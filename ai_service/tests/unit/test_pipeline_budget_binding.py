# -*- coding: utf-8 -*-
"""pipeline 出站口（call_ollama / call_cloud）的任务预算绑定。

桩边界只有传输层 ``requests.post``（回放预设响应 / 抛预设异常），
账本、预扣、结算、失败分类全部真跑。不起真实模型，不发真实网络请求。
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

AI_SERVICE = Path(__file__).resolve().parents[2]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))


class _Resp:
    """requests.Response 的最小替身。"""

    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


def _tracker():
    return {"total": 0, "calls": 0, "local_calls": 0, "cloud_calls": 0,
            "local_total": 0, "cloud_total": 0}


def _budget_ledger(tmp_path, name="budget.db"):
    from agent.team.budget_ledger import TaskBudgetLedger

    return TaskBudgetLedger(
        db_path=str(tmp_path / name),
        daily_token_limit=10 ** 9,
        legacy_daily_provider=lambda: 0,
    )


def _open_task(ledger, task_id="task-1", *, max_tokens=100_000, max_calls=10):
    from agent.team.contracts import BudgetLimits

    ledger.open_task(task_id, "team_chain_v1",
                     BudgetLimits(max_tokens=max_tokens, max_calls=max_calls),
                     account_group="content:101")


def _bind_scope(ledger, task_id="task-1", step_id="writing"):
    from llm.budget_context import AttemptScope, bind_scope

    bind_scope(AttemptScope(
        ledger=ledger, task_id=task_id, run_id="run-1", step_id=step_id,
        account_group="content:101"))


@pytest.fixture(autouse=True)
def _clear_scope_after():
    from llm.budget_context import clear_scope

    yield
    clear_scope()


def _cloud_ok(usage=True, content="云端正文"):
    payload = {
        "model": "deepseek-chat",
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
    }
    if usage:
        payload["usage"] = {"prompt_tokens": 10, "completion_tokens": 5}
    return _Resp(200, payload)


def _ollama_ok(content="本地正文", usage=True):
    payload = {"message": {"content": content}}
    if usage:
        payload["prompt_eval_count"] = 4
        payload["eval_count"] = 2
    return _Resp(200, payload)


def test_cloud_each_outbound_attempt_is_recorded(tmp_path):
    import pipeline_v32 as pipeline

    ledger = _budget_ledger(tmp_path)
    _open_task(ledger)
    _bind_scope(ledger)
    tracker = _tracker()

    with patch.object(pipeline.requests, "post", return_value=_cloud_ok()) as post:
        assert pipeline.call_cloud("问题", "系统", tracker, "外扩") == "云端正文"
        assert pipeline.call_cloud("问题", "系统", tracker, "外扩") == "云端正文"

    assert post.call_count == 2
    snapshot = ledger.snapshot("task-1")
    assert snapshot["calls"] == 2
    assert [row["kind"] for row in snapshot["rows"]] == ["http_attempt"] * 2
    assert {row["status"] for row in snapshot["rows"]} == {"settled"}
    assert {row["usage_status"] for row in snapshot["rows"]} == {"provider_reported"}
    assert snapshot["used_tokens"] == 30
    # 原有 token 统计口径不变
    assert tracker["calls"] == 2 and tracker["cloud_total"] == 30


def test_outside_scope_keeps_previous_behaviour(tmp_path):
    import pipeline_v32 as pipeline

    from llm.budget_context import clear_scope

    clear_scope()
    ledger = _budget_ledger(tmp_path)
    tracker = _tracker()

    with patch.object(pipeline.requests, "post", return_value=_cloud_ok()) as post:
        assert pipeline.call_cloud("问题", "系统", tracker, "外扩") == "云端正文"
    with patch.object(pipeline.requests, "post", return_value=_ollama_ok()) as local_post:
        with patch.object(pipeline, "OLLAMA_NUM_CTX", 2048), \
                patch.object(pipeline.time, "sleep"):
            assert pipeline.call_ollama("问题", "系统", "qwen", tracker, "框架") == "本地正文"

    assert post.call_count == 1 and local_post.call_count == 1
    snapshot = ledger.snapshot("task-1")
    assert snapshot["rows"] == [] and snapshot["calls"] == 0
    assert tracker["calls"] == 2
    assert tracker["cloud_total"] == 15 and tracker["local_total"] == 1


def test_over_budget_blocks_before_request(tmp_path):
    import pipeline_v32 as pipeline
    from agent.team.contracts import BudgetExhausted

    ledger = _budget_ledger(tmp_path)
    _open_task(ledger, max_calls=0)
    _bind_scope(ledger)

    with patch.object(pipeline.requests, "post", return_value=_cloud_ok()) as post:
        with pytest.raises(BudgetExhausted):
            pipeline.call_cloud("问题", "系统", _tracker(), "外扩")

    post.assert_not_called()
    snapshot = ledger.snapshot("task-1")
    assert snapshot["rows"] == [] and snapshot["calls"] == 0


def test_missing_usage_is_unknown_and_reservation_kept(tmp_path):
    import pipeline_v32 as pipeline

    ledger = _budget_ledger(tmp_path)
    _open_task(ledger)
    _bind_scope(ledger)

    with patch.object(pipeline.requests, "post", return_value=_cloud_ok(usage=False)):
        assert pipeline.call_cloud("问题", "系统", _tracker(), "外扩") == "云端正文"

    snapshot = ledger.snapshot("task-1")
    assert snapshot["calls"] == 1
    row = snapshot["rows"][0]
    assert row["status"] == "unknown"
    assert row["usage_status"] == "unknown"
    assert row["error_code"] == "USAGE_MISSING"
    assert row["actual_tokens"] is None
    # 预扣没被释放：仍然占着额度
    assert snapshot["used_tokens"] == row["reserved_tokens"] > 0


def test_timeout_and_connection_error_keep_reservation(tmp_path):
    import pipeline_v32 as pipeline

    ledger = _budget_ledger(tmp_path)
    _open_task(ledger)
    _bind_scope(ledger)

    with patch.object(pipeline.requests, "post",
                      side_effect=requests.Timeout("read timeout")):
        assert pipeline.call_cloud("问题", "系统", _tracker(), "外扩") is None
    with patch.object(pipeline.requests, "post",
                      side_effect=requests.ConnectionError("connection reset")):
        assert pipeline.call_cloud("问题", "系统", _tracker(), "外扩") is None

    rows = ledger.snapshot("task-1")["rows"]
    assert [row["status"] for row in rows] == ["timeout", "unknown"]
    assert ledger.snapshot("task-1")["calls"] == 2
    assert all(row["status"] != "released" for row in rows)


def test_4xx_releases_reservation_and_is_not_counted(tmp_path):
    import pipeline_v32 as pipeline

    ledger = _budget_ledger(tmp_path)
    _open_task(ledger)
    _bind_scope(ledger)

    with patch.object(pipeline.requests, "post",
                      return_value=_Resp(400, {"error": "bad request"})):
        assert pipeline.call_cloud("问题", "系统", _tracker(), "外扩") is None

    snapshot = ledger.snapshot("task-1")
    assert snapshot["rows"][0]["status"] == "released"
    assert snapshot["rows"][0]["error_code"] == "HTTP_400"
    assert snapshot["calls"] == 0


def test_ollama_counts_every_tier_attempt(tmp_path):
    import pipeline_v32 as pipeline

    ledger = _budget_ledger(tmp_path)
    _open_task(ledger)
    _bind_scope(ledger, step_id="research")
    responses = [
        _Resp(500, {"error": "server exploded"}),
        _ollama_ok(),
    ]

    with patch.object(pipeline.requests, "post", side_effect=responses) as post, \
            patch.object(pipeline, "OLLAMA_NUM_CTX", 2048), \
            patch.object(pipeline.time, "sleep"):
        assert pipeline.call_ollama("问题", "系统", "qwen", _tracker(), "框架") == "本地正文"

    assert post.call_count == 2
    snapshot = ledger.snapshot("task-1")
    assert snapshot["calls"] == 2
    assert [row["status"] for row in snapshot["rows"]] == ["unknown", "settled"]
    assert snapshot["rows"][1]["actual_tokens"] == 6
