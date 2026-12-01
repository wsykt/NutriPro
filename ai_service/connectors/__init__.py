# -*- coding: utf-8 -*-
"""连接器协议（P0）：内部工具端点从"硬编码函数"升级为"声明式注册表"。

对外只暴露稳定入口：
- ``call(name, **kwargs)``    按连接器名调用（代码侧）
- ``call_tool(tool_name, ...)`` 按 function-calling 名调用（模型侧）
- ``tool_schemas()``         导出模型可见的工具目录
- ``register(spec)``         注册新连接器（测试/未来扩展用）

``agent/data_tools.py`` 保留为兼容 facade（旧调用点与 13 项既有测试不动），
新代码一律走本包。
"""

from connectors import builtins as _builtins  # noqa: F401  import 即注册内置 6 个
from connectors.client import (  # noqa: F401
    ConnectorError,
    call,
    call_tool,
    invoke,
)
from connectors.registry import (  # noqa: F401
    ConnectorArgError,
    build_wire_params,
    by_tool_name,
    describe,
    get,
    names,
    register,
    tool_schemas,
    unregister,
)
from connectors.spec import ConnectorSpec, ParamSpec  # noqa: F401

# 注入 registry.call_tool 别名（避免 registry → client 循环导入）
from connectors import registry as _registry

_registry.set_call_tool(call_tool)
