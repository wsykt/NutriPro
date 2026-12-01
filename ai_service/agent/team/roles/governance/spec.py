# -*- coding: utf-8 -*-
"""治理与运维组（5 个角色）的 Agent 规格。

与内容组 spec 的差别
--------------------
1. 本组运行期动作**只允许 READ**：治理检查产生证据，不产生写操作。
2. 每个角色额外声明 ``kind`` 与 ``catalog_role``：
   - ``catalog_role`` 只能是 docs/264 §4 已有的 ``improvement`` / ``ops``；
   - ``kind=deterministic`` 表示这是 docs/264 第 26 行所说的"制度与财务由程序
     执行、不由 Agent 投票决定"的确定性检查，不新增逻辑角色。
3. 额外校验 ``human_gate``：发布/审批/自优化必须保留人工动作，Agent 不得执行。
4. 额外做一次**源码扫描**：适配器里出现已知写入口（``apply_override``、
   ``approve``、``kb_approval.decide`` 等）直接判定配置不合法，防止"配置写着
   人工门禁、代码却留了自动通道"。

工具路径校验口径与内容组一致：``tools[].target`` 必须是真实可 import 且可调用
的属性；类方法写成 ``模块.类.方法``，通过逐级 getattr 解析。
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent.team.contracts import AccessAction

CONFIG_DIR = Path(__file__).resolve().parent / "configs"
ADAPTER_DIR = Path(__file__).resolve().parent / "adapters"
SCHEMA_VERSION = "governance-agent/1"
ALLOWED_ON_FAILURE = ("stop", "partial", "fail", "handoff")
REQUIRED_FIELDS = (
    "schema_version", "role_id", "display_name", "department", "output_type",
    "kind", "catalog_role", "action", "budget", "on_failure", "adapter",
    "tools", "human_gate",
)
ROLE_ORDER = ("budget_ledger", "audit_trace", "release_gate", "improvement", "ops")
CATALOG_ROLES = ("improvement", "ops")
REPO_ROOT = Path(__file__).resolve().parents[5]

# 适配器源码里一旦出现这些调用，就说明"人工门禁"被代码绕过。
FORBIDDEN_CALL_TOKENS = (
    "approve_override(",
    "apply_override(",
    "rollback_override(",
    "kb_approval.decide(",
    "record_precheck(",
    "approval.approve(",
    "CandidateStore.create(",
    "apply_candidate(",
    "service.approve(",
    "service.apply(",
    "ledger.append(",
    "ledger.write_json(",
    "refresh_review_metadata.refresh(",
    "relock_rag_freeze.relock(",
    "db_backup.list_versions(",
)


class AgentSpecError(RuntimeError):
    """配置不合法。带字段名，便于直接定位是哪一份配置写错了。"""

    def __init__(self, role_id: str, problems: List[str]) -> None:
        super().__init__(f"{role_id}: " + "；".join(problems))
        self.role_id = role_id
        self.problems = problems


@dataclass(frozen=True)
class BudgetSpec:
    max_tokens: int
    max_calls: Optional[int] = None
    basis: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "max_calls": self.max_calls,
            "basis": self.basis,
        }


@dataclass(frozen=True)
class AgentSpec:
    role_id: str
    display_name: str
    department: str
    output_type: str
    kind: str
    catalog_role: str
    action: AccessAction
    budget: BudgetSpec
    on_failure: str
    handoff_to: Optional[str]
    escalate_to: Optional[str]
    adapter_module: str
    adapter_entry: str
    human_gate: Dict[str, Any] = field(default_factory=dict)
    tools: List[Dict[str, Any]] = field(default_factory=list)
    blocked_tools: List[Dict[str, Any]] = field(default_factory=list)
    external_evidence: List[Dict[str, str]] = field(default_factory=list)
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: List[str] = field(default_factory=list)
    schema_version: str = SCHEMA_VERSION
    path: Optional[str] = None

    def adapter_ref(self) -> Dict[str, str]:
        return {"module": self.adapter_module, "entry": self.adapter_entry}


def config_path(role_id: str) -> Path:
    return CONFIG_DIR / f"{role_id}.json"


def list_roles() -> List[str]:
    """按固定顺序返回本组角色（顺序即默认检查顺序）。"""
    found = {path.stem for path in CONFIG_DIR.glob("*.json")}
    ordered = [role for role in ROLE_ORDER if role in found]
    return ordered + sorted(found - set(ordered))


def load_spec(role_id: str) -> AgentSpec:
    path = config_path(role_id)
    if not path.exists():
        raise AgentSpecError(role_id, [f"配置文件不存在：{path}"])
    return _parse(role_id, json.loads(path.read_text(encoding="utf-8")), path)


def load_all() -> List[AgentSpec]:
    return [load_spec(role) for role in list_roles()]


def validate_spec(spec: AgentSpec) -> List[str]:
    """结构 + 权限 + 预算 + 工具路径 + 人工门禁的完整校验。"""
    problems: List[str] = []
    if spec.schema_version != SCHEMA_VERSION:
        problems.append(f"schema_version 应为 {SCHEMA_VERSION}，实际 {spec.schema_version}")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", spec.role_id or ""):
        problems.append("role_id 只能是小写字母、数字与下划线")
    if spec.department != "governance":
        problems.append(f"department 应为 governance，实际 {spec.department!r}")
    if spec.kind not in ("agent", "deterministic"):
        problems.append(f"kind 只能是 agent / deterministic，实际 {spec.kind!r}")
    if spec.catalog_role not in CATALOG_ROLES:
        problems.append(
            f"catalog_role 必须是 docs/264 已有角色 {CATALOG_ROLES}，实际 {spec.catalog_role!r}"
        )
    if not isinstance(spec.action, AccessAction):
        problems.append(f"action 不在权限矩阵内：{spec.action}")
    elif spec.action is not AccessAction.READ:
        problems.append(
            f"治理组运行期只允许 READ（证据检查），实际 {spec.action.value}；"
            "写操作属于人工动作，不得由 Agent 执行"
        )
    if not spec.budget.max_tokens or spec.budget.max_tokens <= 0:
        problems.append("budget.max_tokens 必须为正整数")
    if spec.budget.max_calls is not None and spec.budget.max_calls <= 0:
        problems.append("budget.max_calls 必须为正整数或 null")
    if not str(spec.budget.basis or "").strip():
        problems.append("budget.basis 不能为空：预算上限必须写明依据")
    if spec.on_failure not in ALLOWED_ON_FAILURE:
        problems.append(f"on_failure 只能是 {ALLOWED_ON_FAILURE}，实际 {spec.on_failure}")
    if spec.on_failure == "handoff" and not spec.handoff_to:
        problems.append("on_failure=handoff 时必须声明 handoff_to")
    if spec.handoff_to and spec.handoff_to == spec.role_id:
        problems.append("handoff_to 不能指向自己")

    problems.extend(_check_target(
        f"adapter.{spec.adapter_entry}",
        f"{spec.adapter_module}.{spec.adapter_entry}",
    ))
    for tool in spec.tools:
        tool_id = tool.get("tool_id") or "<unnamed>"
        target = str(tool.get("target") or "")
        access = str(tool.get("access") or "READ").upper()
        if access != "READ":
            problems.append(f"工具 {tool_id} 声明了非 READ 动作 {access}，治理组不允许")
        problems.extend(_check_target(f"工具 {tool_id}", target))
    if not spec.tools:
        problems.append("tools 不能为空：没有工具路径就无法证明复用落点真实存在")

    problems.extend(_check_human_gate(spec))
    problems.extend(_check_external_evidence(spec))
    return problems


def validate_all() -> Dict[str, Any]:
    """一次校验全部配置。返回 ``{"ok": bool, "roles": {...}, "write_scan": {...}}``。"""
    report: Dict[str, Any] = {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "roles": {},
        "write_scan": scan_adapter_sources(),
    }
    for role in list_roles():
        try:
            spec = load_spec(role)
        except AgentSpecError as exc:
            report["ok"] = False
            report["roles"][role] = {"ok": False, "problems": exc.problems}
            continue
        problems = validate_spec(spec)
        report["roles"][role] = {
            "ok": not problems,
            "problems": problems,
            "kind": spec.kind,
            "catalog_role": spec.catalog_role,
            "action": spec.action.value,
            "budget": spec.budget.as_dict(),
            "tools": [tool.get("target") for tool in spec.tools],
            "blocked_tools": [tool.get("target") for tool in spec.blocked_tools],
            "adapter": spec.adapter_ref(),
            "on_failure": spec.on_failure,
            "human_gate": spec.human_gate,
        }
        if problems:
            report["ok"] = False
    if report["write_scan"]["hits"]:
        report["ok"] = False
    return report


def scan_adapter_sources() -> Dict[str, Any]:
    """扫描适配器源码，报告是否存在被禁止的写入/审批调用。"""
    hits: List[Dict[str, str]] = []
    files: List[str] = []
    for path in sorted(ADAPTER_DIR.glob("*.py")):
        if path.name == "__init__.py":
            continue
        files.append(path.name)
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_CALL_TOKENS:
            if token in text:
                hits.append({"file": path.name, "token": token})
    return {"files": files, "hits": hits}


# ---------------------------------------------------------------- 内部

def _parse(role_id: str, raw: Dict[str, Any], path: Path) -> AgentSpec:
    missing = [name for name in REQUIRED_FIELDS if name not in raw]
    if missing:
        raise AgentSpecError(role_id, [f"缺少必填字段：{', '.join(missing)}"])
    if raw["role_id"] != role_id:
        raise AgentSpecError(role_id, [f"role_id 与文件名不一致：{raw['role_id']}"])
    try:
        action = AccessAction(str(raw["action"]))
    except ValueError:
        raise AgentSpecError(role_id, [f"action 不在权限矩阵内：{raw['action']!r}"]) from None
    budget = raw.get("budget") or {}
    adapter = raw.get("adapter") or {}
    tools = raw.get("tools") or []
    if not isinstance(tools, list):
        raise AgentSpecError(role_id, ["tools 必须是数组"])
    return AgentSpec(
        role_id=role_id,
        display_name=str(raw["display_name"]),
        department=str(raw["department"]),
        output_type=str(raw["output_type"]),
        kind=str(raw["kind"]),
        catalog_role=str(raw["catalog_role"]),
        action=action,
        budget=BudgetSpec(
            max_tokens=int(budget.get("max_tokens") or 0),
            max_calls=(int(budget["max_calls"]) if budget.get("max_calls") else None),
            basis=str(budget.get("basis") or ""),
        ),
        on_failure=str(raw["on_failure"]),
        handoff_to=raw.get("handoff_to") or None,
        escalate_to=raw.get("escalate_to") or None,
        adapter_module=str(adapter.get("module") or ""),
        adapter_entry=str(adapter.get("entry") or ""),
        human_gate=dict(raw.get("human_gate") or {}),
        tools=[dict(tool) for tool in tools],
        blocked_tools=[dict(tool) for tool in (raw.get("blocked_tools") or [])],
        external_evidence=[dict(item) for item in (raw.get("external_evidence") or [])],
        inputs=dict(raw.get("inputs") or {}),
        outputs=list(raw.get("outputs") or []),
        schema_version=str(raw["schema_version"]),
        path=str(path),
    )


def _check_target(label: str, target: str) -> List[str]:
    ok, detail = resolve_target(target)
    return [] if ok else [f"{label} {detail}"]


def resolve_target(target: str) -> Tuple[bool, str]:
    """解析 ``模块[.对象...]`` 形式的工具路径，返回 (是否可调用, 说明)。"""
    target = str(target or "").strip()
    if not target:
        return False, "未声明 target"
    parts = target.split(".")
    if len(parts) < 2:
        return False, f"target 必须是 模块.属性：{target!r}"
    last_error = ""
    for cut in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:cut])
        try:
            obj: Any = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - 配置问题转可读文本
            last_error = f"无法 import {module_name}：{exc}"
            continue
        try:
            for attr in parts[cut:]:
                obj = getattr(obj, attr)
        except AttributeError as exc:
            return False, f"指向的 {target} 不存在（{exc}）"
        if not callable(obj):
            return False, f"指向的 {target} 不可调用"
        return True, ""
    return False, last_error or f"无法解析 {target}"


def _check_human_gate(spec: AgentSpec) -> List[str]:
    gate = spec.human_gate or {}
    problems: List[str] = []
    required = gate.get("required")
    if not isinstance(required, bool):
        problems.append("human_gate.required 必须是布尔值")
    if required:
        if gate.get("agent_may_execute") is not False:
            problems.append("human_gate.agent_may_execute 必须显式为 false")
        if not gate.get("human_actions"):
            problems.append("human_gate.human_actions 不能为空：必须写明由谁做人工动作")
        if not gate.get("agent_forbidden"):
            problems.append("human_gate.agent_forbidden 不能为空：必须列出 Agent 禁止动作")
    elif not str(gate.get("reason") or "").strip():
        problems.append("human_gate.required=false 时必须写明 reason")
    return problems


def _check_external_evidence(spec: AgentSpec) -> List[str]:
    problems: List[str] = []
    for item in spec.external_evidence:
        path_text = str(item.get("path") or "").strip()
        if not path_text:
            problems.append("external_evidence 缺少 path")
            continue
        path = Path(path_text)
        if not path.is_absolute():
            path = REPO_ROOT / path_text
        if not path.exists():
            problems.append(f"external_evidence 指向的文件不存在：{path_text}")
    return problems
