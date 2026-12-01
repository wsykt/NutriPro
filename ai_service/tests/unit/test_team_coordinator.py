# -*- coding: utf-8 -*-
"""知衡最小闭环：计划校验、执行器选择、状态映射、保存失败与恢复。

全部使用 FakeDispatcher + 临时 SQLite：零真实模型调用、零正式库写入。
工作流开关用 ``WorkflowCatalog.isolated``，角色闸用
``TeamRunPolicy.isolated``，注册表用真实只读目录（不改 ``enabled``）。
"""

from __future__ import annotations

import sqlite3
import sys
import uuid
from types import SimpleNamespace

import pytest

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.contracts import BudgetExhausted, TaskRequest, TeamTaskOutcome
from agent.team.evidence_visibility import StaticEvidenceVisibility
from agent.team.coordinator import (
    ArticleCoordinator,
    CoordinatorError,
    RunNotFound,
    RunStoreWriteFailed,
)
from agent.team.roles.content.chain import load_content_specs
from agent.team.team_policy import RoleCatalog, TeamRunPolicy
from agent.team.workflow_catalog import (
    ARTICLE_WORKFLOW_ID,
    WorkflowCatalog,
)
from agent.team.workflow_plan import (
    PlanError,
    build_article_plan,
    validate_plan,
)
from agent.team.workflow_run_store import RunStoreError, WorkflowRunStore, loads

ALL_ROLES = ("content.research", "content.writing", "content.verification")


# ----------------------------------------------------------------------
# 夹具
# ----------------------------------------------------------------------

class FakeDispatcher:
    """记录请求、按步骤返回预设产物；``service.runner_cmd`` 用于组解析。"""

    def __init__(self, runner_cmd=None):
        self.service = SimpleNamespace(runner_cmd=runner_cmd or [
            sys.executable, "-m", "agent.team.roles.content.runner",
            "--job", "job.json",
        ])
        self.requests = []
        self.calls = {}
        self.behaviour = {}
        self.statuses = {}

    def submit(self, request: TaskRequest) -> TeamTaskOutcome:
        self.requests.append(request)
        step_id = request.payload["steps"][0]["step_id"]
        self.calls[step_id] = self.calls.get(step_id, 0) + 1
        handler = self.behaviour.get(step_id)
        if handler is None:
            handler = _HANDLERS[step_id]
        return handler(request)

    def status(self, task_id, actor_id):
        return self.statuses.get(
            task_id, {"task_id": task_id, "found": False, "task": None})


def _ok(step_id: str, output, *, state: str = "completed",
        artifact_valid: bool = True, publishable: bool = False,
        issues=None) -> TeamTaskOutcome:
    task_id = f"task-{step_id}-{uuid.uuid4().hex[:8]}"
    record = {
        "step_id": step_id,
        "state": state,
        "artifact_valid": bool(artifact_valid),
        "publishable": bool(publishable),
        "output": output,
        "result": {"issues": list(issues or [])},
    }
    return TeamTaskOutcome(
        task_id=task_id, status="succeeded",
        result={"result": {"task_state": state, "steps": {step_id: record}}},
    )


def _fail(step_id: str, code: str = "STEP_FAILED",
          message: str = "执行失败") -> TeamTaskOutcome:
    return TeamTaskOutcome(task_id=f"task-{step_id}-{uuid.uuid4().hex[:8]}",
                           status="failed", error_code=code,
                           error_message=message)


def _interrupted(step_id: str) -> TeamTaskOutcome:
    return TeamTaskOutcome(
        task_id=f"task-{step_id}-{uuid.uuid4().hex[:8]}",
        status="interrupted", error_message="子任务中断")


def _research_ok(request):
    return _ok("research", {
        "evidence_pack_ref": {"evidence_pack_id": "pack-1",
                              "evidence_version": "v1"},
        "evidence_cards": [{"id": "e1"}],
        "gaps": [],
        "excluded_sources": [],
        "claim_ledger_claims": [],
        "counts": {"evidence": 1},
    })


def _writing_ok(request):
    return _ok("writing", {"article": "# 标题\n正文内容", "claim_ledger": [],
                           "evidence_version": "v1"})


def _verification_ok(request):
    return _ok("verification", {"issues": [], "summary": {"hard": 0}},
               publishable=True)


_HANDLERS = {
    "research": _research_ok,
    "writing": _writing_ok,
    "verification": _verification_ok,
}


@pytest.fixture()
def store(tmp_path):
    return WorkflowRunStore(db_path=str(tmp_path / "team_workflows.db"))


def _coordinator(dispatcher, store, *, roles=ALL_ROLES, admin=(101,),
                 gate=None, catalog=None, visibility=None) -> ArticleCoordinator:
    return ArticleCoordinator(
        dispatcher, store,
        catalog=catalog or WorkflowCatalog.isolated([ARTICLE_WORKFLOW_ID]),
        role_catalog=RoleCatalog.from_registry(),
        run_policy=TeamRunPolicy.isolated(list(roles)),
        specs=load_content_specs(),
        gate=gate or AccessGate(StaticRelationGateway()),
        admin_actors=admin,
        evidence_visibility=StaticEvidenceVisibility(visibility or ()),
    )


def _plan(**overrides):
    plan = build_article_plan(topic="高血压人群的饮食要点")
    plan.update(overrides)
    return plan


def _run_rows(store) -> int:
    with sqlite3.connect(store.db_path) as conn:
        return int(conn.execute(
            "SELECT COUNT(*) FROM team_workflow_run").fetchone()[0])


def _only_run_id(store) -> str:
    with sqlite3.connect(store.db_path) as conn:
        return str(conn.execute(
            "SELECT run_id FROM team_workflow_run").fetchone()[0])


# ----------------------------------------------------------------------
# 场景 1：正常候选
# ----------------------------------------------------------------------

def test_normal_candidate_and_confirm_never_publishes(store):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["status"] == "succeeded"
    assert view["display_state"] == "candidate"
    assert view["publication_allowed"] is True
    assert view["ready_for_publish"] is False          # 还没人工复核
    assert view["published"] is False
    assert view["candidate"]["article"].startswith("# 标题")
    assert [s["step_id"] for s in view["steps"]] == [
        "research", "writing", "verification"]
    assert all(s["task_id"] for s in view["steps"])
    assert view["stale"] is False

    summary = loads(store.get(view["run_id"])["summary_json"])
    assert summary["source"] == "template"             # 不调模型拼摘要
    assert summary["display_state"] == "candidate"

    before = store.get(view["run_id"])["updated_at"]
    reviewed = coord.confirm(view["run_id"], actor_id=101, decision="approve",
                             note="证据充分")
    assert reviewed["publication_allowed"] is True     # 未被写入改写
    # P07 双门禁：整篇采用不再等于可发布，还需逐论断全部采用 + 专业审核记录
    assert reviewed["ready_for_publish"] is False
    assert reviewed["publication_status"] == "pending_claim_review"
    assert reviewed["review_status"] == "approved"
    assert reviewed["publication_gate"]["human_adoption_valid"] is True
    assert reviewed["publication_gate"]["all_claims_adopted"] is False
    assert reviewed["professional_review"]["status"] == "pending"
    assert reviewed["published"] is False
    assert store.get(view["run_id"])["updated_at"] == before  # 只加 review 行
    assert len(store.reviews(view["run_id"])) == 1


# ----------------------------------------------------------------------
# 场景 1b：证据可见集只由服务端解析
# ----------------------------------------------------------------------

def test_submit_uses_server_resolved_visibility(store):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store,
                         visibility=["local-pdf:guide.pdf#p13"])

    view = coord.submit(
        _plan(evidence_refs=["local-pdf:guide.pdf#p13"]),
        actor_id=101, subject_id=201)

    assert view["display_state"] == "candidate"
    assert fake.calls == {"research": 1, "writing": 1, "verification": 1}


def test_submit_rejects_invisible_ref_before_any_call(store):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store,
                         visibility=["local-pdf:public.pdf#p1"])

    with pytest.raises(PlanError) as exc:
        coord.submit(_plan(evidence_refs=["local-pdf:secret.pdf#p9"]),
                     actor_id=101, subject_id=201)

    assert exc.value.code == "PLAN_REFERENCE_NOT_VISIBLE"
    assert fake.requests == [] and fake.calls == {}
    assert _run_rows(store) == 0


def test_submit_does_not_accept_visible_refs(store):
    coord = _coordinator(FakeDispatcher(), store)
    with pytest.raises(TypeError):
        coord.submit(_plan(), actor_id=101, subject_id=201,
                     visible_refs=["local-pdf:forged.pdf#p1"])


def test_recover_re_resolves_visibility_before_resuming(store):
    plan = _plan(evidence_refs=["local-pdf:guide.pdf#p13"])
    fake = FakeDispatcher()
    first = _coordinator(fake, store,
                         visibility=["local-pdf:guide.pdf#p13"])
    view = first.submit(plan, actor_id=101, subject_id=201)

    # 证据在中断期间被撤回：恢复必须按当前可见集重新校验
    revoked = _coordinator(fake, store, visibility=[])
    fake.requests.clear()
    with pytest.raises(PlanError) as exc:
        revoked.recover(view["run_id"], actor_id=101, subject_id=201)

    assert exc.value.code == "PLAN_REFERENCE_NOT_VISIBLE"
    assert fake.requests == []


# ----------------------------------------------------------------------
# 场景 2/3：证据不足、角色阻断都在下游之前停下
# ----------------------------------------------------------------------

def test_research_blocked_stops_chain(store):
    fake = FakeDispatcher()
    fake.behaviour["research"] = lambda req: _ok(
        "research", {"evidence_cards": []}, state="blocked",
        artifact_valid=False, issues=[{"code": "NO_EVIDENCE",
                                       "message": "没有可用证据"}])
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["display_state"] == "failed"
    assert fake.calls == {"research": 1}
    research = next(s for s in view["steps"] if s["step_id"] == "research")
    assert research["error_code"] == "STEP_BLOCKED"


def test_writing_blocked_stops_verification(store):
    fake = FakeDispatcher()
    fake.behaviour["writing"] = lambda req: _ok(
        "writing", {"article": ""}, state="blocked", artifact_valid=False)
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["display_state"] == "failed"
    assert fake.calls == {"research": 1, "writing": 1}
    assert "verification" not in fake.calls
    # 已执行步骤如实记录（研究成功、写作阻断）
    steps = {s["step_id"]: s for s in view["steps"]}
    assert steps["research"]["status"] == "succeeded"
    assert steps["writing"]["status"] == "failed"


# ----------------------------------------------------------------------
# 场景 4：预算耗尽
# ----------------------------------------------------------------------

def test_budget_exhausted_during_step_stops_run(store):
    fake = FakeDispatcher()

    def boom(request):
        raise BudgetExhausted("BUDGET_TASK_EXHAUSTED", "tokens", 24000, 24000)

    fake.behaviour["writing"] = boom
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["display_state"] == "failed"
    assert fake.calls == {"research": 1, "writing": 1}
    writing = next(s for s in view["steps"] if s["step_id"] == "writing")
    assert writing["error_code"] == "BUDGET_TASK_EXHAUSTED"


def test_plan_over_budget_rejected_before_any_write(store):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)
    plan = _plan(limits={"max_tokens": 999999, "max_calls": 20})

    with pytest.raises(PlanError) as exc:
        coord.submit(plan, actor_id=101, subject_id=201)

    assert exc.value.code == "PLAN_BUDGET_EXCEEDED"
    assert fake.requests == []
    assert _run_rows(store) == 0


def test_run_records_version_stamp_and_budget_snapshot(store):
    """run 与预算快照绑定版本；重启后仍能对上同一版。"""

    coord = _coordinator(FakeDispatcher(), store)
    view = coord.submit(_plan(), actor_id=101, subject_id=201)
    row = store.get(view["run_id"])

    assert row["workflow_version"] and ":" in row["workflow_version"]
    assert row["profile_version"] and ":" in row["profile_version"]
    assert row["rule_version"]

    snapshot = loads(row["budget_snapshot_json"])
    assert snapshot["versions"]["workflow_version"] == row["workflow_version"]
    assert snapshot["declared"] == {"max_tokens": 216000, "max_calls": 20}
    assert snapshot["effective"]["max_calls"] == 6
    assert snapshot["max_http_attempts"]["local_per_call"] == 8
    assert snapshot["max_http_attempts"]["sdk_retries"] == 0

    reopened = WorkflowRunStore(db_path=store.db_path)
    again = reopened.get(view["run_id"])
    assert again["workflow_version"] == row["workflow_version"]
    assert again["profile_version"] == row["profile_version"]
    assert again["rule_version"] == row["rule_version"]


def test_plan_cannot_self_report_version(store):
    """版本只能由服务端算；计划里带版本字段必须被拒绝。"""

    fake = FakeDispatcher()
    coord = _coordinator(fake, store)
    plan = _plan(workflow_version="user-chosen")

    with pytest.raises(PlanError) as exc:
        coord.submit(plan, actor_id=101, subject_id=201)

    assert exc.value.code == "PLAN_SCHEMA_INVALID"
    assert fake.requests == []
    assert _run_rows(store) == 0


# ----------------------------------------------------------------------
# 场景 5：保存失败
# ----------------------------------------------------------------------

def test_store_create_failure_returns_no_run_and_no_dispatch(store, monkeypatch):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)

    def boom(run):
        raise RunStoreError("create", "disk full")

    monkeypatch.setattr(store, "create", boom)

    with pytest.raises(RunStoreWriteFailed) as exc:
        coord.submit(_plan(), actor_id=101, subject_id=201)

    assert exc.value.code == "RUN_STORE_WRITE_FAILED"
    assert fake.requests == []
    assert _run_rows(store) == 0


def test_step_write_failure_stops_before_next_dispatch(store, monkeypatch):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)
    original = store.upsert_step

    def flaky(run_id, revision, step_id, **fields):
        if step_id == "writing":
            raise RunStoreError("upsert_step", "disk full")
        return original(run_id, revision, step_id, **fields)

    monkeypatch.setattr(store, "upsert_step", flaky)

    with pytest.raises(RunStoreWriteFailed):
        coord.submit(_plan(), actor_id=101, subject_id=201)

    assert fake.calls == {"research": 1}
    assert "verification" not in fake.calls


def test_finish_failure_leaves_run_readable_by_derivation(store, monkeypatch):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)

    def boom(*args, **kwargs):
        raise RunStoreError("finish", "disk full")

    monkeypatch.setattr(store, "finish", boom)

    with pytest.raises(RunStoreWriteFailed):
        coord.submit(_plan(), actor_id=101, subject_id=201)

    run_id = _only_run_id(store)
    assert store.get(run_id)["status"] == "running"
    view = coord.status(run_id, actor_id=101, subject_id=201, scope="user")
    assert view["display_state"] == "candidate"        # 只读推导，不写库
    assert view["stale"] is True and view["recovered"] is True


# ----------------------------------------------------------------------
# 场景 6：重启恢复
# ----------------------------------------------------------------------

def test_recover_reuses_succeeded_step_and_same_tokens(store):
    fake = FakeDispatcher()
    fake.behaviour["writing"] = lambda req: _fail("writing", "WRITING_FAILED",
                                                  "模型超时")
    coord = _coordinator(fake, store)
    failed = coord.submit(_plan(), actor_id=101, subject_id=201)
    assert failed["display_state"] == "failed"
    research_task = next(s["task_id"] for s in failed["steps"]
                         if s["step_id"] == "research")
    chain_id = failed["run_id"]

    # 模拟进程重启：新协调器 + 同一 store；研究任务已成功可复用
    fake.behaviour.pop("writing")
    fake.requests.clear()
    fake.calls.clear()
    fake.statuses[research_task] = {
        "task_id": research_task, "found": True,
        "task": {"status": "succeeded"},
    }
    restarted = _coordinator(fake, store)

    view = restarted.recover(chain_id, actor_id=101, subject_id=201)

    assert view["display_state"] == "candidate"
    assert view["recovered"] is True
    assert [r.payload["steps"][0]["step_id"] for r in fake.requests] == [
        "writing", "verification"]
    assert {r.client_token for r in fake.requests} == {
        f"{chain_id}:writing", f"{chain_id}:verification"}


def test_interrupted_is_not_failed_and_recover_resumes(store):
    fake = FakeDispatcher()
    fake.behaviour["research"] = lambda req: _interrupted("research")
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["status"] == "interrupted"
    assert view["display_state"] == "interrupted"
    assert view["publication_allowed"] is False
    assert view["ready_for_publish"] is False

    # 中断可续跑：同一 run 重新恢复，研究步骤按同 token 重派
    fake.behaviour.pop("research")
    fake.requests.clear()
    restarted = _coordinator(fake, store)
    resumed = restarted.recover(view["run_id"], actor_id=101, subject_id=201)

    assert resumed["display_state"] == "candidate"
    assert resumed["recovered"] is True
    assert [r.payload["steps"][0]["step_id"] for r in fake.requests] == [
        "research", "writing", "verification"]


def test_recover_rejects_drifted_plan(store):
    fake = FakeDispatcher()
    fake.behaviour["writing"] = lambda req: _fail("writing")
    coord = _coordinator(fake, store)
    failed = coord.submit(_plan(), actor_id=101, subject_id=201)

    tampered = _plan()
    tampered["steps"][0]["inputs"]["topic"] = "被篡改的主题"
    store.update_run(failed["run_id"], plan_json=__import__("json").dumps(
        tampered, ensure_ascii=False))

    fake.requests.clear()
    with pytest.raises(CoordinatorError) as exc:
        coord.recover(failed["run_id"], actor_id=101, subject_id=201)
    assert exc.value.code == "RUN_INPUT_DRIFT"
    assert fake.requests == []


# ----------------------------------------------------------------------
# 修订：最多一次，仍不过就转人工复核
# ----------------------------------------------------------------------

def test_revision_runs_once_with_feedback(store):
    fake = FakeDispatcher()

    def verification_by_revision(request):
        if str(request.client_token).endswith("-r1"):
            return _ok("verification", {"issues": [], "summary": {"hard": 0}},
                       publishable=True)
        return _ok("verification", {"issues": []},
                   state="completed_with_blockers", artifact_valid=True,
                   issues=[{"code": "CLAIM_UNSUPPORTED",
                            "message": "结论缺少证据"}])

    fake.behaviour["verification"] = verification_by_revision
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["display_state"] == "candidate"
    assert view["revision_count"] == 1
    assert fake.calls == {"research": 1, "writing": 2, "verification": 2}
    revised = [r for r in fake.requests if str(r.client_token).endswith("-r1")]
    assert len(revised) == 2
    writing_r1 = next(r for r in revised
                      if r.payload["steps"][0]["step_id"] == "writing")
    assert "结论缺少证据" in writing_r1.payload["steps"][0]["inputs"][
        "correction_feedback"]


def test_revision_exhausted_stops_at_pending_review(store):
    fake = FakeDispatcher()
    fake.behaviour["verification"] = lambda req: _ok(
        "verification", {"issues": []}, state="completed_with_blockers",
        artifact_valid=True, issues=[{"code": "CLAIM_UNSUPPORTED",
                                      "message": "结论缺少证据"}])
    coord = _coordinator(fake, store)

    view = coord.submit(_plan(), actor_id=101, subject_id=201)

    assert view["display_state"] == "pending_review"
    assert view["status"] == "waiting_review"
    assert view["publication_allowed"] is False
    assert view["revision_exhausted"] is True
    assert fake.calls == {"research": 1, "writing": 2, "verification": 2}

    reviewed = coord.confirm(view["run_id"], actor_id=101, decision="approve")
    assert reviewed["publication_allowed"] is False   # review 不改写发布资格
    assert reviewed["ready_for_publish"] is False


# ----------------------------------------------------------------------
# 四态在接口层可区分
# ----------------------------------------------------------------------

def test_four_states_are_distinguishable(store):
    def candidate_run():
        fake = FakeDispatcher()
        return _coordinator(fake, store).submit(
            _plan(), actor_id=101, subject_id=201)["display_state"]

    def pending_run():
        fake = FakeDispatcher()
        fake.behaviour["verification"] = lambda req: _ok(
            "verification", {"issues": []}, state="completed_with_blockers",
            artifact_valid=True, issues=[{"message": "缺证据"}])
        plan = _plan(revision={"max": 0})
        return _coordinator(fake, store).submit(
            plan, actor_id=101, subject_id=201)["display_state"]

    def partial_run():
        fake = FakeDispatcher()
        fake.behaviour["verification"] = lambda req: _ok(
            "verification", {"issues": []}, state="partial",
            artifact_valid=True)
        return _coordinator(fake, store).submit(
            _plan(), actor_id=101, subject_id=201)["display_state"]

    def failed_run():
        fake = FakeDispatcher()
        fake.behaviour["research"] = lambda req: _ok(
            "research", {}, state="blocked", artifact_valid=False)
        return _coordinator(fake, store).submit(
            _plan(), actor_id=101, subject_id=201)["display_state"]

    states = {candidate_run(), pending_run(), partial_run(), failed_run()}
    assert states == {"candidate", "pending_review", "partial", "failed"}


# ----------------------------------------------------------------------
# 错误计划 / 越权计划：执行前拒绝，零出站、零落库
# ----------------------------------------------------------------------

def _mutate(plan, mutation):
    mutation(plan)
    return plan


def _set_step(plan, step_id, key, value):
    for step in plan["steps"]:
        if step["step_id"] == step_id:
            step[key] = value


CASES = [
    ("schema-unknown-key", lambda p: p.update({"unexpected": 1}),
     "PLAN_SCHEMA_INVALID"),
    ("step-adapter", lambda p: p["steps"][0].update({"adapter": "evil"}), 
     "PLAN_EXECUTOR_FORBIDDEN"),
    ("inputs-adapter", lambda p: p["steps"][0]["inputs"].update(
        {"runner": "evil"}), "PLAN_EXECUTOR_FORBIDDEN"),
    ("actor-in-plan", lambda p: p.update({"actor_id": 9}), "PLAN_SUBJECT_IN_PLAN"),
    ("publication-in-plan", lambda p: p.update({"publication_allowed": True}),
     "PLAN_PUBLICATION_FORBIDDEN"),
    ("unknown-workflow", lambda p: p.update({"workflow_id": "other_v9"}),
     "WORKFLOW_UNKNOWN"),
    ("unknown-step", lambda p: p["steps"].append(
        {"step_id": "analysis", "role_id": "research", "depends_on": [],
         "inputs": {}}), "PLAN_STEP_UNKNOWN"),
    ("wrong-role", lambda p: _set_step(p, "writing", "role_id", "research"),
     "PLAN_ROLE_NOT_IN_WORKFLOW"),
    ("wrong-dag", lambda p: _set_step(p, "writing", "depends_on", []),
     "PLAN_DAG_INVALID"),
    ("missing-gate", lambda p: p.update({"steps": p["steps"][:2]}),
     "PLAN_GATE_UNSATISFIED"),
    ("invisible-ref", lambda p: p.update({"evidence_refs": ["secret-doc"]}),
     "PLAN_REFERENCE_NOT_VISIBLE"),
    ("revision-too-high", lambda p: p.update({"revision": {"max": 2}}),
     "PLAN_SCHEMA_INVALID"),
]


@pytest.mark.parametrize("name,mutation,code", CASES,
                         ids=[case[0] for case in CASES])
def test_bad_plan_rejected_before_dispatch(store, name, mutation, code):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)
    plan = _mutate(_plan(), mutation)

    with pytest.raises(PlanError) as exc:
        coord.submit(plan, actor_id=101, subject_id=201)

    assert exc.value.code == code
    assert fake.requests == []
    assert _run_rows(store) == 0


def test_disabled_workflow_and_user_entry_rejected(store):
    fake = FakeDispatcher()
    closed = _coordinator(fake, store,
                          catalog=WorkflowCatalog.isolated([]))
    with pytest.raises(PlanError) as exc:
        closed.submit(_plan(), actor_id=101, subject_id=201)
    assert exc.value.code == "WORKFLOW_DISABLED"

    coord = _coordinator(fake, store)
    with pytest.raises(PlanError) as exc:
        coord.submit(_plan(), actor_id=101, subject_id=201, entry="user")
    assert exc.value.code == "WORKFLOW_ENTRY_FORBIDDEN"
    assert fake.requests == []
    assert _run_rows(store) == 0


def test_role_gate_rejects_before_dispatch(store):
    fake = FakeDispatcher()
    coord = _coordinator(fake, store, roles=("content.research",))

    with pytest.raises(CoordinatorError) as exc:
        coord.submit(_plan(), actor_id=101, subject_id=201)

    assert exc.value.code == "ROLE_NOT_ENABLED"
    assert fake.requests == []
    assert _run_rows(store) == 0


def test_executor_group_must_be_content(store):
    fake = FakeDispatcher(runner_cmd=[sys.executable, "-m", "tasks.team_runner"])
    coord = _coordinator(fake, store)

    with pytest.raises(CoordinatorError) as exc:
        coord.submit(_plan(), actor_id=101, subject_id=201)

    assert exc.value.code == "RUNNER_NOT_REGISTERED"
    assert fake.requests == []
    assert _run_rows(store) == 0


# ----------------------------------------------------------------------
# 授权：他人与不存在同构；本人/同主体/代管可读
# ----------------------------------------------------------------------

def _candidate(store) -> dict:
    return _coordinator(FakeDispatcher(), store).submit(
        _plan(), actor_id=101, subject_id=201)


def test_read_authorization(store):
    view = _candidate(store)
    run_id = view["run_id"]
    fake = FakeDispatcher()
    coord = _coordinator(fake, store)

    with pytest.raises(RunNotFound) as other:
        coord.status(run_id, actor_id=999, scope="user")
    with pytest.raises(RunNotFound) as missing:
        coord.status("no-such-run", actor_id=999, scope="user")
    assert (other.value.code, other.value.message) == (
        missing.value.code, missing.value.message)

    # 同主体（断言里的 subject 与 run 一致）可读
    assert coord.status(run_id, actor_id=202, subject_id=201,
                        scope="user")["display_state"] == "candidate"

    # 已确认代管关系可读
    guardian = _coordinator(
        fake, store, gate=AccessGate(StaticRelationGateway(
            confirmed={(303, 201)})))
    assert guardian.status(run_id, actor_id=303, scope="user")["run_id"] == run_id


def test_admin_identity_required(store):
    view = _candidate(store)
    coord = _coordinator(FakeDispatcher(), store)
    with pytest.raises(CoordinatorError) as exc:
        coord.confirm(view["run_id"], actor_id=555, decision="approve")
    assert exc.value.code == "ADMIN_FORBIDDEN"

    closed = _coordinator(FakeDispatcher(), store, admin=())
    with pytest.raises(CoordinatorError) as exc:
        closed.submit(_plan(), actor_id=101, subject_id=201)
    assert exc.value.code == "ADMIN_ENTRY_DISABLED"

    with pytest.raises(CoordinatorError) as exc:
        coord.confirm(view["run_id"], actor_id=101, decision="maybe")
    assert exc.value.code == "RUN_REVIEW_INVALID"


# ----------------------------------------------------------------------
# 计划校验器：独立契约（不经协调器也能用）
# ----------------------------------------------------------------------

def test_validate_plan_is_pure_and_normalizes_order():
    catalog = WorkflowCatalog.isolated([ARTICLE_WORKFLOW_ID])
    plan = _plan()
    plan["steps"].reverse()
    normalized = validate_plan(
        plan, catalog=catalog, role_catalog=RoleCatalog.from_registry(),
        specs=load_content_specs())
    assert [s["step_id"] for s in normalized["steps"]] == [
        "research", "writing", "verification"]
    assert normalized["limits"] == {"max_tokens": 216000, "max_calls": 20}
