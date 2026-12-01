# -*- coding: utf-8 -*-
"""后台长任务持久化（T6）。

为什么需要
----------
``AsyncTaskService`` 之前把任务登记在 ``self._tasks: Dict`` 里 —— 纯内存。
后果：

1. **进程重启后任务全部消失**。用户轮询一个正在跑的任务，得到"任务不存在"，
   分不清是"从来没过"还是"服务重启把它弄丢了"。
2. **200 条上限会淘汰**。跑得久了，早期任务被静默删掉，同样无法追溯。

这里把任务落 SQLite。**不做断点续跑** —— 那是另一件事，需要阶段产物和租约。
本轮只解决"状态不丢"：

- 提交、开始、结束都写库
- 进程启动时，把上次遗留的 PENDING/RUNNING 标成 ``UNCERTAIN``
  （"不知道它跑完没有" —— 这是诚实的状态，不是假装失败或假装成功）

与 ``TaskCardStore`` 的分工：那个是**对话内的任务卡**（随对话演进、有版本），
这个是**作业执行记录**（一次提交一次执行）。两套状态机不合并。

状态机：``PENDING → RUNNING → SUCCESS / FAILED``，外加 ``UNCERTAIN``（重启遗留）。
"""

import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.sqlite_utils import get_conn, init_db
import logging

logger = logging.getLogger(__name__)

# 与 AsyncTaskService 的既有状态名保持一致（前端已经在用），只新增 UNCERTAIN
STATUS_PENDING = "PENDING"
STATUS_RUNNING = "RUNNING"
STATUS_SUCCESS = "SUCCESS"
STATUS_FAILED = "FAILED"
STATUS_UNCERTAIN = "UNCERTAIN"


class BackgroundTaskStore:
    """后台长任务的持久化登记（SQLite）。"""

    def __init__(self, db_path: Optional[str] = None):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        self.db_path = db_path or os.path.join(
            settings.DATA_DIR, "background_tasks.db")
        self.ensure_table()

    def ensure_table(self) -> None:
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS background_tasks (
                    task_id      TEXT PRIMARY KEY,
                    task_type    TEXT,
                    status       TEXT NOT NULL,
                    message      TEXT,
                    stage        TEXT,
                    submit_time  REAL,
                    start_time   REAL,
                    finish_time  REAL,
                    elapsed_ms   REAL,
                    result_json  TEXT,
                    error        TEXT,
                    attempt      INTEGER DEFAULT 0,
                    lease_owner  TEXT,
                    lease_until  REAL,
                    heartbeat    REAL,
                    fence        INTEGER DEFAULT 0
                )
            """,
            """
                CREATE INDEX IF NOT EXISTS idx_bg_task_status
                    ON background_tasks (status)
            """],
        )
        # 老库升级：CREATE TABLE IF NOT EXISTS 不会给已存在的表加列，只能 ALTER
        conn = get_conn(self.db_path)
        try:
            for ddl in (
                "ALTER TABLE background_tasks ADD COLUMN lease_owner TEXT",
                "ALTER TABLE background_tasks ADD COLUMN lease_until REAL",
                "ALTER TABLE background_tasks ADD COLUMN heartbeat REAL",
                # fencing token：每次抢到租约 +1。旧 worker 拿旧 fence 写盘要被拒。
                "ALTER TABLE background_tasks ADD COLUMN fence INTEGER DEFAULT 0",
            ):
                try:
                    conn.execute(ddl)
                    conn.commit()
                except sqlite3.OperationalError:
                    # 列已存在 —— 正常情况，忽略
                    pass
        finally:
            conn.close()

    # ---------------- 写 ----------------

    def upsert(self, task: Dict[str, Any]) -> None:
        """按 task_id 覆盖写入。调用方传的是 AsyncTaskService 的字典快照。"""
        result = task.get("result")
        try:
            result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
        except (TypeError, ValueError):
            # 结果不可序列化时不能让持久化拖垮任务本身，记个占位
            result_json = json.dumps({"_unserializable": True}, ensure_ascii=False)

        conn = get_conn(self.db_path)
        try:
            conn.execute("""
                INSERT INTO background_tasks
                    (task_id, task_type, status, message, stage, submit_time, start_time,
                     finish_time, elapsed_ms, result_json, error, attempt)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(task_id) DO UPDATE SET
                    status=excluded.status,
                    message=excluded.message,
                    stage=excluded.stage,
                    start_time=excluded.start_time,
                    finish_time=excluded.finish_time,
                    elapsed_ms=excluded.elapsed_ms,
                    result_json=excluded.result_json,
                    error=excluded.error,
                    attempt=excluded.attempt
            """, (
                task.get("task_id"),
                task.get("type"),
                task.get("status") or STATUS_PENDING,
                task.get("message"),
                task.get("stage"),
                task.get("submit_time"),
                task.get("start_time"),
                task.get("finish_time"),
                task.get("elapsed_ms"),
                result_json,
                task.get("error"),
                int(task.get("attempt") or 0),
            ))
            conn.commit()
        finally:
            conn.close()

    def mark_interrupted_as_uncertain(self) -> int:
        """进程启动时调用：把上次遗留的未完成任务标为 UNCERTAIN。

        为什么是 UNCERTAIN 而不是 FAILED：进程是在任务执行中被杀掉的，
        我们**不知道**它跑完没有 —— 可能已经写完产物，也可能什么都没做。
        标成 FAILED 会让用户以为可以安全重试，可能造成重复写入。
        """
        conn = get_conn(self.db_path)
        try:
            cur = conn.execute("""
                UPDATE background_tasks
                   SET status = ?, message = ?
                 WHERE status IN (?, ?)
            """, (STATUS_UNCERTAIN,
                  "服务重启时任务未完成，无法确定是否已执行；请按业务幂等键重试",
                  STATUS_PENDING, STATUS_RUNNING))
            conn.commit()
            n = cur.rowcount
        finally:
            conn.close()
        if n:
            logger.warning(f"启动时发现 {n} 个未完成的后台任务，已标记为 UNCERTAIN")
        return n

    # ---------------- 租约（T6） ----------------

    def acquire_lease(self, task_id: str, owner: str, ttl_seconds: float = 60) -> bool:
        """抢租约。只有当前无人持有、或租约已过期，才能抢到。

        为什么需要：两个 worker（或两个进程）可能同时捡起同一个未完成任务。
        没有租约的话，两边都会跑，各自写检查点，最后谁的算数说不清 ——
        更糟的是外部调用被重复执行（付两次钱、写两遍产物）。

        单条 UPDATE 带 WHERE 条件，由数据库保证原子性 —— 不需要应用层加锁。

        @return True 表示抢到了（本次执行拥有该任务）
        """
        now = time.time()
        conn = get_conn(self.db_path)
        try:
            # `fence = fence + 1`：每抢到一次租约，栅栏号 +1。
            # 旧 worker 手里的 fence 从此永远落后 —— 它写盘时会被 `current_fence()`
            # 比对出来并拒绝。**只靠 lease_until 不够**：租约过期后旧 worker
            # 的 `stage.run()` 可能还在跑，跑完照样写，覆盖掉新 worker 的结果。
            cur = conn.execute("""
                UPDATE background_tasks
                   SET lease_owner = ?, lease_until = ?, heartbeat = ?,
                       fence = COALESCE(fence, 0) + 1
                 WHERE task_id = ?
                   AND (lease_owner IS NULL OR lease_until IS NULL OR lease_until < ?)
            """, (owner, now + ttl_seconds, now, task_id, now))
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()

    def current_fence(self, task_id: str) -> Optional[int]:
        """当前租约的栅栏号。没抢到过租约时返回 0。

        调用方在**写盘前**比对：自己手里的 fence 与这个不一致，说明租约
        已经被别人抢走，本次产物必须丢弃 —— 不能覆盖新 worker 的结果。
        """
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT fence FROM background_tasks WHERE task_id = ?",
                (task_id,)).fetchone()
            if row is None:
                return None
            return int(row[0] or 0)
        finally:
            conn.close()

    def renew_lease(self, task_id: str, owner: str, ttl_seconds: float = 60) -> bool:
        """续租 + 心跳。长任务要定期调用，否则租约过期后别人会捡走。

        必须是"持有者本人"才能续 —— 否则抢到一半的任务会被原持有者续回去。
        """
        now = time.time()
        conn = get_conn(self.db_path)
        try:
            cur = conn.execute("""
                UPDATE background_tasks
                   SET lease_until = ?, heartbeat = ?
                 WHERE task_id = ? AND lease_owner = ?
            """, (now + ttl_seconds, now, task_id, owner))
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()

    def release_lease(self, task_id: str, owner: str) -> None:
        """主动释放（任务结束时调用），让别人可以立刻接手。"""
        conn = get_conn(self.db_path)
        try:
            conn.execute("""
                UPDATE background_tasks
                   SET lease_owner = NULL, lease_until = NULL
                 WHERE task_id = ? AND lease_owner = ?
            """, (task_id, owner))
            conn.commit()
        finally:
            conn.close()

    def is_lease_expired(self, task_id: str) -> bool:
        """租约是否已过期（或从未持有）。用于恢复时判断能否接手。"""
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT lease_until FROM background_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        finally:
            conn.close()
        if not row or row[0] is None:
            return True
        return float(row[0]) < time.time()

    # ---------------- 读 ----------------

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            conn.row_factory = sqlite3.Row   # 默认是 tuple，取字段名会报错
            row = conn.execute(
                "SELECT * FROM background_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        finally:
            conn.close()
        return self._row_to_dict(row) if row else None

    def list_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM background_tasks ORDER BY submit_time DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
        return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row) -> Dict[str, Any]:
        keys = ["task_id", "task_type", "status", "message", "stage", "submit_time",
                "start_time", "finish_time", "elapsed_ms", "result_json", "error", "attempt"]
        d = {k: row[k] for k in keys}
        # 对外沿用 AsyncTaskService 的字段名
        d["type"] = d.pop("task_type")
        raw = d.pop("result_json", None)
        if raw:
            try:
                d["result"] = json.loads(raw)
            except (TypeError, ValueError):
                d["result"] = None
        return d
