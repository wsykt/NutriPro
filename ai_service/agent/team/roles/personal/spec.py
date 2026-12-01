# -*- coding: utf-8 -*-
"""数据与个人组（consult / context / diet_plan / exercise / intake / nutrition /
reminder / report / memory）的规格。

与 ``roles/content/spec.py`` 同构：字段、校验口径、返回结构都照抄，便于
注册表那一路把两组配置放在同一张表里校验。本文件只有两处差异，且都在注释里
写明了原因：

1. ``tools[].target`` 允许 ``module.Class.method`` 形式的点分属性——本组要复用
   ``memory.store.MemoryStore.active_for`` 这类对象方法，而内容组只用到模块函数；
2. ``ROLE_ORDER`` 是本组默认链路顺序：consult 先判要不要取数，context 装配事实，
   intake / nutrition / report / memory 按需接力。

校验不做业务判断，也不 import 重量级模型客户端；工具路径只在函数内部 import。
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
SCHEMA_VERSION = "personal-agent/1"
ALLOWED_ON_FAILURE = ("stop", "handoff")
REQUIRED_FIELDS = (
    "schema_version", "role_id", "display_name", "department", "output_type",
    "action", "budget", "on_failure", "adapter", "tools",
)
ROLE_ORDER = ("consult", "context", "diet_plan", "exercise", "intake",
              "nutrition", "reminder", "report", "memory")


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

    def tool_targets(self) -> List[str]:
        return [str(tool.get("target") or "") for tool in self.tools]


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
    # 个人数据组只读：确认写回必须走用户点击的 confirm 闸门，不能是 Agent 动作。
    if isinstance(spec.action, AccessAction) and spec.action is not AccessAction.READ:
        problems.append(f"本组只允许 READ，实际 {spec.action.value}")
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

    problems.extend(_check_target(f"adapter.{spec.adapter_entry}",
                                  f"{spec.adapter_module}.{spec.adapter_entry}"))
    for tool in spec.tools:
        tool_id = tool.get("tool_id") or "<unnamed>"
        target = str(tool.get("target") or "").strip()
        if not target or "." not in target:
            problems.append(f"工具 {tool_id} 的 target 必须是 模块.属性路径：{target!r}")
            continue
        problems.extend(_check_target(f"工具 {tool_id}", target))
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
            "tools": spec.tool_targets(),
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


def _check_target(label: str, target: str) -> List[str]:
    """import 真实模块并沿点分属性走到末端，确认末端可调用。

    与内容组不同的是支持 ``memory.store.MemoryStore.list``：从最长可 import
    前缀开始，剩余片段逐个 getattr。
    """
    parts = [part for part in str(target).split(".") if part]
    if len(parts) < 2:
        return [f"{label} 未声明模块或入口：{target!r}"]
    last_error = ""
    for cut in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:cut])
        try:
            obj: Any = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - 配置问题要转成可读文本
            last_error = f"{module_name}：{exc}"
            continue
        for attr in parts[cut:]:
            if not hasattr(obj, attr):
                return [f"{label} 指向的 {target} 不存在（缺 {attr}）"]
            obj = getattr(obj, attr)
        if not callable(obj):
            return [f"{label} 指向的 {target} 不可调用"]
        return []
    return [f"{label} 无法 import {target}：{last_error or '无可用模块前缀'}"]
