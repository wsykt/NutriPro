# -*- coding: utf-8 -*-
"""任务分派前的权限判定（与 Java ``SubjectAccessPolicy`` 同口径）。

为什么在 Python 侧还要有这一层
------------------------------
AI 服务的任务分派发生在 Python 进程里。若等到 Java 落库时才复查，任务已经
跑完、模型费用已经花掉——那是"执行后回滚"，不是前置拒绝。底座要求：**先判、
再执行**，所以分派入口必须先拿到判定结论。

单一真相源在哪
--------------
关系数据（谁是谁的已确认监护人）仍归 Java 后端。本模块只做两件事：

1. ``decide()``：纯函数，判定顺序与拒绝原因和 Java 完全一致；
2. ``RelationGateway``：关系查询口子。生产实现见
   ``agent.team.relation_gateway.HttpRelationGateway``（调 Java 内部端点，
   失败 fail-closed）；离线测试可用 ``StaticRelationGateway``。
   ``DenyCrossSubjectGateway`` 仍是"没有数据源"时的兜底语义。
"""

from __future__ import annotations

import time
from typing import Protocol, Set, Tuple, runtime_checkable

from agent.team.contracts import (
    POLICY_VERSION,
    AccessAction,
    AccessDecision,
    AccessDenialReason,
    AccessDenied,
)


@runtime_checkable
class RelationGateway(Protocol):
    """关系查询（只读）。任何异常都被 ``decide`` 当成"查不了"→ fail-closed。"""

    def is_confirmed_guardian(self, actor_id: int, subject_id: int) -> bool:
        ...

    def is_pending_relation(self, actor_id: int, subject_id: int) -> bool:
        ...

    def is_revoked_relation(self, actor_id: int, subject_id: int) -> bool:
        ...


class DenyCrossSubjectGateway:
    """默认拒绝网关：不持有任何关系数据，跨 subject 全部拒绝。

    用于离线场景或"关系数据源不可用"的兜底。生产分派通过
    ``HttpRelationGateway`` 查询真实关系；但只要查询失败，最终仍是拒绝
    （fail-closed），不会退化成这个网关的"放行"版本。
    """

    def is_confirmed_guardian(self, actor_id: int, subject_id: int) -> bool:
        return False

    def is_pending_relation(self, actor_id: int, subject_id: int) -> bool:
        return False

    def is_revoked_relation(self, actor_id: int, subject_id: int) -> bool:
        return False


class StaticRelationGateway:
    """固定关系表：用于离线验证与测试，不用于生产接线。"""

    def __init__(self, confirmed: Set[Tuple[int, int]] = None,
                 pending: Set[Tuple[int, int]] = None,
                 revoked: Set[Tuple[int, int]] = None) -> None:
        self.confirmed = set(confirmed or ())
        self.pending = set(pending or ())
        self.revoked = set(revoked or ())

    def is_confirmed_guardian(self, actor_id: int, subject_id: int) -> bool:
        return (actor_id, subject_id) in self.confirmed

    def is_pending_relation(self, actor_id: int, subject_id: int) -> bool:
        return (actor_id, subject_id) in self.pending

    def is_revoked_relation(self, actor_id: int, subject_id: int) -> bool:
        return (actor_id, subject_id) in self.revoked


def decide(actor_id, subject_id, action: AccessAction,
           gateway: RelationGateway = None) -> AccessDecision:
    """判定 actor 能否对 subject 执行 action。

    顺序与 ``SubjectAccessPolicy.decide`` 一致：
    未登录 → 本人 → 无网关 → 已确认关系（再看动作矩阵）→ pending → revoked
    → 无关系 → 查询异常（fail-closed，与"无权"区分）。
    """
    if actor_id is None:
        return AccessDecision(None, subject_id, action, False,
                              AccessDenialReason.UNAUTHENTICATED)
    actor_id = int(actor_id)
    if subject_id is None or int(subject_id) == actor_id:
        return AccessDecision(actor_id, actor_id, action, True)
    subject_id = int(subject_id)
    if gateway is None:
        return AccessDecision(actor_id, subject_id, action, False,
                              AccessDenialReason.NOT_RELATED)

    try:
        if gateway.is_confirmed_guardian(actor_id, subject_id):
            if action.guardian_allowed:
                return AccessDecision(actor_id, subject_id, action, True)
            return AccessDecision(actor_id, subject_id, action, False,
                                  AccessDenialReason.ACTION_NOT_IN_SCOPE)
        if gateway.is_pending_relation(actor_id, subject_id):
            return AccessDecision(actor_id, subject_id, action, False,
                                  AccessDenialReason.RELATION_PENDING)
        if gateway.is_revoked_relation(actor_id, subject_id):
            return AccessDecision(actor_id, subject_id, action, False,
                                  AccessDenialReason.RELATION_REVOKED)
        return AccessDecision(actor_id, subject_id, action, False,
                              AccessDenialReason.NOT_RELATED)
    except Exception:  # noqa: BLE001 - 查不了关系就不能授权，绝不 fail-open
        return AccessDecision(actor_id, subject_id, action, False,
                              AccessDenialReason.LOOKUP_UNAVAILABLE)


class AccessGate:
    """带网关的判定器。分派入口持有一个实例，每次提交都重新判定。"""

    def __init__(self, gateway: RelationGateway = None) -> None:
        self.gateway = gateway

    def check(self, actor_id, subject_id, action: AccessAction) -> AccessDecision:
        return decide(actor_id, subject_id, action, self.gateway)

    def require(self, actor_id, subject_id, action: AccessAction) -> AccessDecision:
        """判定不通过直接抛 ``AccessDenied``（分派前的唯一出口）。"""
        decision = self.check(actor_id, subject_id, action)
        if not decision.allowed:
            raise AccessDenied(decision)
        return decision


def decision_snapshot(decision: AccessDecision) -> dict:
    """审计用快照（不含用户身份以外的任何数据）。"""
    return {**decision.to_stamp(), "decided_at": time.time()}
