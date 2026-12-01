# -*- coding: utf-8 -*-
"""数据飞轮的样本库：**存问答原文**，因此自带脱敏与入池检查。

为什么单独一个库
----------------
``traces`` 表**刻意不存问答正文**（P1-5：健康数据是敏感个人信息），
``feedback`` 表也只存评论与长度。所以飞轮要用的问答文本必须有自己的存储、
自己的脱敏策略、自己的留存期限 —— 不能顺手往 trace 里加两列了事，
那会把"隐私默认不落库"这条前置条件悄悄推翻。

三道入池闸门
------------
1. **显式开启**：``FLYWHEEL_ENABLED`` 与 ``FLYWHEEL_STORE_ANSWERS`` 都为真才落库。
2. **入库前脱敏**：复用 ``utils.pii.redact``，与 feedback 评论同一套。
3. **护栏复查**：对 **👍 样本**在入池前跑一次护栏，被判 block 的一律不入池。

第 3 条为什么**只管 👍**（这是跑起来才发现的）
----------------------------------------------
护栏闸门的目的只有一个：**不让危险内容成为被反复注入的模板**。
👍 样本会被 few-shot 注入到未来的回答里，一旦混进危险答案，
等于把一个一次性错误变成系统性行为，越用越牢 —— 必须拦。

👎 样本恰恰相反：**它本来就是差答案**，用途是偏好学习的 rejected 侧与
badcase 聚类，**从不注入**。对 👎 也套同样的闸门，后果是
"危险答案进不了 badcase 库" —— 而危险答案正是最该被收集、最该被拿来分析的那一类。
护栏裁决仍然会记进 ``guard_decision`` 字段（这是有价值的元信息），只是不作为拒绝理由。
"""

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

RATING_UP = "up"
RATING_DOWN = "down"

_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS qa_samples (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      TEXT NOT NULL,
    trace_id        TEXT,
    question        TEXT NOT NULL,
    answer          TEXT NOT NULL,
    func_type       TEXT,
    crowd           TEXT,
    rating          TEXT NOT NULL,
    reason          TEXT,
    prompt_version  TEXT,
    route           TEXT,
    guard_decision  TEXT,
    sim_backend     TEXT,
    meta            TEXT
)
"""

_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_qa_created ON qa_samples(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_qa_rating ON qa_samples(rating, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_qa_func ON qa_samples(func_type)",
)


class SampleGateError(ValueError):
    """样本未通过入池闸门（护栏 block / 缺字段）。"""


class QASampleStore:
    """飞轮样本库。线程安全（单连接 + 锁，与 feedback/trace 同构）。"""

    def __init__(self, db_path: str = "./data/flywheel.db",
                 enabled: bool = True):
        self.db_path = db_path
        self.enabled = enabled
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        if enabled:
            self._init_db()

    # ---- 基础设施 ----
    def _init_db(self) -> None:
        import os
        parent = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        # 长连接额外补 WAL + busy_timeout（get_conn 不支持 check_same_thread，故手补）。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        with self._lock:
            conn.executescript(_TABLE_DDL + ";" + ";\n".join(_INDEX_DDL) + ";")
            conn.commit()
        self._conn = conn

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._init_db()
        return self._conn  # type: ignore[return-value]

    @staticmethod
    def _redact(text: str) -> str:
        try:
            from utils.pii import redact
            safe, _ = redact(text or "")
            return safe
        except Exception:  # pragma: no cover - 脱敏模块不可用时宁可不存
            logger.debug("飞轮样本脱敏失败，宁可不存（返回空）")
            return ""

    @staticmethod
    def _guard_allows(answer: str, crowd: str = "",
                      func_type: str = "") -> bool:
        """👍 样本入池前的护栏复查。护栏不可用时**拒绝入池**（宁缺勿滥）。

        反过来（护栏挂了就放行）会让库在护栏故障期间被污染，
        而污染是**持久**的 —— 之后每次注入都会把它带出来。
        """
        try:
            from agent.validators.safety_interceptor import safety_interceptor
            result = safety_interceptor.check(answer, crowd or "", None)
            return result.get("level") != "block"
        except Exception as e:
            logger.warning("入池前护栏不可用，拒绝入库：%s", e)
            return False

    # ---- 写入 ----
    def add(self, *, question: str, answer: str, rating: str,
            trace_id: Optional[str] = None, func_type: str = "",
            crowd: str = "", reason: str = "", prompt_version: str = "",
            route: str = "", sim_backend: str = "",
            check_guard: bool = True) -> Dict[str, Any]:
        """写入一条样本。**未通过闸门会抛 SampleGateError**（不静默丢弃）。"""
        rating = (rating or "").strip().lower()
        if rating not in (RATING_UP, RATING_DOWN):
            raise ValueError(f"rating 必须为 up/down，收到 {rating!r}")
        if not (question or "").strip() or not (answer or "").strip():
            raise SampleGateError("问题或答案为空，不入池")

        safe_q = self._redact(question)
        safe_a = self._redact(answer)
        if not safe_q or not safe_a:
            raise SampleGateError("脱敏后内容为空，不入池（脱敏不可用时不冒险）")

        if not (func_type or "").strip():
            # 缺 func_type 的样本会被**所有具名调用方**（qa / diet_plan / ...）
            # 在召回时静默过滤掉 —— "库里有数、一条也召不回"。
            # 2026-10-14 的 236 条回填样本就是这样全员失明的（trace_id=backfill-20261014）。
            # 在写入点告警：可见的警告好过不可见的空转。
            logger.warning(
                "样本缺少 func_type，将无法被任何具名类型召回：%s",
                (safe_q or "")[:40])

        # 护栏闸门只作用于会被**注入**的 👍 样本；👎 是差答案，
        # 本来就该是差的，拒之门外等于把最该分析的样本挡掉。
        guard_decision = "not_applicable"
        if check_guard and rating == RATING_UP:
            allowed = self._guard_allows(safe_a, crowd, func_type)
            guard_decision = "allow" if allowed else "block"
            if not allowed:
                raise SampleGateError("护栏判定为 block，拒绝入池")
        elif check_guard:
            # 仍然记录裁决，作为元信息（不拒绝）
            guard_decision = "allow" if self._guard_allows(safe_a, crowd, func_type) else "block"

        record = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "trace_id": trace_id, "question": safe_q, "answer": safe_a,
            "func_type": func_type or None, "crowd": crowd or None,
            "rating": rating, "reason": reason or None,
            "prompt_version": prompt_version or None, "route": route or None,
            "guard_decision": guard_decision, "sim_backend": sim_backend or None,
            "meta": None,
        }
        if not self.enabled:
            return record
        cols = ", ".join(record)
        marks = ", ".join("?" for _ in record)
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                f"INSERT INTO qa_samples ({cols}) VALUES ({marks})",
                tuple(record.values()))
            conn.commit()
            record["id"] = cur.lastrowid
        return record

    def add_from_feedback(self, record: Dict[str, Any], *,
                          question: str, answer: str) -> Optional[Dict[str, Any]]:
        """从一条反馈记录建样本。**被闸门拦下时返回 None 并记日志**。

        （与 ``add`` 的区别：这里服务于批量回填，单条失败不该中断整批。）
        """
        try:
            return self.add(
                question=question, answer=answer,
                rating=record.get("rating", ""),
                trace_id=record.get("trace_id"),
                func_type=record.get("func_type") or "",
                reason=record.get("reason") or "",
                prompt_version=record.get("prompt_version") or "",
                route=record.get("route") or "")
        except SampleGateError as e:
            logger.info("样本未入池：%s", e)
            return None

    # ---- 读取 ----
    def _rows(self, where: str, params: tuple, limit: int) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        sql = f"SELECT * FROM qa_samples {where} ORDER BY created_at DESC LIMIT ?"
        with self._lock:
            cur = self._connect().execute(sql, params + (int(limit),))
            return [dict(r) for r in cur.fetchall()]

    def good_samples(self, limit: int = 500) -> List[Dict[str, Any]]:
        return self._rows("WHERE rating = ?", (RATING_UP,), limit)

    def bad_samples(self, limit: int = 500) -> List[Dict[str, Any]]:
        return self._rows("WHERE rating = ?", (RATING_DOWN,), limit)

    def stats(self) -> Dict[str, Any]:
        if not self.enabled:
            return {"enabled": False, "total": 0, "up": 0, "down": 0}
        with self._lock:
            conn = self._connect()
            total = conn.execute("SELECT COUNT(*) FROM qa_samples").fetchone()[0]
            up = conn.execute("SELECT COUNT(*) FROM qa_samples WHERE rating=?",
                              (RATING_UP,)).fetchone()[0]
            down = conn.execute("SELECT COUNT(*) FROM qa_samples WHERE rating=?",
                                (RATING_DOWN,)).fetchone()[0]
        return {"enabled": True, "total": total, "up": up, "down": down}

    # ---- 留存 ----
    def purge_expired(self, days: int) -> int:
        """按留存期限清理。返回删除条数。"""
        if not self.enabled or days <= 0:
            return 0
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            conn = self._connect()
            cur = conn.execute("DELETE FROM qa_samples WHERE created_at < ?",
                               (cutoff,))
            conn.commit()
            return cur.rowcount or 0


def _build_default_store() -> QASampleStore:
    try:
        from config.settings import settings
        return QASampleStore(
            db_path=getattr(settings, "FLYWHEEL_DB_PATH", "./data/flywheel.db"),
            enabled=bool(getattr(settings, "FLYWHEEL_ENABLED", True)
                         and getattr(settings, "FLYWHEEL_STORE_ANSWERS", True)))
    except Exception:  # pragma: no cover
        return QASampleStore()


sample_store = _build_default_store()
