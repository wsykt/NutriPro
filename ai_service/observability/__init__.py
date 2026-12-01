# -*- coding: utf-8 -*-
"""可观测层（Observability）。

定位
----
AI 原生服务的迭代依赖「可度量」：没有 trace，就无法回答
"这次改动到底让效果变好了还是变差了"、"成本花在哪了"、"为什么这次慢"。

本模块提供请求级结构化追踪，与 ``guardrails`` 配套：

::

    请求进入
      └─ trace_id 生成（main.py 中间件）
           ├─ 各阶段 add_trace_fields(...)  补充 agent/检索/模型/护栏信息
           └─ end_trace(...)                异步落库（不阻塞响应）

对外接口
--------
::

    from observability import add_trace_fields, end_trace, record_trace, trace_store

    # 在业务代码中补充字段（并发安全）
    add_trace_fields(route="C_direct_stream", provider="deepseek", cloud_tokens=812)

    # 查询与聚合
    trace_store.recent(limit=20)
    trace_store.stats(since_hours=24)

设计约束
--------
1. 写入异步且失败静默 —— 可观测性绝不能成为可用性单点；
2. 请求级字段用 ``contextvars`` 承载 —— 避免并发请求互相污染；
3. 按保留期自动清理 —— 避免 SQLite 无界增长。

两层观测的分工
--------------
- ``trace.py``  —— **单个请求的明细**：可查询、可追溯、带用户上下文（用于定位"这一单为什么错"）；
- ``metrics.py`` —— **全局聚合的指标**：Prometheus 文本格式，供抓取与告警（用于发现"整体在变差"）。

指标不由业务代码各自累加，而是统一从 trace 字段派生（``end_trace`` 内的单一收口点）。
"""

from observability import metrics
from observability.metrics import (
    render_all as render_metrics,
    reset_all as reset_metrics,
    record_feedback,
)
from observability.trace import (
    TraceStore,
    add_trace_fields,
    current_fields,
    current_trace_id,
    end_trace,
    record_trace,
    start_trace,
    trace_store,
)


def note_route(route: str) -> None:
    """记录本次请求**实际执行**的路由。

    这是降级可见性的唯一入口：调用方只需在返回前声明自己走的是哪条路径，
    ``degraded`` 标记由 ``end_trace`` 依据路由名统一派生（判断逻辑不能有两份）。

    不在请求上下文（离线评测 / 单测 / 后台线程）时是空操作。
    """
    try:
        if route:
            add_trace_fields(route=route)
    except Exception:  # pragma: no cover - 观测不得影响业务
        pass


__all__ = [
    "trace_store",
    "TraceStore",
    "start_trace",
    "end_trace",
    "add_trace_fields",
    "current_trace_id",
    "current_fields",
    "record_trace",
    "note_route",
    "metrics",
    "render_metrics",
    "reset_metrics",
    "record_feedback",
]
