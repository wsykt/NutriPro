# -*- coding: utf-8 -*-
"""多 Agent 底座对外契约：错误码、动作矩阵、请求与判定值对象。

为什么单独一个模块
------------------
分派入口、预算账本、子进程 runner 三方都要引用同一批常量。放在执行逻辑里
会形成 ``dispatch → runner → dispatch`` 的循环导入；放在这里则是纯数据，
没有副作用、没有磁盘 I/O，谁都能安全 import。

口径来源（不重新发明）
----------------------
- 权限：``backend-health`` 的 ``AccessAction`` / ``AccessDenialReason`` /
  ``AccessDenialHttp.errorCode``（docs/203）。
- 预算：``tasks/budget.py`` 的按任务类型多维上限 + ``settings.LLM_DAILY_TOKEN_LIMIT``。
- 任务：``services/generation_tasks.py`` 的状态机与错误码。

本模块里的动作矩阵是 Java 枚举的**镜像**（AI 服务不能用 Java 类），
``tests/unit/test_team_access_gate.py`` 会解析 Java 源码做一致性校验，
矩阵改了一边而另一边没改时测试直接失败。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

# 判定口径版本：随 Java 策略一起演进，写进任务快照便于事后判断"当时按哪版判的"。
POLICY_VERSION = "docs-203/2026-11-14"


# ============================================================
# 错误码（对调用方的稳定承诺，不解析文案）
# ============================================================

# ---- 权限（与 backend-health ErrorCode 同名）----
ERR_UNAUTHORIZED = "UNAUTHORIZED"
ERR_SUBJECT_NOT_RELATED = "SUBJECT_NOT_RELATED"
ERR_RELATION_PENDING = "RELATION_PENDING"
ERR_RELATION_REVOKED = "RELATION_REVOKED"
ERR_DELEGATION_NOT_YET_EFFECTIVE = "DELEGATION_NOT_YET_EFFECTIVE"
ERR_DELEGATION_EXPIRED = "DELEGATION_EXPIRED"
ERR_DELEGATION_REQUIRED = "DELEGATION_REQUIRED"
ERR_ACTION_NOT_IN_SCOPE = "ACTION_NOT_IN_SCOPE"
ERR_AUTH_CHECK_UNAVAILABLE = "AUTH_CHECK_UNAVAILABLE"

# ---- 预算：耗尽即拒绝，绝不降级继续跑 ----
ERR_BUDGET_TASK_EXHAUSTED = "BUDGET_TASK_EXHAUSTED"      # 任务级 token 上限
ERR_BUDGET_DAILY_EXHAUSTED = "BUDGET_DAILY_EXHAUSTED"    # 日级 token 上限
ERR_BUDGET_COST_EXHAUSTED = "BUDGET_COST_EXHAUSTED"      # 任务级金额上限
ERR_BUDGET_CALLS_EXHAUSTED = "BUDGET_CALLS_EXHAUSTED"    # 任务级调用次数上限
ERR_BUDGET_COST_UNKNOWN = "BUDGET_COST_UNKNOWN"          # 设了金额上限但单价未配置
ERR_BUDGET_TASK_NOT_OPEN = "BUDGET_TASK_NOT_OPEN"        # 未开预算就调用
ERR_BUDGET_TASK_TYPE_CONFLICT = "BUDGET_TASK_TYPE_CONFLICT"

# ---- runner 侧的执行边界（防止伪造 job 绕过鉴权）----
ERR_ACCESS_DECISION_MISSING = "ACCESS_DECISION_MISSING"
ERR_ACCESS_STAMP_INVALID = "ACCESS_STAMP_INVALID"

# ---- 任务身份与幂等（C01/C03/C04）----
# task_id 由服务端生成，调用方拿不到"指定主键"的能力；重复提交靠
# client_token + 内容指纹识别，作用域是 (actor_id, client_token)。
ERR_IDEMPOTENCY_CONFLICT = "TASK_IDEMPOTENCY_CONFLICT"  # 同 token 换了内容
ERR_IDEMPOTENCY_BUSY = "TASK_IDEMPOTENCY_BUSY"          # 同 token 正在执行
ERR_TASK_NOT_FOUND = "TASK_NOT_FOUND"                   # 不存在或无权访问（不区分）


# ============================================================
# 权限动作
# ============================================================

class AccessAction(str, Enum):
    """对某个 subject 可执行的动作。

    ``guardian_allowed`` 是代管动作矩阵的 Python 镜像，取值必须与
    ``backend-health/.../security/AccessAction.java`` 完全一致。
    """

    READ = "READ"
    WRITE = "WRITE"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    EXPORT = "EXPORT"
    MANAGE_RELATION = "MANAGE_RELATION"

    @property
    def guardian_allowed(self) -> bool:
        return _GUARDIAN_ALLOWED[self]


# 新增动作默认不开放给代管方：必须在这里显式打开。
_GUARDIAN_ALLOWED = {
    AccessAction.READ: True,
    AccessAction.WRITE: True,
    AccessAction.UPDATE: True,
    AccessAction.DELETE: True,
    AccessAction.EXPORT: True,
    AccessAction.MANAGE_RELATION: False,
}


class AccessDenialReason(str, Enum):
    """拒绝原因（与 Java ``AccessDenialReason`` 同名同序）。"""

    NONE = "NONE"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    NOT_RELATED = "NOT_RELATED"
    RELATION_PENDING = "RELATION_PENDING"
    RELATION_REVOKED = "RELATION_REVOKED"
    # 代管窗口：已确认但未到生效时间 / 已过有效期（Java 2026-11 新增）
    RELATION_NOT_YET_EFFECTIVE = "RELATION_NOT_YET_EFFECTIVE"
    RELATION_EXPIRED = "RELATION_EXPIRED"
    ACTION_NOT_IN_SCOPE = "ACTION_NOT_IN_SCOPE"
    # 旧入口带 targetUserId 以他人身份操作：收口后一律拒绝
    LEGACY_TARGET_NOT_SUPPORTED = "LEGACY_TARGET_NOT_SUPPORTED"
    LOOKUP_UNAVAILABLE = "LOOKUP_UNAVAILABLE"

    @property
    def error_code(self) -> str:
        """与 Java ``AccessDenialHttp.errorCode`` 的映射保持一致。"""
        return _REASON_TO_CODE[self]


_REASON_TO_CODE = {
    AccessDenialReason.NONE: "",
    AccessDenialReason.UNAUTHENTICATED: ERR_UNAUTHORIZED,
    AccessDenialReason.NOT_RELATED: ERR_SUBJECT_NOT_RELATED,
    AccessDenialReason.RELATION_PENDING: ERR_RELATION_PENDING,
    AccessDenialReason.RELATION_REVOKED: ERR_RELATION_REVOKED,
    AccessDenialReason.RELATION_NOT_YET_EFFECTIVE: ERR_DELEGATION_NOT_YET_EFFECTIVE,
    AccessDenialReason.RELATION_EXPIRED: ERR_DELEGATION_EXPIRED,
    AccessDenialReason.ACTION_NOT_IN_SCOPE: ERR_ACTION_NOT_IN_SCOPE,
    AccessDenialReason.LEGACY_TARGET_NOT_SUPPORTED: ERR_DELEGATION_REQUIRED,
    AccessDenialReason.LOOKUP_UNAVAILABLE: ERR_AUTH_CHECK_UNAVAILABLE,
}

_REASON_MESSAGE = {
    AccessDenialReason.NONE: "",
    AccessDenialReason.UNAUTHENTICATED: "请先登录",
    AccessDenialReason.NOT_RELATED: "无权操作该用户的数据",
    AccessDenialReason.RELATION_PENDING: "代管关系尚未确认，暂不能操作该用户的数据",
    AccessDenialReason.RELATION_REVOKED: "代管关系已失效，请重新确认授权",
    AccessDenialReason.RELATION_NOT_YET_EFFECTIVE: "代管授权尚未生效",
    AccessDenialReason.RELATION_EXPIRED: "代管授权已过期，请重新确认",
    AccessDenialReason.ACTION_NOT_IN_SCOPE: "当前代管授权不包含该操作",
    AccessDenialReason.LEGACY_TARGET_NOT_SUPPORTED:
        "该入口不支持以他人身份操作，请改用 /api/delegation/{relationId}",
    AccessDenialReason.LOOKUP_UNAVAILABLE: "暂时无法校验授权，请稍后重试",
}


@dataclass(frozen=True)
class AccessDecision:
    """一次「actor 能否对 subject 执行 action」的判定。

    判定与执行分离：调用方先拿到结论，真正执行前再带上它。任务恢复时
    必须**重新判定**，不能复用旧结论（撤销后旧结论立即失效）。
    """

    actor_id: Optional[int]
    subject_id: Optional[int]
    action: AccessAction
    allowed: bool
    reason: AccessDenialReason = AccessDenialReason.NONE
    policy_version: str = POLICY_VERSION

    @property
    def error_code(self) -> str:
        return self.reason.error_code if not self.allowed else ""

    @property
    def message(self) -> str:
        return _REASON_MESSAGE.get(self.reason, "")

    @property
    def is_unauthenticated(self) -> bool:
        return (not self.allowed) and self.reason == AccessDenialReason.UNAUTHENTICATED

    def to_stamp(self) -> Dict[str, Any]:
        """写入 job.json 的"已鉴权"凭据，供 runner 在执行边界复查格式。"""
        return {
            "allowed": self.allowed,
            "actor_id": self.actor_id,
            "subject_id": self.subject_id,
            "action": self.action.value,
            "reason": self.reason.value,
            "policy_version": self.policy_version,
        }


class AccessDenied(RuntimeError):
    """分派前拒绝。带明确错误码，调用方按 code 分支。"""

    def __init__(self, decision: AccessDecision) -> None:
        super().__init__(decision.message or "无权执行该操作")
        self.decision = decision
        self.code = decision.error_code
        self.reason = decision.reason


# ============================================================
# 预算
# ============================================================

@dataclass(frozen=True)
class BudgetLimits:
    """任务级预算上限。任一维度耗尽即拒绝，不做降级。

    ``None`` 表示该维度不设上限（日级上限仍然生效）。
    """

    max_tokens: Optional[int] = None
    max_cents: Optional[float] = None
    max_calls: Optional[int] = None

    @classmethod
    def from_task_type(cls, task_type: str) -> "BudgetLimits":
        """复用 tasks/budget.py 的按任务类型默认值（不另起一套阈值）。"""
        from tasks.budget import budget_for

        budget = budget_for(task_type)
        return cls(max_tokens=budget.max_tokens, max_calls=budget.max_model_calls)


class BudgetExhausted(RuntimeError):
    """预算不足，**调用前**拒绝。

    ``dimension`` 说明是哪个维度（token / cost / calls / cost_unknown），
    ``used`` / ``limit`` 是本次判定时的实况，便于调用方展示与告警。
    """

    def __init__(self, code: str, dimension: str, used: Any, limit: Any,
                 task_id: str = "", detail: str = "") -> None:
        text = f"预算不足（{dimension}）：已用/将用 {used}，上限 {limit}"
        if detail:
            text = f"{text}；{detail}"
        super().__init__(text)
        self.code = code
        self.dimension = dimension
        self.used = used
        self.limit = limit
        self.task_id = task_id


# ============================================================
# 任务请求 / 结果
# ============================================================

@dataclass
class TaskRequest:
    """一次分派请求。

    ``actor_id`` / ``subject_id`` 由服务端认证注入，**不接受客户端自报**
    （Agent 角色不是权限，见 docs/264）。

    **没有 ``task_id`` 字段**：``generation_task.task_id`` 是全局主键，一旦允许
    调用方指定，任何人拿别人的 id 就能回放结果（docs/265 C01）。需要重试去重
    时用 ``client_token``——它只在 ``(actor_id, client_token)`` 作用域内生效，
    与 ``ToolWriteIdempotencyStore`` 的饮食写回幂等同一套语义：同 token 同内容
    复用、换内容冲突。没有 token 时每次提交都是一个新任务。
    """

    actor_id: Optional[int]
    subject_id: Optional[int]
    action: AccessAction
    task_type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    limits: Optional[BudgetLimits] = None
    account_group: str = "default"
    trace_id: Optional[str] = None
    client_token: Optional[str] = None
    # 服务端计算的版本戳与预算快照；不进入 content_canonical，避免改变
    # 既有幂等指纹。旧调用方不传就是空。
    versions: Dict[str, str] = field(default_factory=dict)
    budget_snapshot: Dict[str, Any] = field(default_factory=dict)

    def resolved_limits(self) -> BudgetLimits:
        return self.limits or BudgetLimits.from_task_type(self.task_type)

    def content_canonical(self) -> Dict[str, Any]:
        """幂等比较用的规范化内容（不含 trace_id / client_token 本身）。

        trace_id 是"这一次请求的链路号"，重试时必然变化；把它算进指纹会让
        每次重试都被判成"换了内容"。``task_id`` 不在这里——它是服务端生成的。
        """
        limits = self.resolved_limits()
        return {
            "subject_id": self.subject_id,
            "action": self.action.value,
            "task_type": self.task_type,
            "account_group": self.account_group,
            "payload": self.payload,
            "limits": {
                "max_tokens": limits.max_tokens,
                "max_cents": limits.max_cents,
                "max_calls": limits.max_calls,
            },
        }


@dataclass
class TeamTaskOutcome:
    """分派结果。终态要么成功，要么带明确错误码失败。"""

    task_id: str
    status: str
    attempt: int = 1
    replayed: bool = False
    recovered: bool = False
    error_code: str = ""
    error_message: str = ""
    result: Optional[Dict[str, Any]] = None

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "attempt": self.attempt,
            "replayed": self.replayed,
            "recovered": self.recovered,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "result": self.result,
        }
