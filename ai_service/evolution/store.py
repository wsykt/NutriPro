# -*- coding: utf-8 -*-
"""演化周期审计（全自动优化的"账本"）。

为什么必须有这张表：全自动意味着**没人盯每一轮**。出了问题（比如某次改动
把回答质量带偏），唯一的排查入口就是"哪一轮改了什么、门禁当时给了什么结论"。
所以每一轮都必须落库 —— 包括被拒的提案（拒的原因本身就是重要信号：
反复被拒说明信号侧有问题，或模型总在同一处犯错）。
"""

import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.sqlite_utils import get_conn, init_db


class EvolutionStore:
    """演化周期审计表（SQLite，WAL）。"""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or getattr(
            settings, "EVOLUTION_DB_PATH",
            os.path.join(settings.DATA_DIR, "evolution.db"))
        self.ensure_table()

    def ensure_table(self) -> None:
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS evolution_cycles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    func_type TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    version TEXT,
                    status TEXT NOT NULL,
                    bad_count INTEGER DEFAULT 0,
                    rationale TEXT,
                    expected_effect TEXT,
                    reason TEXT,
                    gate_tail TEXT
                )
            """],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_evo_created ON evolution_cycles(created_at)",
                "CREATE INDEX IF NOT EXISTS idx_evo_status ON evolution_cycles(status)",
            ],
        )

    def record(self, *, func_type: str, mode: str, version: str, status: str,
               bad_count: int = 0, rationale: str = "", expected_effect: str = "",
               reason: str = "", gate_tail: str = "") -> int:
        from datetime import datetime
        now = datetime.now().isoformat(timespec="seconds")
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO evolution_cycles
                   (created_at, func_type, mode, version, status, bad_count,
                    rationale, expected_effect, reason, gate_tail)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (now, func_type, mode, version, status, bad_count,
                 rationale[:500], expected_effect[:300], reason[:1000],
                 gate_tail[-2000:]),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM evolution_cycles ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def kept_versions(self, func_type: str, mode: str) -> List[str]:
        """某目标历史上被保留过的版本（用于"回滚到上一版"的排查）。"""
        conn = get_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT version FROM evolution_cycles WHERE func_type=? AND mode=? "
                "AND status='kept' ORDER BY id DESC", (func_type, mode)).fetchall()
            return [r[0] for r in rows if r[0]]
        finally:
            conn.close()

    def stats(self) -> Dict[str, int]:
        conn = get_conn(self.db_path)
        try:
            out = {}
            for status, cnt in conn.execute(
                    "SELECT status, COUNT(*) FROM evolution_cycles GROUP BY status"):
                out[str(status)] = int(cnt)
            return out
        finally:
            conn.close()


_store = None


def get_store() -> "EvolutionStore":
    """惰性单例：**import 本模块不建库**（B1 纪律：import 期副作用为零）。"""
    global _store
    if _store is None:
        _store = EvolutionStore()
    return _store


def __getattr__(name):
    """兼容 ``from evolution.store import evolution_store`` 的旧写法。"""
    if name == "evolution_store":
        return get_store()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
