"""AI 服务内部调用鉴权。

设计背景
--------
ai_service 在架构上定位为「内部服务」：设计意图是只由 backend-health 通过内网调用，
由后端统一承担用户身份与权限校验。但早期实现存在两个问题：

1. 监听 ``0.0.0.0``，同网段任意主机都能直连该端口；
2. 路由层没有任何鉴权，任何人可绕过 Java 后端直接调用全部 AI 能力
   （知识库写入/删除、会话读取、统计导出等）。

本模块提供一层轻量的内部令牌校验，作为纵深防御的第一道边界。

使用方式
--------
调用方在请求头中携带::

    X-Internal-Token: <AI_INTERNAL_TOKEN>

开关策略（见 ``config.settings.Settings.require_internal_token``）：

- 生产环境（``ENV_MODE=prod``）**强制开启**，且启动时校验令牌非空，
  避免出现「看起来有鉴权、实际令牌为空导致空转」的假安全；
- 开发/演示环境默认**关闭**，保证本地联调与演示流程不被阻断；
- 需要时可用 ``AI_REQUIRE_INTERNAL_TOKEN=true/false`` 显式覆盖。

配套改造：backend-health 侧需在调用 AI 服务的 RestTemplate 上统一注入该请求头。
"""

import hmac
import logging

from fastapi import Request
from fastapi.responses import JSONResponse

from config.settings import settings

logger = logging.getLogger(__name__)

# 无需鉴权的路径：健康检查（供容器探针）、Prometheus 抓取、AI 服务自带的可视化面板
# 说明：/metrics 只暴露聚合计数与耗时分布，不含任何用户数据，故允许直接抓取。
_PUBLIC_PREFIXES = (
    "/health",
    # 就绪探针与健康探针同属容器编排基础设施，且只暴露索引分类/集合加载状态，
    # 不含用户数据；不放行会让 k8s readinessProbe 一律 401。
    "/ready",
    "/metrics",
    "/dashboard",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
)


def _is_public_path(path: str) -> bool:
    """健康检查与自带面板放行；其余一律要求内部令牌。"""
    return any(path == prefix or path.startswith(prefix) for prefix in _PUBLIC_PREFIXES)


def validate_internal_auth_config() -> None:
    """启动自检：生产环境缺少内部令牌时直接失败，杜绝「假安全」。

    只做配置校验，不发起任何网络请求。
    """
    if settings.require_internal_token and not settings.INTERNAL_API_TOKEN.strip():
        raise RuntimeError(
            "ENV_MODE=prod 要求配置 AI_INTERNAL_TOKEN（内部调用令牌），当前为空。\n"
            "请在 ai_service/.env 中设置 AI_INTERNAL_TOKEN=<随机长字符串>，"
            "并在 backend-health 侧配置相同的值（见 AI_INTERNAL_TOKEN 环境变量）。"
        )
    if settings.require_internal_token:
        logger.info("[internal-auth] 内部令牌校验已启用")
    else:
        logger.info(
            "[internal-auth] 内部令牌校验未启用（ENV_MODE=%s）。"
            "生产部署请设置 ENV_MODE=prod 或 AI_REQUIRE_INTERNAL_TOKEN=true。",
            settings.ENV_MODE,
        )


async def internal_auth_middleware(request: Request, call_next):
    """校验 X-Internal-Token；未启用时直接放行。"""
    if not settings.require_internal_token:
        return await call_next(request)

    # 预检请求与放行路径不校验
    if request.method == "OPTIONS" or _is_public_path(request.url.path):
        return await call_next(request)

    provided = request.headers.get("X-Internal-Token", "")
    # 使用常量时间比较，避免通过响应时间差推断令牌内容
    if not provided or not hmac.compare_digest(provided, settings.INTERNAL_API_TOKEN):
        logger.warning(
            "[internal-auth] 拒绝未授权访问：%s %s (来源 %s)",
            request.method,
            request.url.path,
            request.client.host if request.client else "unknown",
        )
        return JSONResponse(
            status_code=401,
            content={
                "success": False,
                "code": 401,
                "message": "未授权：缺少或错误的内部调用令牌",
            },
        )

    return await call_next(request)
