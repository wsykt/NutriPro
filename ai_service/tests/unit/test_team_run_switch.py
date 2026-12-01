# -*- coding: utf-8 -*-
"""运行开关与角色/步骤状态语义（docs/264、docs/266、docs/267）。

覆盖两类反例：

1. 运行开关：团队关闭时提交/恢复/受控执行必须拒绝，且拒绝发生在预算预扣、
   出站调用与任务落库之前；隔离测试只能显式注入授权。
2. 状态映射：blocked 必须阻断依赖它的步骤、partial 按工作流定义处置、
   有 hard blocker 的报告可以生成但不得发布、检查点不得把 blocked 当
   completed、恢复不得绕过 blocked/撤回/过期确认。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

AI_SERVICE = Path(__file__).resolve().parents[2]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.access_gate import AccessGate, StaticRelationGateway  # noqa: E402
from agent.team.budget_ledger import TaskBudgetLedger  # noqa: E402
from agent.team.contracts import (  # noqa: E402
    AccessAction, AccessDenied, BudgetLimits, TaskRequest,
)
from agent.team.dispatch import TeamDispatcher, TeamRunDenied  # noqa: E402
from agent.team.roles import runner_core  # noqa: E402
from agent.team.team_policy import (  # noqa: E402
    SCOPE_PRODUCTION,
    RoleBinding,
    RoleCatalog,
    TeamRunPolicy,
)
from services.generation_tasks import (  # noqa: E402
    TASK_TYPE_TEAM_CHAIN,
    GenerationTaskService,
    GenerationTaskStore,
)
from tasks.checkpoint_store import CheckpointStore  # noqa: E402

CONTENT_ROLES = ("content.research", "content.writing", "content.verification")
ISOLATED_CONTENT = TeamRunPolicy.isolated(CONTENT_ROLES)
ISOLATED_MIXED = TeamRunPolicy.isolated(CONTENT_ROLES + ("personal.reminder",))


# ----------------------------------------------------------------------
# 基础装配
# ----------------------------------------------------------------------


def _catalog() -> RoleCatalog:
    return RoleCatalog.from_bindings([
        RoleBinding("content.research", "content", "research", True,
                    "test.team_adapters", "research"),
        RoleBinding("content.writing", "content", "writing", True,
                    "test.team_adapters", "writing"),
        RoleBinding("content.verification", "content", "verification", True,
                    "test.team_adapters", "verification"),
        RoleBinding("personal.reminder", "personal", "reminder", True,
                    "test.team_adapters", "reminder"),
    ])


def _write_job(tmp_path: Path, *, steps, attempt: int = 1, workflow=None,
               guard=None, policy=None, satisfied=None,
               result_dir: str | None = None) -> Path:
    result_path = tmp_path / "result.json"
    if result_dir:
        result_path = tmp_path / result_dir / "result.json"
    job = {
        "task_id": "task-switch",
        "attempt": attempt,
        "result_path": str(result_path),
        "execution_log": str(tmp_path / "execution.jsonl"),
        "checkpoint_db": str(tmp_path / "checkpoint.db"),
        "ledger_db": str(tmp_path / "ledger.db"),
        "daily_token_limit": 100000,
        "access": {
            "allowed": True, "action": "READ", "policy_version": "test-policy/1",
            "actor_id": 101, "subject_id": 202,
        },
        "run_policy": (policy or ISOLATED_CONTENT).stamp(),
        "workflow": workflow or {},
        "satisfied_dependencies": list(satisfied or []),
        "resume_guard": guard if guard is not None else {
            "reauthorized": True, "required_evidence_refs": [],
        },
        "steps": steps,
    }
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    return path


def _open_task(tmp_path: Path, task_id: str = "task-switch") -> None:
    """模拟分派器在拉起执行器之前登记任务预算。"""

    TaskBudgetLedger(db_path=str(tmp_path / "ledger.db"),
                     daily_token_limit=100000,
                     legacy_daily_provider=lambda: 0).open_task(
        task_id, "team_chain", BudgetLimits(max_tokens=100000),
        actor_id=101, subject_id=202)


def _adapters(calls):
    """固定适配器集合；calls 记录真实被调用的 (module, entry)。"""

    def loader(module: str, entry: str):
        calls.append((module, entry))

        def _run(inputs, context):  # noqa: ANN001 - 测试桩
            if entry == "research":
                return {"result": {"status": "blocked", "issues": ["证据不足"]},
                        "output": {"reason": "no_evidence"}}
            if entry == "writing":
                return {"result": {"status": "complete"}, "output": {"article": "稿"}}
            return {"result": {"status": "complete"}, "output": {"ok": True}}

        return _run

    return loader


def _db_rows(path: Path) -> int:
    if not path.exists():
        return 0
    conn = sqlite3.connect(str(path))
    try:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")]
        return sum(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                   for name in tables)
    finally:
        conn.close()


def _ledger_rows(path: Path) -> int:
    """只看步骤级预扣/结算行；任务预算行由分派器在拉起执行器前登记。"""
    if not path.exists():
        return 0
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT COUNT(*) FROM llm_call_ledger").fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _dispatcher(tmp_path: Path, policy, *,
                runner_module: str = "agent.team.roles.retrieval.runner",
                confirmed=((101, 202),)) -> TeamDispatcher:
    ledger = TaskBudgetLedger(db_path=str(tmp_path / "team_budget.db"),
                              daily_token_limit=100000,
                              legacy_daily_provider=lambda: 0)
    store = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db"))
    service = GenerationTaskService(
        store=store, runner_cmd=[sys.executable, "-m", runner_module],
        result_root=str(tmp_path / "generation-tasks"))
    return TeamDispatcher(
        service, ledger, AccessGate(StaticRelationGateway(confirmed=set(confirmed))),
        checkpoint_db=str(tmp_path / "ckpt.db"), run_policy=policy)


def _request(role_id: str = "knowledge", *, subject_id: int = 202,
             adapter=None, client_token: str = "sw-token-1") -> TaskRequest:
    step = {"step_id": "s1", "role_id": role_id, "tokens": 100,
            "inputs": {"size": 2}}
    if adapter is not None:
        step["adapter"] = adapter
    return TaskRequest(
        actor_id=101, subject_id=subject_id, action=AccessAction.READ,
        task_type=TASK_TYPE_TEAM_CHAIN,
        payload={"steps": [step]},
        limits=BudgetLimits(max_tokens=1000), client_token=client_token)


# ----------------------------------------------------------------------
# 一、运行开关
# ----------------------------------------------------------------------


def test_disabled_policy_rejects_submit_before_any_side_effect(tmp_path):
    dispatcher = _dispatcher(tmp_path, TeamRunPolicy.disabled())

    with pytest.raises(TeamRunDenied) as info:
        dispatcher.submit(_request())

    assert info.value.code == "TEAM_DISABLED"
    assert dispatcher.service.store.list_recent(limit=5) == [], "不得先落任务台账"
    assert dispatcher.idem.peek(101, "sw-token-1") is None, "不得认领幂等 token"
    assert _db_rows(tmp_path / "team_budget.db") == 0, "不得预扣预算"
    assert list(tmp_path.glob("generation-tasks/**/*.json")) == [], "不得产生产物"


def test_disabled_policy_rejects_recover(tmp_path):
    dispatcher = _dispatcher(tmp_path, TeamRunPolicy.disabled())

    outcome = dispatcher.recover()

    assert outcome["error_code"] == "TEAM_DISABLED"
    assert outcome["tasks"] == []


def test_runner_refuses_when_team_disabled_without_adapter_call(tmp_path):
    calls = []
    _open_task(tmp_path)
    job = _write_job(tmp_path, steps=[{
        "step_id": "research", "role_id": "research", "tokens": 100, "inputs": {},
    }], policy=TeamRunPolicy.disabled())

    code = runner_core.run_job(
        job, group="content", policy=TeamRunPolicy.disabled(),
        catalog=_catalog(), loader=_adapters(calls))

    assert code == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "TEAM_DISABLED"
    assert calls == [], "关闭时不得发生任何适配器/模型调用"
    assert _ledger_rows(tmp_path / "ledger.db") == 0, "关闭时不得预扣预算"

    events = [json.loads(line) for line in
              (tmp_path / "execution.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0]["event"] == "run_denied"
    assert events[0]["error_code"] == "TEAM_DISABLED"


def test_isolated_authorization_runs_only_whitelisted_role(tmp_path):
    dispatcher = _dispatcher(
        tmp_path, TeamRunPolicy.isolated({"retrieval.knowledge"}))

    outcome = dispatcher.submit(_request("knowledge"))
    assert outcome.status == "succeeded", (outcome.error_code, outcome.error_message)
    steps = outcome.result["result"]["steps"]
    assert steps["s1"]["role_id"] == "knowledge"
    assert steps["s1"]["output"]["candidate_package"]["total"] > 0

    row_count = len(dispatcher.service.store.list_recent(limit=10))
    with pytest.raises(TeamRunDenied) as info:
        dispatcher.submit(_request("research", client_token="sw-token-2"))
    assert info.value.code == "ROLE_NOT_ENABLED"
    assert len(dispatcher.service.store.list_recent(limit=10)) == row_count, \
        "未放行角色不得留下任务行"


def test_unknown_role_is_rejected_before_task_created(tmp_path):
    dispatcher = _dispatcher(
        tmp_path, TeamRunPolicy.isolated({"retrieval.knowledge"}))

    with pytest.raises(TeamRunDenied) as info:
        dispatcher.submit(_request("ghost"))

    assert info.value.code == "ROLE_UNKNOWN"
    assert dispatcher.service.store.list_recent(limit=5) == []


def test_forged_adapter_module_is_rejected(tmp_path):
    dispatcher = _dispatcher(
        tmp_path, TeamRunPolicy.isolated({"retrieval.knowledge"}))

    with pytest.raises(TeamRunDenied) as info:
        dispatcher.submit(_request(
            "knowledge", adapter={"module": "os", "entry": "system"}))

    assert info.value.code == "ADAPTER_NOT_REGISTERED"
    assert dispatcher.service.store.list_recent(limit=5) == []


def test_production_scope_respects_registry_spec_disabled(tmp_path):
    """注册表 enabled=false 是角色规格状态：即使放行名单包含它也不得执行。"""

    policy = TeamRunPolicy(
        enabled=True, allowed_roles=frozenset({"retrieval.knowledge"}),
        scope=SCOPE_PRODUCTION, source="test")
    dispatcher = _dispatcher(tmp_path, policy)

    with pytest.raises(TeamRunDenied) as info:
        dispatcher.submit(_request("knowledge"))

    assert info.value.code == "ROLE_NOT_ENABLED"
    assert dispatcher.service.store.list_recent(limit=5) == []
    assert _db_rows(tmp_path / "team_budget.db") == 0


def test_cross_subject_submit_is_denied_before_task_created(tmp_path):
    dispatcher = _dispatcher(
        tmp_path, TeamRunPolicy.isolated({"retrieval.knowledge"}),
        confirmed=((101, 999),))

    with pytest.raises(AccessDenied):
        dispatcher.submit(_request("knowledge", subject_id=202))

    assert dispatcher.service.store.list_recent(limit=5) == []


# ----------------------------------------------------------------------
# 二、blocked / partial / 发布门禁
# ----------------------------------------------------------------------


def _chain_workflow() -> dict:
    return {
        "workflow_id": "content_chain_v1",
        "steps": {
            "research": {"role_id": "research", "depends_on": [],
                         "on_partial": "stop", "on_blocked": "stop"},
            "writing": {"role_id": "writing", "depends_on": ["research"],
                        "on_partial": "stop", "on_blocked": "stop"},
        },
    }


def test_blocked_blocks_dependent_step_and_task_is_not_succeeded(tmp_path):
    calls = []
    _open_task(tmp_path)
    job = _write_job(tmp_path, workflow=_chain_workflow(), steps=[
        {"step_id": "research", "role_id": "research", "tokens": 100, "inputs": {}},
        {"step_id": "writing", "role_id": "writing", "tokens": 100, "inputs": {}},
    ])
    loader = _adapters(calls)

    code = runner_core.run_job(
        job, group="content", policy=ISOLATED_CONTENT,
        catalog=_catalog(), loader=loader)

    assert code == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "STEP_BLOCKED"
    assert payload["blocked_steps"] == ["research"]
    assert calls == [("test.team_adapters", "research")], "下游调用次数必须为 0"

    from tasks.checkpoint_store import CheckpointStore
    checkpoint = CheckpointStore(db_path=str(tmp_path / "checkpoint.db"))
    saved = checkpoint.get("task-switch", "research")
    assert saved["state"] == "blocked"
    assert saved["state"] != "completed"


def test_resume_cannot_bypass_blocked_checkpoint(tmp_path):
    calls = []
    _open_task(tmp_path)
    first = _write_job(tmp_path, workflow=_chain_workflow(), steps=[
        {"step_id": "research", "role_id": "research", "tokens": 100, "inputs": {}},
    ])
    loader = _adapters(calls)
    assert runner_core.run_job(first, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader) == 3

    second = _write_job(tmp_path, attempt=2, workflow=_chain_workflow(), steps=[
        {"step_id": "research", "role_id": "research", "tokens": 100, "inputs": {}},
    ])
    assert runner_core.run_job(second, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "RESUME_BLOCKED"
    assert len(calls) == 1, "恢复不得重新调用 blocked 步骤"


def test_partial_stop_workflow_fails_task(tmp_path):
    calls = []
    _open_task(tmp_path)

    def loader(module, entry):
        calls.append((module, entry))
        return lambda inputs, context: {
            "result": {"status": "partial", "issues": ["缺一项统计"]},
            "output": {"article": "半成品"},
        }

    job = _write_job(tmp_path, workflow={
        "workflow_id": "content_chain_v1",
        "steps": {"writing": {"role_id": "writing", "depends_on": [],
                              "on_partial": "stop", "on_blocked": "stop"}},
    }, steps=[{"step_id": "writing", "role_id": "writing",
               "tokens": 100, "inputs": {}}])

    code = runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader)
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    assert code == 3
    assert payload["error_code"] == "STEP_PARTIAL_STOPPED"
    assert calls == [("test.team_adapters", "writing")]


def test_partial_deliver_workflow_keeps_artifact_as_partial(tmp_path):
    calls = []
    _open_task(tmp_path)

    def loader(module, entry):
        calls.append((module, entry))
        return lambda inputs, context: {
            "result": {"status": "partial", "issues": ["提醒渠道未配置"]},
            "output": {"reminders": ["喝水"], "blocked": ["email"]},
        }

    job = _write_job(tmp_path, workflow={
        "workflow_id": "personal_flow_v1",
        "steps": {"reminder": {"role_id": "reminder", "depends_on": [],
                               "on_partial": "deliver_partial",
                               "on_blocked": "stop"}},
    }, steps=[{"step_id": "reminder", "role_id": "reminder",
               "tokens": 100, "inputs": {}}])

    code = runner_core.run_job(job, group="personal", policy=ISOLATED_MIXED,
                               catalog=_catalog(), loader=loader)
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    assert code == 0, "deliver_partial 必须交付部分产物，而不是一律失败"
    result = payload["result"]
    assert result["task_state"] == "partial"
    assert result["steps"]["reminder"]["artifact_valid"] is True
    assert result["publication_allowed"] is False


def test_report_with_hard_blockers_can_be_generated_but_not_published(tmp_path):
    calls = []
    _open_task(tmp_path)

    def loader(module, entry):
        calls.append((module, entry))
        return lambda inputs, context: {
            "result": {"status": "blocked", "issues": ["硬阻断：证据互相矛盾"],
                       "publication_allowed": True},
            "output": {"report": "核查报告", "blockers": ["证据互相矛盾"]},
        }

    job = _write_job(tmp_path, workflow={
        "workflow_id": "content_chain_v1",
        "steps": {"verification": {"role_id": "verification", "depends_on": [],
                                   "on_partial": "deliver_partial",
                                   "on_blocked": "report_with_blockers"}},
    }, steps=[{"step_id": "verification", "role_id": "verification",
               "tokens": 100, "inputs": {}}])

    code = runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader)
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    result = payload["result"]

    assert code == 0, "有 hard blocker 的报告仍算生成成功"
    assert result["task_state"] == "succeeded"
    assert result["steps"]["verification"]["state"] == "completed_with_blockers"
    assert result["steps"]["verification"]["artifact_valid"] is True
    assert result["publication_allowed"] is False, "报告不得让文章通过发布门禁"
    assert calls == [("test.team_adapters", "verification")]


# ----------------------------------------------------------------------
# 三、恢复守卫
# ----------------------------------------------------------------------


def _complete_job(tmp_path: Path, *, attempt: int = 1, guard=None,
                  inputs=None, result_dir: str | None = None) -> Path:
    return _write_job(
        tmp_path, attempt=attempt, guard=guard, result_dir=result_dir,
        workflow={"workflow_id": "content_chain_v1", "steps": {
            "verification": {"role_id": "verification", "depends_on": [],
                             "on_partial": "deliver_partial",
                             "on_blocked": "report_with_blockers"},
        }},
        steps=[{
            "step_id": "verification", "role_id": "verification", "tokens": 100,
            "inputs": inputs or {"article": "定稿"},
        }])


def test_resume_requires_reauthorization(tmp_path):
    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    assert runner_core.run_job(_complete_job(tmp_path), group="content",
                               policy=ISOLATED_CONTENT, catalog=_catalog(),
                               loader=loader) == 0

    job = _complete_job(tmp_path, attempt=2, guard={"reauthorized": False})
    assert runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "RESUME_UNAUTHORIZED"


def test_resume_rejects_changed_input_version(tmp_path):
    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    assert runner_core.run_job(_complete_job(tmp_path), group="content",
                               policy=ISOLATED_CONTENT, catalog=_catalog(),
                               loader=loader) == 0

    job = _complete_job(tmp_path, attempt=2, inputs={"article": "换了版本"})
    assert runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "INPUT_VERSION_CHANGED"


def test_resume_rejects_revoked_evidence(tmp_path):
    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    assert runner_core.run_job(_complete_job(tmp_path), group="content",
                               policy=ISOLATED_CONTENT, catalog=_catalog(),
                               loader=loader) == 0

    job = _complete_job(tmp_path, attempt=2, guard={
        "reauthorized": True,
        "required_evidence_refs": ["ev-1"],
        "revoked_evidence_refs": ["ev-1"],
    })
    assert runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "EVIDENCE_REVOKED"


def test_resume_rejects_expired_confirmation(tmp_path):
    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    assert runner_core.run_job(_complete_job(tmp_path), group="content",
                               policy=ISOLATED_CONTENT, catalog=_catalog(),
                               loader=loader) == 0

    job = _complete_job(tmp_path, attempt=2, guard={
        "reauthorized": True,
        "confirmation": {"required": True, "confirmed_at": time.time() - 7200,
                         "ttl_seconds": 600},
    })
    assert runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "CONFIRMATION_EXPIRED"


# ----------------------------------------------------------------------
# 四、检查点失败与产物复用（不得重复调用模型/重复计费）
# ----------------------------------------------------------------------


def _flaky_checkpoint(monkeypatch, *, message: str = "disk I/O error"):
    """第一次 checkpoint.save 抛错，之后恢复；返回共享状态字典。"""

    real_save = CheckpointStore.save
    state = {"fail": True}

    def flaky(self, task_id, stage, record):  # noqa: ANN001 - 测试桩
        if state["fail"]:
            state["fail"] = False
            raise sqlite3.OperationalError(message)
        return real_save(self, task_id, stage, record)

    monkeypatch.setattr(CheckpointStore, "save", flaky)
    return state


def test_checkpoint_failure_retry_reuses_spooled_artifact(tmp_path, monkeypatch):
    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    spool = tmp_path / "spool" / "task-switch.verification.json"
    _flaky_checkpoint(monkeypatch)

    first = runner_core.run_job(_complete_job(tmp_path), group="content",
                                policy=ISOLATED_CONTENT, catalog=_catalog(),
                                loader=loader)
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    assert first == 3
    assert payload["error_code"] == "CHECKPOINT_WRITE_FAILED", \
        "检查点失败必须与适配器失败可区分"
    assert payload["artifact_spooled"] is True
    assert payload["recycled"] is False
    assert len(calls) == 1
    spooled = json.loads(spool.read_text(encoding="utf-8"))

    second = runner_core.run_job(_complete_job(tmp_path, attempt=2),
                                 group="content", policy=ISOLATED_CONTENT,
                                 catalog=_catalog(), loader=loader)
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    step = result["result"]["steps"]["verification"]

    assert second == 0
    assert len(calls) == 1, "重试不得再次调用模型"
    assert step["output"] == spooled["record"]["output"], "产物必须与首次一致"
    assert step["tokens"] == spooled["record"]["tokens"]
    assert _ledger_rows(tmp_path / "ledger.db") == 1, "重试不得再次预扣"
    saved = CheckpointStore(db_path=str(tmp_path / "checkpoint.db")).get(
        "task-switch", "verification")
    assert saved["state"] == "completed"


def test_spool_survives_new_attempt_directory(tmp_path, monkeypatch):
    """服务端每次重试换 attempt-N 目录，暂存必须放在任务级才能被复用。"""

    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    _flaky_checkpoint(monkeypatch)

    assert runner_core.run_job(
        _complete_job(tmp_path, result_dir="task/attempt-1"),
        group="content", policy=ISOLATED_CONTENT, catalog=_catalog(),
        loader=loader) == 3
    assert len(calls) == 1

    code = runner_core.run_job(
        _complete_job(tmp_path, attempt=2, result_dir="task/attempt-2"),
        group="content", policy=ISOLATED_CONTENT, catalog=_catalog(),
        loader=loader)

    assert code == 0
    assert len(calls) == 1, "换了 attempt 目录也不得重新调用模型"
    assert (tmp_path / "task" / "spool" /
            "task-switch.verification.json").exists()


def test_spooled_artifact_is_not_reused_for_changed_inputs(tmp_path, monkeypatch):
    calls = []
    _open_task(tmp_path)
    loader = _adapters(calls)
    _flaky_checkpoint(monkeypatch)

    assert runner_core.run_job(_complete_job(tmp_path), group="content",
                               policy=ISOLATED_CONTENT, catalog=_catalog(),
                               loader=loader) == 3
    assert len(calls) == 1

    job = _complete_job(tmp_path, attempt=2, inputs={"article": "换了输入"})
    code = runner_core.run_job(job, group="content", policy=ISOLATED_CONTENT,
                               catalog=_catalog(), loader=loader)
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    assert code == 3
    assert payload["error_code"] == "STEP_SPOOL_INVALID"
    assert len(calls) == 1, "暂存不可复用时必须失败关闭，而不是重新计费重跑"


def test_adapter_failure_is_distinguishable_and_leaves_no_spool(tmp_path):
    _open_task(tmp_path)

    def loader(module, entry):
        def _run(inputs, context):  # noqa: ANN001 - 测试桩
            raise RuntimeError("model exploded")

        return _run

    code = runner_core.run_job(_complete_job(tmp_path), group="content",
                               policy=ISOLATED_CONTENT, catalog=_catalog(),
                               loader=loader)
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    assert code == 3
    assert payload["error_code"] == "STEP_ADAPTER_FAILED"
    assert "artifact_spooled" not in payload
    assert not (tmp_path / "spool").exists(), "适配器没产出产物就不该有暂存"
