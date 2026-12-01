# -*- coding: utf-8 -*-
"""关系查询接线：真实 HTTP 请求、状态映射、fail-closed、actor 透传。

这组用例刻意用手写的本地 HTTP 桩（不是 mock 掉 requests），因为要验证的是
**请求真的发出去了**：路径、query 参数、调用方身份头、超时。随后再用同一套
判定函数（``decide``）验证五种结论与失败路径。
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from agent.team.access_gate import AccessGate, decide
from agent.team.contracts import (
    ERR_ACTION_NOT_IN_SCOPE,
    ERR_AUTH_CHECK_UNAVAILABLE,
    ERR_RELATION_PENDING,
    ERR_RELATION_REVOKED,
    ERR_SUBJECT_NOT_RELATED,
    ERR_UNAUTHORIZED,
    AccessAction,
    AccessDenied,
    AccessDenialReason,
    TaskRequest,
)
from agent.team.dispatch import TeamDispatcher, build_dispatcher
from agent.team.team_policy import TeamRunPolicy
from agent.team.relation_gateway import (
    HttpRelationGateway,
    RelationLookupError,
    build_relation_gateway,
)


# ----------------------------------------------------------------------
# 本地 HTTP 桩：模拟 Java 内部端点
# ----------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        server = self.server
        parsed = urlparse(self.path)
        server.requests.append({
            "path": parsed.path,
            "query": {k: v[0] for k, v in parse_qs(parsed.query).items()},
            "headers": dict(self.headers),
        })
        if getattr(server, "delay", 0):
            time.sleep(server.delay)
        body = server.body
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        self.send_response(getattr(server, "status", 200))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            # 超时用例里客户端先断开，桩写回失败是预期噪音
            pass

    def log_message(self, *args):  # 静音
        pass


@pytest.fixture
def stub():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.requests = []
    server.status = 200
    server.delay = 0
    server.body = {"ok": True, "data": {"actor_id": 101, "subject_id": 202,
                                        "relation": "confirmed", "exists": True,
                                        "guardian": True}}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _gateway(server, timeout=1.0, token="internal-tok") -> HttpRelationGateway:
    return HttpRelationGateway(
        base_url="http://127.0.0.1:%d" % server.server_address[1],
        token=token,
        timeout=timeout,
    )


def _body(relation, actor=101, subject=202):
    return {"ok": True, "data": {"actor_id": actor, "subject_id": subject,
                                 "relation": relation,
                                 "exists": relation not in ("none", "self"),
                                 "guardian": relation == "confirmed"}}


# ----------------------------------------------------------------------
# 1) 真实请求 + 状态映射
# ----------------------------------------------------------------------

def test_confirmed_relation_allows_and_sends_identity(stub):
    gateway = _gateway(stub)
    decision = decide(101, 202, AccessAction.WRITE, gateway)

    assert decision.allowed is True
    assert decision.reason == AccessDenialReason.NONE
    assert len(stub.requests) == 1
    req = stub.requests[0]
    assert req["path"] == "/api/internal/tools/relation"
    assert req["query"] == {"actorId": "101", "subjectId": "202"}
    # 调用方身份必须真的发出去；否则 Java 端 401，整条链路只能 fail-closed
    assert req["headers"].get("X-Internal-Token") == "internal-tok"


@pytest.mark.parametrize("relation,reason,code", [
    ("pending", AccessDenialReason.RELATION_PENDING, ERR_RELATION_PENDING),
    ("rejected", AccessDenialReason.RELATION_REVOKED, ERR_RELATION_REVOKED),
    ("none", AccessDenialReason.NOT_RELATED, ERR_SUBJECT_NOT_RELATED),
])
def test_non_confirmed_relations_are_distinguishable(stub, relation, reason, code):
    stub.body = _body(relation)
    decision = decide(101, 202, AccessAction.READ, _gateway(stub))
    assert decision.allowed is False
    assert decision.reason == reason
    assert decision.error_code == code


def test_confirmed_relation_still_obeys_action_matrix(stub):
    stub.body = _body("confirmed")
    decision = decide(101, 202, AccessAction.MANAGE_RELATION, _gateway(stub))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.ACTION_NOT_IN_SCOPE
    assert decision.error_code == ERR_ACTION_NOT_IN_SCOPE


# ----------------------------------------------------------------------
# 2) fail-closed：超时 / 不可达 / 非 200 / 坏 JSON / 未知状态
# ----------------------------------------------------------------------

def test_timeout_is_fail_closed(stub):
    stub.delay = 0.5
    decision = decide(101, 202, AccessAction.READ, _gateway(stub, timeout=0.15))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE
    assert decision.error_code == ERR_AUTH_CHECK_UNAVAILABLE


def test_backend_unreachable_is_fail_closed():
    # 先占一个端口再释放，得到一个"确定没人监听"的地址
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    gateway = HttpRelationGateway(base_url="http://127.0.0.1:%d" % port,
                                  token="internal-tok", timeout=0.5)
    decision = decide(101, 202, AccessAction.READ, gateway)
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE


def test_non_200_is_fail_closed(stub):
    stub.status = 401
    stub.body = {"ok": False, "error": "invalid internal token"}
    decision = decide(101, 202, AccessAction.READ, _gateway(stub))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE


def test_bad_json_is_fail_closed(stub):
    stub.body = b"not-json"
    decision = decide(101, 202, AccessAction.READ, _gateway(stub))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE


def test_unknown_relation_is_fail_closed(stub):
    stub.body = _body("weird")
    decision = decide(101, 202, AccessAction.READ, _gateway(stub))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE


def test_id_mismatch_is_fail_closed(stub):
    stub.body = _body("confirmed", actor=999, subject=202)
    decision = decide(101, 202, AccessAction.READ, _gateway(stub))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE


def test_missing_token_fails_closed_without_request(stub):
    decision = decide(101, 202, AccessAction.READ, _gateway(stub, token=""))
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE
    assert stub.requests == [], "令牌缺失时不应把请求发到后端"


def test_gateway_raises_relation_lookup_error_directly():
    gateway = HttpRelationGateway(base_url="http://127.0.0.1:1",
                                  token="internal-tok", timeout=0.2)
    with pytest.raises(RelationLookupError):
        gateway.is_confirmed_guardian(101, 202)


# ----------------------------------------------------------------------
# 3) 本人 / 未登录：不发起关系查询
# ----------------------------------------------------------------------

class _ExplodingGateway:
    calls = 0

    def is_confirmed_guardian(self, actor_id, subject_id):
        self.calls += 1
        raise AssertionError("本人访问不应查询关系")

    is_pending_relation = is_confirmed_guardian
    is_revoked_relation = is_confirmed_guardian


def test_self_access_does_not_query_relation():
    gateway = _ExplodingGateway()
    for action in AccessAction:
        assert decide(101, 101, action, gateway).allowed, action
    assert decide(101, None, AccessAction.READ, gateway).allowed
    assert gateway.calls == 0


def test_missing_actor_is_unauthenticated_without_lookup():
    gateway = _ExplodingGateway()
    decision = decide(None, 202, AccessAction.READ, gateway)
    assert decision.allowed is False
    assert decision.reason == AccessDenialReason.UNAUTHENTICATED
    assert decision.error_code == ERR_UNAUTHORIZED
    assert gateway.calls == 0


# ----------------------------------------------------------------------
# 4) actor 透传到分派产物：缺失即拒绝，绝不用 subject 顶替
# ----------------------------------------------------------------------

def test_gate_require_missing_actor_denies_without_lookup():
    """分派入口第一道就是 gate.require；actor 缺失时不得把 subject 当 actor。"""
    gate = AccessGate(_ExplodingGateway())
    with pytest.raises(AccessDenied) as exc_info:
        gate.require(None, 202, AccessAction.WRITE)

    denied = exc_info.value
    assert denied.code == ERR_UNAUTHORIZED
    assert denied.decision.actor_id is None
    assert denied.decision.subject_id == 202, "subject 不得被当成 actor"


def test_dispatcher_rejects_missing_actor_before_any_side_effect(tmp_path):
    """请求入口漏传 actor：在开预算、落任务、执行之前就拒绝。"""
    ledger = Mock()
    ledger.db_path = str(tmp_path / "team_budget.db")
    service = Mock()
    dispatcher = TeamDispatcher(service, ledger, AccessGate(_ExplodingGateway()),
                                checkpoint_db=str(tmp_path / "ckpt.db"),
                                run_policy=TeamRunPolicy.isolated([]))

    with pytest.raises(AccessDenied) as exc_info:
        dispatcher.submit(TaskRequest(
            actor_id=None, subject_id=202, action=AccessAction.WRITE,
            task_type="team_chain_v1", payload={"steps": []}))

    denied = exc_info.value
    assert denied.code == ERR_UNAUTHORIZED
    assert denied.decision.actor_id is None
    assert denied.decision.subject_id == 202, "subject 不得被当成 actor"
    ledger.open_task.assert_not_called()
    service.run_task.assert_not_called()


def test_actor_and_subject_flow_into_budget_and_job(tmp_path):
    ledger = Mock()
    ledger.db_path = str(tmp_path / "team_budget.db")
    service = Mock()
    service.result_root = str(tmp_path / "generation-tasks")
    service.run_task.side_effect = RuntimeError("stop-after-dispatch")
    dispatcher = TeamDispatcher(service, ledger,
                                AccessGate(_FakeConfirmedGateway()),
                                checkpoint_db=str(tmp_path / "ckpt.db"),
                                run_policy=TeamRunPolicy.isolated([]))

    with pytest.raises(RuntimeError):
        dispatcher.submit(TaskRequest(
            actor_id=101, subject_id=202, action=AccessAction.WRITE,
            task_type="team_chain_v1", payload={"steps": []}))

    kwargs = ledger.open_task.call_args.kwargs
    assert kwargs["actor_id"] == 101
    assert kwargs["subject_id"] == 202
    run_kwargs = service.run_task.call_args.kwargs
    assert run_kwargs["owner_actor_id"] == 101
    assert run_kwargs["owner_subject_id"] == 202
    job_payload = service.run_task.call_args.args[2]
    assert job_payload["access"]["actor_id"] == 101
    assert job_payload["access"]["subject_id"] == 202
    assert job_payload["access"]["allowed"] is True


class _FakeConfirmedGateway:
    def is_confirmed_guardian(self, actor_id, subject_id):
        return (actor_id, subject_id) == (101, 202)

    def is_pending_relation(self, actor_id, subject_id):
        return False

    def is_revoked_relation(self, actor_id, subject_id):
        return False


# ----------------------------------------------------------------------
# 5) 生产组装：默认网关是 HTTP，不是"没有数据源"
# ----------------------------------------------------------------------

def test_build_relation_gateway_is_http_and_uses_settings():
    gateway = build_relation_gateway()
    assert isinstance(gateway, HttpRelationGateway)
    assert gateway.base_url.startswith("http")
    assert gateway.timeout > 0


def test_production_dispatcher_wires_http_gateway_by_default(tmp_path):
    """生产组装不能退回到"没有数据源"：默认必须真的去查 Java。"""
    dispatcher = build_dispatcher(data_dir=str(tmp_path))
    assert isinstance(dispatcher.gate.gateway, HttpRelationGateway)
