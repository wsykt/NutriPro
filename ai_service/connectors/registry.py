# -*- coding: utf-8 -*-
"""连接器注册表：注册 / 查询 / 参数装配 / schema 导出。

纪律（与 ``agent/registry.py`` 的 AgentRegistry 同构）：
1. 重名注册直接抛错（要覆盖先 unregister）——静默覆盖会让"同一个名字两种行为"；
2. 未知连接器调用返回 None + warning，不抛错（工具是增益，绝不打断主链路）；
3. 必填参数缺失返回 None + warning——旧实现会把缺失的 kwargs 直接传给函数，
   模型少给一个 user_id 就是 TypeError 往上抛（call_tool 的潜在坑）；
4. 多余的参数静默丢弃 + debug 日志——模型幻觉多给的字段不该让调用失败。
"""

import logging
from typing import Any, Callable, Dict, List, Optional

from connectors.spec import ConnectorSpec

logger = logging.getLogger(__name__)

_REGISTRY: Dict[str, ConnectorSpec] = {}


class ConnectorArgError(Exception):
    """参数装配失败（必填缺失/类型不符）。"""


def register(spec: ConnectorSpec) -> ConnectorSpec:
    """注册一个连接器；重名抛错（要替换先 unregister）。"""
    if spec.name in _REGISTRY:
        raise ValueError(f"连接器已注册：{spec.name}（要替换先 unregister）")
    if spec.access not in ("read", "write"):
        raise ValueError(f"未知访问级别：{spec.access}（只允许 read/write）")
    if not spec.path.startswith("/"):
        raise ValueError(f"连接器路径必须以 / 开头：{spec.path}")
    _REGISTRY[spec.name] = spec
    return spec


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def get(name: str) -> Optional[ConnectorSpec]:
    return _REGISTRY.get(name)


def names() -> List[str]:
    """按注册顺序返回连接器名（声明顺序即工具目录顺序）。"""
    return list(_REGISTRY.keys())


def by_tool_name(tool_name: str) -> Optional[ConnectorSpec]:
    for spec in _REGISTRY.values():
        if spec.tool_name == tool_name:
            return spec
    return None


def build_wire_params(spec: ConnectorSpec, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """把公开参数装配成 HTTP 查询参数。

    - 必填缺失 → ConnectorArgError（调用方转 warning + None）；
    - 未给的选填 → 用声明里的默认值（默认值也写在声明里，只有一份）；
    - 声明外参数 → 丢弃 + debug 日志。
    """
    known = {p.public: p for p in spec.params}
    extra = sorted(set(kwargs) - set(known))
    if extra:
        logger.debug("连接器 %s 忽略未声明参数: %s", spec.name, extra)

    wire: Dict[str, Any] = {}
    for public, p in known.items():
        if public in kwargs:
            wire[p.wire] = kwargs[public]
        elif p.required:
            raise ConnectorArgError(
                f"连接器 {spec.name} 缺少必填参数 {public}")
        elif p.default is not None:
            wire[p.wire] = p.default
    return wire


def tool_schemas(access: Optional[str] = None) -> List[Dict[str, Any]]:
    """导出 function-calling 形态的工具目录（不含实现）。

    ``access`` 可过滤分级：``"read"`` 只导读工具（``agent/data_tools`` 的
    兼容目录用这个——写连接器不提前暴露给模型，它走未来的"AI 提议→用户
    确认→写回"两段式流，而非裸工具目录）；None 导出全部。
    """
    specs = _REGISTRY.values()
    if access is not None:
        specs = [s for s in specs if s.access == access]
    return [spec.schema() for spec in specs]


def describe() -> List[Dict[str, Any]]:
    """人类可读的连接器清单（自省/文档/测试用）。"""
    return [{"name": s.name, "tool_name": s.tool_name, "path": s.path,
             "access": s.access, "method": s.method,
             "params": [p.public for p in s.params]}
            for s in _REGISTRY.values()]


# 兼容旧调用点的别名（agent/data_tools 的历史命名）
call_tool: Optional[Callable[..., Any]] = None  # 由 connectors.client 注入，避免循环导入


def set_call_tool(fn: Callable[..., Any]) -> None:
    global call_tool
    call_tool = fn
