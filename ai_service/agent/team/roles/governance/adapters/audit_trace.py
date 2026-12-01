# -*- coding: utf-8 -*-
"""审计与留痕：只读汇总 trace、代际任务与后台任务，输出异常清单。

复用的真实实现
--------------
- ``observability.trace.TraceStore.stats`` / ``recent``（含 token 成本口径）；
- ``services.generation_tasks.GenerationTaskStore.list_recent``；
- ``tasks.background_store.BackgroundTaskStore.list_recent``。

脱敏
----
trace 表会把 ``meta``、``error``、``retrieved_ids`` 等字段原样落库，其中可能
含用户原文或检索片段。审计产物只保留白名单标量字段，其余字段只记录**字段名
与被丢弃的条数**，不记录值。这不是"少给点"，而是审计件本身要能对外流转。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.governance.adapters import (
    blocked, data_dir_of, envelope, path_of,
)
from observability.trace import TraceStore
from services.generation_tasks import GenerationTaskStore
from tasks.background_store import BackgroundTaskStore

SAFE_TRACE_FIELDS = (
    "trace_id", "ts", "method", "path", "status", "elapsed_ms", "user_id",
    "stage", "route", "provider", "mode", "prompt_version", "retrieved_count",
    "local_tokens", "cloud_tokens", "total_tokens", "token_source",
    "guard_source", "guard_decision", "guard_blocked", "guard_issue_count",
    "guard_func_type", "guard_masked_count", "degraded", "validation_level",
)
TASK_FIELDS = ("task_id", "article_id", "task_type", "status",
               "created_at", "updated_at", "submit_time", "update_time")


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    ctx = ctx or {}
    raw_hours = inputs.get("window_hours")
    if raw_hours in (None, ""):
        return blocked(
            "audit_trace", {"window_hours": None},
            missing=["window_hours"],
            notes=["window_hours 是必填项（docs/266 §4.16），不替调用方猜时间窗。"],
        )
    try:
        hours = max(1, int(raw_hours))
        limit = max(1, min(int(inputs.get("limit") or 50), 500))
    except (TypeError, ValueError):
        return blocked(
            "audit_trace", {"window_hours": raw_hours},
            missing=["window_hours"],
            notes=["window_hours/limit 必须是整数。"],
        )

    root = data_dir_of(ctx)
    trace_db = path_of(ctx, "trace_db") or str(root / "trace.db")
    background_db = path_of(ctx, "background_db") or str(root / "background_tasks.db")
    task_db = path_of(ctx, "task_db") or str(root / "generation_tasks.db")

    store = TraceStore(db_path=trace_db)
    stats = store.stats(since_hours=hours)
    recent_raw = store.recent(limit=limit)
    recent, redaction = _redact(recent_raw)

    generation = GenerationTaskStore(db_path=task_db).list_recent(limit=limit)
    background = BackgroundTaskStore(db_path=background_db).list_recent(limit=limit)

    anomalies = _anomalies(stats, generation, background)
    output = {
        "window_hours": hours,
        "stats": stats,
        "recent": recent,
        "generation_tasks": [_slim(row) for row in generation],
        "background_tasks": [_slim(row) for row in background],
        "anomalies": anomalies,
        "redaction": redaction,
        "read_only": True,
    }
    notes = [
        "trace 仅保留白名单字段；meta/error/retrieved_ids 等含文本字段已丢弃。",
        "统计窗口与 TraceStore.stats 一致（since_hours），未二次加工 token 数。",
    ]
    status = "partial" if any(item.get("severity") == "high" for item in anomalies) else "complete"
    return envelope(
        "audit_trace", output, status=status,
        evidence_refs=[trace_db, task_db, background_db],
        missing=[item["kind"] for item in anomalies if item.get("severity") == "high"],
        notes=notes,
    )


def _redact(rows: List[Dict[str, Any]]) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    dropped: Dict[str, int] = {}
    safe_rows: List[Dict[str, Any]] = []
    for row in rows:
        safe: Dict[str, Any] = {}
        for key, value in row.items():
            if key in SAFE_TRACE_FIELDS:
                safe[key] = value
            else:
                dropped[key] = dropped.get(key, 0) + 1
        safe_rows.append(safe)
    return safe_rows, {
        "dropped_fields": dict(sorted(dropped.items())),
        "policy": "trace_text_fields_removed",
    }


def _slim(row: Dict[str, Any]) -> Dict[str, Any]:
    return {key: row.get(key) for key in TASK_FIELDS if key in row}


def _anomalies(stats: Dict[str, Any], generation: List[Dict[str, Any]],
               background: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    errors = int(stats.get("errors") or 0)
    if errors:
        items.append({"kind": "http_errors", "count": errors,
                      "severity": "high" if float(stats.get("error_rate") or 0) >= 0.05 else "medium"})
    if float(stats.get("error_rate") or 0) >= 0.05:
        items.append({"kind": "high_error_rate", "value": stats.get("error_rate"),
                      "severity": "high"})
    if int(stats.get("tokens_missing") or 0):
        items.append({"kind": "token_accounting_gap",
                      "count": int(stats.get("tokens_missing") or 0),
                      "severity": "medium"})
    if float(stats.get("guard_block_rate") or 0) >= 0.2 and int(stats.get("guard_checked") or 0):
        items.append({"kind": "high_guard_block_rate",
                      "value": stats.get("guard_block_rate"), "severity": "medium"})
    failed_generation = [row for row in generation
                         if str(row.get("status") or "").lower() in ("failed", "error")]
    if failed_generation:
        items.append({"kind": "generation_failures", "count": len(failed_generation),
                      "severity": "high"})
    failed_background = [row for row in background
                         if str(row.get("status") or "").lower() in ("failed", "error")]
    if failed_background:
        items.append({"kind": "background_failures", "count": len(failed_background),
                      "severity": "high"})
    return items
