# -*- coding: utf-8 -*-
"""内容生产组（研究 / 写作 / 核查）的 Agent 规格。

为什么配置与代码分开
--------------------
三个 Agent 的结构必须一致，后续角色才能照抄。把"动作、预算、工具白名单、
失败策略、适配器入口"放在 JSON 里，代码只负责**加载并校验**，就不需要
每加一个角色就改一遍执行层。

校验口径（validate_all 会逐条检查）
----------------------------------
1. 配置结构一致：必填字段齐全、``schema_version`` 一致、``role_id`` 与文件名一致；
2. 工具路径真实存在：每个 ``tools[].target`` 必须能被 import 且可调用，
   **不接受文档里的示意函数名**；
3. 权限动作在矩阵内：``action`` 必须是 ``AccessAction`` 的成员；
4. 预算上限有值：``max_tokens`` 必须为正整数（没有上限的任务不允许被领取）。

本模块不执行任何业务逻辑，也不 import 重量级模块（工具校验在函数内部按需 import）。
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
SCHEMA_VERSION = "content-agent/1"
ALLOWED_ON_FAILURE = ("stop", "handoff")
REQUIRED_FIELDS = (
    "schema_version", "role_id", "display_name", "department", "output_type",
    "action", "budget", "on_failure", "adapter", "tools",
)
ROLE_ORDER = ("research", "writing", "verification")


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

    def as_dict(self) -> Dict[str, Any]:
        return {"max_tokens": self.max_tokens, "max_calls": self.max_calls}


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
    tools: List[Dict[str, str]] = field(default_factory=list)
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
    """结构 + 工具路径 + 权限动作 + 预算的完整校验。返回问题列表。"""
    problems: List[str] = []
    if spec.schema_version != SCHEMA_VERSION:
        problems.append(f"schema_version 应为 {SCHEMA_VERSION}，实际 {spec.schema_version}")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", spec.role_id or ""):
        problems.append("role_id 只能是小写字母、数字与下划线")
    if not isinstance(spec.action, AccessAction):
        problems.append(f"action 不在权限矩阵内：{spec.action}")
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

    problems.extend(_check_target(f"adapter.{spec.adapter_entry}", spec.adapter_module,
                                  spec.adapter_entry))
    for tool in spec.tools:
        tool_id = tool.get("tool_id") or "<unnamed>"
        target = str(tool.get("target") or "")
        module_name, _, attr = target.rpartition(".")
        if not module_name or not attr:
            problems.append(f"工具 {tool_id} 的 target 必须是 模块.函数：{target!r}")
            continue
        problems.extend(_check_target(f"工具 {tool_id}", module_name, attr))
    if not spec.tools:
        problems.append("tools 不能为空：没有工具路径就无法证明复用落点真实存在")
    return problems


def validate_all() -> Dict[str, Any]:
    """一次校验全部配置。返回 ``{"ok": bool, "roles": {...}}``，不抛异常。"""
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
            "tools": [tool.get("target") for tool in spec.tools],
            "adapter": spec.adapter_ref(),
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
        tools=[dict(tool) for tool in tools],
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
