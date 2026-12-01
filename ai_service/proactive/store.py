# -*- coding: utf-8 -*-
"""主动式触达状态存储（P3-P2）。

只管"**触达的状态**"，不管提醒内容本身——
内容都落在 P3-P0 的 generations 表（可召回/替换），本库只记：

- ``proactive_state``：每用户 opt-in 开关 + 最近一次评估时间（评估冷却）；
- ``proactive_deliveries``：每条已交付提醒的交付记录——
  - 频控计数（今日已交付几条）；
  - 去重窗口（同一规则 N 小时内不重复触达）；
  - 横幅状态机（delivered → dismissed / recalled）+ 有效期（TTL）；
  - 部分唯一索引 ``idx_pd_live(user_id, rule_id) WHERE status='delivered'``：
    并发下同一规则只可能有一条 delivered（应用层去重之外的 DB 层兜底，
    历史重复行在建索引前清理，保证旧库迁移幂等生效）。

状态机（deliveries.status）：
``delivered``（横幅可见）→ ``dismissed``（用户知道了）/ ``recalled``（被撤回，内容层同步 recall）。
终态不可回退；同一条 generation 的召回由 router 层同时调 generations.recall。
"""

import functools
import json
import logging
import os
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.sqlite_utils import get_conn, init_db

logger = logging.getLogger(__name__)

STATUS_DELIVERED = "delivered"
STATUS_DISMISSED = "dismissed"
STATUS_RECALLED = "recalled"

# SQLite 并发写竞争的重试参数。WAL 下 -shm/-wal 竞争会间歇抛
# OperationalError（database is locked / attempt to write a readonly
# database），直接冒泡会把端点打成 500——写路径上做有限退避重试兜底。
_WRITE_MAX_ATTEMPTS = 3
_WRITE_RETRY_BASE_DELAY = 0.05


def _write_with_retry(fn):
    """写路径装饰器：遇 SQLite 并发写竞争（OperationalError）退避重试。

    只包"写函数"整体（含建连接），不改 get_conn 的连接创建语义；
    重试间隔 50ms×n，最多 3 次，仍失败则原样抛出交给上层端点兜底。
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        for attempt in range(1, _WRITE_MAX_ATTEMPTS + 1):
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as e:
                if attempt >= _WRITE_MAX_ATTEMPTS:
                    raise
                logger.warning(
                    "proactive 写竞争，重试 %d/%d：%s",
                    attempt, _WRITE_MAX_ATTEMPTS - 1, e)
                time.sleep(_WRITE_RETRY_BASE_DELAY * attempt)
    return wrapper


def _now() -> datetime:
    return datetime.now()


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


class ProactiveStore:
    """主动式触达状态存储（SQLite，WAL）。"""

    def __init__(self, db_path: Optional[str] = None):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        self.db_path = db_path or getattr(
            settings, "PROACTIVE_DB_PATH",
            os.path.join(settings.DATA_DIR, "proactive.db"))
        self.ensure_table()

    def ensure_table(self):
        init_db(
            self.db_path,
            ddl_statements=[
                """
                CREATE TABLE IF NOT EXISTS proactive_state (
                    user_id TEXT PRIMARY KEY,
                    opt_in INTEGER NOT NULL DEFAULT 0,
                    last_eval_at TIMESTAMP,
                    updated_at TIMESTAMP
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS proactive_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    content TEXT,
                    status TEXT NOT NULL DEFAULT 'delivered',
                    delivered_at TIMESTAMP,
                    dismissed_at TIMESTAMP,
                    recalled_at TIMESTAMP,
                    meta TEXT
                )
                """,
                # docs/213：周报订阅状态。active / paused / cancelled 全部落库，
                # 重启后仍生效；cancelled 在下发前会被再次校验。
                """
                CREATE TABLE IF NOT EXISTS weekly_subscription (
                    user_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'active',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    weekday INTEGER NOT NULL DEFAULT 1,
                    hour INTEGER NOT NULL DEFAULT 9,
                    channel TEXT NOT NULL DEFAULT 'in_app',
                    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
                    profile TEXT,
                    last_sent_week TEXT,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP,
                    actor_id TEXT,
                    quiet_start_hour INTEGER,
                    quiet_end_hour INTEGER
                )
                """,
                # 每个用户每个 ISO 周最多一条投递记录：实例重启/重复扫描幂等。
                """
                CREATE TABLE IF NOT EXISTS weekly_delivery (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    iso_week TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT,
                    report TEXT,
                    created_at TIMESTAMP,
                    UNIQUE(user_id, iso_week)
                )
                """,
                # P10：周报下发任务状态机。与 weekly_delivery（对外投递账本）分开：
                # job 管"这一周的任务当前走到哪一步"（租约/重试/死信），
                # delivery 只在**终态**写一条，保证同一周不会重复生成/重复发送。
                """
                CREATE TABLE IF NOT EXISTS weekly_dispatch_job (
                    user_id TEXT NOT NULL,
                    iso_week TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TIMESTAMP,
                    lease_owner TEXT,
                    lease_expires_at TIMESTAMP,
                    last_error TEXT,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP,
                    PRIMARY KEY(user_id, iso_week)
                )
                """,
                # 行为提醒按规则开关：用户明确关闭后不再推送。
                """
                CREATE TABLE IF NOT EXISTS proactive_rule_pref (
                    user_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TIMESTAMP,
                    PRIMARY KEY(user_id, rule_id)
                )
                """,
                # 用户定时提醒（personal.reminder）：一次/每日，按用户时区触发。
                # 三张表与周报分开：提醒的槽位是（提醒, 本地日期），
                # 不能复用 weekly_delivery 的（用户, ISO 周）语义。
                """
                CREATE TABLE IF NOT EXISTS reminder_schedule (
                    reminder_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
                    hour INTEGER NOT NULL,
                    minute INTEGER NOT NULL DEFAULT 0,
                    repeat TEXT NOT NULL DEFAULT 'once',
                    start_date TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'in_app',
                    status TEXT NOT NULL DEFAULT 'active',
                    quiet_start_hour INTEGER,
                    quiet_end_hour INTEGER,
                    last_skip_reason TEXT,
                    last_checked_at TIMESTAMP,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP,
                    completed_at TIMESTAMP,
                    cancelled_at TIMESTAMP
                )
                """,
                # 每个提醒每个本地时点最多一条结果：唯一约束兜底重复触发。
                """
                CREATE TABLE IF NOT EXISTS reminder_delivery (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    reminder_id TEXT NOT NULL,
                    occurrence_key TEXT NOT NULL,
                    scheduled_local_at TEXT,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT,
                    payload TEXT,
                    created_at TIMESTAMP,
                    UNIQUE(user_id, reminder_id, occurrence_key)
                )
                """,
                # 提醒下发任务：字段与 weekly_dispatch_job 同构，复用同一套
                # 租约/退避/死信语义（次数耗尽写死信并占住该时点）。
                """
                CREATE TABLE IF NOT EXISTS reminder_dispatch_job (
                    user_id TEXT NOT NULL,
                    reminder_id TEXT NOT NULL,
                    occurrence_key TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TIMESTAMP,
                    lease_owner TEXT,
                    lease_expires_at TIMESTAMP,
                    last_error TEXT,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP,
                    PRIMARY KEY(user_id, reminder_id, occurrence_key)
                )
                """,
            ],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_pd_user ON proactive_deliveries(user_id)",
                "CREATE INDEX IF NOT EXISTS idx_pd_user_status ON proactive_deliveries(user_id, status)",
                "CREATE INDEX IF NOT EXISTS idx_pd_user_rule ON proactive_deliveries(user_id, rule_id)",
                "CREATE INDEX IF NOT EXISTS idx_wd_user ON weekly_delivery(user_id, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_wdj_state ON weekly_dispatch_job(state, next_attempt_at)",
                "CREATE INDEX IF NOT EXISTS idx_rs_user ON reminder_schedule(user_id, status)",
                "CREATE INDEX IF NOT EXISTS idx_rd_user ON reminder_delivery(user_id, reminder_id, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_rdj_state ON reminder_dispatch_job(state, next_attempt_at)",
            ],
        )
        # 旧库迁移：CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，
        # 静默时段与 actor 字段必须显式 ALTER（幂等，缺什么补什么）。
        self._migrate_weekly_subscription_columns()
        # P1-1：并发兜底——同一用户同一规则只允许一条 delivered。
        # 先清理旧库可能残留的并发重复行（每组保留最小 id），再建部分唯一
        # 索引；否则历史脏数据会让 CREATE UNIQUE INDEX 直接失败。
        self._ensure_live_unique_index()

    @_write_with_retry
    def _migrate_weekly_subscription_columns(self):
        """给旧库补 P10 新增列（actor_id / 静默时段）。

        只做 ADD COLUMN：SQLite 不支持带默认值的复杂迁移，这里全部允许
        NULL，语义由读路径兜底（actor 缺失按本人处理，静默时段缺失即无）。
        """
        wanted = {
            "actor_id": "TEXT",
            "quiet_start_hour": "INTEGER",
            "quiet_end_hour": "INTEGER",
        }
        conn = get_conn(self.db_path)
        try:
            existing = {row[1] for row in conn.execute(
                "PRAGMA table_info(weekly_subscription)").fetchall()}
            for name, ddl in wanted.items():
                if name not in existing:
                    conn.execute(
                        f"ALTER TABLE weekly_subscription ADD COLUMN {name} {ddl}")
                    logger.info("weekly_subscription 迁移补列: %s", name)
            conn.commit()
        finally:
            conn.close()

    @_write_with_retry
    def _ensure_live_unique_index(self):
        """建 (user_id, rule_id) 的部分唯一索引（仅约束 delivered 行）。

        旧库迁移：先 DELETE 去重再 CREATE UNIQUE INDEX IF NOT EXISTS，
        重复执行不报错（幂等）。同规则 dismiss/recall 后的再次交付不受
        约束——历史终态行本就可以有多条。
        """
        conn = get_conn(self.db_path)
        try:
            cur = conn.execute(
                "DELETE FROM proactive_deliveries WHERE status='delivered' "
                "AND id NOT IN (SELECT MIN(id) FROM proactive_deliveries "
                "WHERE status='delivered' GROUP BY user_id, rule_id)"
            )
            if cur.rowcount and cur.rowcount > 0:
                logger.info(
                    "清理历史重复 delivered 行 %d 条（建唯一索引前）",
                    cur.rowcount)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_pd_live "
                "ON proactive_deliveries(user_id, rule_id) "
                "WHERE status='delivered'"
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # opt-in / 评估冷却
    # ------------------------------------------------------------------
    def get_state(self, user_id: Any) -> Dict[str, Any]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT user_id, opt_in, last_eval_at, updated_at "
                "FROM proactive_state WHERE user_id=?",
                (str(user_id),),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return {"user_id": str(user_id), "opt_in": False,
                    "last_eval_at": None, "updated_at": None}
        return {"user_id": row[0], "opt_in": bool(row[1]),
                "last_eval_at": row[2], "updated_at": row[3]}

    @_write_with_retry
    def set_opt_in(self, user_id: Any, enabled: bool) -> Dict[str, Any]:
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO proactive_state (user_id, opt_in, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                       opt_in=excluded.opt_in, updated_at=excluded.updated_at""",
                (str(user_id), 1 if enabled else 0, _iso()),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_state(user_id)

    def is_opted_in(self, user_id: Any) -> bool:
        return self.get_state(user_id)["opt_in"]

    def can_evaluate(self, user_id: Any, cooldown_min: int) -> bool:
        """评估冷却：距上次评估超过 cooldown_min 才允许再次扫库评估。"""
        last = self.get_state(user_id)["last_eval_at"]
        if not last:
            return True
        try:
            last_dt = datetime.fromisoformat(str(last))
        except ValueError:
            return True
        return _now() - last_dt >= timedelta(minutes=max(0, cooldown_min))

    @_write_with_retry
    def mark_evaluated(self, user_id: Any):
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO proactive_state (user_id, opt_in, last_eval_at, updated_at)
                   VALUES (?, 0, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                       last_eval_at=excluded.last_eval_at,
                       updated_at=excluded.updated_at""",
                (str(user_id), _iso(), _iso()),
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 频控 / 去重
    # ------------------------------------------------------------------
    def count_delivered_since(self, user_id: Any, since_iso: str) -> int:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM proactive_deliveries "
                "WHERE user_id=? AND delivered_at>=?",
                (str(user_id), since_iso),
            ).fetchone()
        finally:
            conn.close()
        return int(row[0] or 0)

    def last_delivery_for_rule(self, user_id: Any, rule_id: str) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, user_id, rule_id, generation_id, content, status, "
                "delivered_at, dismissed_at, recalled_at, meta "
                "FROM proactive_deliveries "
                "WHERE user_id=? AND rule_id=? ORDER BY id DESC LIMIT 1",
                (str(user_id), rule_id),
            ).fetchone()
        finally:
            conn.close()
        return _row_to_delivery(row) if row else None

    # ------------------------------------------------------------------
    # 交付 / 状态流转
    # ------------------------------------------------------------------
    @_write_with_retry
    def record_delivery(self, *, user_id: Any, rule_id: str,
                        generation_id: str, content: str = "",
                        meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO proactive_deliveries
                   (user_id, rule_id, generation_id, content, status,
                    delivered_at, meta)
                   VALUES (?, ?, ?, ?, 'delivered', ?, ?)""",
                (str(user_id), rule_id, generation_id, content,
                 _iso(), json.dumps(meta or {}, ensure_ascii=False)),
            )
            conn.commit()
            row_id = cur.lastrowid
        finally:
            conn.close()
        return self.get_delivery(row_id)

    def get_delivery(self, delivery_id: int) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, user_id, rule_id, generation_id, content, status, "
                "delivered_at, dismissed_at, recalled_at, meta "
                "FROM proactive_deliveries WHERE id=?",
                (delivery_id,),
            ).fetchone()
        finally:
            conn.close()
        return _row_to_delivery(row) if row else None

    @_write_with_retry
    def update_status(self, user_id: Any, generation_id: str,
                      status: str) -> Optional[Dict[str, Any]]:
        """按 generation_id 推进交付状态（dismissed / recalled）。

        幂等：已是终态则原样返回，不覆盖时间戳。
        终态冻结是设计行为（dismissed/recalled 不可互切回退）；返回体中
        以 ``updated`` 明示本次**是否真的发生了状态迁移**——终态互切时
        返回当前态 + ``updated=False``，调用方据此如实回报，而不是看到
        非 None 就谎称"已更新"。
        """
        if status not in (STATUS_DISMISSED, STATUS_RECALLED):
            raise ValueError(f"非法状态: {status}")
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, status FROM proactive_deliveries "
                "WHERE user_id=? AND generation_id=? ORDER BY id DESC LIMIT 1",
                (str(user_id), generation_id),
            ).fetchone()
            if row is None:
                return None
            if row[1] != STATUS_DELIVERED:
                rec = self.get_delivery(row[0])
                if rec is not None:
                    rec["updated"] = False
                return rec
            ts_col = "dismissed_at" if status == STATUS_DISMISSED else "recalled_at"
            conn.execute(
                f"UPDATE proactive_deliveries SET status=?, {ts_col}=? WHERE id=?",
                (status, _iso(), row[0]),
            )
            conn.commit()
        finally:
            conn.close()
        rec = self.get_delivery(row[0])
        if rec is not None:
            rec["updated"] = True
        return rec

    def pending_deliveries(self, user_id: Any, ttl_hours: int) -> List[Dict[str, Any]]:
        """当前横幅可见的交付（status=delivered 且在 TTL 内）。

        只做状态/TTL 过滤；"内容是否仍 active"由调用方查 generations 门
        （避免在本层耦合门的状态——召回门是唯一事实源）。
        """
        cutoff = _iso(_now() - timedelta(hours=max(0, ttl_hours)))
        conn = get_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id, user_id, rule_id, generation_id, content, status, "
                "delivered_at, dismissed_at, recalled_at, meta "
                "FROM proactive_deliveries "
                "WHERE user_id=? AND status='delivered' AND delivered_at>=? "
                "ORDER BY id ASC",
                (str(user_id), cutoff),
            ).fetchall()
        finally:
            conn.close()
        return [_row_to_delivery(r) for r in rows]

    # ------------------------------------------------------------------
    # 行为提醒：规则开关 + 同一规则同一天只推一次
    # ------------------------------------------------------------------
    def is_rule_enabled(self, user_id: Any, rule_id: str) -> bool:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT enabled FROM proactive_rule_pref WHERE user_id=? AND rule_id=?",
                (str(user_id), rule_id),
            ).fetchone()
        finally:
            conn.close()
        return True if row is None else bool(row[0])

    @_write_with_retry
    def set_rule_enabled(self, user_id: Any, rule_id: str, enabled: bool) -> Dict[str, Any]:
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO proactive_rule_pref (user_id, rule_id, enabled, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(user_id, rule_id) DO UPDATE SET
                       enabled=excluded.enabled, updated_at=excluded.updated_at""",
                (str(user_id), rule_id, 1 if enabled else 0, _iso()),
            )
            conn.commit()
        finally:
            conn.close()
        return {"user_id": str(user_id), "rule_id": rule_id, "enabled": bool(enabled)}

    def delivered_on_date(self, user_id: Any, rule_id: str, day: str) -> bool:
        """该规则在该自然日是否已交付过（含已 dismissed 的记录）。

        与 48h 去重窗口叠加：同一天绝不重复推送；用户点"知道了"后，
        这条记录本身也会挡住当天再次推送。
        """
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT 1 FROM proactive_deliveries "
                "WHERE user_id=? AND rule_id=? AND substr(delivered_at, 1, 10)=? "
                "LIMIT 1",
                (str(user_id), rule_id, day),
            ).fetchone()
        finally:
            conn.close()
        return row is not None

    # ------------------------------------------------------------------
    # 周报订阅（docs/213）
    # ------------------------------------------------------------------
    def get_weekly_subscription(self, user_id: Any) -> Dict[str, Any]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT user_id, status, enabled, weekday, hour, channel, timezone, "
                "profile, last_sent_week, created_at, updated_at, "
                "actor_id, quiet_start_hour, quiet_end_hour "
                "FROM weekly_subscription WHERE user_id=?",
                (str(user_id),),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return {
                "user_id": str(user_id),
                "subscribed": False,
                "status": "not_subscribed",
                "enabled": False,
                "weekday": 1,
                "hour": 9,
                "channel": "in_app",
                "timezone": "Asia/Shanghai",
                "profile": {},
                "last_sent_week": None,
                "created_at": None,
                "updated_at": None,
                "actor_id": None,
                "quiet_start_hour": None,
                "quiet_end_hour": None,
            }
        return _row_to_subscription(row)

    @_write_with_retry
    def save_weekly_subscription(
        self, user_id: Any, *, weekday: int = 1, hour: int = 9,
        channel: str = "in_app", timezone: str = "Asia/Shanghai",
        enabled: bool = True, profile: Optional[Dict[str, Any]] = None,
        actor_id: Any = None,
        quiet_start_hour: Optional[int] = None,
        quiet_end_hour: Optional[int] = None,
    ) -> Dict[str, Any]:
        """保存订阅（同时把 cancelled/paused 恢复为 active）。

        ``actor_id`` 是发起订阅的人：缺省即本人（user_id）。代管场景下
        actor != user_id，投递前会再次查询关系（P10：撤权后拒发）。
        静默时段 ``[quiet_start_hour, quiet_end_hour)`` 允许跨零点；
        两个字段必须同时有值或同时为空。
        """
        if profile is None:
            profile = self.get_weekly_subscription(user_id).get("profile") or {}
        actor = str(actor_id) if actor_id not in (None, "") else str(user_id)
        now = _iso()
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO weekly_subscription
                   (user_id, status, enabled, weekday, hour, channel, timezone,
                    profile, created_at, updated_at,
                    actor_id, quiet_start_hour, quiet_end_hour)
                   VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                       status='active', enabled=excluded.enabled,
                       weekday=excluded.weekday, hour=excluded.hour,
                       channel=excluded.channel, timezone=excluded.timezone,
                       profile=excluded.profile, updated_at=excluded.updated_at,
                       actor_id=excluded.actor_id,
                       quiet_start_hour=excluded.quiet_start_hour,
                       quiet_end_hour=excluded.quiet_end_hour""",
                (str(user_id), 1 if enabled else 0, int(weekday), int(hour),
                 channel, timezone,
                 json.dumps(profile or {}, ensure_ascii=False), now, now,
                 actor,
                 None if quiet_start_hour is None else int(quiet_start_hour),
                 None if quiet_end_hour is None else int(quiet_end_hour)),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_weekly_subscription(user_id)

    @_write_with_retry
    def set_weekly_subscription_status(self, user_id: Any, status: str) -> Optional[Dict[str, Any]]:
        """状态流转：paused / active / cancelled。取消后下发前会再次校验。"""
        if status not in ("active", "paused", "cancelled"):
            raise ValueError(f"非法订阅状态: {status}")
        conn = get_conn(self.db_path)
        try:
            cur = conn.execute(
                "UPDATE weekly_subscription SET status=?, updated_at=? WHERE user_id=?",
                (status, _iso(), str(user_id)),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
        finally:
            conn.close()
        return self.get_weekly_subscription(user_id)

    def list_weekly_subscriptions(self, user_id: Any = None) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            if user_id is None:
                rows = conn.execute(
                    "SELECT user_id, status, enabled, weekday, hour, channel, timezone, "
                    "profile, last_sent_week, created_at, updated_at, "
                    "actor_id, quiet_start_hour, quiet_end_hour "
                    "FROM weekly_subscription ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT user_id, status, enabled, weekday, hour, channel, timezone, "
                    "profile, last_sent_week, created_at, updated_at, "
                    "actor_id, quiet_start_hour, quiet_end_hour "
                    "FROM weekly_subscription WHERE user_id=?",
                    (str(user_id),),
                ).fetchall()
        finally:
            conn.close()
        return [_row_to_subscription(r) for r in rows]

    def weekly_delivery_exists(self, user_id: Any, iso_week: str) -> bool:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT 1 FROM weekly_delivery WHERE user_id=? AND iso_week=? LIMIT 1",
                (str(user_id), iso_week),
            ).fetchone()
        finally:
            conn.close()
        return row is not None

    @_write_with_retry
    def record_weekly_delivery(
        self, *, user_id: Any, iso_week: str, channel: str,
        status: str, reason: str = "", report: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """幂等写入投递记录；同周已存在则返回 False（不重复发送）。"""
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO weekly_delivery
                   (user_id, iso_week, channel, status, reason, report, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (str(user_id), iso_week, channel, status, reason,
                 json.dumps(report or {}, ensure_ascii=False), _iso()),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            conn.close()

    @_write_with_retry
    def mark_weekly_sent(self, user_id: Any, iso_week: str):
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                "UPDATE weekly_subscription SET last_sent_week=?, updated_at=? WHERE user_id=?",
                (iso_week, _iso(), str(user_id)),
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # P10：周报下发任务（认领 / 租约 / 重试退避 / 死信 / 原子投递）
    # ------------------------------------------------------------------
    def get_weekly_job(self, user_id: Any, iso_week: str) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT user_id, iso_week, channel, state, attempts, next_attempt_at, "
                "lease_owner, lease_expires_at, last_error, created_at, updated_at "
                "FROM weekly_dispatch_job WHERE user_id=? AND iso_week=?",
                (str(user_id), iso_week),
            ).fetchone()
        finally:
            conn.close()
        return _row_to_job(row) if row else None

    @_write_with_retry
    def claim_weekly_job(
        self, *, user_id: Any, iso_week: str, channel: str,
        owner: str, lease_seconds: int, max_attempts: int,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """原子认领本周任务（多实例/重复触发下只有一个 owner 成功）。

        条件全部写在 UPDATE 的 WHERE 里，靠 SQLite 行锁完成"检查并认领"：
        - 该周已有终态投递记录 → 不认领；
        - 已 delivered / denied / dead_letter → 不认领；
        - 未到 next_attempt_at（退避中）→ 不认领；
        - 仍有未过期租约（别的实例在跑）→ 不认领；
        - attempts 已达上限 → 不认领，并把任务收口为 ``dead_letter``
          （占住该周槽位，不再提供重试入口）。
        """
        now = now or _now()
        now_iso = _iso(now)
        lease_until = _iso(now + timedelta(seconds=max(1, int(lease_seconds))))
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO weekly_dispatch_job
                   (user_id, iso_week, channel, state, attempts, next_attempt_at,
                    created_at, updated_at)
                   VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)
                   ON CONFLICT(user_id, iso_week) DO NOTHING""",
                (str(user_id), iso_week, channel, now_iso, now_iso, now_iso),
            )
            existing = conn.execute(
                "SELECT 1 FROM weekly_delivery WHERE user_id=? AND iso_week=? LIMIT 1",
                (str(user_id), iso_week),
            ).fetchone()
            if existing is not None:
                conn.commit()
                job = self.get_weekly_job(user_id, iso_week)
                return {"claimed": False, "reason": "already_delivered", "job": job}
            cur = conn.execute(
                """UPDATE weekly_dispatch_job
                   SET state='leased', lease_owner=?, lease_expires_at=?,
                       attempts=attempts+1, updated_at=?
                   WHERE user_id=? AND iso_week=?
                     AND state IN ('pending', 'retry', 'cancelled')
                     AND attempts < ?
                     AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                     AND (lease_expires_at IS NULL OR lease_expires_at <= ?)""",
                (owner, lease_until, now_iso,
                 str(user_id), iso_week, int(max_attempts),
                 now_iso, now_iso),
            )
            conn.commit()
            claimed = cur.rowcount > 0
        finally:
            conn.close()
        job = self.get_weekly_job(user_id, iso_week)
        if (not claimed and job is not None
                and job.get("state") in ("pending", "retry", "cancelled")
                and int(job.get("attempts") or 0) >= int(max_attempts)):
            # 兜底：旧数据/未传 max_attempts 的 reclaim 可能留下"次数已满但
            # 仍是 retry"的任务。认领失败时直接收口为死信，避免无限挂起。
            marked = self.mark_weekly_dead_letter(
                user_id=user_id, iso_week=iso_week,
                reason=("max_attempts_exhausted:"
                        + str(job.get("last_error") or "attempts_exhausted")))
            job = self.get_weekly_job(user_id, iso_week)
            return {
                "claimed": False,
                "reason": "attempts_exhausted",
                "job": job,
                "dead_lettered": bool(marked.get("finalized")),
            }
        return {
            "claimed": claimed,
            "reason": "claimed" if claimed else "not_claimable",
            "job": job,
        }

    @_write_with_retry
    def mark_weekly_dead_letter(
        self, *, user_id: Any, iso_week: str,
        reason: str = "max_attempts_exhausted",
    ) -> Dict[str, Any]:
        """次数耗尽后的终态收口：写死信记录占住该周槽位（幂等）。

        - ``weekly_delivery`` 的 ``UNIQUE(user_id, iso_week)`` 是"该周已处理"的
          唯一凭据：死信写进去后，同周任何再次触发都不会再生成/投递；
        - 同步推进 ``last_sent_week``，让 ``due_state`` 在同一周直接短路；
        - 已有终态记录（delivered/denied/not_connected…）时不覆盖，只把仍挂在
          pending/retry/leased 的任务改成 dead_letter；
        - 不增加 attempts、不删除记录、不提供"再试一次"入口。
        """
        now_iso = _iso()
        reason = str(reason or "max_attempts_exhausted")[:500]
        conn = get_conn(self.db_path)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            job = conn.execute(
                "SELECT channel FROM weekly_dispatch_job "
                "WHERE user_id=? AND iso_week=?",
                (str(user_id), iso_week),
            ).fetchone()
            if job is None:
                conn.execute("ROLLBACK")
                return {"finalized": False, "reason": "job_not_found"}
            existing = conn.execute(
                "SELECT status FROM weekly_delivery "
                "WHERE user_id=? AND iso_week=? ORDER BY id DESC LIMIT 1",
                (str(user_id), iso_week),
            ).fetchone()
            created = False
            if existing is None:
                conn.execute(
                    """INSERT INTO weekly_delivery
                       (user_id, iso_week, channel, status, reason, report, created_at)
                       VALUES (?, ?, ?, 'dead_letter', ?, '{}', ?)""",
                    (str(user_id), iso_week, job[0] or "in_app", reason, now_iso),
                )
                conn.execute(
                    "UPDATE weekly_subscription SET last_sent_week=?, updated_at=?"
                    " WHERE user_id=?",
                    (iso_week, now_iso, str(user_id)),
                )
                created = True
            cur = conn.execute(
                """UPDATE weekly_dispatch_job
                   SET state='dead_letter', lease_owner=NULL, lease_expires_at=NULL,
                       next_attempt_at=NULL, last_error=?, updated_at=?
                   WHERE user_id=? AND iso_week=?
                     AND state IN ('pending','retry','cancelled','leased')""",
                (reason, now_iso, str(user_id), iso_week),
            )
            conn.execute("COMMIT")
            return {
                "finalized": True,
                "record_created": created,
                "weekly_status": existing[0] if existing else "dead_letter",
                "job_updated": int(cur.rowcount or 0),
            }
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {"finalized": False, "reason": "already_recorded"}
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @_write_with_retry
    def release_weekly_job(
        self, *, user_id: Any, iso_week: str, owner: str,
        error: str, next_attempt_at: Optional[datetime],
        state: str = "retry",
    ) -> Optional[Dict[str, Any]]:
        """释放租约：可重试 → retry + 退避时间；不可重试 → dead_letter。

        只允许当前 owner 释放（lease_owner 不等则不动），避免"实例 A 的
        失败把实例 B 正在跑的任务打回重试"。
        """
        if state not in ("retry", "dead_letter", "pending"):
            raise ValueError(f"非法 job 状态: {state}")
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """UPDATE weekly_dispatch_job
                   SET state=?, lease_owner=NULL, lease_expires_at=NULL,
                       next_attempt_at=?, last_error=?, updated_at=?
                   WHERE user_id=? AND iso_week=? AND lease_owner=?
                     AND state='leased'""",
                (state,
                 _iso(next_attempt_at) if next_attempt_at else None,
                 str(error)[:500], _iso(), str(user_id), iso_week, owner),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_weekly_job(user_id, iso_week)

    @_write_with_retry
    def reclaim_expired_leases(
        self, now: Optional[datetime] = None,
        max_attempts: Optional[int] = None,
    ) -> int:
        """重启补偿：处理租约过期（进程崩溃/被杀）的任务。

        - 未达上限：放回 retry，不增加 attempts（认领时已计过一次）；
        - 已达上限：直接收口为 dead_letter 并占用该周槽位，避免"永远 retry、
          下一周也补不回来"的静默黑洞。
        """
        now_iso = _iso(now or _now())
        conn = get_conn(self.db_path)
        try:
            expired = conn.execute(
                """SELECT user_id, iso_week, attempts FROM weekly_dispatch_job
                   WHERE state='leased' AND lease_expires_at IS NOT NULL
                     AND lease_expires_at <= ?""",
                (now_iso,),
            ).fetchall()
        finally:
            conn.close()

        reclaimed = 0
        for user_id, iso_week, attempts in expired:
            if max_attempts is not None and int(attempts or 0) >= int(max_attempts):
                marked = self.mark_weekly_dead_letter(
                    user_id=user_id, iso_week=iso_week,
                    reason="max_attempts_exhausted:lease_expired")
                if marked.get("finalized"):
                    reclaimed += 1
                continue
            conn = get_conn(self.db_path)
            try:
                cur = conn.execute(
                    """UPDATE weekly_dispatch_job
                       SET state='retry', lease_owner=NULL, lease_expires_at=NULL,
                           next_attempt_at=?, last_error='lease_expired', updated_at=?
                       WHERE user_id=? AND iso_week=? AND state='leased'
                         AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?""",
                    (now_iso, now_iso, str(user_id), iso_week, now_iso),
                )
                conn.commit()
                reclaimed += int(cur.rowcount or 0)
            finally:
                conn.close()
        return reclaimed

    @_write_with_retry
    def finalize_weekly_delivery(
        self, *, user_id: Any, iso_week: str, channel: str, owner: str,
        status: str, reason: str = "",
        report: Optional[Dict[str, Any]] = None,
        consume_week: bool = True,
        pause_subscription: bool = False,
    ) -> Dict[str, Any]:
        """把投递结果原子落库（退订/撤权竞态的最终裁决点）。

        一个 ``BEGIN IMMEDIATE`` 事务里完成：
        1. 校验租约仍归本 owner（防止 A 的结果覆盖 B 的投递）；
        2. **重新读取订阅状态**——扫描后、生成期间用户可能已取消；
        3. 写 ``weekly_delivery``（唯一约束兜底）+ 更新 ``last_sent_week``；
        4. 推进 job 终态。

        竞态处置：退订生效点就是这里。若订阅已不是 active+enabled，
        整笔回滚、不落任何投递记录，返回 ``cancelled_in_flight``。
        ``consume_week=False`` 时不占用本周投递槽（供 retry/denied 之外
        的中性场景使用）。
        """
        now_iso = _iso()
        conn = get_conn(self.db_path)
        conn.isolation_level = None  # 手动控制事务，避免隐式 BEGIN 嵌套
        try:
            conn.execute("BEGIN IMMEDIATE")
            job = conn.execute(
                "SELECT state, lease_owner FROM weekly_dispatch_job "
                "WHERE user_id=? AND iso_week=?",
                (str(user_id), iso_week),
            ).fetchone()
            if job is not None and job[0] == "leased" and job[1] != owner:
                conn.execute("ROLLBACK")
                return {"published": False, "reason": "lease_lost"}
            sub = conn.execute(
                "SELECT status, enabled FROM weekly_subscription WHERE user_id=?",
                (str(user_id),),
            ).fetchone()
            if sub is None or sub[0] != "active" or not sub[1]:
                conn.execute("ROLLBACK")
                return {"published": False, "reason": "cancelled_in_flight"}
            if consume_week:
                conn.execute(
                    """INSERT INTO weekly_delivery
                       (user_id, iso_week, channel, status, reason, report, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (str(user_id), iso_week, channel, status, reason,
                     json.dumps(report or {}, ensure_ascii=False), now_iso),
                )
                conn.execute(
                    "UPDATE weekly_subscription SET last_sent_week=?, updated_at=?"
                    " WHERE user_id=?",
                    (iso_week, now_iso, str(user_id)),
                )
            if pause_subscription:
                conn.execute(
                    "UPDATE weekly_subscription SET status='paused', updated_at=?"
                    " WHERE user_id=?",
                    (now_iso, str(user_id)),
                )
            conn.execute(
                """UPDATE weekly_dispatch_job
                   SET state=?, lease_owner=NULL, lease_expires_at=NULL,
                       next_attempt_at=NULL, last_error=?, updated_at=?
                   WHERE user_id=? AND iso_week=?""",
                (status, reason[:500], now_iso, str(user_id), iso_week),
            )
            conn.execute("COMMIT")
            return {"published": True, "reason": "ok"}
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {"published": False, "reason": "already_delivered"}
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def list_weekly_jobs(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT user_id, iso_week, channel, state, attempts, next_attempt_at, "
                "lease_owner, lease_expires_at, last_error, created_at, updated_at "
                "FROM weekly_dispatch_job ORDER BY updated_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        finally:
            conn.close()
        return [_row_to_job(r) for r in rows]

    def weekly_delivery_status(self, user_id: Any, iso_week: str) -> Optional[str]:
        """该周已落库的投递终态（delivered / not_connected / dead_letter…）。"""
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT status FROM weekly_delivery WHERE user_id=? AND iso_week=?"
                " ORDER BY id DESC LIMIT 1",
                (str(user_id), iso_week),
            ).fetchone()
        finally:
            conn.close()
        return row[0] if row else None

    def latest_weekly_deliveries(self, user_id: Any, limit: int = 5) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT user_id, iso_week, channel, status, reason, report, created_at "
                "FROM weekly_delivery WHERE user_id=? ORDER BY id DESC LIMIT ?",
                (str(user_id), int(limit)),
            ).fetchall()
        finally:
            conn.close()
        return [_row_to_weekly_delivery(r) for r in rows]

    # ------------------------------------------------------------------
    # 用户定时提醒（personal.reminder）
    #
    # 与周报共享同一套状态机：租约（leased + lease_expires_at）、指数退避
    # （next_attempt_at / attempts）、死信（dead_letter 写入 delivery 并占住
    # 该次时点）。区别只有槽位键：周报是（user, iso_week），提醒是
    # （user, reminder_id, 本地日期）。所有按 user_id 过滤，越权与不存在
    # 在 Store 层即折叠为同一个 None。
    # ------------------------------------------------------------------
    @_write_with_retry
    def create_reminder(
        self, *, user_id: Any, title: str, message: str, timezone: str,
        hour: int, minute: int, repeat: str, start_date: str,
        channel: str = "in_app",
        quiet_start_hour: Optional[int] = None,
        quiet_end_hour: Optional[int] = None,
        reminder_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        rid = str(reminder_id or uuid.uuid4().hex)
        now_iso = _iso()
        conn = get_conn(self.db_path)
        try:
            existing = conn.execute(
                "SELECT user_id FROM reminder_schedule WHERE reminder_id=?",
                (rid,),
            ).fetchone()
            if existing is not None and existing[0] != str(user_id):
                # 别人的 reminder_id 与不存在同构：不暴露存在性。
                return {"created": False, "reason": "not_found", "reminder": None}
            if existing is None:
                conn.execute(
                    """INSERT INTO reminder_schedule
                       (reminder_id, user_id, title, message, timezone, hour,
                        minute, repeat, start_date, channel, status,
                        quiet_start_hour, quiet_end_hour, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)""",
                    (rid, str(user_id), title, message, timezone, int(hour),
                     int(minute), repeat, start_date, channel,
                     quiet_start_hour, quiet_end_hour, now_iso, now_iso),
                )
                created = True
            else:
                # 只更新内容与时间，不擅自把 cancelled/completed 改回 active。
                conn.execute(
                    """UPDATE reminder_schedule
                       SET title=?, message=?, timezone=?, hour=?, minute=?,
                           repeat=?, start_date=?, channel=?,
                           quiet_start_hour=?, quiet_end_hour=?, updated_at=?
                       WHERE reminder_id=? AND user_id=?""",
                    (title, message, timezone, int(hour), int(minute), repeat,
                     start_date, channel, quiet_start_hour, quiet_end_hour,
                     now_iso, rid, str(user_id)),
                )
                created = False
            conn.commit()
        finally:
            conn.close()
        return {
            "created": created,
            "reason": "ok",
            "reminder": self.get_reminder(user_id, rid),
        }

    def get_reminder(self, user_id: Any, reminder_id: str) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM reminder_schedule WHERE reminder_id=? AND user_id=?",
                (str(reminder_id), str(user_id)),
            ).fetchone()
        finally:
            conn.close()
        return _row_to_reminder(row) if row else None

    def list_reminders(
        self, user_id: Any = None, include_inactive: bool = False, limit: int = 50,
    ) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            clauses = []
            params: List[Any] = []
            if user_id not in (None, ""):
                clauses.append("user_id=?")
                params.append(str(user_id))
            if not include_inactive:
                clauses.append("status='active'")
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(int(limit))
            rows = conn.execute(
                "SELECT * FROM reminder_schedule" + where
                + " ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        finally:
            conn.close()
        return [_row_to_reminder(r) for r in rows]

    @_write_with_retry
    def set_reminder_status(
        self, user_id: Any, reminder_id: str, status: str,
    ) -> Optional[Dict[str, Any]]:
        if status not in ("active", "completed", "cancelled"):
            raise ValueError(f"非法提醒状态: {status}")
        now_iso = _iso()
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """UPDATE reminder_schedule
                   SET status=?, updated_at=?,
                       completed_at=CASE WHEN ?='completed' THEN ? ELSE completed_at END,
                       cancelled_at=CASE WHEN ?='cancelled' THEN ? ELSE cancelled_at END
                   WHERE reminder_id=? AND user_id=?""",
                (status, now_iso, status, now_iso, status, now_iso,
                 str(reminder_id), str(user_id)),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_reminder(user_id, reminder_id)

    @_write_with_retry
    def mark_reminder_checked(
        self, user_id: Any, reminder_id: str,
        skip_reason: Optional[str] = None,
    ) -> None:
        """记录最近一次判定结果（时区不可用等跳过的原因），供站内展示。"""
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                "UPDATE reminder_schedule SET last_skip_reason=?, last_checked_at=?"
                " WHERE reminder_id=? AND user_id=?",
                (skip_reason, _iso(), str(reminder_id), str(user_id)),
            )
            conn.commit()
        finally:
            conn.close()

    @_write_with_retry
    def claim_reminder_job(
        self, *, user_id: Any, reminder_id: str, occurrence_key: str,
        channel: str, owner: str, lease_seconds: int = 900,
        max_attempts: int = 3, now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """原子认领某提醒的某个时点（语义与 claim_weekly_job 一致）。"""
        now = now or _now()
        now_iso = _iso(now)
        lease_until = _iso(now + timedelta(seconds=max(1, int(lease_seconds))))
        uid = str(user_id)
        rid = str(reminder_id)
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """INSERT INTO reminder_dispatch_job
                   (user_id, reminder_id, occurrence_key, channel, state, attempts,
                    next_attempt_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                   ON CONFLICT(user_id, reminder_id, occurrence_key) DO NOTHING""",
                (uid, rid, occurrence_key, channel, now_iso, now_iso, now_iso),
            )
            existing = conn.execute(
                "SELECT 1 FROM reminder_delivery"
                " WHERE user_id=? AND reminder_id=? AND occurrence_key=? LIMIT 1",
                (uid, rid, occurrence_key),
            ).fetchone()
            if existing is not None:
                conn.commit()
                return {
                    "claimed": False, "reason": "already_delivered",
                    "job": self.get_reminder_job(uid, rid, occurrence_key),
                }
            cur = conn.execute(
                """UPDATE reminder_dispatch_job
                   SET state='leased', lease_owner=?, lease_expires_at=?,
                       attempts=attempts+1, updated_at=?
                   WHERE user_id=? AND reminder_id=? AND occurrence_key=?
                     AND state IN ('pending', 'retry', 'cancelled')
                     AND attempts < ?
                     AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                     AND (lease_expires_at IS NULL OR lease_expires_at <= ?)""",
                (owner, lease_until, now_iso, uid, rid, occurrence_key,
                 int(max_attempts), now_iso, now_iso),
            )
            conn.commit()
            claimed = cur.rowcount > 0
        finally:
            conn.close()
        job = self.get_reminder_job(uid, rid, occurrence_key)
        if (not claimed and job is not None
                and job.get("state") in ("pending", "retry", "cancelled")
                and int(job.get("attempts") or 0) >= int(max_attempts)):
            marked = self.mark_reminder_dead_letter(
                user_id=uid, reminder_id=rid, occurrence_key=occurrence_key,
                reason="max_attempts_exhausted:"
                       + str(job.get("last_error") or "attempts_exhausted"),
            )
            return {
                "claimed": False,
                "reason": "attempts_exhausted",
                "job": self.get_reminder_job(uid, rid, occurrence_key),
                "dead_lettered": bool(marked.get("finalized")),
            }
        return {
            "claimed": claimed,
            "reason": "claimed" if claimed else "not_claimable",
            "job": job,
        }

    def get_reminder_job(
        self, user_id: Any, reminder_id: str, occurrence_key: str,
    ) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM reminder_dispatch_job"
                " WHERE user_id=? AND reminder_id=? AND occurrence_key=?",
                (str(user_id), str(reminder_id), str(occurrence_key)),
            ).fetchone()
        finally:
            conn.close()
        return _row_to_reminder_job(row) if row else None

    @_write_with_retry
    def mark_reminder_dead_letter(
        self, *, user_id: Any, reminder_id: str, occurrence_key: str,
        reason: str = "max_attempts_exhausted",
        channel: Optional[str] = None,
        scheduled_local_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """次数耗尽：写死信记录占住该时点（幂等，之后不再触发）。"""
        now_iso = _iso()
        reason = str(reason or "max_attempts_exhausted")[:500]
        uid, rid = str(user_id), str(reminder_id)
        conn = get_conn(self.db_path)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            job = conn.execute(
                "SELECT channel FROM reminder_dispatch_job"
                " WHERE user_id=? AND reminder_id=? AND occurrence_key=?",
                (uid, rid, occurrence_key),
            ).fetchone()
            if job is None and channel is None:
                conn.execute("ROLLBACK")
                return {"finalized": False, "reason": "job_not_found"}
            existing = conn.execute(
                "SELECT status FROM reminder_delivery"
                " WHERE user_id=? AND reminder_id=? AND occurrence_key=?"
                " ORDER BY id DESC LIMIT 1",
                (uid, rid, occurrence_key),
            ).fetchone()
            created = False
            if existing is None:
                conn.execute(
                    """INSERT INTO reminder_delivery
                       (user_id, reminder_id, occurrence_key, scheduled_local_at,
                        channel, status, reason, payload, created_at)
                       VALUES (?, ?, ?, ?, ?, 'dead_letter', ?, '{}', ?)""",
                    (uid, rid, occurrence_key, scheduled_local_at,
                     (job[0] if job else channel) or "in_app", reason, now_iso),
                )
                conn.execute(
                    "UPDATE reminder_schedule SET last_checked_at=?, last_skip_reason=?"
                    " WHERE reminder_id=? AND user_id=?",
                    (now_iso, reason, rid, uid),
                )
                created = True
            cur = conn.execute(
                """UPDATE reminder_dispatch_job
                   SET state='dead_letter', lease_owner=NULL, lease_expires_at=NULL,
                       next_attempt_at=NULL, last_error=?, updated_at=?
                   WHERE user_id=? AND reminder_id=? AND occurrence_key=?
                     AND state IN ('pending','retry','cancelled','leased')""",
                (reason, now_iso, uid, rid, occurrence_key),
            )
            conn.execute("COMMIT")
            return {
                "finalized": True,
                "record_created": created,
                "reminder_status": existing[0] if existing else "dead_letter",
                "job_updated": int(cur.rowcount or 0),
            }
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {"finalized": False, "reason": "already_recorded"}
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @_write_with_retry
    def release_reminder_job(
        self, *, user_id: Any, reminder_id: str, occurrence_key: str, owner: str,
        error: str, next_attempt_at: Optional[datetime],
        state: str = "retry",
    ) -> Optional[Dict[str, Any]]:
        if state not in ("retry", "dead_letter", "pending"):
            raise ValueError(f"非法 job 状态: {state}")
        conn = get_conn(self.db_path)
        try:
            conn.execute(
                """UPDATE reminder_dispatch_job
                   SET state=?, lease_owner=NULL, lease_expires_at=NULL,
                       next_attempt_at=?, last_error=?, updated_at=?
                   WHERE user_id=? AND reminder_id=? AND occurrence_key=?
                     AND lease_owner=? AND state='leased'""",
                (state,
                 _iso(next_attempt_at) if next_attempt_at else None,
                 str(error)[:500], _iso(), str(user_id), str(reminder_id),
                 str(occurrence_key), owner),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_reminder_job(user_id, reminder_id, occurrence_key)

    @_write_with_retry
    def reclaim_expired_reminder_leases(
        self, now: Optional[datetime] = None,
        max_attempts: Optional[int] = None,
    ) -> int:
        """重启补偿：与 reclaim_expired_leases 同一口径。"""
        now_iso = _iso(now or _now())
        conn = get_conn(self.db_path)
        try:
            expired = conn.execute(
                """SELECT user_id, reminder_id, occurrence_key, attempts
                   FROM reminder_dispatch_job
                   WHERE state='leased' AND lease_expires_at IS NOT NULL
                     AND lease_expires_at <= ?""",
                (now_iso,),
            ).fetchall()
        finally:
            conn.close()

        reclaimed = 0
        for user_id, reminder_id, occurrence_key, attempts in expired:
            if max_attempts is not None and int(attempts or 0) >= int(max_attempts):
                marked = self.mark_reminder_dead_letter(
                    user_id=user_id, reminder_id=reminder_id,
                    occurrence_key=occurrence_key,
                    reason="max_attempts_exhausted:lease_expired",
                )
                if marked.get("finalized"):
                    reclaimed += 1
                continue
            conn = get_conn(self.db_path)
            try:
                cur = conn.execute(
                    """UPDATE reminder_dispatch_job
                       SET state='retry', lease_owner=NULL, lease_expires_at=NULL,
                           next_attempt_at=?, last_error='lease_expired', updated_at=?
                       WHERE user_id=? AND reminder_id=? AND occurrence_key=?
                         AND state='leased' AND lease_expires_at IS NOT NULL
                         AND lease_expires_at <= ?""",
                    (now_iso, now_iso, str(user_id), str(reminder_id),
                     str(occurrence_key), now_iso),
                )
                conn.commit()
                reclaimed += int(cur.rowcount or 0)
            finally:
                conn.close()
        return reclaimed

    @_write_with_retry
    def finalize_reminder_delivery(
        self, *, user_id: Any, reminder_id: str, occurrence_key: str,
        channel: str, owner: str, status: str, reason: str = "",
        payload: Optional[Dict[str, Any]] = None,
        scheduled_local_at: Optional[str] = None,
        consume_slot: bool = True,
    ) -> Dict[str, Any]:
        """把某次时点的结果原子落库（取消/完成竞态的最终裁决点）。"""
        now_iso = _iso()
        uid, rid = str(user_id), str(reminder_id)
        conn = get_conn(self.db_path)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            job = conn.execute(
                "SELECT state, lease_owner FROM reminder_dispatch_job"
                " WHERE user_id=? AND reminder_id=? AND occurrence_key=?",
                (uid, rid, occurrence_key),
            ).fetchone()
            if job is not None and job[0] == "leased" and job[1] != owner:
                conn.execute("ROLLBACK")
                return {"published": False, "reason": "lease_lost"}
            schedule = conn.execute(
                "SELECT status, channel FROM reminder_schedule"
                " WHERE reminder_id=? AND user_id=?",
                (rid, uid),
            ).fetchone()
            if schedule is None:
                conn.execute("ROLLBACK")
                return {"published": False, "reason": "not_found"}
            if status not in ("skipped", "missed") and schedule[0] != "active":
                conn.execute("ROLLBACK")
                return {"published": False, "reason": "cancelled_in_flight"}
            if consume_slot:
                conn.execute(
                    """INSERT INTO reminder_delivery
                       (user_id, reminder_id, occurrence_key, scheduled_local_at,
                        channel, status, reason, payload, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (uid, rid, occurrence_key, scheduled_local_at,
                     channel or schedule[1] or "in_app", status, reason,
                     json.dumps(payload or {}, ensure_ascii=False), now_iso),
                )
                conn.execute(
                    "UPDATE reminder_schedule SET last_checked_at=?, last_skip_reason=?"
                    " WHERE reminder_id=? AND user_id=?",
                    (now_iso, reason or None, rid, uid),
                )
            conn.execute(
                """UPDATE reminder_dispatch_job
                   SET state=?, lease_owner=NULL, lease_expires_at=NULL,
                       next_attempt_at=NULL, last_error=?, updated_at=?
                   WHERE user_id=? AND reminder_id=? AND occurrence_key=?""",
                (status, reason[:500], now_iso, uid, rid, occurrence_key),
            )
            conn.execute("COMMIT")
            return {"published": True, "reason": "ok"}
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {"published": False, "reason": "already_delivered"}
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def latest_reminder_deliveries(
        self, user_id: Any, reminder_id: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            if reminder_id:
                rows = conn.execute(
                    "SELECT * FROM reminder_delivery"
                    " WHERE user_id=? AND reminder_id=? ORDER BY id DESC LIMIT ?",
                    (str(user_id), str(reminder_id), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminder_delivery WHERE user_id=?"
                    " ORDER BY id DESC LIMIT ?",
                    (str(user_id), int(limit)),
                ).fetchall()
        finally:
            conn.close()
        return [_row_to_reminder_delivery(r) for r in rows]

    def list_reminder_jobs(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM reminder_dispatch_job ORDER BY updated_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        finally:
            conn.close()
        return [_row_to_reminder_job(r) for r in rows]


def _row_to_subscription(row) -> Dict[str, Any]:
    try:
        profile = json.loads(row[7]) if row[7] else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        profile = {}
    return {
        "user_id": row[0],
        "subscribed": True,
        "status": row[1],
        "enabled": bool(row[2]),
        "weekday": int(row[3]),
        "hour": int(row[4]),
        "channel": row[5],
        "timezone": row[6],
        "profile": profile if isinstance(profile, dict) else {},
        "last_sent_week": row[8],
        "created_at": row[9],
        "updated_at": row[10],
        # P10：actor_id 是"谁发起了这条订阅"（本人或代管人）；
        # 旧数据为 NULL 时按本人处理（user_id 即 actor），语义在 dispatch 层收敛。
        "actor_id": row[11],
        "quiet_start_hour": row[12],
        "quiet_end_hour": row[13],
    }


def _row_to_job(row) -> Dict[str, Any]:
    return {
        "user_id": row[0],
        "iso_week": row[1],
        "channel": row[2],
        "state": row[3],
        "attempts": int(row[4] or 0),
        "next_attempt_at": row[5],
        "lease_owner": row[6],
        "lease_expires_at": row[7],
        "last_error": row[8],
        "created_at": row[9],
        "updated_at": row[10],
    }


def _row_to_weekly_delivery(row) -> Dict[str, Any]:
    try:
        report = json.loads(row[5]) if row[5] else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        report = {}
    return {
        "user_id": row[0],
        "iso_week": row[1],
        "channel": row[2],
        "status": row[3],
        "reason": row[4],
        "report": report if isinstance(report, dict) else {},
        "created_at": row[6],
    }


def _row_to_delivery(row) -> Dict[str, Any]:
    return {
        "delivery_id": row[0],
        "user_id": row[1],
        "rule_id": row[2],
        "generation_id": row[3],
        "content": row[4],
        "status": row[5],
        "delivered_at": row[6],
        "dismissed_at": row[7],
        "recalled_at": row[8],
        "meta": _safe_meta(row[9], row[0]),
    }


def _safe_meta(raw, row_id) -> Dict[str, Any]:
    """解析 delivery meta；损坏（非法 JSON / 非对象）时按 {} 处理。

    一条脏 meta 不该废掉该用户全部横幅（pending_deliveries 整体抛错 →
    路由兜底返空列表 → 用户一条提醒都看不到）。风格与
    generations/store.py 的同类保护一致，但这里按空处理（下游
    ``meta.get("title")`` 需要的是 dict）。
    """
    if not raw:
        return {}
    try:
        meta = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        logger.warning("delivery meta 损坏，按空处理: id=%s", row_id)
        return {}
    if not isinstance(meta, dict):
        logger.warning("delivery meta 非对象，按空处理: id=%s", row_id)
        return {}
    return meta


# 单例（路由与 engine 共用；测试用 ProactiveStore(tmp_path) 隔离）
proactive_store = ProactiveStore()


def _row_to_reminder(row) -> Dict[str, Any]:
    return {
        "reminder_id": row[0],
        "user_id": row[1],
        "title": row[2],
        "message": row[3],
        "timezone": row[4],
        "hour": int(row[5]),
        "minute": int(row[6]),
        "repeat": row[7],
        "start_date": row[8],
        "channel": row[9],
        "status": row[10],
        "quiet_start_hour": row[11],
        "quiet_end_hour": row[12],
        "last_skip_reason": row[13],
        "last_checked_at": row[14],
        "created_at": row[15],
        "updated_at": row[16],
        "completed_at": row[17],
        "cancelled_at": row[18],
    }


def _row_to_reminder_delivery(row) -> Dict[str, Any]:
    try:
        payload = json.loads(row[8]) if row[8] else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        payload = {}
    return {
        "id": row[0],
        "user_id": row[1],
        "reminder_id": row[2],
        "occurrence_key": row[3],
        "scheduled_local_at": row[4],
        "channel": row[5],
        "status": row[6],
        "reason": row[7],
        "payload": payload if isinstance(payload, dict) else {},
        "created_at": row[9],
    }


def _row_to_reminder_job(row) -> Dict[str, Any]:
    return {
        "user_id": row[0],
        "reminder_id": row[1],
        "occurrence_key": row[2],
        "channel": row[3],
        "state": row[4],
        "attempts": int(row[5] or 0),
        "next_attempt_at": row[6],
        "lease_owner": row[7],
        "lease_expires_at": row[8],
        "last_error": row[9],
        "created_at": row[10],
        "updated_at": row[11],
    }
