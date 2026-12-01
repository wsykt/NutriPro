# -*- coding: utf-8 -*-
"""可观测层：请求级 Trace 持久化。

改造前的问题
------------
``main.py`` 里已有 ``trace_id_middleware``，但它只做两件事：生成 trace_id、
把它写进日志文本。结果是：

1. **不可查询**：想知道"上一次周报为什么慢"只能 grep 日志文本；
2. **不可聚合**：拿不到采纳率、拦截率、P95 延迟、单次成本这类指标；
3. **上下文丢失**：agent 命中、检索文档、prompt 版本、模型来源、护栏裁决
   这些关键字段没有落到任何结构化存储里。

本模块把 trace 升级为一等公民：每次请求一行记录，可查询、可聚合、可追溯。

设计要点
--------
- **非阻塞**：写入通过单线程 executor 异步完成，绝不阻塞事件循环或请求返回；
- **永不影响主流程**：所有异常都被吞掉并降级（可观测性不能成为可用性单点）；
- **请求级隔离**：当前 trace_id 用 ``contextvars`` 承载，避免并发请求串台
  （原 token 统计用全局可变对象，并发下会互相污染）；
- **可回收**：按 ``TRACE_RETENTION_DAYS`` 定期清理，避免 SQLite 无限增长。
"""

import json
import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from observability.metrics import is_degraded_route, record_from_trace

logger = logging.getLogger(__name__)

# 当前请求的 trace_id（contextvars 保证协程/线程隔离）
_current_trace_id: ContextVar[Optional[str]] = ContextVar("current_trace_id", default=None)

# 当前请求的附加字段（由各阶段补充，请求结束时统一落库）
_current_trace_fields: ContextVar[Optional[dict]] = ContextVar("current_trace_fields", default=None)

_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS traces (
    trace_id            TEXT PRIMARY KEY,
    ts                  TEXT    NOT NULL,
    method              TEXT,
    path                TEXT,
    status              INTEGER,
    elapsed_ms          INTEGER,
    user_id             INTEGER,
    stage               TEXT,
    route               TEXT,
    provider            TEXT,
    mode                TEXT,
    prompt_version      TEXT,
    retrieved_count     INTEGER,
    retrieved_ids       TEXT,
    local_tokens        INTEGER,
    cloud_tokens        INTEGER,
    total_tokens        INTEGER,
    guard_source        TEXT,
    guard_decision      TEXT,
    guard_blocked       INTEGER,
    guard_issue_count   INTEGER,
    guard_func_type     TEXT,
    guard_masked_count  INTEGER,
    degraded            INTEGER,
    validation_level    TEXT,
    error               TEXT,
    meta                TEXT,
    flywheel_backend             TEXT,
    flywheel_degraded            INTEGER,
    flywheel_considered          INTEGER,
    flywheel_fewshot_injected    INTEGER,
    flywheel_fewshot_top_score   REAL,
    flywheel_min_sim             REAL,
    flywheel_skipped_guard       INTEGER,
    ctx_budget_chars             INTEGER,
    ctx_used_chars               INTEGER,
    ctx_blocks                   INTEGER,
    ctx_dropped                  INTEGER,
    ctx_truncated                INTEGER,
    ctx_deduped                  INTEGER,
    ctx_profile_fields           INTEGER,
    ctx_profile_missing          TEXT,
    ctx_profile_derived          TEXT,
    ctx_profile_unknown          TEXT,
    ctx_history_available        INTEGER,
    ctx_history_kept             INTEGER,
    ctx_history_dropped          INTEGER,
    ctx_history_dropped_turns    INTEGER,
    ctx_history_truncated        INTEGER,
    ctx_history_chars            INTEGER,
    ctx_health_derived           TEXT,
    ctx_health_missing           TEXT,
    local_llm_degraded           INTEGER,
    vision_used                  INTEGER,
    vision_ms                    INTEGER,
    retrieval_ms                 INTEGER,
    model_ms                     INTEGER,
    validation_ms                INTEGER,
    persist_ms                   INTEGER,
    pipeline_ms                  INTEGER,
    queue_ms                     INTEGER,
    exec_ms                      INTEGER,
    token_source                 TEXT,
    profile_correction_status     TEXT,
    profile_correction_written    INTEGER,
    profile_correction_turn       TEXT,
    profile_correction_degraded   INTEGER,
    task_id                      TEXT,
    task_status                  TEXT,
    task_error_code              TEXT,
    dispatch_mode                TEXT,
    dispatch_capability          TEXT,
    dispatch_source              TEXT,
    dispatch_ms                  INTEGER,
    memory_injected              INTEGER,
    memory_extracted             INTEGER,
    memory_retired               INTEGER,
    memory_injected_ids          TEXT,
    memory_mode                  TEXT,
    memory_hot                   INTEGER,
    memory_cold_blocks           TEXT,
    memory_pending_proposed      INTEGER,
    memory_candidates_stored     INTEGER,
    router_error                 TEXT,
    kb_retrieve_error            TEXT
);
"""

# 索引**必须与建表分开执行**：它们引用了列名，而旧库可能还没有那些列。
# 正确顺序是 建表 → 补列 → 建索引；若合并在一次 executescript 里，
# 旧库上 CREATE INDEX 会因 unknown column 直接失败，连带整段脚本回滚。
_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_traces_ts       ON traces(ts DESC)",
    "CREATE INDEX IF NOT EXISTS idx_traces_path     ON traces(path)",
    "CREATE INDEX IF NOT EXISTS idx_traces_ts_guard ON traces(guard_blocked, ts DESC)",
)

_SCHEMA = _TABLE_DDL + "\n" + ";\n".join(_INDEX_DDL) + ";\n"

# 写入 traces 表的字段白名单（避免任意键写库）
_FIELDS = (
    "method", "path", "status", "elapsed_ms", "user_id", "stage", "route",
    "provider", "mode", "prompt_version", "retrieved_count", "retrieved_ids",
    "local_tokens", "cloud_tokens", "total_tokens",
    "guard_source", "guard_decision", "guard_blocked", "guard_issue_count",
    "guard_func_type", "guard_masked_count", "degraded",
    "validation_level", "error", "meta",
    # 数据飞轮一级：不在这里就会被 add_trace_fields 静默丢弃，
    # 于是"注入了几条、后端降级了没"永远查不到（有测试钉死）
    "flywheel_backend", "flywheel_degraded", "flywheel_considered",
    "flywheel_fewshot_injected", "flywheel_fewshot_top_score",
    "flywheel_min_sim", "flywheel_skipped_guard",
    "ctx_budget_chars", "ctx_used_chars", "ctx_blocks", "ctx_dropped",
    "ctx_truncated", "ctx_deduped",
    "ctx_profile_fields", "ctx_profile_missing", "ctx_profile_derived",
    "ctx_profile_unknown",
    "ctx_history_available", "ctx_history_kept", "ctx_history_dropped",
    "ctx_history_dropped_turns", "ctx_history_truncated", "ctx_history_chars",
    "ctx_health_derived", "ctx_health_missing",
    # 本地 LLM 失败退规则引擎的显式标记（provider 本就在白名单里）。
    # 为什么不复用 route 名：route 之后可能被 a_passed 分支重新 publish
    # 成 A_template_local，把"LLM 失败的兜底"覆盖成"A 路径成功"。
    # 独立字段不会被覆盖，degraded 派生时也会看它。
    "local_llm_degraded",
    # P3-P3 多模态：图片是否真的过了视觉模型、耗时多少 —— 不记就查不到
    # "这条回答到底看没看图"（图片调用的 token 成本在 token_usage 里单列记录）。
    "vision_used", "vision_ms",
    # P0 能力路由：这次"该用哪个功能"是谁决定的（规则/本地模型/回退）、
    # 选了哪个能力、判定耗时 —— 路由错了要能回答"为什么错了"。
    "dispatch_mode", "dispatch_capability", "dispatch_source", "dispatch_ms",
    # P2 长期记忆：本轮注入了多少条记忆（memory_injected）、从消息里
    # 新沉淀了多少条（memory_extracted）、用户改主意退休了多少条
    # （memory_retired）—— 记忆错了/没生效，靠这几列对账；
    # memory_injected_ids 记具体注入了哪些（排障要看"到底注入了什么"）。
    "memory_injected", "memory_extracted", "memory_retired",
    "memory_injected_ids",
    # 注入分层口径（memory_mode=full/hot_cold/fallback_full、热层条数、
    # 冷层命中块）与 P0 止损计数：自动写入关闭时 memory_extracted=0，
    # 但 memory_pending_proposed 记录"本轮抽到多少候选"，证明抽取在工作、
    # 只是没有落库。
    "memory_mode", "memory_hot", "memory_cold_blocks",
    "memory_pending_proposed", "memory_candidates_stored",
    # 主链路可观测（2026-10-16）：ModeRouter 路由失败回退旧流水线时记入，
    # 防止"双模式/能力判定静默失效、系统悄悄退化"却查不到。独立字段不被
    # 后续 route 覆盖（同 local_llm_degraded 的取舍）。
    "router_error",
    # 检索主链路异常（2026-10-17）：原实现整段 try/except: pass，
    # 检索崩溃与“库里没资料”表现完全一致（都返回空上下文），线上无法区分
    # “没资料”与“检索挂了”。保留降级行为，但异常原因必须可查。
    "kb_retrieve_error",
    # 延迟分段（2026-11-14）：只有一个 elapsed_ms 时，只能知道“这次慢”，
    # 回答不了“慢在检索、模型还是写库”。各阶段分别落列，互不覆盖。
    "retrieval_ms", "model_ms", "validation_ms", "persist_ms", "pipeline_ms",
    # 长任务（docs/215）与请求 trace 的关联：只给 task_id 时也能找到对应请求。
    "queue_ms", "exec_ms", "task_id", "task_status", "task_error_code",
    # token 来源口径：provider_reported=上游 usage 实测 / estimated=估算 /
    # mixed=同请求两种都有。没有这一列，估算与实测会被加在一起当成"真实成本"。
    "token_source",
    # 档案更正持久化（docs/228）：这轮到底写没写、写了几条、哪一轮、是否降级。
    # 不在这里会被 add_trace_fields 静默丢弃，排障时无法区分
    # "用户没陈述" 与 "陈述了但写库失败"。
    "profile_correction_status", "profile_correction_written",
    "profile_correction_turn", "profile_correction_degraded",
)

# 列类型表（供自愈式迁移使用）。必须与 _SCHEMA 保持一致 ——
# 白名单里有、建表语句里没有的字段，会因写入静默失败而永远为 NULL。
_COLUMN_TYPES = {
    "method": "TEXT", "path": "TEXT", "status": "INTEGER", "elapsed_ms": "INTEGER",
    "user_id": "INTEGER", "stage": "TEXT", "route": "TEXT", "provider": "TEXT",
    "mode": "TEXT", "prompt_version": "TEXT", "retrieved_count": "INTEGER",
    "retrieved_ids": "TEXT", "local_tokens": "INTEGER", "cloud_tokens": "INTEGER",
    "total_tokens": "INTEGER", "guard_source": "TEXT", "guard_decision": "TEXT",
    "guard_blocked": "INTEGER", "guard_issue_count": "INTEGER",
    "guard_func_type": "TEXT", "guard_masked_count": "INTEGER",
    "degraded": "INTEGER", "validation_level": "TEXT", "error": "TEXT", "meta": "TEXT",
    "flywheel_backend": "TEXT", "flywheel_degraded": "INTEGER",
    "flywheel_considered": "INTEGER", "flywheel_fewshot_injected": "INTEGER",
    "flywheel_fewshot_top_score": "REAL", "flywheel_min_sim": "REAL",
    "flywheel_skipped_guard": "INTEGER",
    "ctx_budget_chars": "INTEGER", "ctx_used_chars": "INTEGER",
    "ctx_blocks": "INTEGER", "ctx_dropped": "INTEGER",
    "ctx_truncated": "INTEGER", "ctx_deduped": "INTEGER",
    "ctx_profile_fields": "INTEGER", "ctx_profile_missing": "TEXT",
    "ctx_profile_derived": "TEXT", "ctx_profile_unknown": "TEXT",
    "ctx_history_available": "INTEGER", "ctx_history_kept": "INTEGER",
    "ctx_history_dropped": "INTEGER", "ctx_history_dropped_turns": "INTEGER",
    "ctx_history_truncated": "INTEGER", "ctx_history_chars": "INTEGER",
    "ctx_health_derived": "TEXT", "ctx_health_missing": "TEXT",
    "local_llm_degraded": "INTEGER",
    "vision_used": "INTEGER", "vision_ms": "INTEGER",
    "dispatch_mode": "TEXT", "dispatch_capability": "TEXT",
    "dispatch_source": "TEXT", "dispatch_ms": "INTEGER",
    "memory_injected": "INTEGER", "memory_extracted": "INTEGER",
    "memory_retired": "INTEGER", "memory_injected_ids": "TEXT",
    "memory_mode": "TEXT", "memory_hot": "INTEGER",
    "memory_cold_blocks": "TEXT", "memory_pending_proposed": "INTEGER",
    "memory_candidates_stored": "INTEGER",
    "router_error": "TEXT", "kb_retrieve_error": "TEXT",
    "retrieval_ms": "INTEGER", "model_ms": "INTEGER", "validation_ms": "INTEGER",
    "persist_ms": "INTEGER", "pipeline_ms": "INTEGER",
    "queue_ms": "INTEGER", "exec_ms": "INTEGER",
    "task_id": "TEXT", "task_status": "TEXT", "task_error_code": "TEXT",
    "token_source": "TEXT",
    "profile_correction_status": "TEXT",
    "profile_correction_written": "INTEGER",
    "profile_correction_turn": "TEXT",
    "profile_correction_degraded": "INTEGER",
}


class TraceStore:
    """请求级 Trace 存储（SQLite）。"""

    def __init__(self, db_path: str = "./data/trace.db", enabled: bool = True,
                 retention_days: int = 30):
        self.db_path = db_path
        self.enabled = enabled
        self.retention_days = retention_days
        self._executor: Optional[ThreadPoolExecutor] = None
        self._init_lock = threading.Lock()
        self._initialized = False
        self._write_lock = threading.Lock()
        if enabled:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trace-writer")

    # ------------------------------------------------------------------
    # 连接与建表
    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        directory = os.path.dirname(os.path.abspath(self.db_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        # 统一走 get_conn（WAL + busy_timeout），避免并发写锁（2026-10-16 收口）。
        from utils.sqlite_utils import get_conn
        conn = get_conn(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            conn = self._connect()
            try:
                conn.execute(_TABLE_DDL)
                self._ensure_columns(conn)          # 必须先补列
                for statement in _INDEX_DDL:        # 再建索引（索引引用列名）
                    conn.execute(statement)
                conn.commit()
            finally:
                conn.close()
            self._initialized = True
            self._cleanup_old()

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection) -> None:
        """自愈式列迁移：为已存在的旧库补上新增字段。

        为什么必须做：``_write`` 按字段白名单动态拼 INSERT。若库里没有该列，
        SQL 会报错，而写入异常是**静默吞掉**的（可观测性不能影响业务）——
        于是新加的字段会永远为 NULL 且无人察觉。显式迁移把这类问题前置暴露。
        """
        try:
            existing = {row[1] for row in conn.execute("PRAGMA table_info(traces)").fetchall()}
        except sqlite3.Error:
            return
        if not existing:
            return
        for column, ddl_type in _COLUMN_TYPES.items():
            if column not in existing:
                try:
                    conn.execute(f"ALTER TABLE traces ADD COLUMN {column} {ddl_type}")
                except sqlite3.Error as e:  # pragma: no cover
                    logger.debug("[trace] 补列 %s 失败（已忽略）: %s", column, e)

    def _cleanup_old(self) -> None:
        """清理超过保留期的历史记录。"""
        if self.retention_days <= 0:
            return
        cutoff = (datetime.now() - timedelta(days=self.retention_days)).isoformat()
        conn = self._connect()
        try:
            conn.execute("DELETE FROM traces WHERE ts < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def _write(self, trace_id: str, fields: Dict[str, Any]) -> None:
        """实际落库（upsert，允许同一 trace 被多次补充字段）。"""
        try:
            self._ensure_schema()
            payload = {k: v for k, v in fields.items() if k in _FIELDS}
            for key, value in list(payload.items()):
                if isinstance(value, (list, dict)):
                    payload[key] = json.dumps(value, ensure_ascii=False)
            if "guard_blocked" in payload:
                payload["guard_blocked"] = 1 if payload["guard_blocked"] else 0

            columns = ["trace_id", "ts"] + list(payload.keys())
            values = [trace_id, datetime.now().isoformat(timespec="seconds")] + list(payload.values())
            placeholders = ", ".join("?" for _ in columns)
            updates = ", ".join(f"{k}=excluded.{k}" for k in payload.keys())

            with self._write_lock:
                conn = self._connect()
                try:
                    conn.execute(
                        f"INSERT INTO traces ({', '.join(columns)}) VALUES ({placeholders}) "
                        f"ON CONFLICT(trace_id) DO UPDATE SET {updates}",
                        values,
                    )
                    conn.commit()
                finally:
                    conn.close()
        except Exception as e:  # pragma: no cover - 可观测性不得影响业务
            logger.debug("[trace] 写入失败（已忽略）: %s", e)

    def record(self, trace_id: Optional[str], **fields: Any) -> None:
        """异步记录一条 trace（不阻塞调用方）。"""
        if not self.enabled or not trace_id:
            return
        if self._executor is None:
            self._write(trace_id, fields)
            return
        try:
            self._executor.submit(self._write, trace_id, fields)
        except Exception as e:  # pragma: no cover
            logger.debug("[trace] 提交写入任务失败（已忽略）: %s", e)

    def flush(self, timeout: float = 5.0) -> None:
        """等待写入队列排空（请求结束时可选调用）。"""
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trace-writer")

    def shutdown(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=False)
            self._executor = None

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def fetch(self, trace_id: str) -> Optional[Dict[str, Any]]:
        self._ensure_schema()
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def recent(self, limit: int = 50, path_like: str = "") -> List[Dict[str, Any]]:
        self._ensure_schema()
        conn = self._connect()
        try:
            if path_like:
                rows = conn.execute(
                    "SELECT * FROM traces WHERE path LIKE ? ORDER BY ts DESC LIMIT ?",
                    (f"%{path_like}%", int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM traces ORDER BY ts DESC LIMIT ?", (int(limit),)
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def stats(self, since_hours: int = 24) -> Dict[str, Any]:
        """聚合指标：请求量、错误率、护栏拦截率、延迟分位、token 成本。"""
        self._ensure_schema()
        cutoff = (datetime.now() - timedelta(hours=since_hours)).isoformat()
        conn = self._connect()
        try:
            row = conn.execute(
                """SELECT
                     COUNT(*)                                   AS total,
                     SUM(CASE WHEN status >= 500 THEN 1 ELSE 0 END) AS errors,
                     SUM(CASE WHEN guard_blocked = 1 THEN 1 ELSE 0 END) AS guard_blocked,
                     SUM(CASE WHEN guard_decision IS NOT NULL THEN 1 ELSE 0 END) AS guarded,
                     SUM(COALESCE(cloud_tokens,0))              AS cloud_tokens,
                     SUM(COALESCE(local_tokens,0))              AS local_tokens,
                     -- 调了模型却没记 token 的次数。缺了不补 0，
                     -- 否则"成本一直很稳"可能只是"一直在漏记"。
                     -- 注意：provider 的实际取值是 deepseek/local_fallback，
                     -- 用 IN ('cloud','local') 永远匹配不到 → 恒为 0（假安全）。
                     SUM(CASE WHEN provider IS NOT NULL AND total_tokens IS NULL
                              THEN 1 ELSE 0 END)              AS tokens_missing,
                     SUM(CASE WHEN provider IS NOT NULL AND total_tokens IS NOT NULL
                              THEN 1 ELSE 0 END)              AS tokens_accounted
                   FROM traces WHERE ts >= ?""",
                (cutoff,),
            ).fetchone()

            token_sources = {
                (r["source"] or "unknown"): int(r["calls"] or 0)
                for r in conn.execute(
                    """SELECT COALESCE(token_source, 'unknown') AS source, COUNT(*) AS calls
                       FROM traces WHERE ts >= ? AND provider IS NOT NULL
                       GROUP BY source""",
                    (cutoff,),
                ).fetchall()
            }

            elapsed = [
                r[0] for r in conn.execute(
                    "SELECT elapsed_ms FROM traces WHERE ts >= ? AND elapsed_ms IS NOT NULL ORDER BY elapsed_ms",
                    (cutoff,),
                ).fetchall()
            ]

            by_route = [
                dict(r) for r in conn.execute(
                    """SELECT COALESCE(route, 'unknown') AS route, COUNT(*) AS calls
                       FROM traces WHERE ts >= ? GROUP BY route ORDER BY calls DESC LIMIT 20""",
                    (cutoff,),
                ).fetchall()
            ]

            total = row["total"] or 0
            result = {
                "window_hours": since_hours,
                "total": total,
                "errors": row["errors"] or 0,
                "error_rate": round((row["errors"] or 0) / total, 4) if total else 0.0,
                "guard_checked": row["guarded"] or 0,
                "guard_blocked": row["guard_blocked"] or 0,
                "guard_block_rate": round((row["guard_blocked"] or 0) / (row["guarded"] or 1), 4)
                if row["guarded"] else 0.0,
                "cloud_tokens": row["cloud_tokens"] or 0,
                "local_tokens": row["local_tokens"] or 0,
                # 上面两个是"有记账的那些调用的求和"，不是"全部调用"。
                # 这个数说明有多少次调用压根没记账 —— 大于 0 就说明
                # 成本口径不完整，别把 token 求和当总成本。
                "tokens_missing": row["tokens_missing"] or 0,
                # 有 provider 且确实记下了 token 的调用数 —— cost 的置信度依据
                "tokens_accounted": row["tokens_accounted"] or 0,
                "token_sources": token_sources,
                "latency_ms": {
                    "p50": _percentile(elapsed, 50),
                    "p95": _percentile(elapsed, 95),
                    "max": elapsed[-1] if elapsed else 0,
                },
                "by_route": by_route,
            }
            # 成本口径独立成块：估算必须显式标注，不能混进"真实账单"
            try:
                from observability.cost import summarize as _cost_summarize
                result["cost"] = _cost_summarize(
                    cloud_tokens=int(row["cloud_tokens"] or 0),
                    local_tokens=int(row["local_tokens"] or 0),
                    missing_calls=int(row["tokens_missing"] or 0),
                    token_calls=int(row["tokens_accounted"] or 0) + int(row["tokens_missing"] or 0),
                    token_sources=token_sources,
                    since_iso=cutoff,
                    db_path=self.db_path,
                )
            except Exception as e:  # pragma: no cover - 观测不得影响查询
                result["cost"] = {
                    "status": "unknown", "amount": None,
                    "note": f"成本汇总失败: {e}",
                }
            return result
        finally:
            conn.close()


def _percentile(sorted_values: List[int], pct: int) -> int:
    """线性插值分位数（输入需已升序）。"""
    if not sorted_values:
        return 0
    if len(sorted_values) == 1:
        return int(sorted_values[0])
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    weight = rank - low
    return int(sorted_values[low] * (1 - weight) + sorted_values[high] * weight)


# ----------------------------------------------------------------------
# 请求级便捷接口（contextvars 隔离，并发安全）
# ----------------------------------------------------------------------

def start_trace(trace_id: str) -> None:
    _current_trace_id.set(trace_id)
    _current_trace_fields.set({})


def current_trace_id() -> Optional[str]:
    return _current_trace_id.get()


def current_fields() -> Dict[str, Any]:
    """当前请求已收集的 trace 字段快照。

    供中间件在 ``end_trace``（会清空上下文）**之前**读取，
    从而把 ``route`` / ``prompt_version`` 回写到响应头 ——
    调用方与评测脚本据此知道"这次答案是哪条路径、哪版 prompt 产出的"。
    """
    return dict(_current_trace_fields.get() or {})


def add_trace_fields(**fields: Any) -> None:
    """在当前请求的 trace 上补充字段（供各阶段调用）。"""
    bucket = _current_trace_fields.get()
    if bucket is None:
        return
    for key, value in fields.items():
        if key in _FIELDS and value is not None:
            bucket[key] = value


def note_stage_ms(**stages: Any) -> None:
    """累加延迟分段（同一请求内可能多次调用同一阶段）。

    为什么是累加而不是覆盖：一次回答可能调多次模型（重试/校验/云端兜底），
    只留最后一次会把"总模型耗时"算小，进而把真正的慢点藏起来。
    """
    bucket = _current_trace_fields.get()
    if bucket is None:
        return
    for key, value in stages.items():
        if key not in _FIELDS or value is None:
            continue
        try:
            delta = max(0, int(float(value)))
        except (TypeError, ValueError):
            continue
        try:
            bucket[key] = int(bucket.get(key) or 0) + delta
        except (TypeError, ValueError):
            bucket[key] = delta


def note_llm_usage(source: str, total: int, input_tokens: int = 0,
                   output_tokens: int = 0, model: str = "",
                   measured: bool = True) -> None:
    """把一次模型调用的 token 用量记到当前请求的 trace。

    口径必须显式：``measured=True`` 表示来自上游返回的 usage（实测），
    ``False`` 表示本地估算。混合调用记为 ``mixed``，绝不把估算当实测。
    """
    bucket = _current_trace_fields.get()
    if bucket is None:
        return
    try:
        value = max(0, int(total or 0))
    except (TypeError, ValueError):
        return
    key = "local" if source == "local" else "cloud"
    bucket[f"{key}_tokens"] = int(bucket.get(f"{key}_tokens") or 0) + value
    bucket["total_tokens"] = int(bucket.get("total_tokens") or 0) + value
    current = "provider_reported" if measured else "estimated"
    previous = bucket.get("token_source")
    if previous is None:
        bucket["token_source"] = current
    elif previous != current:
        bucket["token_source"] = "mixed"


def end_trace(**fields: Any) -> None:
    """结束当前请求的 trace，合并字段并落库，同时清空上下文避免泄漏。

    这里是**指标的单一收口点**：所有业务代码只需照常 ``add_trace_fields(...)``，
    Prometheus 指标自动派生（见 ``observability/metrics.record_from_trace``）。
    集中在一处翻译，避免"指标与 trace 对不上"这类经典问题。
    """
    add_trace_fields(**fields)
    trace_id = _current_trace_id.get()
    bucket = _current_trace_fields.get() or {}

    # 降级标记由 route 派生，统一在此写入 ——
    # 这样业务代码只需照常设置 route，无需各自判断"这算不算降级"（判断逻辑必须唯一）。
    # 降级派生：既看 route 名，也看显式的 local_llm_degraded 标记。
    # 后者存在的理由：本地 LLM 失败退规则引擎时，route 之后会被
    # a_passed 分支重新 publish 成 A_template_local（看起来像成功），
    # 只有独立字段能穿过那次覆盖。
    if bucket.get("route") or bucket.get("local_llm_degraded"):
        try:
            degraded = (is_degraded_route(bucket.get("route"))
                        or bool(bucket.get("local_llm_degraded")))
            bucket["degraded"] = 1 if degraded else 0
        except Exception:  # pragma: no cover
            pass

    if trace_id:
        trace_store.record(trace_id, **bucket)

    # 指标派生（异常已内部吞掉，绝不影响请求返回）
    duration_s: Optional[float] = None
    if bucket.get("elapsed_ms") is not None:
        try:
            duration_s = float(bucket["elapsed_ms"]) / 1000.0
        except (TypeError, ValueError):
            duration_s = None
    record_from_trace(bucket, duration_s=duration_s)

    _current_trace_fields.set(None)
    _current_trace_id.set(None)


def record_trace(trace_id: Optional[str] = None, **fields: Any) -> None:
    """直接按 trace_id 落库（后台线程等无请求上下文的场景使用）。"""
    trace_store.record(trace_id or current_trace_id(), **fields)


# 单例（路径在首次 import 时读取配置；测试可自行实例化 TraceStore）
def _build_default_store() -> TraceStore:
    try:
        from config.settings import settings
        return TraceStore(
            db_path=getattr(settings, "TRACE_DB_PATH", "./data/trace.db"),
            enabled=getattr(settings, "TRACE_ENABLED", True),
            retention_days=getattr(settings, "TRACE_RETENTION_DAYS", 30),
        )
    except Exception:
        return TraceStore()


trace_store = _build_default_store()
