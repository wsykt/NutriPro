# -*- coding: utf-8 -*-
"""WP-03 连续候选任务测评：台账、恢复、成本口径与报告。

这些测试**不调模型、不连服务**：执行器用假实现替换，只验测评链路本身。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

AI_SERVICE_DIR = Path(__file__).resolve().parents[2]
if str(AI_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_DIR))

_SCRIPT = AI_SERVICE_DIR / "scripts" / "candidate_batch_eval.py"
_spec = importlib.util.spec_from_file_location("candidate_batch_eval", _SCRIPT)
batch_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(batch_eval)

from tasks.batch_ledger import (  # noqa: E402
    COST_KNOWN,
    COST_UNKNOWN,
    BatchLedger,
    cost_from_tokens,
    task_key,
)


class FakeRunner:
    name = "pipeline"

    def __init__(self, fail_seqs=(), tokens=None):
        self.calls = []
        self.fail_seqs = set(fail_seqs)
        self._tokens = tokens

    def run(self, task, artifact_dir):
        self.calls.append(task["seq"])
        if task["seq"] in self.fail_seqs:
            raise TimeoutError("upstream timed out")
        return {
            "article": "正文 " + task["topic"],
            "checkpoint_id": f"run-{task['seq']}",
            "validation": {"pass": True, "structure_errors": [], "chart_errors": []},
        }

    def tokens(self, result):
        return self._tokens

    def quality(self, result):
        return dict(result["validation"], basis="pipeline_validation")


def _args(tmp_path, **overrides):
    argv = ["--batch-id", "b1", "--runner", "pipeline",
            "--out-dir", str(tmp_path / "batch")]
    for key, value in overrides.items():
        flag = "--" + key.replace("_", "-")
        if isinstance(value, bool):
            if value:
                argv.append(flag)
        else:
            argv.extend([flag, str(value)])
    return batch_eval.parse_args(argv)


def _run(tmp_path, monkeypatch, runner, **overrides):
    monkeypatch.setattr(batch_eval, "build_runner", lambda args: runner)
    summary = batch_eval.run_batch(_args(tmp_path, **overrides))
    return summary, BatchLedger(str(tmp_path / "batch" / "ledger.db"))


# ======================================================================
# 成本口径
# ======================================================================
def test_cost_is_unknown_without_price_not_zero():
    cost = cost_from_tokens({"total": 1000}, None)
    assert cost["status"] == COST_UNKNOWN
    assert cost["amount"] is None
    assert "单价" in cost["note"]


def test_cost_is_unknown_without_tokens():
    cost = cost_from_tokens(None, 0.000002)
    assert cost["status"] == COST_UNKNOWN
    assert cost["amount"] is None


def test_cost_can_be_known_zero_when_usage_is_really_zero():
    cost = cost_from_tokens({"total": 0}, 0.000002)
    assert cost["status"] == COST_KNOWN
    assert cost["amount"] == 0.0


def test_cost_falls_back_to_local_plus_cloud():
    cost = cost_from_tokens({"local": 100, "cloud": 50, "total": None}, 0.01)
    assert cost["status"] == COST_KNOWN
    assert cost["amount"] == pytest.approx(1.5)


# ======================================================================
# 台账与恢复
# ======================================================================
def test_prepare_rejects_changed_input_for_same_seq(tmp_path):
    ledger = BatchLedger(str(tmp_path / "l.db"))
    ledger.prepare("b1", [{"seq": 1, "topic": "A", "persona": "p"}], "pipeline")
    with pytest.raises(ValueError, match="task_key 不一致"):
        ledger.prepare("b1", [{"seq": 1, "topic": "B", "persona": "p"}], "pipeline")


def test_recover_running_marks_interrupted(tmp_path):
    ledger = BatchLedger(str(tmp_path / "l.db"))
    ledger.prepare("b1", [{"seq": 1, "topic": "A", "persona": "p"}], "pipeline")
    ledger.mark_running("b1", 1)
    assert ledger.recover_running("b1") == 1
    row = ledger.list_tasks("b1")[0]
    assert row["status"] == "interrupted"
    assert row["failure_class"] == "interrupted"


def test_interrupt_then_resume_does_not_regenerate_finished_tasks(tmp_path, monkeypatch):
    runner = FakeRunner()
    summary, ledger = _run(tmp_path, monkeypatch, runner, simulate_interrupt=3)
    assert summary["simulated_interrupt"] is True
    assert summary["success"] == 3
    assert runner.calls == [1, 2, 3]
    assert (tmp_path / "batch" / "report-interrupted.md").exists()
    assert (tmp_path / "batch" / "summary-interrupted.json").exists()

    second = FakeRunner()
    summary2, ledger = _run(tmp_path, monkeypatch, second, resume=True)
    assert summary2["success"] == 10
    assert second.calls == [4, 5, 6, 7, 8, 9, 10], "已完成任务不得再次执行"
    assert summary2["resumed_count"] == 3
    assert summary2["rework_count"] == 0


def test_failed_task_is_retained_and_classified(tmp_path, monkeypatch):
    runner = FakeRunner(fail_seqs={2})
    summary, ledger = _run(tmp_path, monkeypatch, runner)
    assert summary["success"] == 9
    assert summary["failed"] == 1
    assert summary["failure_classes"] == {"timeout": 1}

    row = [r for r in ledger.list_tasks("b1") if r["seq"] == 2][0]
    assert row["status"] == "failed"
    assert row["cost_status"] == COST_UNKNOWN
    assert Path(row["artifact_dir"], "error.txt").exists()
    assert "TimeoutError" in Path(row["artifact_dir"], "error.txt").read_text(encoding="utf-8")


def test_retry_failed_counts_as_rework(tmp_path, monkeypatch):
    _run(tmp_path, monkeypatch, FakeRunner(fail_seqs={2}))
    summary, _ = _run(tmp_path, monkeypatch, FakeRunner(), resume=True, retry_failed=True)
    assert summary["success"] == 10
    assert summary["rework_count"] == 1
    assert summary["failure_classes"] == {}


# ======================================================================
# 汇总与报告
# ======================================================================
def test_summary_percentiles_and_unknown_cost(tmp_path, monkeypatch):
    # 直接用台账造 10 条不同耗时，避免依赖真实时钟
    ledger = BatchLedger(str(tmp_path / "l.db"))
    ledger.prepare("b1", [{"seq": i, "topic": f"T{i}", "persona": "p"} for i in range(1, 11)],
                   "pipeline")
    for i in range(1, 11):
        ledger.mark_running("b1", i)
        ledger.mark_success("b1", i, duration_ms=i * 100, tokens=None,
                            cost=cost_from_tokens(None, None), quality_pass=True,
                            quality={"pass": True}, artifact_dir=str(tmp_path / f"t{i}"),
                            checkpoint_id=None, result_sha256="x")
    summary = ledger.summary("b1")
    assert summary["p50_ms"] == 500
    assert summary["p95_ms"] == 1000
    assert summary["cost_complete"] is False
    assert summary["cost_unknown_tasks"] == 10
    assert summary["cost_known_total"] is None


def test_report_states_unknown_cost_and_failure_class(tmp_path, monkeypatch):
    _run(tmp_path, monkeypatch, FakeRunner(fail_seqs={3}))
    report = (tmp_path / "batch" / "report.md").read_text(encoding="utf-8")
    assert "连续候选任务测评报告" in report
    assert "unknown" in report
    assert "成本：**不完整**" in report
    assert "timeout" in report
    assert "P50/P95" in report


def test_task_key_is_stable_and_input_sensitive():
    base = {"topic": "A", "persona": "p", "keywords": ["k1", "k2"]}
    assert task_key("b", 1, base, "pipeline") == task_key("b", 1, base, "pipeline")
    assert task_key("b", 1, base, "pipeline") != task_key("b", 1, base, "http")
    changed = dict(base, topic="B")
    assert task_key("b", 1, base, "pipeline") != task_key("b", 1, changed, "pipeline")


def test_small_batch_conclusion_does_not_overclaim():
    summary = {"model_stub": False, "total": 1}
    assert "样本不足 10 条" in batch_eval._conclusion(summary)


def test_java_runner_reuses_generation_id_and_parses_tokens(tmp_path, monkeypatch):
    """java-candidate 模式：同 generationId 重试必须命中同一条候选。"""
    import requests

    calls = []

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "id": 7,
                "status": "pending_review",
                "technicalStatus": "passed",
                "reportJson": json.dumps({
                    "generationContext": {
                        "tokens": {"local": {"total": 10}, "cloud": {"total": 20}, "total": 30}
                    },
                    "gateStatus": "pending_review",
                    "technicalStatus": "passed",
                }),
            }

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "body": json})
        return FakeResponse()

    monkeypatch.setattr(requests, "post", fake_post)
    runner = batch_eval.JavaCandidateRunner("http://fake", "token", 10)
    result = runner.run({"article_id": 3, "_generation_id": "gen-1"}, tmp_path)

    assert len(calls) == 2
    assert [c["body"]["generationId"] for c in calls] == ["gen-1", "gen-1"]
    assert result["_retry"]["same_candidate_id"] is True
    assert runner.tokens(result)["total"] == 30
    assert runner.quality(result)["pass"] is True
