# -*- coding: utf-8 -*-
"""内部团队任务入口（``/api/v1/team/tasks``）的鉴权、断言与幂等验证。

覆盖三类风险：
1. **入口鉴权不能依赖开发开关**：内部令牌为空/缺失/错误一律拒绝；
2. **actor 只能来自签名断言**：body 自报 actor 必须 400，断言过期/不一致必须 401；
3. **重复提交不重复建任务/扣费**：真实 ``TeamDispatcher`` + 临时目录验证。

关系判定用 ``StaticRelationGateway``，不连 Java；存储全部指向 ``tmp_path``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.budget_ledger import TaskBudgetLedger
from agent.team.contracts import TaskRequest, TeamTaskOutcome
from agent.team.dispatch import TeamDispatcher
from agent.team.team_policy import TeamRunPolicy
from agent.team.idempotency import TaskIdempotencyStore
from config.settings import settings
from routers import team_tasks
from services.generation_tasks import (
    TASK_TYPE_TEAM_CHAIN,
    GenerationTaskService,
    GenerationTaskStore,
)
from utils.actor_assertion import mint_actor_assertion

SECRET = "test-secret"


# ----------------------------------------------------------------------
# 夹具与工具
# ----------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _internal_token(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", SECRET, raising=False)


class FakeDispatcher:
    """只记录调用、按预设返回；不碰磁盘，用于验证入口层行为。"""

    def __init__(self, outcome=None, status_view=None,
                 submit_exc=None, status_exc=None):
        self.outcome = outcome
        self.status_view = status_view
        self.submit_exc = submit_exc
        self.status_exc = status_exc
        self.requests = []
        self.status_calls = []

    def submit(self, request: TaskRequest) -> TeamTaskOutcome:
        self.requests.append(request)
        if self.submit_exc is not None:
            raise self.submit_exc
        return self.outcome or TeamTaskOutcome(task_id="task-fake", status="succeeded")

    def status(self, task_id, actor_id):
        self.status_calls.append((task_id, actor_id))
        if self.status_exc is not None:
            raise self.status_exc
        if self.status_view is not None:
            return self.status_view
        return {"found": False, "error_code": "TASK_NOT_FOUND"}


def _client(dispatcher) -> TestClient:
    app = FastAPI()
    app.include_router(team_tasks.router)
    app.dependency_overrides[team_tasks.get_team_dispatcher] = lambda: dispatcher
    return TestClient(app)


def _headers(assertion: str | None = None, token: str = SECRET) -> dict:
    headers = {}
    if token is not None:
        headers["X-Internal-Token"] = token
    if assertion is not None:
        headers["X-Actor-Assertion"] = assertion
    return headers


def _assertion(actor=101, subject=101, ttl=60, secret=SECRET) -> str:
    return mint_actor_assertion(actor, subject, secret, ttl=ttl)


def _make_real_dispatcher(tmp_path: Path, confirmed=(), pending=(), revoked=()):
    """真实分派器 + 固定关系表 + 临时库（不写真实 data 目录）。"""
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
    gateway = StaticRelationGateway(
        confirmed=set(confirmed), pending=set(pending), revoked=set(revoked))
    dispatcher = TeamDispatcher(
        service, ledger, AccessGate(gateway),
        checkpoint_db=str(tmp_path / "ckpt.db"),
        idem=TaskIdempotencyStore(db_path=str(tmp_path / "team_idem.db")),
        run_policy=TeamRunPolicy.isolated([]),
    )
    return dispatcher, ledger


# ----------------------------------------------------------------------
# 内部令牌：无条件校验
# ----------------------------------------------------------------------

def test_internal_token_not_configured_returns_503(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", "")
    fake = FakeDispatcher()
    resp = _client(fake).post("/api/v1/team/tasks", json={},
                              headers=_headers(_assertion(), token=None))
    assert resp.status_code == 503
    assert resp.json()["detail"] == "INTERNAL_AUTH_NOT_CONFIGURED"
    assert fake.requests == []


def test_missing_or_wrong_token_rejected_even_in_dev_mode(monkeypatch):
    # 显式关掉全局开关：新入口仍必须拒绝（不能依赖 require_internal_token）。
    monkeypatch.setenv("AI_REQUIRE_INTERNAL_TOKEN", "false")
    assert settings.require_internal_token is False

    fake = FakeDispatcher()
    client = _client(fake)

    missing = client.post("/api/v1/team/tasks", json={},
                          headers=_headers(_assertion(), token=None))
    assert missing.status_code == 401
    assert missing.json()["detail"] == "INTERNAL_TOKEN_INVALID"

    wrong = client.post("/api/v1/team/tasks", json={},
                        headers=_headers(_assertion(), token="wrong"))
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "INTERNAL_TOKEN_INVALID"

    denied = client.get("/api/v1/team/tasks/t-1",
                        headers=_headers(_assertion(), token="wrong"))
    assert denied.status_code == 401
    assert fake.requests == [] and fake.status_calls == []


# ----------------------------------------------------------------------
# 断言：缺失 / 签名错 / 过期 / subject 不一致
# ----------------------------------------------------------------------

def test_assertion_missing_is_rejected():
    fake = FakeDispatcher()
    resp = _client(fake).post("/api/v1/team/tasks", json={}, headers=_headers())
    assert resp.status_code == 401
    assert resp.json()["detail"] == "ACTOR_ASSERTION_MISSING"
    assert fake.requests == []


def test_assertion_with_bad_signature_is_rejected():
    fake = FakeDispatcher()
    forged = _assertion(secret="other-secret")
    resp = _client(fake).post("/api/v1/team/tasks", json={},
                              headers=_headers(forged))
    assert resp.status_code == 401
    assert resp.json()["detail"] == "ACTOR_ASSERTION_INVALID"
    assert fake.requests == []


def test_expired_assertion_is_rejected():
    fake = FakeDispatcher()
    resp = _client(fake).post("/api/v1/team/tasks", json={},
                              headers=_headers(_assertion(ttl=-10)))
    assert resp.status_code == 401
    assert resp.json()["detail"] == "ACTOR_ASSERTION_EXPIRED"
    assert fake.requests == []


def test_subject_mismatch_is_rejected():
    fake = FakeDispatcher()
    resp = _client(fake).post(
        "/api/v1/team/tasks",
        json={"subject_id": 101},
        headers=_headers(_assertion(actor=101, subject=202)),
    )
    assert resp.status_code == 401
    assert resp.json()["detail"] == "ACTOR_ASSERTION_MISMATCH"
    assert fake.requests == []


# ----------------------------------------------------------------------
# 请求体不得携带 actor
# ----------------------------------------------------------------------

@pytest.mark.parametrize("field", ["actor_id", "actorId"])
def test_body_actor_is_rejected(field):
    fake = FakeDispatcher()
    resp = _client(fake).post(
        "/api/v1/team/tasks",
        json={field: 202, "subject_id": 101},
        headers=_headers(_assertion()),
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "ACTOR_IN_REQUEST_BODY"
    assert "认证上下文" in resp.json()["message"]
    assert fake.requests == []


# ----------------------------------------------------------------------
# 本人提交
# ----------------------------------------------------------------------

def test_own_submit_uses_actor_from_assertion():
    fake = FakeDispatcher(outcome=TeamTaskOutcome(
        task_id="task-abc", status="succeeded", attempt=1,
        result={"secret": "should-not-leak"}))
    resp = _client(fake).post(
        "/api/v1/team/tasks",
        json={"payload": {"steps": []}, "account_group": "someone-else"},
        headers=_headers(_assertion(actor=101, subject=101)),
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["task_id"] == "task-abc"
    assert data["status"] == "succeeded"
    assert "result" not in data, "提交响应不得带结果内容"

    assert len(fake.requests) == 1
    req = fake.requests[0]
    assert req.actor_id == 101, "actor 必须来自断言"
    assert req.subject_id == 101
    assert req.task_type == TASK_TYPE_TEAM_CHAIN
    assert req.account_group == "family-101", "account_group 由服务端派生"
    assert req.client_token.startswith("auto:"), "缺省 token 用内容指纹派生"


# ----------------------------------------------------------------------
# 代管关系：confirmed / pending / revoked / 无关系
# ----------------------------------------------------------------------

@pytest.mark.parametrize("case,expected_status,expected_code", [
    ("confirmed", 200, ""),
    ("pending", 403, "RELATION_PENDING"),
    ("revoked", 403, "RELATION_REVOKED"),
    ("none", 403, "SUBJECT_NOT_RELATED"),
])
def test_guardian_matrix(tmp_path, case, expected_status, expected_code):
    dispatcher, _ = _make_real_dispatcher(
        tmp_path,
        confirmed={(101, 202)} if case == "confirmed" else (),
        pending={(101, 202)} if case == "pending" else (),
        revoked={(101, 202)} if case == "revoked" else (),
    )
    resp = _client(dispatcher).post(
        "/api/v1/team/tasks",
        json={"subject_id": 202, "payload": {"steps": []}},
        headers=_headers(_assertion(actor=101, subject=202)),
    )
    assert resp.status_code == expected_status, resp.text
    if expected_code:
        assert resp.json()["detail"] == expected_code
    else:
        assert resp.json()["data"]["status"] == "succeeded"


# ----------------------------------------------------------------------
# 查询：他人 task_id 查不到任何内容
# ----------------------------------------------------------------------

def test_other_actor_gets_404_without_any_task_data(tmp_path):
    dispatcher, _ = _make_real_dispatcher(tmp_path)
    client = _client(dispatcher)

    submit = client.post(
        "/api/v1/team/tasks",
        json={"payload": {"steps": []}, "client_token": "ct-own"},
        headers=_headers(_assertion(actor=101, subject=101)),
    )
    assert submit.status_code == 200
    task_id = submit.json()["data"]["task_id"]

    mine = client.get(f"/api/v1/team/tasks/{task_id}",
                      headers=_headers(_assertion(actor=101, subject=101)))
    assert mine.status_code == 200
    data = mine.json()["data"]
    for forbidden in ("budget", "trace_id", "result", "owner_actor_id"):
        assert forbidden not in data
    assert data["task_id"] == task_id

    other = client.get(f"/api/v1/team/tasks/{task_id}",
                       headers=_headers(_assertion(actor=999, subject=999)))
    assert other.status_code == 404
    body = other.json()
    assert body["detail"] == "TASK_NOT_FOUND"
    assert not body.get("data")
    serialized = json.dumps(body)
    assert task_id not in serialized, "不得回填他人 task_id"
    assert "task" not in body and "budget" not in body


# ----------------------------------------------------------------------
# 幂等：同 token 同内容复用、不重复扣费；自动指纹同样复用
# ----------------------------------------------------------------------

def test_repeat_submit_reuses_task_and_does_not_recharge(tmp_path):
    dispatcher, ledger = _make_real_dispatcher(tmp_path)
    client = _client(dispatcher)
    headers = _headers(_assertion(actor=101, subject=101))
    payload = {"steps": [{"step_id": "s1", "tokens": 10}]}

    first = client.post("/api/v1/team/tasks",
                        json={"payload": payload, "client_token": "ct-idem"},
                        headers=headers)
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]
    task_id = first_data["task_id"]
    assert first_data["replayed"] is False

    snap_once = ledger.snapshot(task_id)

    second = client.post("/api/v1/team/tasks",
                         json={"payload": payload, "client_token": "ct-idem"},
                         headers=headers)
    assert second.status_code == 200, second.text
    second_data = second.json()["data"]
    assert second_data["task_id"] == task_id
    assert second_data["replayed"] is True

    rows = GenerationTaskStore(
        db_path=str(tmp_path / "generation_tasks.db")).list_recent(10)
    assert len(rows) == 1, "同 token 同内容不得产生第二条任务"

    snap_twice = ledger.snapshot(task_id)
    assert (snap_twice["used_tokens"], snap_twice["used_cents"], snap_twice["calls"]) \
        == (snap_once["used_tokens"], snap_once["used_cents"], snap_once["calls"])
    assert snap_twice["budget"]["max_tokens"] == snap_once["budget"]["max_tokens"]

    # 不带 client_token：自动内容指纹同样复用
    auto_payload = {"steps": []}
    auto1 = client.post("/api/v1/team/tasks", json={"payload": auto_payload},
                        headers=headers)
    auto2 = client.post("/api/v1/team/tasks", json={"payload": auto_payload},
                        headers=headers)
    assert auto1.status_code == auto2.status_code == 200
    assert auto2.json()["data"]["task_id"] == auto1.json()["data"]["task_id"]
    assert auto2.json()["data"]["replayed"] is True

    # trace_id 是元数据，不参与内容指纹：同内容不同 trace_id 仍复用
    trace_a = client.post(
        "/api/v1/team/tasks",
        json={"payload": {"steps": [], "trace_id": "trace-a"}},
        headers=headers,
    )
    trace_b = client.post(
        "/api/v1/team/tasks",
        json={"payload": {"steps": [], "trace_id": "trace-b"}},
        headers=headers,
    )
    assert trace_a.status_code == trace_b.status_code == 200
    assert trace_b.json()["data"]["task_id"] == trace_a.json()["data"]["task_id"]
    assert trace_b.json()["data"]["task_id"] == auto1.json()["data"]["task_id"]

    # 换内容 + 新 token：新任务
    changed = client.post(
        "/api/v1/team/tasks",
        json={"payload": {"steps": [{"step_id": "s2", "tokens": 5}]},
              "client_token": "ct-new"},
        headers=headers,
    )
    assert changed.status_code == 200
    assert changed.json()["data"]["task_id"] not in (
        task_id, auto1.json()["data"]["task_id"])
