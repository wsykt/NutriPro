# -*- coding: utf-8 -*-
"""部署与就绪：只读检查指标、观测库、任务库与备份/迁移事实。

复用的真实实现
--------------
- ``observability.metrics.render_all``（Prometheus 文本）；
- ``observability.trace.TraceStore.stats``；
- ``services.generation_tasks.GenerationTaskStore.list_recent``；
- ``tasks.background_store.BackgroundTaskStore.list_recent``。

为什么不用 db_backup / run_migrations
------------------------------------
- ``scripts.db_backup.list_versions`` 会 ``INSERT OR REPLACE schema_meta``，是写操作；
- ``backend-health/db/migration/run_migrations.py`` 位于带连字符的目录，无法作为
  Python 包 import。
两者都在 ``external_evidence`` 里登记为"存在但未执行"，由调用方用
``inputs.external_verified`` 显式提供核验结果；没提供就是 ``unverified``，
不会因为"文件存在"就判就绪。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, List

from agent.team.roles.governance.adapters import (
    blocked, data_dir_of, envelope, path_of,
)
from observability.metrics import render_all
from observability.trace import TraceStore
from services.generation_tasks import GenerationTaskStore
from tasks.background_store import BackgroundTaskStore

TASK_FIELDS = ("task_id", "article_id", "task_type", "status",
               "created_at", "updated_at", "submit_time", "update_time", "error_code")
EXTERNAL_CHECKS = (
    ("backup", "ai_service/scripts/db_backup.py", "list_versions 会写 schema_meta，未执行"),
    ("migration", "backend-health/db/migration/run_migrations.py",
     "目录含连字符，AI 服务无法 import，未执行"),
    ("java_health", "backend-health/src/main/java/com/health/controller/HealthController.java",
     "Java 服务未在本次检查中调用"),
    ("startup_guard", "backend-health/src/main/java/com/health/config/ProductionStartupGuard.java",
     "Java 启动自检未在本次检查中调用"),
)


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    ctx = ctx or {}
    raw_hours = inputs.get("window_hours")
    if raw_hours in (None, ""):
        return blocked(
            "ops", {"window_hours": None},
            missing=["window_hours"],
            notes=["window_hours 是必填项（docs/266 §4.16）。"],
        )
    try:
        hours = max(1, int(raw_hours))
        limit = max(1, min(int(inputs.get("limit") or 20), 100))
    except (TypeError, ValueError):
        return blocked("ops", {"window_hours": raw_hours},
                       missing=["window_hours"],
                       notes=["window_hours/limit 必须是整数。"])

    root = data_dir_of(ctx)
    checks: List[Dict[str, Any]] = []

    data_dir_ok = root.is_dir()
    checks.append({
        "name": "data_dir",
        "status": "ok" if data_dir_ok else "failed",
        "path": str(root),
    })

    metrics_output: Dict[str, Any]
    try:
        text = render_all()
        lines = text.splitlines()
        metrics_output = {
            "status": "ok",
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "lines": len(lines),
            "sample": lines[:30],
        }
    except Exception as exc:  # noqa: BLE001 - 观测缺依赖不应拖垮就绪检查
        metrics_output = {"status": "failed", "error": str(exc)}
    checks.append({"name": "metrics_render", "status": metrics_output["status"]})

    trace_db = path_of(ctx, "trace_db") or str(root / "trace.db")
    try:
        trace_stats = TraceStore(db_path=trace_db).stats(since_hours=hours)
        trace_status = "ok"
    except Exception as exc:  # noqa: BLE001
        trace_stats = {"error": str(exc)}
        trace_status = "failed"
    checks.append({"name": "trace_db", "status": trace_status, "path": trace_db})

    task_db = path_of(ctx, "task_db") or str(root / "generation_tasks.db")
    generation, generation_status = _safe_tasks(
        lambda: GenerationTaskStore(db_path=task_db).list_recent(limit=limit))
    checks.append({"name": "generation_task_db", "status": generation_status,
                   "path": task_db})

    background_db = path_of(ctx, "background_db") or str(root / "background_tasks.db")
    background, background_status = _safe_tasks(
        lambda: BackgroundTaskStore(db_path=background_db).list_recent(limit=limit))
    checks.append({"name": "background_task_db", "status": background_status,
                   "path": background_db})

    verified = inputs.get("external_verified") or {}
    external = []
    for name, path_text, reason in EXTERNAL_CHECKS:
        given = verified.get(name)
        external.append({
            "name": name,
            "path": path_text,
            "status": "ok" if given is True else ("failed" if given is False else "unverified"),
            "reason": reason,
        })
    checks.extend([{"name": item["name"], "status": item["status"]} for item in external])

    degraded = [item["name"] for item in checks
                if item["status"] in ("failed", "unverified")]
    required_failed = [item["name"] for item in checks
                       if item["status"] == "failed"]
    if required_failed:
        readiness = "not_ready"
    elif degraded:
        readiness = "degraded"
    else:
        readiness = "ready"

    output = {
        "window_hours": hours,
        "checks": checks,
        "metrics": metrics_output,
        "trace": trace_stats,
        "tasks": {
            "generation": [_slim(row) for row in generation],
            "background": [_slim(row) for row in background],
            "by_status": _by_status(generation, background),
        },
        "external_checks": external,
        "degraded": degraded,
        "readiness": readiness,
        "ready": readiness == "ready",
        "read_only": True,
    }
    notes = [
        "metrics/trace/任务库为真实只读调用；备份、迁移与 Java 健康检查未执行。",
        "external_verified 只接受调用方显式布尔值；缺省即 unverified，不当作通过。",
    ]
    return envelope(
        "ops", output,
        status="complete" if readiness != "not_ready" else "partial",
        evidence_refs=[str(root), trace_db, task_db, background_db],
        missing=degraded,
        notes=notes,
    )


def _safe_tasks(loader) -> tuple[List[Dict[str, Any]], str]:
    try:
        return list(loader() or []), "ok"
    except Exception:  # noqa: BLE001 - 单个库失败不影响其它就绪项
        return [], "failed"


def _slim(row: Dict[str, Any]) -> Dict[str, Any]:
    return {key: row.get(key) for key in TASK_FIELDS if key in row}


def _by_status(generation: List[Dict[str, Any]],
               background: List[Dict[str, Any]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for row in list(generation) + list(background):
        status = str(row.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return dict(sorted(counts.items()))
