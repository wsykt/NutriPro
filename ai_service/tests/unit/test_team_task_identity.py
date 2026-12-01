# -*- coding: utf-8 -*-
"""任务身份、幂等与子态（docs/265 C01 / C03 / C04 / C05）。

- task_id 由服务端生成，调用方不能指定；
- 查询按 actor 判定归属，不存在与无权访问返回同一结构；
- 重复提交靠 (actor_id, client_token) + 内容指纹；
- sub_status 是主状态机之外的附加标注，旧数据读出 NULL。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.budget_ledger import TaskBudgetLedger
from agent.team.contracts import AccessAction, BudgetLimits, TaskRequest
from agent.team.dispatch import TeamDispatcher
from agent.team.team_policy import TeamRunPolicy
from agent.team.idempotency import IdempotencyConflict, TaskIdempotencyStore
from services.generation_tasks import (
    TASK_TYPE_TEAM_CHAIN,
    GenerationTaskService,
    GenerationTaskStore,
)


def _make(tmp_path: Path, confirmed=((101, 202),)):
    ledger = TaskBudgetLedger(
        db_path=str(tmp_path / "team_budget.db"),
        daily_token_limit=100000,
        legacy_daily_provider=lambda: 0,
    )
    store = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db"))
    service = GenerationTaskService(
        store=store,
        runner_cmd=[sys.executable, "-m", "tasks.team_runner"],
        result_root=str(tmp_path / "generation-tasks"),
    )
    service.lease_seconds = 5.0
    gateway = StaticRelationGateway(confirmed=set(confirmed))
    dispatcher = TeamDispatcher(
        service, ledger, AccessGate(gateway),
        checkpoint_db=str(tmp_path / "ckpt.db"),
        idem=TaskIdempotencyStore(db_path=str(tmp_path / "team_idem.db")),
        run_policy=TeamRunPolicy.isolated([]),
    )
    return dispatcher, gateway, ledger, store


def _request(token=None, actor=101, subject=101, payload=None):
    return TaskRequest(
        actor_id=actor, subject_id=subject, action=AccessAction.WRITE,
        task_type=TASK_TYPE_TEAM_CHAIN,
        payload={"steps": []} if payload is None else payload,
        limits=BudgetLimits(max_tokens=1000, max_calls=5),
        account_group="family-101", client_token=token,
    )


# ----------------------------------------------------------------------
# C01 / C05：他人拿 task_id 查不到，也看不出它是否存在
# ----------------------------------------------------------------------

def test_status_hides_existence_from_other_actors(tmp_path):
    dispatcher, _, _, store = _make(tmp_path)
    outcome = dispatcher.submit(_request(token="ct-own"))
    assert outcome.status == "succeeded"
    task_id = outcome.task_id

    mine = dispatcher.status(task_id, 101)
    assert mine["found"] is True
    assert mine["task"]["status"] == "succeeded"

    other = dispatcher.status(task_id, 999)
    ghost = dispatcher.status("no-such-task", 999)
    # 完全同一结构：无法用响应差异探测某个 task_id 是否存在
    assert other == ghost
    assert other["found"] is False
    assert other["error_code"] == "TASK_NOT_FOUND"
    assert "budget" not in other and "task" not in other


def test_subject_and_confirmed_guardian_can_read_by_the_same_matrix(tmp_path):
    dispatcher, _, _, _ = _make(tmp_path, confirmed=((101, 202),))
    # actor 101 代管 subject 202：分派按 WRITE（矩阵允许）
    outcome = dispatcher.submit(_request(token="ct-guardian", subject=202))
    task_id = outcome.task_id

    assert dispatcher.status(task_id, 101)["found"] is True   # 本人（发起人）
    assert dispatcher.status(task_id, 202)["found"] is True   # subject 本人
    assert dispatcher.status(task_id, 303)["found"] is False  # 无关第三方


# ----------------------------------------------------------------------
# C03 / C04：client_token + 内容指纹
# ----------------------------------------------------------------------

def test_same_token_same_content_replays_and_changed_content_conflicts(tmp_path):
    dispatcher, _, _, store = _make(tmp_path)

    first = dispatcher.submit(_request(token="ct-idem"))
    second = dispatcher.submit(_request(token="ct-idem"))

    assert second.task_id == first.task_id, "同 token 同内容必须复用同一任务"
    assert second.replayed is True
    assert (tmp_path / "generation_tasks.db").exists()
    rows = GenerationTaskStore(
        db_path=str(tmp_path / "generation_tasks.db")).list_recent(10)
    assert len(rows) == 1, "不得因为重复提交产生第二条任务"

    with pytest.raises(IdempotencyConflict) as exc_info:
        dispatcher.submit(_request(
            token="ct-idem", payload={"steps": [{"step_id": "s1", "tokens": 1}]}))
    assert exc_info.value.code == "TASK_IDEMPOTENCY_CONFLICT"

    still = store.get(first.task_id)
    assert still["status"] == "succeeded"


def test_token_is_scoped_to_the_actor(tmp_path):
    dispatcher, _, _, _ = _make(tmp_path)
    a = dispatcher.submit(_request(token="same", actor=101, subject=101))
    b = dispatcher.submit(_request(token="same", actor=102, subject=102))
    assert b.task_id != a.task_id, "同一 token 在不同 actor 下不得互相复用"
    # 各自的 token 只能看到自己的任务
    assert dispatcher.status(a.task_id, 102)["found"] is False


# ----------------------------------------------------------------------
# 子态：可空、只增不改主状态、旧数据读出 None
# ----------------------------------------------------------------------

def test_sub_status_is_optional_and_does_not_touch_main_status(tmp_path):
    store = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db"))
    store.claim("t1", TASK_TYPE_TEAM_CHAIN, "h", {"task_type": TASK_TYPE_TEAM_CHAIN})
    store.finalize_terminal("t1", "succeeded", "", "", ("queued", "running"))

    assert store.get("t1")["sub_status"] is None
    assert store.set_sub_status("t1", "waiting_review") is True
    row = store.get("t1")
    assert row["status"] == "succeeded", "子态不得改写主状态"
    assert row["sub_status"] == "waiting_review"
    assert store.set_sub_status("t1", None) is True
    assert store.get("t1")["sub_status"] is None

    with pytest.raises(ValueError):
        store.set_sub_status("t1", "not-a-sub-status")


_LEGACY_DDL = """
CREATE TABLE generation_task (
    task_id            TEXT PRIMARY KEY,
    task_type          TEXT NOT NULL,
    input_hash         TEXT NOT NULL,
    status             TEXT NOT NULL,
    stage              TEXT,
    attempt            INTEGER NOT NULL DEFAULT 1,
    trace_id           TEXT,
    owner_pid          INTEGER,
    owner_started_at   REAL,
    owner_instance_id  TEXT,
    owner_host         TEXT,
    worker_pid         INTEGER,
    created_at         REAL NOT NULL,
    started_at         REAL,
    heartbeat_at       REAL,
    finished_at        REAL,
    cancel_requested_at REAL,
    terminal_reason    TEXT,
    error_code         TEXT,
    error_message      TEXT,
    result_path        TEXT,
    result_sha256      TEXT,
    recovered          INTEGER NOT NULL DEFAULT 0,
    payload_json       TEXT
);
"""


def test_legacy_rows_without_sub_status_read_as_null(tmp_path):
    db_path = tmp_path / "generation_tasks.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(_LEGACY_DDL)
        conn.execute(
            """
            INSERT INTO generation_task
                (task_id, task_type, input_hash, status, attempt, created_at,
                 heartbeat_at, recovered, payload_json)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            ("legacy-1", TASK_TYPE_TEAM_CHAIN, "h", "succeeded", 1,
             1.0, 1.0, 0, "{}"),
        )
        conn.commit()
    finally:
        conn.close()

    # 打开时自愈补列；历史行不回填，读出就是 NULL
    store = GenerationTaskStore(db_path=str(db_path))
    row = store.get("legacy-1")
    assert row["status"] == "succeeded"
    assert row["sub_status"] is None
    assert row["owner_actor_id"] is None

    service = GenerationTaskService(
        store=store,
        runner_cmd=[sys.executable, "-m", "tasks.team_runner"],
        result_root=str(tmp_path / "generation-tasks"),
    )
    view = service.status("legacy-1")
    assert view["status"] == "succeeded"
    assert view["sub_status"] is None
