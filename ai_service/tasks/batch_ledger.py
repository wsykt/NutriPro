# -*- coding: utf-8 -*-
"""连续候选任务的测评台账（WP-03）。

为什么单独做一层台账
--------------------
docs/177 P3 要的不是"再跑一次"，而是**连续 10 个任务的逐条证据**：

- 每个任务成功/失败、耗时、成本都要能单独查；
- 中断后重跑不能把已完成的任务再跑一遍（否则既重复生成又重复计费）；
- 失败任务和中间产物必须保留，否则无法归因；
- 成本缺失时只能记 ``unknown``，**不能记 0** —— 0 会被当成"免费"。

这些要求与 `tasks/store.py` 的任务卡不是一回事：任务卡是**会话态**的用户任务，
本台账是**测评批次**的执行记录，只服务于离线/半离线批量测评，不参与线上对话。

幂等口径
--------
每个任务有稳定的 ``task_key`` = 输入指纹（批次 + 序号 + 主题/人群/文章ID/执行器）。
- 同一批次、同一 ``seq`` 但 ``task_key`` 变了 → 直接报错，不能拿旧结果冒充新输入；
- 已完成（success）的任务在 resume 时直接复用，**不再调用执行器**；
- 进程在 running 状态被杀 → 下次启动先标记为 ``interrupted``，再按策略决定是否重跑。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from utils.sqlite_utils import get_conn, init_db

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"

COST_KNOWN = "known"
COST_UNKNOWN = "unknown"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def task_key(batch_id: str, seq: int, task: Dict[str, Any], runner: str) -> str:
    """输入指纹。只包含影响生成结果的字段，避免 dict 顺序造成假漂移。"""
    material = {
        "batch": batch_id,
        "seq": seq,
        "runner": runner,
        "topic": task.get("topic"),
        "persona": task.get("persona"),
        "article_id": task.get("article_id"),
        "keywords": task.get("keywords") or [],
    }
    raw = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cost_from_tokens(tokens: Optional[Dict[str, Any]],
                     price_per_token: Optional[float]) -> Dict[str, Any]:
    """把 token 用量折算成成本记录。

    规则（对应 WP-03 验收口径"缺失成本记 unknown，不得记 0"）：
    - 没有 token 明细 → unknown；
    - 没有配置单价 → unknown（**不能**用 0 表示"不知道"）；
    - token 总数为 0 且确实返回了 0 → known，金额 0（这是"有证据的零"）；
    - 其余按 total × 单价计算。
    """
    if not tokens:
        return {"status": COST_UNKNOWN, "amount": None,
                "note": "上游未返回 token 用量"}
    total = tokens.get("total")
    if total is None:
        total = _sum_known(tokens.get("local"), tokens.get("cloud"))
    if total is None:
        return {"status": COST_UNKNOWN, "amount": None,
                "note": "上游 token 用量缺 total 且无法由 local/cloud 求和"}
    try:
        total = int(total)
    except (TypeError, ValueError):
        return {"status": COST_UNKNOWN, "amount": None,
                "note": f"token total 不是整数：{total!r}"}
    if price_per_token is None:
        return {"status": COST_UNKNOWN, "amount": None,
                "note": "未配置单价，不臆造金额"}
    amount = round(total * float(price_per_token), 6)
    return {"status": COST_KNOWN, "amount": amount,
            "note": f"{total} tokens × {price_per_token}/token"}


def _sum_known(*values) -> Optional[int]:
    parts = [v for v in values if isinstance(v, (int, float))]
    if not parts:
        return None
    return int(sum(parts))


class BatchLedger:
    """一个测评批次的任务台账（SQLite，WAL）。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.ensure_table()

    def ensure_table(self) -> None:
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS candidate_batch_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    task_key TEXT NOT NULL,
                    topic TEXT,
                    persona TEXT,
                    task_json TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    started_at TEXT,
                    finished_at TEXT,
                    duration_ms INTEGER,
                    tokens_json TEXT,
                    cost_status TEXT,
                    cost_amount REAL,
                    cost_note TEXT,
                    quality_pass INTEGER,
                    quality_json TEXT,
                    failure_class TEXT,
                    error TEXT,
                    artifact_dir TEXT,
                    checkpoint_id TEXT,
                    result_sha256 TEXT,
                    resumed INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(batch_id, seq)
                )
            """],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_cbt_batch ON candidate_batch_tasks(batch_id)",
                "CREATE INDEX IF NOT EXISTS idx_cbt_status ON candidate_batch_tasks(batch_id, status)",
            ],
        )

    # ------------------------------------------------------------------
    # 批次与任务登记
    # ------------------------------------------------------------------
    def prepare(self, batch_id: str, tasks: List[Dict[str, Any]], runner: str) -> None:
        """登记任务。已存在的 seq 必须输入指纹一致，否则拒绝。"""
        if not tasks:
            raise ValueError("tasks 不能为空")
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            for index, task in enumerate(tasks, start=1):
                seq = int(task.get("seq") or index)
                key = task_key(batch_id, seq, task, runner)
                cur.execute(
                    "SELECT task_key, status FROM candidate_batch_tasks "
                    "WHERE batch_id = ? AND seq = ?", (batch_id, seq))
                existing = cur.fetchone()
                if existing:
                    if existing[0] != key:
                        raise ValueError(
                            f"批次 {batch_id} 第 {seq} 个任务的输入已变化（task_key 不一致）；"
                            "请换新 batch_id，不能沿用旧结果")
                    continue
                cur.execute(
                    """INSERT INTO candidate_batch_tasks
                       (batch_id, seq, task_key, topic, persona, task_json, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (batch_id, seq, key, task.get("topic"), task.get("persona"),
                     json.dumps(task, ensure_ascii=False), STATUS_PENDING))
            conn.commit()
        finally:
            conn.close()

    def recover_running(self, batch_id: str) -> int:
        """把上次进程遗留的 running 标记为 interrupted。返回条数。"""
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "UPDATE candidate_batch_tasks SET status = ?, finished_at = ?, "
                "failure_class = COALESCE(failure_class, 'interrupted'), "
                "error = COALESCE(error, '进程中断，未记录完成状态') "
                "WHERE batch_id = ? AND status = ?",
                (STATUS_INTERRUPTED, now_iso(), batch_id, STATUS_RUNNING))
            conn.commit()
            return cur.rowcount or 0
        finally:
            conn.close()

    def mark_resumed(self, batch_id: str, seq: int) -> None:
        """resume 时复用已完成任务：只打标记，不重新执行、不产生新费用。"""
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "UPDATE candidate_batch_tasks SET resumed = 1 "
                "WHERE batch_id = ? AND seq = ? AND status = ?",
                (batch_id, seq, STATUS_SUCCESS))
            conn.commit()
        finally:
            conn.close()

    def mark_running(self, batch_id: str, seq: int) -> None:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "UPDATE candidate_batch_tasks SET status = ?, attempts = attempts + 1, "
                "started_at = ?, finished_at = NULL WHERE batch_id = ? AND seq = ?",
                (STATUS_RUNNING, now_iso(), batch_id, seq))
            conn.commit()
        finally:
            conn.close()

    def mark_success(self, batch_id: str, seq: int, *, duration_ms: int,
                     tokens: Optional[Dict[str, Any]], cost: Dict[str, Any],
                     quality_pass: Optional[bool], quality: Optional[Dict[str, Any]],
                     artifact_dir: str, checkpoint_id: Optional[str],
                     result_sha256: str, resumed: bool = False) -> None:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """UPDATE candidate_batch_tasks SET
                     status = ?, finished_at = ?, duration_ms = ?, tokens_json = ?,
                     cost_status = ?, cost_amount = ?, cost_note = ?,
                     quality_pass = ?, quality_json = ?, failure_class = NULL,
                     error = NULL, artifact_dir = ?, checkpoint_id = ?,
                     result_sha256 = ?, resumed = ?
                   WHERE batch_id = ? AND seq = ?""",
                (STATUS_SUCCESS, now_iso(), int(duration_ms),
                 json.dumps(tokens, ensure_ascii=False) if tokens else None,
                 cost.get("status"), cost.get("amount"), cost.get("note"),
                 None if quality_pass is None else (1 if quality_pass else 0),
                 json.dumps(quality or {}, ensure_ascii=False),
                 artifact_dir, checkpoint_id, result_sha256,
                 1 if resumed else 0, batch_id, seq))
            conn.commit()
        finally:
            conn.close()

    def mark_failed(self, batch_id: str, seq: int, *, duration_ms: int,
                    failure_class: str, error: str,
                    tokens: Optional[Dict[str, Any]], cost: Dict[str, Any],
                    artifact_dir: Optional[str], checkpoint_id: Optional[str]) -> None:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """UPDATE candidate_batch_tasks SET
                     status = ?, finished_at = ?, duration_ms = ?, tokens_json = ?,
                     cost_status = ?, cost_amount = ?, cost_note = ?,
                     failure_class = ?, error = ?, artifact_dir = ?,
                     checkpoint_id = ?
                   WHERE batch_id = ? AND seq = ?""",
                (STATUS_FAILED, now_iso(), int(duration_ms),
                 json.dumps(tokens, ensure_ascii=False) if tokens else None,
                 cost.get("status"), cost.get("amount"), cost.get("note"),
                 failure_class, (error or "")[:4000], artifact_dir,
                 checkpoint_id, batch_id, seq))
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 读取与汇总
    # ------------------------------------------------------------------
    def list_tasks(self, batch_id: str) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT seq, task_key, topic, persona, task_json, status, attempts, "
                "started_at, finished_at, duration_ms, tokens_json, cost_status, "
                "cost_amount, cost_note, quality_pass, quality_json, failure_class, "
                "error, artifact_dir, checkpoint_id, result_sha256, resumed "
                "FROM candidate_batch_tasks WHERE batch_id = ? ORDER BY seq",
                (batch_id,))
            rows = cur.fetchall()
        finally:
            conn.close()
        keys = ["seq", "task_key", "topic", "persona", "task_json", "status",
                "attempts", "started_at", "finished_at", "duration_ms",
                "tokens_json", "cost_status", "cost_amount", "cost_note",
                "quality_pass", "quality_json", "failure_class", "error",
                "artifact_dir", "checkpoint_id", "result_sha256", "resumed"]
        out = []
        for row in rows:
            item = dict(zip(keys, row))
            for field in ("task_json", "tokens_json", "quality_json"):
                if item.get(field):
                    try:
                        item[field] = json.loads(item[field])
                    except Exception:
                        item[field] = None
            out.append(item)
        return out

    def summary(self, batch_id: str) -> Dict[str, Any]:
        tasks = self.list_tasks(batch_id)
        executed = [t for t in tasks if t["status"] in (STATUS_SUCCESS, STATUS_FAILED)]
        successes = [t for t in tasks if t["status"] == STATUS_SUCCESS]
        failures = [t for t in tasks if t["status"] == STATUS_FAILED]
        interrupted = [t for t in tasks if t["status"] == STATUS_INTERRUPTED]
        pending = [t for t in tasks if t["status"] == STATUS_PENDING]

        durations = [int(t["duration_ms"]) for t in executed if t["duration_ms"] is not None]
        known_costs = [float(t["cost_amount"]) for t in tasks
                       if t["cost_status"] == COST_KNOWN and t["cost_amount"] is not None]
        unknown_costs = [t["seq"] for t in tasks if t["cost_status"] == COST_UNKNOWN]
        no_cost_record = [t["seq"] for t in tasks
                          if t["status"] in (STATUS_SUCCESS, STATUS_FAILED)
                          and not t["cost_status"]]

        failure_classes: Dict[str, int] = {}
        for task in failures:
            key = task.get("failure_class") or "unclassified"
            failure_classes[key] = failure_classes.get(key, 0) + 1

        rework = sum(max(0, int(t["attempts"]) - 1) for t in tasks)
        quality_checked = [t for t in successes if t["quality_pass"] is not None]
        quality_passed = [t for t in quality_checked if t["quality_pass"]]

        return {
            "batch_id": batch_id,
            "total": len(tasks),
            "success": len(successes),
            "failed": len(failures),
            "interrupted": len(interrupted),
            "pending": len(pending),
            "executed": len(executed),
            "success_rate": _rate(len(successes), len(executed)),
            "overall_success_rate": _rate(len(successes), len(tasks)),
            "duration_basis": "成功 + 失败任务的实际耗时（不含未执行的 pending）",
            "p50_ms": _percentile(durations, 50),
            "p95_ms": _percentile(durations, 95),
            "min_ms": min(durations) if durations else None,
            "max_ms": max(durations) if durations else None,
            "rework_count": rework,
            "resumed_count": sum(1 for t in tasks if t["resumed"]),
            "cost_known_total": round(sum(known_costs), 6) if known_costs else None,
            "cost_known_tasks": len(known_costs),
            "cost_unknown_tasks": len(unknown_costs),
            "cost_unknown_seqs": unknown_costs,
            "cost_missing_record_seqs": no_cost_record,
            "cost_complete": bool(executed) and not unknown_costs and not no_cost_record,
            "failure_classes": failure_classes,
            "quality_checked": len(quality_checked),
            "quality_passed": len(quality_passed),
            "quality_pass_rate": _rate(len(quality_passed), len(quality_checked)),
        }


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _percentile(values: Iterable[int], pct: int) -> Optional[int]:
    """最近秩法（nearest-rank）。样本少时也不做插值，避免"看起来更精确"。"""
    data = sorted(values)
    if not data:
        return None
    import math
    rank = max(1, math.ceil(pct / 100.0 * len(data)))
    return data[min(rank, len(data)) - 1]
