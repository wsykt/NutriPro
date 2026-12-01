"""团队运行策略、角色目录与工作流状态语义。

这里把三种此前被混用的语义拆开：

1. **角色规格状态**（``RoleBinding.spec_enabled``）：来自服务端注册表
   ``agent_registry.json``。它是静态规格，回答"这个角色是否已被官方启用"，
   本身不构成运行时开关。
2. **团队运行开关**（``TeamRunPolicy``）：服务端配置，回答"此刻是否允许
   这个角色被真实执行"。默认关闭，必须由运维显式配置或由隔离测试显式注入。
3. **隔离测试授权**（``TeamRunPolicy.isolated``）：仅用于离线测试的显式
   依赖注入，不会改写任何生产配置。

除此之外，本模块还定义"角色状态 → 步骤状态 → 主任务状态"的映射表。
状态之间的关系必须保持单向、可解释：

    角色执行成功 ≠ 报告已生成 ≠ 产物可交付 ≠ 依赖满足 ≠ 可发布
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional, Tuple

# ----------------------------------------------------------------------
# 稳定错误码
# ----------------------------------------------------------------------

TEAM_DISABLED = "TEAM_DISABLED"
ROLE_NOT_ENABLED = "ROLE_NOT_ENABLED"
ROLE_UNKNOWN = "ROLE_UNKNOWN"
ADAPTER_NOT_REGISTERED = "ADAPTER_NOT_REGISTERED"
RUNNER_NOT_REGISTERED = "RUNNER_NOT_REGISTERED"
RUN_POLICY_INVALID = "RUN_POLICY_INVALID"
STEP_INVALID = "STEP_INVALID"
RESUME_UNAUTHORIZED = "RESUME_UNAUTHORIZED"
RESUME_BLOCKED = "RESUME_BLOCKED"
INPUT_VERSION_CHANGED = "INPUT_VERSION_CHANGED"
EVIDENCE_REVOKED = "EVIDENCE_REVOKED"
CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
STEP_BLOCKED = "STEP_BLOCKED"
STEP_PARTIAL_STOPPED = "STEP_PARTIAL_STOPPED"
STEP_ADAPTER_UNKNOWN = "STEP_ADAPTER_UNKNOWN"
# 产物暂存与检查点写入失败：必须是两种可区分的结局。
# 产物已暂存（spool）时重试可复用，不再产生模型调用；暂存本身失败则只能重跑。
STEP_SPOOL_WRITE_FAILED = "STEP_SPOOL_WRITE_FAILED"
STEP_SPOOL_INVALID = "STEP_SPOOL_INVALID"
CHECKPOINT_WRITE_FAILED = "CHECKPOINT_WRITE_FAILED"

SCOPE_PRODUCTION = "production"
SCOPE_ISOLATED = "isolated-test"

# 步骤状态：checkpoint 里只认 completed 可跳过
STATE_COMPLETED = STEP_COMPLETED = "completed"
STATE_COMPLETED_WITH_BLOCKERS = STEP_COMPLETED_WITH_BLOCKERS = "completed_with_blockers"
STATE_PARTIAL = STEP_PARTIAL = "partial"
# 注意：错误码 STEP_BLOCKED（"STEP_BLOCKED"）在上方；步骤状态用 STATE_BLOCKED，
# 两者同名会互相覆盖，曾导致失败结果里 error_code 被写成 "blocked"。
STATE_BLOCKED = "blocked"
STATE_WAITING = STEP_WAITING = "waiting"
STATE_SKIPPED = STEP_SKIPPED = "skipped"
STATE_FAILED = STEP_FAILED = "failed"

# on_partial: 工作流对 partial 的决定
PARTIAL_CONTINUE = "continue"        # 允许下游继续（缺口如实记录）
PARTIAL_DELIVER = "deliver_partial"  # 交付部分产物，任务终态 partial
PARTIAL_WAIT = "wait"                # 停下来等待人工/补充输入
PARTIAL_STOP = "stop"                # 视为失败，阻断下游

# on_blocked: 工作流对 blocked 的决定
BLOCKED_STOP = "stop"                    # 没有可用产物，阻断下游
BLOCKED_REPORT_WITH_BLOCKERS = "report_with_blockers"  # 报告已生成但不可发布

REGISTRY_FILENAME = "agent_registry.json"

PRODUCTION_ENV_FLAG = "NUTRIPRO_TEAM_RUN_ENABLED"
PRODUCTION_ENV_ROLES = "NUTRIPRO_TEAM_RUN_ROLES"


class PolicyError(ValueError):
    """运行策略凭据不合法（损坏或被改写）。"""


# ----------------------------------------------------------------------
# 角色目录：唯一可信的"角色 → 适配器"解析来源
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class RoleBinding:
    """服务端注册目录中的一条角色绑定。"""

    agent_id: str
    group: str
    role_id: str
    spec_enabled: bool
    adapter_module: str
    adapter_entry: str
    on_failure: str = "stop"

    @property
    def qualified(self) -> str:
        return f"{self.group}.{self.role_id}"


class RoleCatalog:
    """注册表视图。

    适配器只能从这里解析；请求体或模型自报的 ``payload.adapter`` 不参与
    解析，只用于与注册结果做一致性校验（不一致即拒绝）。
    """

    def __init__(self, bindings: Mapping[Tuple[str, str], RoleBinding]):
        self._bindings: Dict[Tuple[str, str], RoleBinding] = dict(bindings)

    @classmethod
    def from_registry(cls, path: Optional[Path] = None) -> "RoleCatalog":
        registry_path = Path(path) if path else Path(__file__).resolve().parent / REGISTRY_FILENAME
        try:
            raw = json.loads(registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PolicyError(f"无法读取角色注册表 {registry_path}: {exc}") from exc
        bindings: Dict[Tuple[str, str], RoleBinding] = {}
        for agent in raw.get("agents") or []:
            if not isinstance(agent, dict):
                continue
            group = str(agent.get("group") or "").strip()
            role_id = str(agent.get("role_id_local") or "").strip()
            if not group or not role_id:
                continue
            adapter = agent.get("adapter") or {}
            failure = agent.get("failure") or {}
            bindings[(group, role_id)] = RoleBinding(
                agent_id=str(agent.get("agent_id") or f"{group}.{role_id}"),
                group=group,
                role_id=role_id,
                spec_enabled=bool(agent.get("enabled")),
                adapter_module=str(adapter.get("module") or ""),
                adapter_entry=str(adapter.get("entry") or "run"),
                on_failure=str(failure.get("on_failure") or "stop"),
            )
        return cls(bindings)

    @classmethod
    def from_bindings(cls, bindings: Iterable[RoleBinding]) -> "RoleCatalog":
        return cls({(b.group, b.role_id): b for b in bindings})

    def get(self, group: str, role_id: str) -> Optional[RoleBinding]:
        return self._bindings.get((group, role_id))

    def for_group(self, group: str) -> Dict[str, RoleBinding]:
        return {role: binding for (g, role), binding in self._bindings.items() if g == group}

    def all(self) -> Dict[Tuple[str, str], RoleBinding]:
        return dict(self._bindings)


# ----------------------------------------------------------------------
# 工作流状态语义
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class StepPolicy:
    """一个业务步骤在失败/部分完成时的处置方式。"""

    role_id: str
    depends_on: Tuple[str, ...] = ()
    on_partial: str = PARTIAL_STOP
    on_blocked: str = BLOCKED_STOP
    produces_artifact: bool = True

    def as_payload(self) -> Dict[str, Any]:
        return {
            "role_id": self.role_id,
            "depends_on": list(self.depends_on),
            "on_partial": self.on_partial,
            "on_blocked": self.on_blocked,
            "produces_artifact": self.produces_artifact,
        }


def _steps(*policies: StepPolicy) -> Dict[str, StepPolicy]:
    return {p.role_id: p for p in policies}


# 工作流是服务端定义，不读取请求体。组内单步任务同样落在这张表里，
# 这样"某角色被 blocked 时算不算交付"不取决于调用方心情。
WORKFLOWS: Dict[str, Dict[str, Any]] = {
    "content_chain_v1": {
        "group": "content",
        "steps": _steps(
            StepPolicy("research", on_partial=PARTIAL_STOP, on_blocked=BLOCKED_STOP),
            StepPolicy(
                "writing", depends_on=("research",),
                on_partial=PARTIAL_STOP, on_blocked=BLOCKED_STOP,
            ),
            StepPolicy(
                "verification", depends_on=("writing",),
                on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_REPORT_WITH_BLOCKERS,
            ),
        ),
    },
    "personal_flow_v1": {
        "group": "personal",
        "steps": _steps(
            StepPolicy("context", on_partial=PARTIAL_CONTINUE, on_blocked=BLOCKED_STOP),
            StepPolicy("consult", on_partial=PARTIAL_CONTINUE, on_blocked=BLOCKED_STOP),
            StepPolicy("diet_plan", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("exercise", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("intake", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("nutrition", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("reminder", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("report", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("memory", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
        ),
    },
    "governance_checks_v1": {
        "group": "governance",
        "steps": _steps(
            StepPolicy("budget_ledger", on_partial=PARTIAL_DELIVER,
                       on_blocked=BLOCKED_REPORT_WITH_BLOCKERS),
            StepPolicy("audit_trace", on_partial=PARTIAL_DELIVER,
                       on_blocked=BLOCKED_REPORT_WITH_BLOCKERS),
            StepPolicy("improvement", on_partial=PARTIAL_DELIVER,
                       on_blocked=BLOCKED_REPORT_WITH_BLOCKERS),
            StepPolicy("ops", on_partial=PARTIAL_DELIVER,
                       on_blocked=BLOCKED_REPORT_WITH_BLOCKERS),
            StepPolicy("release_gate", on_partial=PARTIAL_DELIVER,
                       on_blocked=BLOCKED_REPORT_WITH_BLOCKERS),
        ),
    },
    "retrieval_lookup_v1": {
        "group": "retrieval",
        "steps": _steps(
            StepPolicy("consult", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("research", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
            StepPolicy("knowledge", on_partial=PARTIAL_DELIVER, on_blocked=BLOCKED_STOP),
        ),
    },
    "base_simulated_v1": {"group": "base", "steps": {}},
}

WORKFLOW_BY_GROUP: Dict[str, str] = {
    spec["group"]: workflow_id for workflow_id, spec in WORKFLOWS.items()
}


def workflow_for_group(group: str) -> Optional[str]:
    return WORKFLOW_BY_GROUP.get(group)


def step_policy(group: str, role_id: str) -> StepPolicy:
    """未登记的角色一律按最保守策略处理（partial/blocked 都停）。"""

    workflow_id = workflow_for_group(group)
    if not workflow_id:
        return StepPolicy(role_id)
    return WORKFLOWS[workflow_id]["steps"].get(role_id) or StepPolicy(role_id)


def workflow_payload(group: str, step_ids: Iterable[str]) -> Dict[str, Any]:
    """把服务端工作流定义展开成 job 里的权威副本。"""

    workflow_id = workflow_for_group(group) or ""
    steps: Dict[str, Any] = {}
    for step_id in step_ids:
        policy = step_policy(group, step_id)
        entry = policy.as_payload()
        entry["step_id"] = step_id
        steps[step_id] = entry
    return {"workflow_id": workflow_id, "group": group, "steps": steps}


# ----------------------------------------------------------------------
# 运行策略
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    code: str = ""
    message: str = ""


def _digest(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class TeamRunPolicy:
    enabled: bool = False
    allowed_roles: FrozenSet[str] = field(default_factory=frozenset)
    scope: str = SCOPE_PRODUCTION
    source: str = "default"

    # -- 构造 ---------------------------------------------------------

    @classmethod
    def disabled(cls) -> "TeamRunPolicy":
        return cls(enabled=False, allowed_roles=frozenset(), source="default-closed")

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "TeamRunPolicy":
        env = os.environ if environ is None else environ
        flag = str(env.get(PRODUCTION_ENV_FLAG, "")).strip().lower()
        enabled = flag in ("1", "true", "yes", "on")
        roles = frozenset(
            part.strip() for part in str(env.get(PRODUCTION_ENV_ROLES, "")).split(",")
            if part.strip()
        )
        if not enabled:
            return cls.disabled()
        return cls(enabled=True, allowed_roles=roles, scope=SCOPE_PRODUCTION,
                   source=f"env:{PRODUCTION_ENV_FLAG}")

    @classmethod
    def isolated(cls, roles: Iterable[str]) -> "TeamRunPolicy":
        """隔离测试授权：只能显式注入，不读写生产配置。"""

        return cls(
            enabled=True,
            allowed_roles=_normalize_roles(roles),
            scope=SCOPE_ISOLATED,
            source="explicit-dependency-injection",
        )

    # -- 判定 ---------------------------------------------------------

    def check_team(self) -> PolicyDecision:
        if not self.enabled:
            return PolicyDecision(False, TEAM_DISABLED, "团队运行开关未开启")
        return PolicyDecision(True)

    def check_role(self, binding: Optional[RoleBinding]) -> PolicyDecision:
        team = self.check_team()
        if not team.allowed:
            return team
        if binding is None:
            return PolicyDecision(False, ROLE_UNKNOWN, "角色不在服务端注册目录中")
        if binding.qualified not in self.allowed_roles:
            return PolicyDecision(
                False, ROLE_NOT_ENABLED,
                f"角色 {binding.qualified} 未被运行策略放行",
            )
        if self.scope != SCOPE_ISOLATED and not binding.spec_enabled:
            return PolicyDecision(
                False, ROLE_NOT_ENABLED,
                f"角色 {binding.qualified} 在注册表中未启用",
            )
        return PolicyDecision(True)

    # -- 凭据 ---------------------------------------------------------

    def stamp(self) -> Dict[str, Any]:
        body = {
            "enabled": self.enabled,
            "scope": self.scope,
            "roles": sorted(self.allowed_roles),
            "source": self.source,
        }
        body["policy_id"] = _digest(body)
        return body

    @classmethod
    def from_stamp(cls, data: Optional[Mapping[str, Any]]) -> Optional["TeamRunPolicy"]:
        if not data:
            return None
        if not isinstance(data, Mapping):
            raise PolicyError("run_policy 凭据格式不合法")
        body = {
            "enabled": bool(data.get("enabled")),
            "scope": str(data.get("scope") or SCOPE_PRODUCTION),
            "roles": sorted(str(r) for r in (data.get("roles") or [])),
            "source": str(data.get("source") or ""),
        }
        if data.get("policy_id") != _digest(body):
            raise PolicyError("run_policy 凭据校验失败")
        return cls(
            enabled=body["enabled"],
            allowed_roles=frozenset(body["roles"]),
            scope=body["scope"],
            source=body["source"],
        )


def _normalize_roles(roles: Iterable[str]) -> FrozenSet[str]:
    normalized = set()
    for role in roles:
        text = str(role).strip()
        if not text:
            continue
        normalized.add(text.replace(":", ".").replace("/", "."))
    return frozenset(normalized)


def steps_digest(steps: Iterable[Mapping[str, Any]]) -> str:
    """输入版本指纹：恢复时用它判断"输入是否还是同一份"。"""

    material = []
    for step in steps or []:
        step = step or {}
        material.append({
            "step_id": str(step.get("step_id") or ""),
            "role_id": str(step.get("role_id") or ""),
            "inputs": step.get("inputs") or {},
        })
    return _digest({"steps": material})


def resolve_runner_group(runner_cmd: Optional[Iterable[Any]]) -> str:
    """从服务端配置的 runner 命令推断组；无法识别时返回空串（失败关闭）。"""

    import re

    cmd_parts = runner_cmd if isinstance(runner_cmd, (list, tuple)) else []
    cmd = " ".join(str(part) for part in cmd_parts)
    match = re.search(r"agent\.team\.roles\.([a-z0-9_]+)\.runner", cmd)
    if match:
        return match.group(1)
    if not cmd or "tasks.team_runner" in cmd:
        return "base"
    return ""
