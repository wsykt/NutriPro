# -*- coding: utf-8 -*-
"""P3：任务结果回流成记忆候选，并把记忆/审计绑到 run。

覆盖验收要求：
1. 任务产物只落 pending 候选，不写 memories；
2. 候选与记忆审计都带 run_id / conversation_id / turn_seq / actor；
3. 同一个 run 重放幂等，不复活已拒绝候选；
4. 迟到（有新任务）的 run 不产候选；确认只受取消/明确冲突/任务归档阻断；
   更新任务与候选陈述不冲突时，用户主动确认照常生效；
5. 代管场景候选归属 subject，actor 与 subject 分开校验，撤权即拒绝；
6. 审计能按 run_id 还原"哪次任务改了什么记忆"。
"""

from __future__ import annotations

import os
import sys
import time

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from agent.team.access_gate import StaticRelationGateway  # noqa: E402
from agent.team.personal_advice_coordinator import (  # noqa: E402
    PersonalAdviceCoordinator, PersonalAdviceError,
)
from agent.team.personal_weekly import (  # noqa: E402
    PersonalWeeklyRuns, WeeklyRunConflict,
)
from agent.team.workflow_run_store import WorkflowRunStore  # noqa: E402
from memory import store as mstore  # noqa: E402
from memory.store import CANDIDATE_REJECTED, MemoryStore  # noqa: E402
from memory.task_feedback import (  # noqa: E402
    ERR_ACCESS_DENIED, ERR_RUN_ARCHIVED, ERR_RUN_CANCELLED, ERR_RUN_CONFLICT,
    ERR_RUN_LATE, SOURCE_ADVICE_ADOPT, SOURCE_RECORD_CONFIRM,
    SOURCE_WEEKLY_EDIT, TaskFeedbackError, candidate_write_block_reason,
    offer_task_candidates,
)

WORKFLOW_DIET = "personal_diet_record"
WORKFLOW_WEEKLY = "personal_weekly_report"
WORKFLOW_ADVICE = "personal_diet_advice"


@pytest.fixture
def memory(tmp_path, monkeypatch):
    store = MemoryStore(db_path=str(tmp_path / "memories.db"))
    monkeypatch.setattr(mstore, "memory_store", store)
    return store


@pytest.fixture
def runs(tmp_path):
    from memory import task_feedback
    store = WorkflowRunStore(db_path=str(tmp_path / "runs.db"))
    task_feedback.set_run_store(store)
    return store


def _create_run(store: WorkflowRunStore, run_id: str, *, actor: int,
                subject: int, workflow: str = WORKFLOW_DIET,
                status: str = "running", token: str | None = None) -> dict:
    store.create({
        "run_id": run_id, "workflow_id": workflow, "entry": "user",
        "actor_id": actor, "subject_id": subject, "status": status,
        "plan_json": "{}", "plan_digest": "d",
        "client_token": token or run_id,
    })
    return store.get(run_id)


def _client(memory, monkeypatch) -> TestClient:
    from routers.memory import router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# ============================================================
# 1. 只落候选 + 来源绑定
# ============================================================

def test_task_feedback_only_creates_pending_candidates(memory, runs):
    _create_run(runs, "run-1", actor=7, subject=7)

    result = offer_task_candidates(
        actor_id=7, subject_id=7, run_id="run-1",
        text="我最近在减脂，不吃香菜", source=SOURCE_WEEKLY_EDIT,
        conversation_id="conv-1", turn_seq=4, store=runs)

    assert result.stored >= 1
    assert memory.list(7, limit=100) == []  # 不自动写记忆事实
    candidates = memory.list_candidates(7)
    assert candidates, "任务产物应落 pending 候选"
    one = next(c for c in candidates if c["content"] == "不吃香菜")
    assert one["status"] == "pending"
    assert one["user_id"] == "7"
    assert one["origin_run_id"] == "run-1"
    assert one["origin_conversation_id"] == "conv-1"
    assert one["origin_turn_seq"] == 4
    assert one["origin_actor_id"] == 7
    # 候选创建也留审计：能回答"哪次任务提出了这条候选"。
    propose = [a for a in memory.list_audit(7, run_id="run-1")
               if a["action"] == "candidate_propose"]
    assert len(propose) == len(candidates)
    assert propose[0]["origin_conversation_id"] == "conv-1"


# ============================================================
# 2. 同一个 run 重放幂等
# ============================================================

def test_same_run_replay_does_not_resurrect_rejected(memory, runs):
    _create_run(runs, "run-2", actor=7, subject=7)
    kwargs = dict(actor_id=7, subject_id=7, run_id="run-2",
                  text="不吃香菜", source=SOURCE_RECORD_CONFIRM,
                  conversation_id="c2", turn_seq=1, store=runs)

    first = offer_task_candidates(**kwargs)
    assert first.stored == 1
    cand = memory.list_candidates(7)[0]
    memory.resolve_candidate(cand["id"], 7, CANDIDATE_REJECTED,
                             reason="用户忽略")

    again = offer_task_candidates(**kwargs)
    assert again.stored == 0
    assert again.candidate_ids == []
    assert memory.get_candidate(cand["id"], 7)["status"] == CANDIDATE_REJECTED
    # 重放没有新增"提出"审计，也没有出现第二条候选。
    assert len([a for a in memory.list_audit(7, run_id="run-2")
                if a["action"] == "candidate_propose"]) == 1
    assert len(memory.list_candidates(7, status=CANDIDATE_REJECTED)) == 1


# ============================================================
# 3. 取消 / 迟到
# ============================================================

def test_cancelled_run_cannot_offer_or_write(memory, runs):
    _create_run(runs, "run-cancel", actor=7, subject=7)
    offer_task_candidates(actor_id=7, subject_id=7, run_id="run-cancel",
                          text="不吃香菜", source=SOURCE_RECORD_CONFIRM,
                          store=runs)
    cand = memory.list_candidates(7)[0]

    runs.update_run("run-cancel", status="cancelled", display_state="cancelled",
                    finished_at=time.time())

    with pytest.raises(TaskFeedbackError) as exc:
        offer_task_candidates(actor_id=7, subject_id=7, run_id="run-cancel",
                              text="不吃香菜", source=SOURCE_RECORD_CONFIRM,
                              store=runs, strict=True)
    assert exc.value.code == ERR_RUN_CANCELLED
    assert candidate_write_block_reason(cand, store=runs) == ERR_RUN_CANCELLED

    client = _client(memory, None)
    resp = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                       json={"user_id": "7"})
    assert resp.json()["code"] == 409
    assert resp.json()["detail"] == ERR_RUN_CANCELLED
    assert memory.list(7, limit=100) == []


def test_late_run_cannot_offer_but_existing_candidate_can_confirm(memory, runs):
    """迟到响应不得新增候选；但用户主动确认已存在的候选照常生效（陈述不冲突）。"""
    _create_run(runs, "run-old", actor=7, subject=7, token="old")
    offer_task_candidates(actor_id=7, subject_id=7, run_id="run-old",
                          text="不吃香菜", source=SOURCE_WEEKLY_EDIT, store=runs)
    cand = memory.list_candidates(7)[0]

    time.sleep(0.01)
    _create_run(runs, "run-new", actor=7, subject=7, token="new")

    # 旧 run 的迟到响应不再产候选。
    with pytest.raises(TaskFeedbackError) as exc:
        offer_task_candidates(actor_id=7, subject_id=7, run_id="run-old",
                              text="不吃香菜", source=SOURCE_WEEKLY_EDIT,
                              store=runs, strict=True)
    assert exc.value.code == ERR_RUN_LATE

    # 确认已存在的候选：更新任务只有"在"、没有冲突陈述 → 放行。
    assert candidate_write_block_reason(cand, store=runs) == ""
    client = _client(memory, None)
    resp = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                       json={"user_id": "7"})
    assert resp.status_code == 200
    assert [m["content"] for m in memory.list(7, limit=100)] == ["不吃香菜"]


def test_newer_conflicting_statement_blocks_confirmation(memory, runs):
    """更新任务提出同对象、极性相反的陈述 → 明确冲突，旧候选不能确认。"""
    _create_run(runs, "run-old-c", actor=7, subject=7, token="old-c")
    offer_task_candidates(
        actor_id=7, subject_id=7, run_id="run-old-c",
        items=[{"kind": "preference", "content": "不吃香菜"}],
        source=SOURCE_WEEKLY_EDIT, store=runs)
    old_cand = memory.list_candidates(7)[0]

    time.sleep(0.01)
    _create_run(runs, "run-new-c", actor=7, subject=7, token="new-c")
    offer_task_candidates(
        actor_id=7, subject_id=7, run_id="run-new-c",
        items=[{"kind": "preference", "content": "吃香菜"}],
        source=SOURCE_WEEKLY_EDIT, store=runs)

    assert candidate_write_block_reason(old_cand, store=runs) == ERR_RUN_CONFLICT

    client = _client(memory, None)
    resp = client.post(f"/api/v1/memory/candidates/{old_cand['id']}/confirm",
                       json={"user_id": "7"})
    assert resp.json()["code"] == 409
    assert resp.json()["detail"] == ERR_RUN_CONFLICT
    assert memory.list(7, limit=100) == []


def test_archived_run_record_blocks_confirmation(memory, runs, tmp_path):
    """run 记录已归档/清理（查不到）→ fail-closed，不能凭候选写成记忆。"""
    from memory import task_feedback

    _create_run(runs, "run-gone", actor=7, subject=7)
    offer_task_candidates(actor_id=7, subject_id=7, run_id="run-gone",
                          text="不吃香菜", source=SOURCE_WEEKLY_EDIT, store=runs)
    cand = memory.list_candidates(7)[0]

    archived = WorkflowRunStore(db_path=str(tmp_path / "empty_runs.db"))
    task_feedback.set_run_store(archived)  # 模拟保留策略清理后查不到记录

    assert candidate_write_block_reason(cand, store=archived) == ERR_RUN_ARCHIVED

    client = _client(memory, None)
    resp = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                       json={"user_id": "7"})
    assert resp.json()["code"] == 409
    assert resp.json()["detail"] == ERR_RUN_ARCHIVED
    assert memory.list(7, limit=100) == []


# ============================================================
# 4. 代管：subject 归属 + actor 校验 + 撤权
# ============================================================

def test_delegated_candidates_belong_to_subject_and_revoke_blocks(memory, runs):
    gateway = StaticRelationGateway(confirmed={(1, 2)})
    _create_run(runs, "run-deleg", actor=1, subject=2)

    result = offer_task_candidates(
        actor_id=1, subject_id=2, run_id="run-deleg",
        text="我不吃香菜", source=SOURCE_RECORD_CONFIRM,
        conversation_id="conv-d", turn_seq=2, store=runs, gateway=gateway,
        strict=True)
    assert result.stored == 1

    subject_cands = memory.list_candidates(2)
    assert [c["user_id"] for c in subject_cands] == ["2"]
    assert subject_cands[0]["origin_actor_id"] == 1
    # actor 自己看不到这条候选（归属 subject）。
    assert memory.list_candidates(1) == []
    audit = memory.list_audit(2, run_id="run-deleg")
    assert any(a["actor"] == "guardian:1" for a in audit)

    # 撤权：已确认关系移除，并登记为 revoked。
    gateway.confirmed.clear()
    gateway.revoked.add((1, 2))
    with pytest.raises(TaskFeedbackError) as exc:
        offer_task_candidates(
            actor_id=1, subject_id=2, run_id="run-deleg",
            text="我不吃葱", source=SOURCE_RECORD_CONFIRM,
            store=runs, gateway=gateway, strict=True)
    assert exc.value.code == ERR_ACCESS_DENIED
    assert len(memory.list_candidates(2)) == 1  # 没有新增
    # 撤权后 actor 侧读不到 subject 的候选与记忆（归属 subject）。
    assert memory.list_candidates(1) == []
    assert memory.list(1, limit=100) == []

    # 确认后只有 subject 能读到自己名下的事实记忆。
    client = _client(memory, None)
    resp = client.post(
        f"/api/v1/memory/candidates/{subject_cands[0]['id']}/confirm",
        json={"user_id": "2"})
    assert resp.status_code == 200
    assert resp.json()["data"]["memory"]["user_id"] == "2"
    assert memory.list(1, limit=100) == []
    assert [m["content"] for m in memory.list(2, limit=100)] == ["不吃香菜"]


# ============================================================
# 5. 确认写入 + 审计按 run 回溯
# ============================================================

def test_confirm_binds_memory_and_audit_to_run(memory, runs, monkeypatch):
    _create_run(runs, "run-audit", actor=7, subject=7, status="succeeded",
                workflow=WORKFLOW_WEEKLY)
    offer_task_candidates(
        actor_id=7, subject_id=7, run_id="run-audit", text="对花生过敏",
        source=SOURCE_WEEKLY_EDIT, conversation_id="conv-a", turn_seq=9,
        store=runs)
    cand = memory.list_candidates(7)[0]

    client = _client(memory, monkeypatch)
    resp = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                       json={"user_id": "7"})
    assert resp.status_code == 200
    mid = resp.json()["data"]["memory"]["id"]

    rec = memory.get(mid)
    assert rec["origin_run_id"] == "run-audit"
    assert rec["origin_conversation_id"] == "conv-a"
    assert rec["origin_turn_seq"] == 9
    assert rec["origin_actor_id"] == 7

    actions = {a["action"] for a in memory.list_audit(7, run_id="run-audit")}
    assert {"candidate_propose", "add", "candidate_confirm"} <= actions
    add_row = next(a for a in memory.list_audit(7, run_id="run-audit")
                   if a["action"] == "add")
    assert add_row["after_content"] == "对花生过敏"
    assert add_row["origin_conversation_id"] == "conv-a"
    assert add_row["origin_turn_seq"] == 9

    # API 也能按 run 还原。
    audit_resp = client.get("/api/v1/memory/audit",
                            params={"user_id": "7", "run_id": "run-audit"})
    assert audit_resp.json()["data"]["count"] == 3


# ============================================================
# 6. 周报补充说明 / 建议采纳
# ============================================================

def test_weekly_note_only_offers_candidates(memory, runs):
    _create_run(runs, "run-weekly", actor=7, subject=7,
                workflow=WORKFLOW_WEEKLY, status="succeeded")
    service = PersonalWeeklyRuns(runs)

    payload = service.add_note("run-weekly", 7, 7, "我最近改成晚上不吃主食",
                               conversation_id="conv-w", turn_seq=3)
    assert payload["memory_candidates"]["stored"] == 1
    cand = memory.list_candidates(7)[0]
    assert cand["origin_run_id"] == "run-weekly"
    assert cand["source"] == SOURCE_WEEKLY_EDIT
    assert memory.list(7, limit=100) == []

    runs.update_run("run-weekly", status="cancelled")
    with pytest.raises(WeeklyRunConflict):
        service.add_note("run-weekly", 7, 7, "我不吃香菜")


def test_weekly_note_source_survives_refresh_and_account_switch(memory, runs):
    """周报补充候选的来源可追溯：刷新后仍在、切账号不可见、确认后仍带 run_id。"""
    _create_run(runs, "run-weekly-src", actor=7, subject=7,
                workflow=WORKFLOW_WEEKLY, status="succeeded")
    service = PersonalWeeklyRuns(runs)
    note = "我最近改成晚上不吃主食"
    service.add_note("run-weekly-src", 7, 7, note)

    client = _client(memory, None)
    # 刷新（重新请求）后，候选的来源字段仍来自服务端持久化。
    for _ in range(2):
        resp = client.get("/api/v1/memory/candidates",
                          params={"user_id": "7", "status": "pending"})
        body = resp.json()["data"]
        assert body["count"] == 1
        cand = body["candidates"][0]
        assert cand["source"] == SOURCE_WEEKLY_EDIT
        assert cand["origin_run_id"] == "run-weekly-src"
        assert cand["origin_actor_id"] == 7
        assert cand["source_text"] == note

    # 切账号：别人的候选列表里看不到这条周报候选。
    other = client.get("/api/v1/memory/candidates",
                       params={"user_id": "8", "status": "pending"})
    assert other.json()["data"]["count"] == 0

    # 用户确认后，记忆事实与审计仍能回溯到同一次周报任务。
    cand = body["candidates"][0]
    confirmed = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                            json={"user_id": "7"})
    assert confirmed.json()["success"] is True
    memory_fact = confirmed.json()["data"]["memory"]
    assert memory_fact["source"] == SOURCE_WEEKLY_EDIT
    assert memory_fact["origin_run_id"] == "run-weekly-src"
    assert memory_fact["origin_actor_id"] == 7
    audit = client.get("/api/v1/memory/audit",
                       params={"user_id": "7", "run_id": "run-weekly-src"})
    assert audit.json()["data"]["count"] >= 1


def test_advice_adoption_only_offers_candidates(memory, runs):
    _create_run(runs, "run-advice", actor=7, subject=7,
                workflow=WORKFLOW_ADVICE, status="succeeded")
    coordinator = object.__new__(PersonalAdviceCoordinator)
    coordinator.store = runs
    coordinator.gateway = None

    view = coordinator.adopt(run_id="run-advice", actor_id=7, subject_id=7,
                             text="我不吃香菜", conversation_id="conv-x",
                             turn_seq=6)
    assert view["adopted"] is True
    assert view["idempotent"] is False
    assert view["source"] == SOURCE_ADVICE_ADOPT
    cand = memory.list_candidates(7)[0]
    assert cand["source"] == SOURCE_ADVICE_ADOPT
    assert cand["origin_run_id"] == "run-advice"
    assert cand["origin_turn_seq"] == 6
    assert memory.list(7, limit=100) == []

    # 同一建议重复采纳：不新增候选、不写事实，回执幂等。
    again = coordinator.adopt(run_id="run-advice", actor_id=7, subject_id=7,
                              text="我不吃香菜")
    assert again["idempotent"] is True
    assert again["memory_candidates"]["stored"] == 0
    assert len(memory.list_candidates(7)) == 1

    runs.update_run("run-advice", status="cancelled")
    with pytest.raises(PersonalAdviceError):
        coordinator.adopt(run_id="run-advice", actor_id=7, subject_id=7,
                          text="我不吃香菜")
