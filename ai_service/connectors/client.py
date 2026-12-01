# -*- coding: utf-8 -*-
"""连接器 HTTP 运行时：令牌 / trace 透传 / 超时 / 降级。

行为与改造前 ``agent/data_tools._get/_safe`` 逐字一致（有 13 项测试钉着）：
- URL = ``settings.BACKEND_BASE_URL`` + 声明路径；
- 有令牌才带 ``X-Internal-Token``；有 trace 才带 ``X-Trace-Id``；
- 超时取 ``settings.DATA_TOOLS_TIMEOUT``；
- 非 200 / 非 ok / 网络异常 / 坏 JSON → warning + None（增益语义，绝不打断主链路）；
- ``DATA_TOOLS_ENABLED=false`` → 一个请求都不发。

新增治理（写回分级）：``access=write`` 的连接器默认拒绝调用，
需 ``CONNECTOR_WRITE_ENABLED=true`` 且调用方显式传 ``confirm=True``。
"""

import logging
import time
from typing import Any, Dict, Optional

from config.settings import settings
from connectors import registry
from connectors.registry import ConnectorArgError

logger = logging.getLogger(__name__)


class ConnectorError(Exception):
    """连接器调用失败（网络/令牌/业务错误）。"""


class ConnectorConflict(ConnectorError):
    """同一 clientToken 被用于不同内容（Java 侧 409 + IDEMPOTENCY_CONTENT_CONFLICT）。

    单独成类是为了让写回确认端点把它翻译成明确的业务冲突，而不是像普通失败那样
    当成 502（docs/198）。注意"并发进行中"也是 409，但不是内容冲突，不能混用。
    """

    def __init__(self, message: str, payload: Dict[str, Any] = None):
        super().__init__(message)
        self.payload = payload or {}


class ConnectorAuthDenied(ConnectorError):
    """写端落库前授权复查拒绝（docs/214）。

    与"内容冲突"（409）和"普通失败"（降级成 None → 502）都分开：调用方必须把
    这类失败原样报给用户（未写入任何记录），不能提示"重试"。
    """

    def __init__(self, message: str, status: int = 403,
                 code: str = "WRITEBACK_NOT_AUTHORIZED", reason: str = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.reason = reason


# 写端身份校验失败的机器码（docs/214）：与幂等冲突 IDEMPOTENCY_CONTENT_CONFLICT 互斥。
WRITEBACK_AUTH_CODES = frozenset({
    "WRITEBACK_ACTOR_REQUIRED",
    "WRITEBACK_NOT_AUTHORIZED",
    "WRITEBACK_AUTH_UNAVAILABLE",
})


def _write_enabled() -> bool:
    return bool(getattr(settings, "CONNECTOR_WRITE_ENABLED", False))


def invoke(spec, wire_params: Dict[str, Any], *, timeout: int = None) -> Any:
    """按声明发一次 GET，返回 data 载荷；任何失败抛 ConnectorError。

    注意：**访问治理不在这里**。``invoke`` 是底层"把请求发出去"的入口，
    read/write 闸门只由 ``call()`` 一处裁决（双重检查会让已放行的请求
    在底层被二次拦截——2026-10-17 实测踩过）。直接调 ``invoke`` 的
    调用方须自行确认已过治理。
    """
    if not getattr(settings, "DATA_TOOLS_ENABLED", True):
        raise ConnectorError("数据工具开关已关闭（DATA_TOOLS_ENABLED=false）")

    url = getattr(settings, "BACKEND_BASE_URL", "http://127.0.0.1:8082") + spec.path
    headers: Dict[str, str] = {}
    token = getattr(settings, "INTERNAL_API_TOKEN", "") or ""
    if token:
        headers["X-Internal-Token"] = token
    try:  # trace 透传（Java 侧日志与本次 AI 请求同 ID）
        from observability import current_trace_id
        trace_id = current_trace_id()
        if trace_id:
            headers["X-Trace-Id"] = trace_id
    except Exception as e:
        logger.debug("内部工具请求头构造失败，继续无扩展头: %s", e)

    timeout = int(timeout if timeout is not None
                  else getattr(settings, "DATA_TOOLS_TIMEOUT", 8))
    try:
        import requests  # 局部导入：仅本模块需要出站 HTTP
        if spec.method == "POST":
            # 写回连接器：参数作为 JSON body 发送（不进 URL query，避免落访问日志）
            resp = requests.post(url, json=wire_params, headers=headers, timeout=timeout)
        else:
            resp = requests.get(url, params=wire_params, headers=headers, timeout=timeout)
        if resp.status_code in (400, 401, 403, 503):
            payload: Dict[str, Any] = {}
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                pass
            code = payload.get("code")
            if isinstance(code, str) and code in WRITEBACK_AUTH_CODES:
                # 身份校验失败：保持写端给出的状态码与机器码，绝不降级成普通失败
                raise ConnectorAuthDenied(
                    payload.get("error") or f"HTTP {resp.status_code}: {resp.text[:150]}",
                    status=resp.status_code, code=code, reason=payload.get("reason"))
            raise ConnectorError(f"HTTP {resp.status_code}: {resp.text[:150]}")
        if resp.status_code == 409:
            payload = {}
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                pass
            if payload.get("code") == "IDEMPOTENCY_CONTENT_CONFLICT" or payload.get("conflict") is True:
                raise ConnectorConflict(f"HTTP 409: {resp.text[:150]}", payload)
            raise ConnectorError(f"HTTP 409: {resp.text[:150]}")
        if resp.status_code != 200:
            raise ConnectorError(f"HTTP {resp.status_code}: {resp.text[:150]}")
        payload = resp.json()
        if not isinstance(payload, dict) or not payload.get("ok"):
            raise ConnectorError(f"业务错误: {str(payload)[:150]}")
        return payload.get("data")
    except ConnectorError:
        raise
    except Exception as e:
        raise ConnectorError(f"{type(e).__name__}: {str(e)[:150]}") from e


def call(name: str, *, confirm: bool = False, **kwargs) -> Optional[Any]:
    """按连接器名调用；未知/缺参/任何失败都返回 None（增益语义）。

    ``confirm`` 只对 write 连接器有意义：显式确认才会放行。
    """
    spec = registry.get(name)
    if spec is None:
        logger.warning("未知连接器: %s", name)
        return None
    try:
        wire = registry.build_wire_params(spec, kwargs)
    except ConnectorArgError as e:
        logger.warning("连接器参数错误: %s", e)
        return None
    if spec.access == "write" and not (_write_enabled() and confirm):
        logger.warning("写回连接器 %s 被治理闸门拒绝（需 CONNECTOR_WRITE_ENABLED + confirm）", name)
        return None
    try:
        return invoke(spec, wire)
    except ConnectorAuthDenied:
        # 授权复查失败必须原样上报；降级成 None 会被端点误翻成 502（docs/214）
        raise
    except ConnectorConflict:
        # 内容冲突必须让上层看见；降级成 None 会被误当成普通失败（docs/198）
        raise
    except ConnectorError as e:
        logger.warning("连接器调用失败 %s: %s", spec.path, e)
        return None


def call_tool(tool_name: str, **kwargs) -> Optional[Any]:
    """按 function-calling 名调用（模型侧入口）。"""
    spec = registry.by_tool_name(tool_name)
    if spec is None:
        logger.warning("未知数据工具: %s", tool_name)
        return None
    return call(spec.name, **kwargs)
