# -*- coding: utf-8 -*-
"""反馈采集单测（数据飞轮入口）。

三条核心不变量：
1. **没有 trace_id 的反馈要被拒绝** —— 无法归因的反馈是噪声，接受它只会制造虚假数据量；
2. **写入即归因** —— 能从 trace 反查 route / prompt_version / 护栏裁决；
3. **归因失败不阻断写入** —— trace 已过期时反馈仍须保存（只是 enriched=0）。
"""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from feedback.store import VALID_REASONS, FeedbackStore  # noqa: E402
from observability import trace as trace_mod  # noqa: E402


@pytest.fixture
def store(tmp_path):
    return FeedbackStore(db_path=str(tmp_path / "feedback.db"))


@pytest.fixture
def traced(tmp_path, monkeypatch):
    """准备一条可被归因的 trace 记录。"""
    trace_store = trace_mod.TraceStore(db_path=str(tmp_path / "trace.db"))
    monkeypatch.setattr(trace_mod, "trace_store", trace_store)

    trace_mod.start_trace("trace-for-feedback")
    trace_mod.add_trace_fields(
        route="C_direct_fallback_local",
        prompt_version="h1234567890",
        guard_func_type="qa",
        guard_decision="warn",
        retrieved_count=4,
    )
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200, elapsed_ms=800)
    trace_store.flush()
    return trace_store


# ----------------------------------------------------------------------
# 写入
# ----------------------------------------------------------------------

def test_add_up_and_down(store):
    up = store.add(rating="up", trace_id="t1", user_id=7)
    down = store.add(rating="down", trace_id="t2", reason="accuracy")
    assert up["rating"] == "up"
    assert down["reason"] == "accuracy"
    assert down["id"] > up["id"]


def test_invalid_rating_rejected(store):
    with pytest.raises(ValueError):
        store.add(rating="meh")


def test_unknown_reason_downgraded_to_other(store):
    """未知归因不应报错打断用户，降级为 other 即可。"""
    record = store.add(rating="down", trace_id="t", reason="i_am_not_a_reason")
    assert record["reason"] == "other"


# ----------------------------------------------------------------------
# 回流：反馈 → 飞轮样本库
# ----------------------------------------------------------------------

def test_reflux_to_flywheel_seeds_good_and_bad_samples(tmp_path):
    """👍 入 good 池（过护栏闸门）、👎 入 bad 池；这是 P1-4 真正闭环的燃料来源。"""
    from flywheel.store import QASampleStore

    fstore = QASampleStore(db_path=str(tmp_path / "flywheel.db"))
    fb = FeedbackStore(db_path=str(tmp_path / "fb.db"))

    good_id = fb.reflux_to_flywheel(
        question="糖尿病人能吃西瓜吗", answer="建议少量食用并监测血糖。",
        rating="up", store=fstore)
    bad_id = fb.reflux_to_flywheel(
        question="降压药能自己停吗", answer="可以自己停药没问题。",
        rating="down", store=fstore)

    assert good_id is not None, "👍 好答案应入池"
    assert bad_id is not None, "👎 差答案也应入池（供 badcase 分析）"
    assert len(fstore.good_samples()) == 1
    assert len(fstore.bad_samples()) == 1


def test_reflux_to_flywheel_is_noop_without_text():
    """缺问答文本时静默跳过，不报错、不写库。"""
    fb = FeedbackStore(db_path=":memory:")
    assert fb.reflux_to_flywheel(question="", answer="", rating="up") is None
    assert fb.reflux_to_flywheel(question="q", answer="", rating="up") is None


def test_reflux_to_flywheel_fail_safe_on_store_error():
    """飞轮故障绝不影响反馈写入 —— 异常必须被吞掉并返回 None。"""
    fb = FeedbackStore(db_path=":memory:")

    class BoomStore:
        enabled = True

        def add(self, **kwargs):
            raise RuntimeError("simulated flywheel outage")

    assert fb.reflux_to_flywheel(
        question="q", answer="a", rating="up", store=BoomStore()) is None


def test_all_documented_reasons_accepted(store):
    for reason in VALID_REASONS:
        assert store.add(rating="down", trace_id="t", reason=reason)["reason"] == reason


# ----------------------------------------------------------------------
# 归因（本模块的核心价值）
# ----------------------------------------------------------------------

def test_feedback_is_attributed_from_trace(store, traced):
    record = store.add(rating="down", trace_id="trace-for-feedback", reason="accuracy")
    assert record["enriched"] == 1
    assert record["route"] == "C_direct_fallback_local"
    assert record["prompt_version"] == "h1234567890"
    assert record["func_type"] == "qa"
    assert record["guardian"] == "warn"
    assert record["retrieved_count"] == 4


def test_attribution_degrades_gracefully_when_trace_expired(store, traced):
    """trace 已过期/不存在时，反馈仍须写入成功。"""
    record = store.add(rating="down", trace_id="not-a-real-trace", reason="vague")
    assert record["id"] is not None
    assert record["enriched"] == 0
    assert record["route"] is None


def test_comment_is_redacted_before_storage(store, traced):
    """用户常在补充说明里写手机号 —— 落库前必须脱敏。"""
    record = store.add(rating="down", trace_id="trace-for-feedback",
                       comment="我妈手机号13812345678，她的情况没说清")
    assert "13812345678" not in (record["comment"] or "")
    assert "[手机号]" in (record["comment"] or "")


def test_long_comment_is_truncated(store):
    record = store.add(rating="down", trace_id="t", comment="啊" * 2000)
    assert len(record["comment"]) <= 500


# ----------------------------------------------------------------------
# 查询与统计
# ----------------------------------------------------------------------

def test_badcases_only_include_attributed_downs(store, traced):
    store.add(rating="up", trace_id="trace-for-feedback")
    store.add(rating="down", trace_id="trace-for-feedback", reason="accuracy")
    store.add(rating="down", trace_id="no-such-trace", reason="vague")   # 未归因

    badcases = store.badcases()
    assert len(badcases) == 1
    assert badcases[0]["reason"] == "accuracy"


def test_stats_reports_satisfaction_and_attribution(store, traced):
    store.add(rating="up", trace_id="trace-for-feedback")
    store.add(rating="up", trace_id="trace-for-feedback")
    store.add(rating="down", trace_id="trace-for-feedback", reason="blocked")
    store.add(rating="down", trace_id="expired", reason="blocked")

    stats = store.stats(since_days=30)
    assert stats["total"] == 4
    assert stats["up"] == 2
    assert stats["down"] == 2
    assert stats["satisfaction_rate"] == 0.5
    assert stats["attribution_coverage"] == 0.75
    reasons = {item["reason"]: item["count"] for item in stats["by_reason"]}
    assert reasons["blocked"] == 2
    # 按 prompt 版本下钻：正是"哪一版模板更容易被点踩"的依据
    prompts = {item["prompt_version"]: item["downs"] for item in stats["by_prompt_version"]}
    assert prompts.get("h1234567890") == 1


def test_export_badcases_writes_jsonl(store, traced, tmp_path):
    store.add(rating="down", trace_id="trace-for-feedback", reason="accuracy")
    target = tmp_path / "badcases.jsonl"
    count = store.export_badcases(str(target), limit=10)
    assert count == 1
    lines = target.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    import json
    assert json.loads(lines[0])["reason"] == "accuracy"


# ----------------------------------------------------------------------
# 路由层：trace_id 是硬要求
# ----------------------------------------------------------------------

def test_router_rejects_feedback_without_trace_id():
    """没有 trace_id 的反馈必须被拒绝 —— 否则会攒出一堆无法归因的噪声。"""
    from routers import feedback as feedback_router
    response = asyncio.run(feedback_router.submit_feedback({"rating": "down"}))
    assert response.status_code == 400
    import json
    body = json.loads(response.body)
    assert body["detail"] == "MISSING_TRACE_ID"


def test_router_rejects_invalid_rating():
    from routers import feedback as feedback_router
    response = asyncio.run(feedback_router.submit_feedback(
        {"rating": "maybe", "trace_id": "abc"}))
    assert response.status_code == 400


def test_router_accepts_valid_feedback(store, traced, monkeypatch):
    from routers import feedback as feedback_router
    monkeypatch.setattr(feedback_router, "feedback_store", store)

    result = asyncio.run(feedback_router.submit_feedback({
        "rating": "down", "trace_id": "trace-for-feedback", "reason": "blocked",
    }))
    assert result["code"] == 200
    assert result["data"]["attributed"] is True
    assert result["data"]["route"] == "C_direct_fallback_local"
