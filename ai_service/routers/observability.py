# -*- coding: utf-8 -*-
"""可观测查询路由（/api/v1/observability/*）。

对外暴露 trace 的读取与聚合能力，供管理端与可视化面板使用：

- GET /api/v1/observability/traces        最近 N 条 trace（可按路径过滤）
- GET /api/v1/observability/traces/{id}   单条 trace 详情
- GET /api/v1/observability/stats         窗口聚合指标（请求量/错误率/拦截率/延迟分位/token 成本）
- GET /api/v1/observability/cost          成本口径（估算与真实账单分列）
- POST /api/v1/observability/cost/bill    导入真实供应商账单（唯一写入入口）

说明：trace 本身只由 main.py 中间件异步写入；本路由唯一的写操作是导入
供应商账单（人工复核后录入），不参与业务状态。
"""

from fastapi import APIRouter

from observability import trace_store
from utils.response_utils import success_response, error_response

router = APIRouter()


@router.get("/api/v1/observability/traces")
async def list_traces(limit: int = 50, path: str = ""):
    """最近 trace 列表。

    Args:
        limit: 返回条数（1~500）
        path: 可选，按请求路径模糊过滤（如 "/api/v1/chat"）
    """
    limit = max(1, min(int(limit), 500))
    return success_response(data={
        "items": trace_store.recent(limit=limit, path_like=path),
        "limit": limit,
        "path_filter": path,
    })


@router.get("/api/v1/observability/traces/{trace_id}")
async def get_trace(trace_id: str):
    """单条 trace 详情。"""
    record = trace_store.fetch(trace_id)
    if not record:
        return error_response(message="trace 不存在", code=404, detail="TRACE_NOT_FOUND")
    return success_response(data=record)


@router.get("/api/v1/observability/stats")
async def trace_stats(hours: int = 24):
    """窗口聚合指标：请求量、错误率、护栏拦截率、延迟分位、token 成本。"""
    hours = max(1, min(int(hours), 24 * 30))
    return success_response(data=trace_store.stats(since_hours=hours))


@router.get("/api/v1/observability/cost")
async def trace_cost(hours: int = 24):
    """成本口径：估算（假设单价）与真实供应商账单分列，不合并。

    ``cost.estimated.status=unknown`` 时金额为 null —— 未配置单价或漏记 token，
    不代表开销为 0。
    """
    hours = max(1, min(int(hours), 24 * 30))
    stats = trace_store.stats(since_hours=hours)
    return success_response(data={
        "window_hours": hours,
        "cost": stats.get("cost"),
        "token_sources": stats.get("token_sources"),
        "tokens_missing": stats.get("tokens_missing"),
        "tokens_accounted": stats.get("tokens_accounted"),
    })


@router.post("/api/v1/observability/cost/bill")
async def import_provider_bill(data: dict):
    """导入真实供应商账单（替换估算的唯一入口）。

    body:
        period_start: "2026-11-01"
        period_end:   "2026-11-30"
        amount:       123.45
        currency:     "CNY"（可选）
        source:       "deepseek-console"
        note:         "11 月账单导出"（可选）
    """
    from observability import cost as cost_mod

    try:
        row = cost_mod.record_provider_bill(
            period_start=str(data.get("period_start") or "").strip(),
            period_end=str(data.get("period_end") or "").strip(),
            amount=float(data.get("amount")),
            currency=str(data.get("currency") or "CNY"),
            source=str(data.get("source") or "").strip(),
            note=str(data.get("note") or ""),
            db_path=trace_store.db_path,
        )
    except (TypeError, ValueError) as e:
        return error_response(message=str(e), code=400, detail="INVALID_BILL")
    return success_response(data=row)
