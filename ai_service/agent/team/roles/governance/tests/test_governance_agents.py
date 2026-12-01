# -*- coding: utf-8 -*-
"""治理与运维组：配置、适配器、链路与门禁的验收。

桩的边界
--------
本组适配器不调用任何外部模型或 HTTP。测试里唯一的替身是进程边界：
``GenerationTaskService`` 原本 spawn 子进程执行 runner，测试把 ``Popen``
换成"同进程调用同一个 ``runner.main``"。任务的鉴权、预扣、检查点、终态
全部走生产代码。另有一个测试用自造的 ``answer_provider`` 验证
``eval.runner.run_eval`` 的注入路径，该 provider 只是确定性的字符串返回，
不代表真实模型质量。

没有用桩顶替真实实现：TraceStore / FeedbackStore / TaskBudgetLedger /
CandidateStore / prompt_control / kb_approval 都是真实读写本地 SQLite 或 JSONL。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

AI_SERVICE = Path(__file__).resolve().parents[5]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.team_policy import TeamRunPolicy  # noqa: E402

# 隔离测试授权：显式放行治理组角色（运行开关默认关闭）
ISOLATED = TeamRunPolicy.isolated([
    "governance.budget_ledger", "governance.audit_trace",
    "governance.improvement", "governance.ops", "governance.release_gate",
])


class _InlinePopen:
    """只桩进程边界：子进程换成同进程执行同一个治理 runner。"""

    def __init__(self, cmd, **kwargs):
        from agent.team.roles.governance import runner
        self.pid = os.getpid()
        self.returncode = runner.main([str(cmd[-1])])

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture()
def dispatcher(tmp_path):
    from agent.team.access_gate import StaticRelationGateway
    from agent.team.roles.governance.chain import build_governance_dispatcher
    with patch("services.generation_tasks.subprocess.Popen", _InlinePopen):
        instance = build_governance_dispatcher(
            data_dir=str(tmp_path / "data"),
            relation_gateway=StaticRelationGateway(confirmed={(101, 202)}),
            daily_token_limit=10_000_000,
            run_policy=ISOLATED,
        )
        instance.service.poll_interval = 0
        yield instance


# ---------------------------------------------------------------- 配置

def test_configs_are_consistent_and_tools_exist():
    from agent.team.roles.governance.spec import validate_all
    report = validate_all()
    assert report["ok"] is True, json.dumps(report, ensure_ascii=False, indent=2)
    assert set(report["roles"]) == {
        "budget_ledger", "audit_trace", "release_gate", "improvement", "ops",
    }
    for role in report["roles"].values():
        assert role["action"] == "READ"
        assert role["budget"]["max_tokens"] > 0
        assert role["tools"]


def test_adapters_have_no_write_or_approval_calls():
    from agent.team.roles.governance.spec import scan_adapter_sources
    scan = scan_adapter_sources()
    assert scan["files"], "适配器文件没有被扫描到"
    assert scan["hits"] == [], scan["hits"]


def test_human_gate_required_for_release_and_improvement():
    from agent.team.roles.governance.spec import load_all
    specs = {spec.role_id: spec for spec in load_all()}
    for role in ("release_gate", "improvement"):
        gate = specs[role].human_gate
        assert gate["required"] is True
        assert gate["agent_may_execute"] is False
        assert gate["human_actions"]
        assert gate["agent_forbidden"]


# ---------------------------------------------------------------- 适配器

def test_budget_summary_matches_real_ledger(tmp_path):
    from agent.team.budget_ledger import TaskBudgetLedger
    from agent.team.contracts import BudgetLimits
    from agent.team.roles.governance.adapters import budget_ledger

    db_path = str(tmp_path / "team_budget.db")
    ledger = TaskBudgetLedger(db_path=db_path, daily_token_limit=100000)
    ledger.open_task("task-a", "team_chain_v1", BudgetLimits(max_tokens=1000, max_calls=2),
                     account_group="gov:101", actor_id=101, subject_id=202)
    reservation = ledger.reserve("task-a", run_id="r1", step_id="s1", tokens=500,
                                 model="m", source="cloud", account_group="gov:101")
    ledger.settle(reservation.ledger_id, actual_tokens=320, model="m")

    env = budget_ledger.run({}, {"paths": {"ledger_db": db_path}})
    output = env["output"]
    assert env["usage"] == {"tokens": 0, "calls": 0}
    assert output["daily"]["ledger_tokens"] == 320
    assert output["daily"]["calls"] == 1
    assert output["tasks"][0]["task_id"] == "task-a"
    # 单价未配置时金额保持 None，适配器不补 0
    assert output["daily"]["ledger_cents"] is None
    assert "unit_price_not_configured" in output["gaps"]


def test_audit_trace_redacts_text_and_reports_anomalies(tmp_path):
    from observability.trace import TraceStore
    from agent.team.roles.governance.adapters import audit_trace

    trace_db = str(tmp_path / "trace.db")
    store = TraceStore(db_path=trace_db)
    store.record("t-1", path="/api/chat", status=500, elapsed_ms=1200,
                 cloud_tokens=10, meta='{"prompt":"用户原文 secret"}',
                 error="upstream secret stack", retrieved_ids="chunk-1,chunk-2")
    store.record("t-2", path="/api/chat", status=200, elapsed_ms=300,
                 cloud_tokens=5, meta='{"prompt":"另一段原文"}')
    store.flush()

    env = audit_trace.run({"window_hours": 24}, {"paths": {
        "trace_db": trace_db,
        "background_db": str(tmp_path / "bg.db"),
        "task_db": str(tmp_path / "gt.db"),
    }})
    output = env["output"]
    assert output["stats"]["total"] == 2
    assert output["stats"]["errors"] == 1
    assert len(output["recent"]) == 2
    dumped = json.dumps(output["recent"], ensure_ascii=False)
    assert "secret" not in dumped and "用户原文" not in dumped
    assert set(output["redaction"]["dropped_fields"]) >= {"meta", "error", "retrieved_ids"}
    assert any(item["kind"] == "http_errors" for item in output["anomalies"])
    assert env["result"]["publication_allowed"] is False


def test_audit_trace_requires_window_hours():
    from agent.team.roles.governance.adapters import audit_trace
    env = audit_trace.run({}, {})
    assert env["result"]["status"] == "blocked"
    assert env["result"]["coverage"]["missing"] == ["window_hours"]


def test_release_gate_never_publishes_prompt_override(tmp_path):
    from agent.team.roles.governance.adapters import release_gate
    from generations import prompt_control
    from optimization.ledger import Ledger

    root = tmp_path / "self_optimization"
    ledger = Ledger(root)
    request = prompt_control.request_override(
        func_type="chat", mode="default", text="新的提示词",
        requested_by="ai:improvement", reason="单测", ledger=ledger,
    )
    ctx = {"paths": {"self_opt_data_dir": str(root)}}

    first = release_gate.run(
        {"target_kind": "prompt_override", "request_id": request["request_id"]}, ctx)
    assert "HUMAN_APPROVAL_MISSING" in first["output"]["blocking"]
    assert "EVAL_REQUIRED" in first["output"]["blocking"][0]
    assert first["output"]["publication_allowed"] is False
    assert first["result"]["publication_allowed"] is False

    # 只通过人工批准，仍然缺独立评测 -> 闸门继续挡住
    prompt_control.approve_override(
        request_id=request["request_id"], approver="human:tester",
        reason="人工同意", ledger=ledger)
    second = release_gate.run(
        {"target_kind": "prompt_override", "request_id": request["request_id"]}, ctx)
    assert second["output"]["approval_present"] is True
    assert any(item.startswith("EVAL_REQUIRED") for item in second["output"]["blocking"])
    assert second["output"]["ready_for_human_action"] is False

    # 没有生成生效文件，也没有 applied 事件
    files = {path.name for path in root.rglob("*") if path.is_file()}
    assert request["request_id"] in "".join(files)
    assert not any(name.endswith(".md") for name in files)
    events = [json.loads(line) for line in
              (root / "prompt_overrides.jsonl").read_text(encoding="utf-8").splitlines()]
    assert not any(event.get("event") == "applied" for event in events)


def test_release_gate_article_is_explicitly_blocked():
    from agent.team.roles.governance.adapters import release_gate
    env = release_gate.run({"target_kind": "article", "article_id": "a-1"}, {})
    assert env["result"]["status"] == "blocked"
    assert "ARTICLE_PUBLISH_GATE_NOT_CALLABLE_FROM_AI_SERVICE" in env["output"]["blocking"]
    assert env["output"]["publication_allowed"] is False


def test_improvement_only_returns_reject_or_needs_human(tmp_path):
    from agent.team.roles.governance.adapters import improvement
    from feedback.store import FeedbackStore

    feedback_db = str(tmp_path / "feedback.db")
    store = FeedbackStore(db_path=feedback_db)
    for _ in range(3):
        store.add(rating="down", reason="other", comment="数值不对")

    env = improvement.run(
        {"problem_scope": "数值准确性"},
        {"paths": {"feedback_db": feedback_db,
                   "self_opt_data_dir": str(tmp_path / "self_optimization")}},
    )
    output = env["output"]
    assert output["recommendation"] in ("reject", "needs_human")
    assert output["recommendation"] != "approve"
    assert output["approval_required"] is True
    assert output["publication_allowed"] is False
    assert output["feedback"]["stats"]["down"] == 3
    assert any(item["kind"] == "repeated_reason" for item in output["findings"])
    assert not (tmp_path / "self_optimization" / "approvals.jsonl").exists()


def test_improvement_eval_runner_uses_injected_provider(tmp_path):
    """只验证注入边界：用仓库自带的离线 reference provider，不调用模型。"""
    from agent.team.roles.governance.adapters import improvement
    from eval.providers import ReferenceProvider

    cases = [{
        "id": "case-1", "question": "蛋白质吃多少",
        "reference_answer": "参考答案", "expected_points": [],
    }]
    env = improvement.run(
        {"problem_scope": "回归", "cases": cases, "threshold": 0.5},
        {"paths": {"feedback_db": str(tmp_path / "fb.db"),
                   "self_opt_data_dir": str(tmp_path / "self_optimization")},
         "answer_provider": ReferenceProvider()},
    )
    assert env["output"]["eval"] is not None
    assert env["output"]["eval"]["summary"]["total"] == 1
    assert env["output"]["recommendation"] in ("reject", "needs_human")


def test_ops_readiness_is_degraded_without_external_verification(tmp_path):
    from agent.team.roles.governance.adapters import ops
    paths = {
        "data_dir": str(tmp_path),
        "trace_db": str(tmp_path / "trace.db"),
        "task_db": str(tmp_path / "gt.db"),
        "background_db": str(tmp_path / "bg.db"),
    }
    env = ops.run({"window_hours": 24}, {"paths": paths})
    output = env["output"]
    assert output["readiness"] == "degraded"
    assert output["ready"] is False
    assert "migration" in output["degraded"]
    assert output["metrics"]["status"] == "ok"

    verified = ops.run({"window_hours": 24, "external_verified": {
        "backup": True, "migration": True, "java_health": True, "startup_guard": True,
    }}, {"paths": paths})
    assert verified["output"]["readiness"] == "ready"


# ---------------------------------------------------------------- 链路与底座

def test_chain_runs_all_governance_roles(dispatcher, tmp_path):
    from agent.team.roles.governance.chain import run_governance_chain

    report = run_governance_chain(
        dispatcher, actor_id=101, subject_id=202, chain_id="e2e-governance-1",
        inputs={
            "audit_trace": {"window_hours": 24},
            "ops": {"window_hours": 24},
            "improvement": {"problem_scope": "数值准确性"},
            "release_gate": {"target_kind": "article", "article_id": "a-1"},
        },
    )
    assert report["status"] == "succeeded", json.dumps(report, ensure_ascii=False, indent=2)[:3000]
    assert [step["role_id"] for step in report["steps"]] == [
        "budget_ledger", "audit_trace", "release_gate", "improvement", "ops",
    ]
    assert all(step["status"] == "succeeded" for step in report["steps"])
    # article 闸门与缺省的 release/improvement 会如实 blocked，而不是伪造通过
    assert "release_gate" in report["blocked"]
    assert report["outputs"]["ops"]["readiness"] in ("ready", "degraded")
    assert report["outputs"]["release_gate"]["publication_allowed"] is False

    rows = dispatcher.service.store.list_recent(limit=10)
    assert len(rows) == 5
    assert all(row["status"] == "succeeded" for row in rows)


def test_chain_records_real_release_gate_request(dispatcher, tmp_path):
    from agent.team.roles.governance.chain import run_governance_chain
    from generations import prompt_control
    from optimization.ledger import Ledger

    data_dir = tmp_path / "data"
    root = data_dir / "self_optimization"
    request = prompt_control.request_override(
        func_type="chat", mode="default", text="候选提示词",
        requested_by="ai:improvement", reason="链路验收", ledger=Ledger(root),
    )
    report = run_governance_chain(
        dispatcher, actor_id=101, subject_id=202, roles=["release_gate"],
        chain_id="e2e-governance-gate",
        inputs={"release_gate": {
            "target_kind": "prompt_override", "request_id": request["request_id"],
        }},
    )
    assert report["status"] == "succeeded"
    assert report["blocked"] == ["release_gate"]
    output = report["outputs"]["release_gate"]
    assert output["approval_present"] is False
    assert output["publication_allowed"] is False


def test_chain_denies_cross_subject(dispatcher):
    from agent.team.access_gate import AccessDenied
    from agent.team.contracts import TaskRequest
    from agent.team.roles.governance.spec import load_spec

    spec = load_spec("ops")
    request = TaskRequest(
        actor_id=101, subject_id=999, action=spec.action, task_type="team_chain_v1",
        payload={"role_id": "ops", "steps": []}, account_group="governance:101",
        trace_id="denied", client_token="denied:1",
    )
    with pytest.raises(AccessDenied):
        dispatcher.submit(request)
    assert dispatcher.service.store.list_recent(limit=5) == []


def test_base_modules_work_without_governance_package(tmp_path):
    """删除性验证的进程内版本：屏蔽治理包后，审计/就绪/发布基础链路仍可用。"""
    script = """
import sys
sys.modules['agent.team.roles.governance'] = None
from observability.trace import TraceStore
from observability.metrics import render_all
from agent.team.budget_ledger import TaskBudgetLedger
from generations import prompt_control
from optimization.ledger import Ledger
import tempfile
root = tempfile.mkdtemp()
store = TraceStore(db_path=root + '/trace.db')
print(store.stats(since_hours=24)['total'], len(render_all()) > 0)
ledger = TaskBudgetLedger(db_path=root + '/budget.db')
print(ledger.daily_snapshot()['ledger_tokens'])
print(len(prompt_control.list_requests()))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=str(AI_SERVICE),
        capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "True" in completed.stdout
