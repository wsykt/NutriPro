# -*- coding: utf-8 -*-
"""T17 全链路观测与成本：口径测试。

这里钉住的是**口径**而不是实现细节：
- 缺 token / 缺单价 → unknown + amount=None，不能是 0；
- 估算必须带 basis=assumed_unit_price，不能冒充真实账单；
- 一个请求的 token、分段耗时、失败原因要能落到同一行 trace；
- task_id 与 trace_id 必须互查得到。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from config.settings import settings  # noqa: E402
from observability import cost as cost_mod  # noqa: E402
from observability import trace as trace_mod  # noqa: E402


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = trace_mod.TraceStore(db_path=str(tmp_path / "trace.db"))
    monkeypatch.setattr(trace_mod, "trace_store", s)
    return s


@pytest.fixture(autouse=True)
def _clean_context():
    trace_mod._current_trace_fields.set(None)
    trace_mod._current_trace_id.set(None)
    yield
    trace_mod._current_trace_fields.set(None)
    trace_mod._current_trace_id.set(None)


def _record(store, trace_id, **fields):
    store.record(trace_id, method="POST", path="/api/v1/chat", status=200,
                 elapsed_ms=10, **fields)


def _flush(store):
    """TraceStore 写入是异步队列；统计前必须排空，否则统计到的是"还没写"。"""
    store.flush()


def test_request_tokens_land_in_trace_with_measured_source(store):
    """上游 usage 必须按请求落到 trace，并标明是实测口径。"""
    trace_mod.start_trace("req-token-1")
    trace_mod.note_llm_usage(source="cloud", total=120, input_tokens=80,
                             output_tokens=40, measured=True)
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200,
                        elapsed_ms=30)
    store.flush()

    rec = store.fetch("req-token-1")
    assert rec["cloud_tokens"] == 120
    assert rec["total_tokens"] == 120
    assert rec["token_source"] == "provider_reported"


def test_estimated_and_measured_mix_is_marked_mixed(store):
    """同一请求里估算与实测混用，必须标 mixed，不能算成实测。"""
    trace_mod.start_trace("req-mixed")
    trace_mod.note_llm_usage(source="local", total=10, measured=True)
    trace_mod.note_llm_usage(source="cloud", total=20, measured=False)
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200,
                        elapsed_ms=5)
    store.flush()

    rec = store.fetch("req-mixed")
    assert rec["total_tokens"] == 30
    assert rec["token_source"] == "mixed"


def test_stage_latency_accumulates(store):
    """同一请求多次调用同一阶段应累加，而不是只留最后一次。"""
    trace_mod.start_trace("req-stage")
    trace_mod.note_stage_ms(model_ms=300, retrieval_ms=40)
    trace_mod.note_stage_ms(model_ms=200, persist_ms=15)
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200,
                        elapsed_ms=600)
    store.flush()

    rec = store.fetch("req-stage")
    assert rec["model_ms"] == 500
    assert rec["retrieval_ms"] == 40
    assert rec["persist_ms"] == 15


def test_no_price_configured_yields_unknown_not_zero(store, monkeypatch):
    """没有单价时金额必须是 None —— 0 会被误读成"没有花钱"。"""
    monkeypatch.setattr(settings, "CLOUD_PRICE_PER_TOKEN", "", raising=False)
    monkeypatch.setattr(settings, "LOCAL_PRICE_PER_TOKEN", "", raising=False)
    _record(store, "r-no-price", provider="deepseek", cloud_tokens=500,
            total_tokens=500, token_source="provider_reported")
    _flush(store)

    cost = store.stats(since_hours=24)["cost"]["estimated"]
    assert cost["status"] == "unknown"
    assert cost["amount"] is None
    assert cost["basis"] == "no_price_configured"


def test_configured_price_is_estimate_with_assumed_basis(store, monkeypatch):
    """配置单价后得到的是估算，basis 必须写明 assumed_unit_price。"""
    monkeypatch.setattr(settings, "CLOUD_PRICE_PER_TOKEN", 0.001, raising=False)
    monkeypatch.setattr(settings, "LOCAL_PRICE_PER_TOKEN", 0.0, raising=False)
    _record(store, "r-price", provider="deepseek", cloud_tokens=2000,
            total_tokens=2000, token_source="provider_reported")
    _flush(store)

    cost = store.stats(since_hours=24)["cost"]["estimated"]
    assert cost["status"] == "known"
    assert cost["amount"] == pytest.approx(2.0)
    assert cost["basis"] == "assumed_unit_price"


def test_missing_tokens_make_cost_partial_not_known(store, monkeypatch):
    """有调用没记 token 时只能给下限（partial），并显式报漏记条数。"""
    monkeypatch.setattr(settings, "CLOUD_PRICE_PER_TOKEN", 0.001, raising=False)
    monkeypatch.setattr(settings, "LOCAL_PRICE_PER_TOKEN", 0.0, raising=False)
    _record(store, "r-ok", provider="deepseek", cloud_tokens=1000,
            total_tokens=1000, token_source="provider_reported")
    # 调了模型但没有 token 记账
    _record(store, "r-missing", provider="deepseek")
    _flush(store)

    stats = store.stats(since_hours=24)
    assert stats["tokens_missing"] == 1
    assert stats["tokens_accounted"] == 1
    assert stats["cost"]["estimated"]["status"] == "partial"


def test_provider_reported_zero_is_known_zero(store, monkeypatch):
    """只有上游明确返回 0 token 才允许 known 0；这与"没记录"不是一回事。"""
    monkeypatch.setattr(settings, "CLOUD_PRICE_PER_TOKEN", 0.001, raising=False)
    monkeypatch.setattr(settings, "LOCAL_PRICE_PER_TOKEN", 0.0, raising=False)
    trace_mod.start_trace("r-zero")
    trace_mod.add_trace_fields(provider="deepseek")
    trace_mod.note_llm_usage(source="cloud", total=0, measured=True)
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200,
                        elapsed_ms=3)
    store.flush()

    cost = store.stats(since_hours=24)["cost"]["estimated"]
    assert cost["status"] == "known"
    assert cost["amount"] == 0
    assert cost["basis"] == "assumed_unit_price"


def test_provider_bill_is_separate_from_estimate(store, monkeypatch):
    """真实账单单独返回，不能覆盖/合并估算值。"""
    monkeypatch.setattr(settings, "CLOUD_PRICE_PER_TOKEN", 0.001, raising=False)
    monkeypatch.setattr(settings, "LOCAL_PRICE_PER_TOKEN", 0.0, raising=False)
    _record(store, "r-bill", provider="deepseek", cloud_tokens=1000,
            total_tokens=1000, token_source="provider_reported")
    _flush(store)
    cost_mod.record_provider_bill(
        period_start="2026-11-01", period_end="2026-11-30", amount=9.9,
        currency="CNY", source="deepseek-console",
        db_path=store.db_path,
    )

    cost = store.stats(since_hours=24)["cost"]
    assert cost["estimated"]["amount"] == pytest.approx(1.0)
    assert cost["provider_bill"]["amount"] == pytest.approx(9.9)
    assert cost["authoritative"] == "provider_bill"


def test_task_view_exposes_trace_and_stage_durations():
    """task_id → trace_id、队列等待/执行耗时都要能从任务视图拿到。"""
    from services.generation_tasks import GenerationTaskService

    class _Stub:
        @staticmethod
        def _action_for(row):
            return "none"

    row = {
        "task_id": "task-1", "task_type": "article_mother_draft",
        "status": "succeeded", "stage": "done", "attempt": 1,
        "recovered": 0, "error_code": None, "error_message": None,
        "terminal_reason": None, "trace_id": "trace-abc",
        "created_at": 100.0, "started_at": 100.5, "heartbeat_at": 101.0,
        "finished_at": 102.5, "cancel_requested_at": None,
    }
    view = GenerationTaskService._view(_Stub(), row)
    assert view["trace_id"] == "trace-abc"
    assert view["queue_ms"] == 500
    assert view["exec_ms"] == 2000


def test_task_claim_persists_trace_id(tmp_path):
    """任务底账必须真的存 trace_id（否则视图字段永远是空的）。"""
    from services.generation_tasks import GenerationTaskStore

    store = GenerationTaskStore(db_path=str(tmp_path / "tasks.db"))
    claim = store.claim("task-2", "article_mother_draft", "hash-2", {},
                        trace_id="trace-xyz")
    assert claim.row["trace_id"] == "trace-xyz"
    assert store.get("task-2")["trace_id"] == "trace-xyz"


@pytest.mark.anyio
async def test_validation_failure_leaves_attributable_trace(store):
    """400 校验失败也要在 trace 里留下原因，而不是只有一行日志。"""
    import httpx

    import main as app_module

    token = (settings.INTERNAL_API_TOKEN or "").strip()
    headers = {"X-Trace-Id": "trace-val-fail"}
    if token:
        headers["X-Internal-Token"] = token

    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test",
                                 headers=headers) as client:
        resp = await client.post("/api/v1/chat", json={"user_id": "42"})

    assert resp.status_code == 400
    assert resp.json().get("code") == "MISSING_FIELD"

    store.flush()
    rec = store.fetch("trace-val-fail")
    assert rec is not None, "400 请求没有 trace 行"
    assert rec["status"] == 400
    assert "MISSING_FIELD" in (rec["error"] or "")
