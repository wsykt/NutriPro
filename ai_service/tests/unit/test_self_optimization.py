"""受控自优化流程的结构性测试。

这里不测"AI 改得好不好"，只测流程不变量：
证据强制、去重统计、候选不可执行、评测独立、AI 不能批准、
无批准不生效、生效可回退、CLI 不存在自动入口。
"""

from __future__ import annotations

import inspect
import json
import shutil
from pathlib import Path

import pytest

from eval.self_optimization import evaluation
from optimization.apply import ApprovalRequired, apply_approved_candidate
from optimization.candidates import (
    CandidateRejected,
    CandidateStore,
    compute_content_hash,
)
from optimization import cli
from optimization.feedback_intake import FeedbackIntake
from optimization.ledger import Ledger, sha256_file
from optimization.service import SelfOptimizationService
from optimization.taxonomy import ProblemValidationError

AI_SERVICE = Path(__file__).resolve().parents[2]
EVAL_SOURCE = Path(evaluation.__file__).resolve().parent
BUSINESS_FILE = AI_SERVICE / "feedback" / "store.py"

PAYLOAD = {
    "parameters": {
        "plausible_lower_bound": 8.0,
        "suspect_below": 10.0,
        "range_endpoints": "inclusive",
    },
    "rule_text": "百分数区间按两端解析，下界 8% 视为常规；单值 <10% 仍上报。",
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    eval_dir = tmp_path / "eval"
    eval_dir.mkdir()
    for name in ("evidence_metric_v1.json", "thresholds_v1.json"):
        shutil.copy(EVAL_SOURCE / name, eval_dir / name)
    monkeypatch.setenv("SELF_OPT_EVAL_DIR", str(eval_dir))
    monkeypatch.setenv("SELF_OPT_DATA_DIR", str(tmp_path / "data"))
    evaluation.lock_eval(actor="human:fixture", reason="测试初始化评测锁")
    service = SelfOptimizationService()
    return {"tmp": tmp_path, "service": service, "eval_dir": eval_dir}


def _record_problem(service, **overrides):
    kwargs = dict(
        problem_type="evidence_support",
        version="prompts.evidence.v3",
        failure_code="EVIDENCE_PERCENT_RANGE_LOWER_BOUND",
        evidence=["gate:task-09"],
        source="drill",
        note="8% 区间下界被误判",
    )
    kwargs.update(overrides)
    return service.intake(**kwargs)


def _propose(service, problem, **overrides):
    kwargs = dict(
        kind="declarative_rule",
        rule_id="evidence-percent-bound-v2",
        title="百分数区间按两端解析",
        problem_type="evidence_support",
        problem_ids=[problem["problem_id"]],
        rationale="task-09 中 8%~12% 的下界 8% 被旧规则误判为可疑。",
        payload=PAYLOAD,
        affected_paths=["ai_service/optimization/runtime/rules/evidence_percent_bound.json"],
        created_by="ai:optimizer",
    )
    kwargs.update(overrides)
    return service.propose(**kwargs)["candidate"]


def _to_approved(service):
    problem = _record_problem(service)
    candidate = _propose(service, problem)
    report = service.evaluate(candidate["candidate_id"])
    assert report["status"] == "pass", report
    service.precheck(
        candidate_id=candidate["candidate_id"],
        actor="ai:reviewer",
        verdict="pass",
        notes="独立评测 6/6，无假阳性",
    )
    service.approve(
        candidate_id=candidate["candidate_id"],
        approver="human:reviewer",
        reason="人工核对用例与报告",
    )
    return problem, candidate


# ----------------------------------------------------------------------
# 反馈 -> 问题
# ----------------------------------------------------------------------
def test_problem_requires_known_type_and_evidence(env):
    service = env["service"]
    with pytest.raises(ProblemValidationError):
        _record_problem(service, problem_type="probably_bad")
    with pytest.raises(ProblemValidationError):
        _record_problem(service, evidence=[])
    with pytest.raises(ProblemValidationError):
        _record_problem(service, evidence=["unknown-kind:x"])
    with pytest.raises(ProblemValidationError):
        _record_problem(service, evidence=["gate:"])


def test_dedup_merges_occurrences_and_stats(env):
    service = env["service"]
    first = _record_problem(service)
    second = _record_problem(
        service, evidence=["article:art-20261114-02"], source="user-report"
    )
    assert first["event"] == "recorded"
    assert second["event"] == "merged"
    assert second["problem_id"] == first["problem_id"]
    stats = service.stats()
    assert stats["occurrences"] == 2
    assert stats["problems"] == 1
    assert stats["by_type"]["evidence_support"] == 2
    assert stats["by_evidence_kind"] == {"article": 1, "gate": 1}

    _record_problem(
        service, problem_type="chart_shape", failure_code="CHART_SINGLE_ROW"
    )
    assert service.stats()["by_type"]["chart_shape"] == 1
    assert service.stats(problem_type="chart_shape")["problems"] == 1


# ----------------------------------------------------------------------
# 候选
# ----------------------------------------------------------------------
def test_candidate_rejects_executable_payload(env):
    service = env["service"]
    problem = _record_problem(service)
    with pytest.raises(CandidateRejected):
        _propose(service, problem, payload={**PAYLOAD, "patch": "--- a\n+++ b"})
    with pytest.raises(CandidateRejected):
        _propose(service, problem, payload={**PAYLOAD, "parameters": {"script": "rm"}})
    with pytest.raises(CandidateRejected):
        _propose(service, problem, kind="auto_patch")


def test_candidate_cannot_touch_eval_or_business_code(env):
    service = env["service"]
    problem = _record_problem(service)
    for bad in (
        ["ai_service/pipeline_v32.py"],
        ["ai_service/eval/self_optimization/evidence_metric_v1.json"],
        ["ai_service/optimization/runtime/../pipeline_v32.py"],
    ):
        with pytest.raises(CandidateRejected):
            _propose(service, problem, affected_paths=bad)


def test_candidate_creation_does_not_modify_business_files(env):
    service = env["service"]
    before = sha256_file(BUSINESS_FILE)
    _propose(service, _record_problem(service))
    assert sha256_file(BUSINESS_FILE) == before


def test_tampered_candidate_file_is_rejected(env):
    service = env["service"]
    candidate = _propose(service, _record_problem(service))
    ledger = Ledger()
    path = ledger.path(f"candidates/{candidate['candidate_id']}.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["payload"]["parameters"]["suspect_below"] = 1.0
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CandidateRejected):
        CandidateStore(ledger).load(candidate["candidate_id"])


# ----------------------------------------------------------------------
# 评测独立性
# ----------------------------------------------------------------------
def test_eval_set_tamper_is_detected(env):
    service = env["service"]
    candidate = _propose(service, _record_problem(service))
    suite = env["eval_dir"] / "evidence_metric_v1.json"
    suite.write_text(suite.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(evaluation.EvalSuiteChanged):
        service.evaluate(candidate["candidate_id"])


def test_candidate_cannot_loosen_thresholds(env):
    service = env["service"]
    problem = _record_problem(service)
    candidate = _propose(
        service,
        problem,
        payload={
            "parameters": {
                "plausible_lower_bound": 0.0,
                "suspect_below": 1.0,
                "range_endpoints": "inclusive",
            },
            "rule_text": "放宽到所有数字都不上报",
        },
    )
    report = service.evaluate(candidate["candidate_id"])
    assert report["status"] == "fail"
    assert any("PARAMETER_DRIFT" in r for r in report["reasons"])


def test_unknown_rule_is_not_evaluable_and_fails(env):
    service = env["service"]
    candidate = _propose(
        service, _record_problem(service), rule_id="evidence-percent-bound-v99"
    )
    report = service.evaluate(candidate["candidate_id"])
    assert report["status"] == "fail"
    assert any("UNSUPPORTED_RULE" in r for r in report["reasons"])


def test_evaluation_improves_over_baseline(env):
    service = env["service"]
    candidate = _propose(service, _record_problem(service))
    report = service.evaluate(candidate["candidate_id"])
    assert report["baseline"]["case_pass_rate"] < report["candidate"]["case_pass_rate"]
    assert report["candidate"]["false_positive_rate"] == 0.0
    assert report["candidate"]["recall"] == 1.0
    assert report["status"] == "pass"


# ----------------------------------------------------------------------
# 批准 / 生效 / 回退
# ----------------------------------------------------------------------
def test_ai_cannot_approve_or_submit_human_precheck(env):
    service = env["service"]
    candidate = _propose(service, _record_problem(service))
    service.evaluate(candidate["candidate_id"])
    with pytest.raises(PermissionError):
        service.approve(
            candidate_id=candidate["candidate_id"],
            approver="ai:reviewer",
            reason="模型认为可以",
        )
    with pytest.raises(PermissionError):
        service.precheck(
            candidate_id=candidate["candidate_id"],
            actor="human:reviewer",
            verdict="pass",
        )


def test_apply_blocked_without_human_approval(env):
    service = env["service"]
    candidate = _propose(service, _record_problem(service))
    service.evaluate(candidate["candidate_id"])
    service.precheck(
        candidate_id=candidate["candidate_id"], actor="ai:reviewer", verdict="pass"
    )
    with pytest.raises(ApprovalRequired):
        service.apply(candidate["candidate_id"])
    assert not Ledger().exists("state.json")


def test_apply_signature_has_no_bypass(env):
    params = set(inspect.signature(apply_approved_candidate).parameters)
    assert params == {"candidate_id", "ledger"}


def test_approved_apply_then_rollback_records_who_why(env):
    service = env["service"]
    _, candidate = _to_approved(service)
    applied = service.apply(candidate["candidate_id"])
    assert applied["state"]["version"] == 1
    assert applied["approval"]["ai_precheck_is_basis"] is False
    rule = applied["state"]["rules"]["evidence-percent-bound-v2"]
    assert rule["candidate_id"] == candidate["candidate_id"]
    assert service.candidate_status(candidate["candidate_id"])["status"] == "applied"

    rolled = service.rollback(actor="human:reviewer", reason="演练回退到基线")
    assert rolled["state"]["version"] == 0
    assert rolled["rollback"]["actor"] == "human:reviewer"
    assert rolled["rollback"]["reason"] == "演练回退到基线"
    assert rolled["rollback"]["from_version"] == 1

    ledger = Ledger()
    assert ledger.read("rollbacks.jsonl")[-1]["to_version"] == 0
    assert service.candidate_status(candidate["candidate_id"])["status"] == "rolled_back"

    with pytest.raises(PermissionError):
        service.rollback(actor="ai:optimizer", reason="自动回退")
    with pytest.raises(ValueError):
        service.rollback(actor="human:reviewer", reason="")


def test_lock_eval_rejected_while_candidate_in_flight(env):
    service = env["service"]
    _propose(service, _record_problem(service))
    with pytest.raises(ValueError):
        service.lock_eval(actor="human:reviewer", reason="想换评测集")
    with pytest.raises(PermissionError):
        service.lock_eval(actor="ai:optimizer", reason="AI 想换评测集")


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def test_cli_exposes_no_auto_or_force_command():
    parser = cli._build_parser()
    for action in parser._actions:
        if action.__class__.__name__ != "_SubParsersAction":
            continue
        names = set(action.choices)
        assert not any("auto" in n or "force" in n for n in names)
        assert {"intake", "propose", "evaluate", "precheck", "approve", "apply", "rollback"} <= names


def test_apply_without_approval_via_cli_returns_exit_3(env, capsys):
    service = env["service"]
    candidate = _propose(service, _record_problem(service))
    service.evaluate(candidate["candidate_id"])
    code = cli.main(["apply", "--candidate", candidate["candidate_id"]])
    out = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_APPROVAL_REQUIRED
    assert out["error"] == "ApprovalRequired"
