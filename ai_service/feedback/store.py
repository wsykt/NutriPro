# -*- coding: utf-8 -*-
"""反馈存储：数据飞轮的入口。

为什么这是基础设施而不是「产品功能」
------------------------------------
数据飞轮的第一步**只是收集**。没有它，后面全部无源可依：

- 评测集只能靠人工构想（这就是为什么黄金集只有 16 条）；
- badcase 池永远为空，无从知道线上真实错在哪；
- 偏好数据（chosen/rejected）无从积累，微调永远停在"以后再说"。

而反馈数据**不能追溯补采** —— 今天不上线采集，三个月后手上仍然是零。
这是整个 B 档里唯一"晚了就补不回来"的项。

关键约束：**反馈必须携带 trace_id**
-----------------------------------
一条孤立的"👎"没有价值 —— 你只知道用户不满意，不知道是检索错了、
prompt 版本有问题，还是护栏误拦。带上 trace_id 后，可以反查到：
route（走了哪条路径）/ prompt_version（哪版模板）/ 检索条数 / 护栏裁决。

因此本模块在写入时会**自动用 trace_id 回溯补齐这些维度**；
trace 不存在（如已过保留期）时降级为只存用户侧信息，不阻断写入。
"""

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 归因选项：直接对应问题域，让"点踩"变成可用信号而非情绪表达
# （每一项都指向一个具体的排查方向 —— 见 routers/feedback.py 的说明）
REASON_ACCURACY = "accuracy"     # 答得不对/不准确 → 事实性：检索 or 模型幻觉
REASON_RELEVANCE = "relevance"   # 不相关/答非所问 → 路由 or 上下文
REASON_VAGUE = "vague"           # 太笼统/没用   → prompt 或上下文深度
REASON_BLOCKED = "blocked"       # 被拦掉了      → 护栏误拦
REASON_SLOW = "slow"             # 太慢          → 性能与降级
REASON_OTHER = "other"

VALID_REASONS = (
    REASON_ACCURACY, REASON_RELEVANCE, REASON_VAGUE,
    REASON_BLOCKED, REASON_SLOW, REASON_OTHER,
)

RATING_UP = "up"
RATING_DOWN = "down"
VALID_RATINGS = (RATING_UP, RATING_DOWN)

_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS feedback (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      TEXT NOT NULL,
    trace_id        TEXT,
    user_id         INTEGER,
    rating          TEXT NOT NULL,
    reason          TEXT,
    comment         TEXT,
    func_type       TEXT,
    route           TEXT,
    prompt_version  TEXT,
    guardian        TEXT,
    retrieved_count INTEGER,
    answer_len      INTEGER,
    enriched        INTEGER DEFAULT 0
)
"""

# 索引与建表分开执行（与 trace.py 同样的理由：索引引用列名，
# 若将来给旧库补列，合并在一次 executescript 里会因 unknown column 整段失败）
_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_feedback_rating  ON feedback(rating, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_feedback_trace   ON feedback(trace_id)",
)


class FeedbackStore:
    """用户反馈存储（SQLite）。"""

    def __init__(self, db_path: str = "./data/feedback.db", enabled: bool = True):
        self.db_path = db_path
        self.enabled = enabled
        self._lock = threading.Lock()
        self._initialized = False
        self._init_lock = threading.Lock()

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
                for statement in _INDEX_DDL:
                    conn.execute(statement)
                conn.commit()
            finally:
                conn.close()
            self._initialized = True

    # ------------------------------------------------------------------
    # 归因：用 trace_id 反查上下文
    # ------------------------------------------------------------------
    @staticmethod
    def _enrich_from_trace(trace_id: Optional[str]) -> Dict[str, Any]:
        """按 trace_id 回溯补齐 route / prompt_version / 护栏裁决等维度。

        这是本模块的核心价值：让"用户不满意"变成"**哪个环节**让用户不满意"。
        trace 查不到（过期清理 / 未落库）时返回空字典，反馈照常保存。
        """
        if not trace_id:
            return {}
        try:
            # 从模块属性取值（而非 from observability import trace_store 的包级绑定），
            # 保证与 trace.py 内部使用的是同一个实例，测试替换时也能生效。
            from observability.trace import trace_store
            record = trace_store.fetch(trace_id)
            if not record:
                return {}
            return {
                "route": record.get("route"),
                "prompt_version": record.get("prompt_version"),
                "func_type": record.get("guard_func_type"),
                "guardian": record.get("guard_decision"),
                "retrieved_count": record.get("retrieved_count"),
                "enriched": 1,
            }
        except Exception as e:  # pragma: no cover - 归因失败不得阻断反馈写入
            logger.debug("[feedback] trace 归因失败（已忽略）: %s", e)
            return {}

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def add(self, *, rating: str, trace_id: Optional[str] = None,
            user_id: Optional[int] = None, reason: str = "",
            comment: str = "", answer_len: int = 0) -> Dict[str, Any]:
        """写入一条反馈，返回落库后的记录（含归因结果）。"""
        rating = (rating or "").strip().lower()
        if rating not in VALID_RATINGS:
            raise ValueError(f"rating 必须为 {VALID_RATINGS} 之一，收到 {rating!r}")
        reason = (reason or "").strip().lower()
        if reason and reason not in VALID_REASONS:
            reason = REASON_OTHER

        # 评论可能含个人信息（用户常写"我妈138xxxx的药"），先脱敏再存
        safe_comment, pii_hits = "", {}
        if comment:
            try:
                from utils.pii import redact
                safe_comment, pii_hits = redact(comment)
                safe_comment = safe_comment[:500]
            except Exception:  # pragma: no cover
                safe_comment = ""

        enriched = self._enrich_from_trace(trace_id)

        payload = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "trace_id": trace_id,
            "user_id": user_id,
            "rating": rating,
            "reason": reason or None,
            "comment": safe_comment or None,
            "func_type": enriched.get("func_type"),
            "route": enriched.get("route"),
            "prompt_version": enriched.get("prompt_version"),
            "guardian": enriched.get("guardian"),
            "retrieved_count": enriched.get("retrieved_count"),
            "answer_len": int(answer_len or 0),
            "enriched": enriched.get("enriched", 0),
        }

        # 指标：Prometheus 侧同样关心反馈率
        try:
            from observability import record_feedback
            record_feedback(rating, reason or "unspecified")
        except Exception:  # pragma: no cover
            pass

        if not self.enabled:
            return payload

        self._ensure_schema()
        columns = ", ".join(payload.keys())
        placeholders = ", ".join("?" for _ in payload)
        with self._lock:
            conn = self._connect()
            try:
                cursor = conn.execute(
                    f"INSERT INTO feedback ({columns}) VALUES ({placeholders})",
                    list(payload.values()),
                )
                conn.commit()
                payload["id"] = cursor.lastrowid
            finally:
                conn.close()

        if pii_hits:
            logger.info("[feedback] 评论已脱敏 %s", pii_hits)
        return payload

    # ------------------------------------------------------------------
    # 回流：反馈 → 数据飞轮样本库（P1-4 真正闭环的缺失环）
    # ------------------------------------------------------------------
    def reflux_to_flywheel(self, *, question: str, answer: str, rating: str,
                           trace_id: Optional[str] = None, func_type: str = "",
                           reason: str = "", prompt_version: str = "",
                           route: str = "", crowd: str = "",
                           store: Any = None) -> Optional[int]:
        """把一条带问答文本的反馈回流进飞轮样本库 —— 数据飞轮一级的燃料来源。

        这是 P1-4 此前**唯一断掉的环**：反馈只落 feedback.db，从不回流，
        导致 ``qa_samples`` 永远为空、``orchestrator._get_fewshot_context`` 在
        库空时直接返回空串，**few-shot 一级从未真正注入过**。接上后：

        - 👍（好答案）：过护栏闸门后入 good 池，成为后续相似问题的 few-shot 参考；
        - 👎（差答案）：仅记录裁决、不拒之门外（差答案是最该分析的样本）。

        **任何异常都吞掉** —— 飞轮是增益而非依赖，回流失败绝不让用户反馈写不进去。
        显式传入 ``store`` 仅用于测试（与 ``build_library`` 读同一全局库才有效）。
        """
        if not (question or "").strip() or not (answer or "").strip():
            return None
        try:
            if store is None:
                from flywheel import sample_store
                store = sample_store
            if not getattr(store, "enabled", True):
                return None
            rec = store.add(
                question=question, answer=answer, rating=rating,
                trace_id=trace_id, func_type=func_type, reason=reason,
                prompt_version=prompt_version, route=route, crowd=crowd,
                check_guard=True,
            )
            return rec.get("id")
        except Exception as e:  # 飞轮故障绝不影响反馈写入
            logger.info("[feedback→flywheel 回流跳过] %s: %s", type(e).__name__, e)
            return None

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def recent(self, limit: int = 50, rating: str = "") -> List[Dict[str, Any]]:
        self._ensure_schema()
        conn = self._connect()
        try:
            if rating:
                rows = conn.execute(
                    "SELECT * FROM feedback WHERE rating = ? ORDER BY id DESC LIMIT ?",
                    (rating, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM feedback ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def badcases(self, limit: int = 200) -> List[Dict[str, Any]]:
        """badcase 池：点踩样本，供人工标注后进入评测集。

        已按归因维度排序，便于先看"同一原因反复出现"的系统性问题，
        而不是淹没在零散个案里。
        """
        self._ensure_schema()
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT * FROM feedback WHERE rating = ? AND enriched = 1
                   ORDER BY reason, id DESC LIMIT ?""",
                (RATING_DOWN, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def stats(self, since_days: int = 30) -> Dict[str, Any]:
        self._ensure_schema()
        cutoff = (datetime.now() - timedelta(days=since_days)).isoformat()
        conn = self._connect()
        try:
            row = conn.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN rating = 'up' THEN 1 ELSE 0 END) AS ups,
                          SUM(CASE WHEN rating = 'down' THEN 1 ELSE 0 END) AS downs,
                          SUM(CASE WHEN enriched = 1 THEN 1 ELSE 0 END) AS enriched
                   FROM feedback WHERE created_at >= ?""",
                (cutoff,),
            ).fetchone()
            by_reason = [
                dict(r) for r in conn.execute(
                    """SELECT COALESCE(reason, 'unspecified') AS reason, COUNT(*) AS count
                       FROM feedback WHERE created_at >= ? AND rating = 'down'
                       GROUP BY reason ORDER BY count DESC""",
                    (cutoff,),
                ).fetchall()
            ]
            by_prompt = [
                dict(r) for r in conn.execute(
                    """SELECT COALESCE(prompt_version, 'unknown') AS prompt_version,
                              SUM(CASE WHEN rating = 'down' THEN 1 ELSE 0 END) AS downs,
                              COUNT(*) AS total
                       FROM feedback WHERE created_at >= ?
                       GROUP BY prompt_version ORDER BY downs DESC LIMIT 20""",
                    (cutoff,),
                ).fetchall()
            ]
            total = row["total"] or 0
            ups = row["ups"] or 0
            downs = row["downs"] or 0
            return {
                "window_days": since_days,
                "total": total,
                "up": ups,
                "down": downs,
                "satisfaction_rate": round(ups / total, 4) if total else 0.0,
                "attribution_coverage": round((row["enriched"] or 0) / total, 4) if total else 0.0,
                "by_reason": by_reason,
                "by_prompt_version": by_prompt,
            }
        finally:
            conn.close()

    def export_badcases(self, path: str, limit: int = 500) -> int:
        """导出 badcase 为 JSONL，供标注后进入评测集。返回导出条数。"""
        items = self.badcases(limit=limit)
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            for item in items:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        return len(items)


def _build_default_store() -> FeedbackStore:
    try:
        from config.settings import settings
        return FeedbackStore(
            db_path=getattr(settings, "FEEDBACK_DB_PATH", "./data/feedback.db"),
            enabled=getattr(settings, "FEEDBACK_ENABLED", True),
        )
    except Exception:  # pragma: no cover
        return FeedbackStore()


feedback_store = _build_default_store()
