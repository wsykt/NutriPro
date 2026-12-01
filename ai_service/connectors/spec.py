# -*- coding: utf-8 -*-
"""连接器规格（P0 连接器协议化的唯一事实源）。

背景
----
改造前「工具」的形态是：端点路径写在函数体里（``_safe("/api/internal/tools/
diet-recent", ...)``），JSON Schema 声明在另一处（``TOOL_SPECS``），公开参数名
（``user_id``）与线上参数名（``userId``）的映射散落在第三处。三处各写各的，
新增一个工具要改三个地方，漏一处就静默漂移（schema 说默认 7 天、代码发 30 天）。

本模块把三者合成一个 ``ConnectorSpec``：**一个连接器 = 一条声明**，
schema 与线上参数全部由声明生成，消费方只认连接器名。

访问分级
--------
``access`` 只有两档：``read``（默认，随时可调）/ ``write``（默认拒绝，
需显式开 ``CONNECTOR_WRITE_ENABLED`` 且调用方传 ``confirm=True``）——
写回类工具（AI 帮记饮食/运动）未来落地时，治理闸门先于功能存在。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class ParamSpec:
    """一个参数的声明：公开名 → 线上名 + 类型 + 必填 + 默认值。

    ``public`` 是给模型/代码看的名字（snake_case），``wire`` 是 HTTP 查询参数名
    （Java 端点的 camelCase）。映射只在声明里发生一次，不再有第二份。
    """

    public: str
    wire: str
    type: str = "integer"          # JSON Schema 类型
    required: bool = False
    default: Any = None
    description: str = ""


@dataclass(frozen=True)
class ConnectorSpec:
    """一个内部工具连接器的完整声明。"""

    name: str                      # 连接器标识（代码侧调用用），如 "diet_recent"
    tool_name: str                 # function-calling 名（模型侧），如 "get_diet_recent"
    path: str                      # Java 内部端点路径
    description: str
    params: Tuple[ParamSpec, ...] = ()
    method: str = "GET"            # 只支持 GET；写回工具落地时再扩 POST
    access: str = "read"           # read | write

    def schema(self) -> Dict[str, Any]:
        """生成 function-calling 形态的 schema（由声明推导，不再手写第二份）。"""
        properties: Dict[str, Any] = {}
        required = []
        for p in self.params:
            entry: Dict[str, Any] = {"type": p.type}
            if p.description:
                entry["description"] = p.description
            properties[p.public] = entry
            if p.required:
                required.append(p.public)
        return {
            "name": self.tool_name,
            "description": self.description,
            "parameters": {"type": "object", "properties": properties,
                           "required": required},
        }
