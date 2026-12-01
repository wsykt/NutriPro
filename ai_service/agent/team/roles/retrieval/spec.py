# -*- coding: utf-8 -*-
"""检索组的 Agent 规格（consult / research / knowledge）。

为什么要独立一份 spec 加载器
----------------------------
``agent/team/`` 根目录的公共底座本轮禁止修改，而并行推进的另外三路各自维护
自己的 ``roles/<组>/spec.py``。为了不跨组 import（那会让某一路删目录时带崩
另一路），本文件自带加载与校验，schema 与字段口径保持一致
（``schema_version`` / ``role_id`` / ``action`` / ``budget`` / ``adapter`` / ``tools``）。

校验口径（``validate_all`` 逐条检查）
------------------------------------
1. 结构：必填字段齐全、``role_id`` 与文件名一致、且必须属于 docs/264 的检索线；
2. 权限：``action`` 必须是 ``AccessAction`` 成员；**本组只允许 READ**
   （consult / research / knowledge 都是只读岗位，写到别的动作说明配置写错了）；
3. 工具：``purpose`` 必须是 docs/264 §16 给出的工具类别，``target`` 必须能
   import 且可调用（不接受文档里的示意函数名），``mode`` 必须是 ``read``；
4. 预算：``max_tokens`` 为正整数、``max_calls`` 为正整数或 null。

本模块不执行任何业务逻辑，也不在导入期 import 重量级模块（工具校验按需 import）。
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.team.contracts import AccessAction

CONFIG_DIR = Path(__file__).resolve().parent / "configs"
SCHEMA_VERSION = "retrieval-agent/1"
ROLE_ORDER = ("consult", "research", "knowledge")
ALLOWED_ON_FAILURE = ("stop", "handoff")

# docs/264 §16.2 / §16.8 / §16.9 的工具类别（目标工具 ID，需绑定真实处理器）
ALLOWED_PURPOSES = {
    "knowledge_search_for_purpose",   # consult / research
    "subject_snapshot_read",          # consult
    "source_artifact_read",           # research
    "allowlisted_literature_read",    # research
    "source_inventory_read",          # knowledge
    "candidate_quality_read",         # knowledge
    "shadow_eval_read",               # knowledge
    "release_diff_preview",           # knowledge
}

REQUIRED_FIELDS = (
    "schema_version", "role_id", "display_name", "department", "output_type",
    "action", "budget", "on_failure", "adapter", "tools",
)


class AgentSpecError(RuntimeError):
    """配置不合法。带 role_id 与问题列表，便于直接定位哪份配置写错了。"""

    def __init__(self, role_id: str, problems: List[str]) -> None:
        super().__init__(f"{role_id}: " + "；".join(problems))
        self.role_id = role_id
        self.problems = problems


@dataclass(frozen=True)
class BudgetSpec:
    max_tokens: int
    max_calls: Optional[int] = None

    def as_dict(self) -> Dict[str, Any]:
        return {"max_tokens": self.max_tokens, "max_calls": self.max_calls}


@dataclass(frozen=True)
class ToolBinding:
    tool_id: str
    purpose: str
    target: str
    mode: str = "read"

    def as_dict(self) -> Dict[str, str]:
        return {"tool_id": self.tool_id, "purpose": self.purpose,
                "target": self.target, "mode": self.mode}


@dataclass(frozen=True)
class AgentSpec:
    role_id: str
    display_name: str
    department: str
    output_type: str
    action: AccessAction
    budget: BudgetSpec
    on_failure: str
    handoff_to: Optional[str]
    adapter_module: str
    adapter_entry: str
    tools: List[ToolBinding] = field(default_factory=list)
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: List[str] = field(default_factory=list)
    schema_version: str = SCHEMA_VERSION
    path: Optional[str] = None

    def adapter_ref(self) -> Dict[str, str]:
        return {"module": self.adapter_module, "entry": self.adapter_entry}


def config_path(role_id: str) -> Path:
    return CONFIG_DIR / f"{role_id}.json"


def list_roles() -> List[str]:
    """按固定顺序返回本组角色（顺序即默认链路顺序）。"""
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
    """结构 + 权限动作 + 工具白名单 + 预算的完整校验，返回问题列表。"""
    problems: List[str] = []
    if spec.schema_version != SCHEMA_VERSION:
        problems.append(f"schema_version 应为 {SCHEMA_VERSION}，实际 {spec.schema_version}")
    if spec.role_id not in ROLE_ORDER:
        problems.append(
            f"role_id 必须属于检索线 {ROLE_ORDER}（docs/264 §16.2/§16.8/§16.9），实际 {spec.role_id}")
    if spec.action != AccessAction.READ:
        problems.append(
            f"本组是只读岗位，action 只能是 READ，实际 {spec.action.value}")
    if not spec.budget.max_tokens or spec.budget.max_tokens <= 0:
        problems.append("budget.max_tokens 必须为正整数")
    if spec.budget.max_calls is not None and spec.budget.max_calls <= 0:
        problems.append("budget.max_calls 必须为正整数或 null")
    if spec.on_failure not in ALLOWED_ON_FAILURE:
        problems.append(f"on_failure 只能是 {ALLOWED_ON_FAILURE}，实际 {spec.on_failure}")
    if spec.on_failure == "handoff" and not spec.handoff_to:
        problems.append("on_failure=handoff 时必须声明 handoff_to")
    if spec.handoff_to and spec.handoff_to == spec.role_id:
        problems.append("handoff_to 不能指向自己")

    problems.extend(_check_target(
        f"adapter.{spec.adapter_entry}", spec.adapter_module, spec.adapter_entry))
    if not spec.tools:
        problems.append("tools 不能为空：没有工具路径就无法证明复用落点真实存在")
    seen_ids: set = set()
    for tool in spec.tools:
        label = tool.tool_id or "<unnamed>"
        if not re.fullmatch(r"[a-z][a-z0-9_]*", tool.tool_id or ""):
            problems.append(f"工具 ID 只能是小写字母、数字与下划线：{tool.tool_id!r}")
        if tool.tool_id in seen_ids:
            problems.append(f"工具 ID 重复：{tool.tool_id}")
        seen_ids.add(tool.tool_id)
        if tool.purpose not in ALLOWED_PURPOSES:
            problems.append(f"工具 {label} 的 purpose 不在 docs/264 工具类别内：{tool.purpose!r}")
        if tool.mode != "read":
            problems.append(f"工具 {label} 只能是只读绑定（mode=read），实际 {tool.mode!r}")
        module_name, _, attr = str(tool.target or "").rpartition(".")
        if not module_name or not attr:
            problems.append(f"工具 {label} 的 target 必须是 模块.函数：{tool.target!r}")
            continue
        problems.extend(_check_target(f"工具 {label}", module_name, attr))
    return problems


def validate_all() -> Dict[str, Any]:
    """一次校验全部配置，返回 ``{"ok": bool, "roles": {...}}``，不抛异常。"""
    report: Dict[str, Any] = {"ok": True, "schema_version": SCHEMA_VERSION, "roles": {}}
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
            "action": spec.action.value,
            "budget": spec.budget.as_dict(),
            "tools": [tool.as_dict() for tool in spec.tools],
            "adapter": spec.adapter_ref(),
            "outputs": list(spec.outputs),
            "on_failure": spec.on_failure,
        }
        if problems:
            report["ok"] = False
    return report


# ---------------------------------------------------------------- 内部

def _parse(role_id: str, raw: Dict[str, Any], path: Path) -> AgentSpec:
    missing = [name for name in REQUIRED_FIELDS if name not in raw]
    if missing:
        raise AgentSpecError(role_id, [f"缺少必填字段：{', '.join(missing)}"])
    if raw["role_id"] != role_id:
        raise AgentSpecError(role_id, [f"role_id 与文件名不一致：{raw['role_id']}"])
    if role_id not in ROLE_ORDER:
        raise AgentSpecError(role_id, [f"role_id 不属于检索线：{role_id}"])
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
        action=action,
        budget=BudgetSpec(
            max_tokens=int(budget.get("max_tokens") or 0),
            max_calls=(int(budget["max_calls"]) if budget.get("max_calls") else None),
        ),
        on_failure=str(raw["on_failure"]),
        handoff_to=raw.get("handoff_to") or None,
        adapter_module=str(adapter.get("module") or ""),
        adapter_entry=str(adapter.get("entry") or ""),
        tools=[
            ToolBinding(
                tool_id=str(item.get("tool_id") or ""),
                purpose=str(item.get("purpose") or ""),
                target=str(item.get("target") or ""),
                mode=str(item.get("mode") or "read"),
            )
            for item in tools
        ],
        inputs=dict(raw.get("inputs") or {}),
        outputs=list(raw.get("outputs") or []),
        schema_version=str(raw["schema_version"]),
        path=str(path),
    )


def _check_target(label: str, module_name: str, attr: str) -> List[str]:
    """import 真实模块并确认属性可调用；任何失败都如实报出来。"""
    if not module_name or not attr:
        return [f"{label} 未声明模块或入口"]
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 - 配置问题要转成可读文本
        return [f"{label} 无法 import {module_name}：{exc}"]
    target = getattr(module, attr, None)
    if target is None:
        return [f"{label} 指向的 {module_name}.{attr} 不存在"]
    if not callable(target):
        return [f"{label} 指向的 {module_name}.{attr} 不可调用"]
    return []
