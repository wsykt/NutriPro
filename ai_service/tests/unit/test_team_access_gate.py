# -*- coding: utf-8 -*-
"""权限前置判定：口径、矩阵、fail-closed，以及与 Java 源码的一致性。

Java 那份策略是单一真相源。AI 服务不可能 import Java 类，所以这里做两件事：
1. 覆盖判定顺序与拒绝原因；
2. 解析 Java 源码比对动作矩阵与错误码映射——两边改歪了测试立刻红。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent.team.access_gate import (
    AccessGate,
    DenyCrossSubjectGateway,
    StaticRelationGateway,
    decide,
)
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
)

REPO_ROOT = Path(__file__).resolve().parents[3]
JAVA_SECURITY = REPO_ROOT / "backend-health" / "src" / "main" / "java" / "com" / "health" / "security"


def test_unauthenticated_is_distinct_from_forbidden():
    decision = decide(None, 202, AccessAction.READ)
    assert not decision.allowed
    assert decision.reason == AccessDenialReason.UNAUTHENTICATED
    assert decision.error_code == ERR_UNAUTHORIZED
    assert decision.is_unauthenticated


def test_self_access_always_allowed():
    gateway = DenyCrossSubjectGateway()
    for action in AccessAction:
        decision = decide(101, 101, action, gateway)
        assert decision.allowed, action
    # subject 缺失时按本人处理（与 Java 一致）
    assert decide(101, None, AccessAction.READ, gateway).allowed is True


def test_confirmed_guardian_obeys_action_matrix():
    gateway = StaticRelationGateway(confirmed={(101, 202)})
    for action in (AccessAction.READ, AccessAction.WRITE, AccessAction.UPDATE,
                   AccessAction.DELETE, AccessAction.EXPORT):
        assert decide(101, 202, action, gateway).allowed, action
    denied = decide(101, 202, AccessAction.MANAGE_RELATION, gateway)
    assert not denied.allowed
    assert denied.reason == AccessDenialReason.ACTION_NOT_IN_SCOPE
    assert denied.error_code == ERR_ACTION_NOT_IN_SCOPE


@pytest.mark.parametrize("gateway,reason,code", [
    (StaticRelationGateway(pending={(101, 202)}),
     AccessDenialReason.RELATION_PENDING, ERR_RELATION_PENDING),
    (StaticRelationGateway(revoked={(101, 202)}),
     AccessDenialReason.RELATION_REVOKED, ERR_RELATION_REVOKED),
    (StaticRelationGateway(), AccessDenialReason.NOT_RELATED, ERR_SUBJECT_NOT_RELATED),
    (DenyCrossSubjectGateway(), AccessDenialReason.NOT_RELATED, ERR_SUBJECT_NOT_RELATED),
])
def test_denial_reasons_are_distinguishable(gateway, reason, code):
    decision = decide(101, 202, AccessAction.READ, gateway)
    assert not decision.allowed
    assert decision.reason == reason
    assert decision.error_code == code


def test_lookup_failure_is_fail_closed():
    class BrokenGateway:
        def is_confirmed_guardian(self, actor_id, subject_id):
            raise RuntimeError("db down")

        def is_pending_relation(self, actor_id, subject_id):
            return False

        def is_revoked_relation(self, actor_id, subject_id):
            return False

    decision = decide(101, 202, AccessAction.READ, BrokenGateway())
    assert not decision.allowed
    assert decision.reason == AccessDenialReason.LOOKUP_UNAVAILABLE
    assert decision.error_code == ERR_AUTH_CHECK_UNAVAILABLE


def test_require_raises_with_code():
    gate = AccessGate(DenyCrossSubjectGateway())
    with pytest.raises(AccessDenied) as exc_info:
        gate.require(101, 202, AccessAction.WRITE)
    assert exc_info.value.code == ERR_SUBJECT_NOT_RELATED
    assert exc_info.value.decision.allowed is False


# ----------------------------------------------------------------------
# 与 Java 单一真相源的一致性（文件缺失时 skip，不算通过）
# ----------------------------------------------------------------------

def _java_text(name: str) -> str:
    path = JAVA_SECURITY / name
    if not path.exists():
        pytest.skip(f"找不到 Java 策略源文件：{path}")
    return path.read_text(encoding="utf-8")


def test_action_matrix_matches_java():
    text = _java_text("AccessAction.java")
    java_matrix = {
        name: (value == "true")
        for name, value in re.findall(r"\b([A-Z_]+)\((true|false)\)", text)
    }
    assert java_matrix, "未能从 AccessAction.java 解析出动作矩阵"
    python_matrix = {action.value: action.guardian_allowed for action in AccessAction}
    assert python_matrix == java_matrix


def test_denial_reason_names_match_java():
    text = _java_text("AccessDenialReason.java")
    java_names = set(re.findall(r"^\s{4}([A-Z_]+)\(", text, flags=re.MULTILINE))
    assert java_names == {reason.value for reason in AccessDenialReason}


def test_error_code_mapping_matches_java():
    text = _java_text("AccessDenialHttp.java")
    java_map = dict(re.findall(r"case ([A-Z_]+):\s*return ErrorCode\.([A-Z_]+);", text))
    # Java 的 switch 把 NOT_RELATED 放在 default 分支
    assert "NOT_RELATED" not in java_map
    java_map["NOT_RELATED"] = "SUBJECT_NOT_RELATED"
    python_map = {
        reason.value: reason.error_code
        for reason in AccessDenialReason
        if reason is not AccessDenialReason.NONE
    }
    assert python_map == java_map
