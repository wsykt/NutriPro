# -*- coding: utf-8 -*-
"""多 Agent 执行底座（预算 / 权限 / 任务台账）。

本包只提供**程序执行层**的最小可验证底座，不包含任何角色人格、话术或提示词：

- ``contracts``     对外契约：错误码、动作矩阵、请求/判定值对象
- ``access_gate``   (actor, subject, action) 前置判定，口径对齐 Java SubjectAccessPolicy
- ``relation_gateway`` 关系查询生产实现（调 Java 内部端点，失败 fail-closed）
- ``budget_ledger`` 按任务 / 按日的 token 与金额账本，预扣式硬上限
- ``dispatch``      分派入口：先鉴权 → 开预算 → 落任务台账 → 执行

设计约束见 docs/264 与 docs/multi-agent-system/2026-11-15。
"""

from agent.team.contracts import (  # noqa: F401
    AccessAction,
    AccessDecision,
    AccessDenialReason,
    AccessDenied,
    BudgetExhausted,
    BudgetLimits,
    TaskRequest,
    TeamTaskOutcome,
)

__all__ = [
    "AccessAction",
    "AccessDecision",
    "AccessDenialReason",
    "AccessDenied",
    "BudgetExhausted",
    "BudgetLimits",
    "TaskRequest",
    "TeamTaskOutcome",
]
