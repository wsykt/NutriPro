# -*- coding: utf-8 -*-
"""任务级幂等：``(actor_id, client_token)`` + 内容指纹。

为什么不能再拿 task_id 当幂等键
------------------------------
``generation_task.task_id`` 是全局主键，分派与查询都以它为唯一入口。如果允许
调用方指定 task_id，等于把主键暴露成"读别人结果的钥匙"（docs/265 C01）。
所以：

1. ``task_id`` 由服务端生成（``uuid4().hex``）；
2. 去重靠独立的 ``client_token``，作用域是 **(actor_id, client_token)**；
3. 同 token 必须同内容才复用，换任何会进入执行的字段都是冲突，不静默回放。

与饮食写回幂等（``ToolWriteIdempotencyStore``）对齐的部分
--------------------------------------------------------
- 键域：actor + token，跨用户互不可见；
- 指纹：规范化 JSON（key 排序）+ SHA-256，覆盖"实际会执行的内容"；
- 同 token + 同内容 → 回放；同 token + 不同内容 → 冲突（调用方按 409 处理）；
- 认领有短租约：进程崩溃后最多锁一个租约即可被接管，不会永久占住 token；
- 成功结果保留 24h，过期由下次认领时顺手清理。

**有意保留的差异**：写回是"失败即释放"，任务不是。任务失败时已经有任务行，
释放 token 会让重试变成"另起一条任务"，既丢 attempt 历史，也容易产生两条
同内容任务。这里的做法是保留认领并复用同一 ``task_id``，重试走 existing 的
``attempt+1``（状态机本身的条件更新保证不会并行跑两份）。
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from utils.log_config import get_logger
from utils.sqlite_utils import get_conn

logger = get_logger("team_idempotency")

STATUS_IN_PROGRESS = "IN_PROGRESS"
STATUS_SUCCESS = "SUCCESS"

DEFAULT_RETENTION_SECONDS = 24 * 60 * 60
DEFAULT_LEASE_SECONDS = 60.0
DEFAULT_WAIT_SECONDS = 1.5
_POLL_INTERVAL_SECONDS = 0.1

DDL = """
CREATE TABLE IF NOT EXISTS team_task_idempotency (
    actor_id     INTEGER NOT NULL,
    client_token TEXT NOT NULL,
    status       TEXT NOT NULL,
    task_id      TEXT,
    request_hash TEXT,
    claim_id     TEXT,
    created_at   REAL NOT NULL,
    expires_at   REAL NOT NULL,
    PRIMARY KEY (actor_id, client_token)
);
CREATE INDEX IF NOT EXISTS idx_team_idem_expires
    ON team_task_idempotency(expires_at);
"""


class IdempotencyConflict(RuntimeError):
    """同 token 已绑定过不同内容：拒绝执行，也不回放旧任务。"""

    code = "TASK_IDEMPOTENCY_CONFLICT"

    def __init__(self, client_token: str) -> None:
        super().__init__(f"client_token {client_token} 已用于不同内容的任务")
        self.client_token = client_token


class IdempotencyBusy(RuntimeError):
    """同 token 的任务仍在执行：调用方应稍后查询，而不是再提交一次。"""

    code = "TASK_IDEMPOTENCY_BUSY"

    def __init__(self, client_token: str) -> None:
        super().__init__(f"client_token {client_token} 对应的任务正在执行")
        self.client_token = client_token


@dataclass
class IdempotencyClaim:
    """一次认领的结果。``task_id`` 由服务端在此处确定（不是调用方传入）。"""

    kind: str  # acquired / done / conflict / busy
    task_id: Optional[str] = None
    claim_id: Optional[str] = None


class TaskIdempotencyStore:
    """SQLite 幂等表。所有状态推进都是条件更新（认领凭证必须匹配）。"""

    def __init__(self, db_path: Optional[str] = None,
                 retention_seconds: Optional[float] = None,
                 lease_seconds: Optional[float] = None,
                 wait_seconds: Optional[float] = None) -> None:
        if not db_path:
            from config.settings import settings
            root = Path(getattr(settings, "DATA_DIR", "./data"))
            db_path = str(root / "team_idempotency.db")
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.retention_seconds = float(
            DEFAULT_RETENTION_SECONDS if retention_seconds is None else retention_seconds)
        self.lease_seconds = float(
            DEFAULT_LEASE_SECONDS if lease_seconds is None else lease_seconds)
        self.wait_seconds = float(
            DEFAULT_WAIT_SECONDS if wait_seconds is None else wait_seconds)
        conn = self._conn()
        try:
            conn.executescript(DDL)
            conn.commit()
        finally:
            conn.close()

    # ---------------- 连接 ----------------
    def _conn(self) -> sqlite3.Connection:
        conn = get_conn(self.db_path, busy_timeout_ms=15000)
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None  # 手动 BEGIN IMMEDIATE
        return conn

    @contextmanager
    def _tx(self):
        conn = self._conn()
        try:
            self._begin_immediate(conn)
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            conn.close()

    @staticmethod
    def _begin_immediate(conn: sqlite3.Connection, attempts: int = 3) -> None:
        last: Optional[sqlite3.OperationalError] = None
        for i in range(attempts):
            try:
                conn.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError as exc:
                text = str(exc).lower()
                if "locked" not in text and "busy" not in text:
                    raise
                last = exc
                time.sleep(0.05 * (i + 1))
        if last is not None:
            raise last

    # ---------------- 对外 ----------------
    def claim(self, actor_id: int, client_token: str, content_hash: str,
              new_task_id: str,
              lease_seconds: Optional[float] = None) -> IdempotencyClaim:
        """认领 token。

        - ``acquired``：本次负责执行，用返回的 ``task_id``（可能是上次崩溃留下的）；
        - ``done``：同内容已经成功过，直接复用返回的 ``task_id``；
        - ``conflict``：同 token 换了内容；
        - ``busy``：同 token 的任务仍在执行，等待窗口内没有结论。
        """
        token = str(client_token or "").strip()
        if not token:
            raise ValueError("client_token 不能为空")
        actor = int(actor_id)
        now = time.time()
        # 认领租约与任务租约保持一致：认领"活着"的判据不能比任务本身更久，
        # 否则任务已被判定中断，token 还锁着，重试只能拿到 BUSY。
        lease = float(self.lease_seconds if lease_seconds is None else lease_seconds)

        # 只清成功态过期行；IN_PROGRESS 过期行要留着复用它的 task_id，
        # 否则崩溃重试会另起一条任务（等于把"未完成的同一件事"再跑一遍）。
        self._purge_success(actor, token, now)

        claim_id = uuid.uuid4().hex
        try:
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO team_task_idempotency
                        (actor_id, client_token, status, task_id, request_hash,
                         claim_id, created_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (actor, token, STATUS_IN_PROGRESS, new_task_id, content_hash,
                     claim_id, now, now + lease),
                )
            return IdempotencyClaim("acquired", new_task_id, claim_id)
        except sqlite3.IntegrityError:
            pass

        deadline = now + self.wait_seconds
        while True:
            row = self._get(actor, token)
            if row is None:
                return IdempotencyClaim("busy")
            stored_hash = row.get("request_hash") or ""
            if stored_hash and stored_hash != content_hash:
                # 内容不同：无论上次是否完成都拒绝。静默接管会让"同 token
                # 换了输入"变成一条没人能解释的新任务。
                return IdempotencyClaim("conflict")
            if row["status"] == STATUS_SUCCESS:
                return IdempotencyClaim("done", row.get("task_id"))
            if float(row["expires_at"]) <= time.time():
                # 上个认领者失联：接管，并沿用它的 task_id 继续（attempt+1）
                takeover = uuid.uuid4().hex
                with self._tx() as conn:
                    changed = conn.execute(
                        """
                        UPDATE team_task_idempotency
                           SET claim_id=?, expires_at=?
                         WHERE actor_id=? AND client_token=? AND claim_id=?
                           AND status=?
                        """,
                        (takeover, time.time() + lease,
                         actor, token, row["claim_id"], STATUS_IN_PROGRESS),
                    ).rowcount
                if changed:
                    return IdempotencyClaim(
                        "acquired", row.get("task_id") or new_task_id, takeover)
                continue
            if time.time() >= deadline:
                return IdempotencyClaim("busy")
            time.sleep(_POLL_INTERVAL_SECONDS)

    def takeover(self, actor_id: int, client_token: str, content_hash: str,
                 new_task_id: str,
                 lease_seconds: Optional[float] = None) -> Optional[IdempotencyClaim]:
        """接管一个"认领还挂着、但任务已落终态"的 token。

        认领租约只防并发重复提交，不能比任务本身的终态判据更权威：任务已被
        恢复逻辑判成 interrupted/failed，重试就应该立即复用同一 task_id，
        而不是干等 60s 租约。内容指纹不一致仍然拒绝。
        """
        actor = int(actor_id)
        token = str(client_token or "").strip()
        lease = float(self.lease_seconds if lease_seconds is None else lease_seconds)
        row = self._get(actor, token)
        if not row:
            return None
        stored_hash = row.get("request_hash") or ""
        if stored_hash and stored_hash != content_hash:
            return IdempotencyClaim("conflict")
        if row["status"] == STATUS_SUCCESS:
            return IdempotencyClaim("done", row.get("task_id"))
        takeover_id = uuid.uuid4().hex
        with self._tx() as conn:
            changed = conn.execute(
                """
                UPDATE team_task_idempotency
                   SET claim_id=?, expires_at=?
                 WHERE actor_id=? AND client_token=? AND claim_id=? AND status=?
                """,
                (takeover_id, time.time() + lease, actor, token,
                 row["claim_id"], STATUS_IN_PROGRESS),
            ).rowcount
        if not changed:
            return None
        return IdempotencyClaim("acquired", row.get("task_id") or new_task_id,
                                takeover_id)

    def mark_success(self, actor_id: int, client_token: str, claim_id: str,
                     task_id: str) -> bool:
        """任务成功后把认领行推进成功态。认领凭证不匹配则不动（迟到的执行者）。"""
        if not claim_id:
            return False
        now = time.time()
        with self._tx() as conn:
            changed = conn.execute(
                """
                UPDATE team_task_idempotency
                   SET status=?, task_id=?, expires_at=?
                 WHERE actor_id=? AND client_token=? AND claim_id=? AND status=?
                """,
                (STATUS_SUCCESS, task_id, now + self.retention_seconds,
                 int(actor_id), str(client_token), claim_id, STATUS_IN_PROGRESS),
            ).rowcount
        return bool(changed)

    def release(self, actor_id: int, client_token: str, claim_id: str) -> None:
        """只释放"还没建立任务行"的认领（失败不缓存）。"""
        if not claim_id:
            return
        try:
            with self._tx() as conn:
                conn.execute(
                    """
                    DELETE FROM team_task_idempotency
                     WHERE actor_id=? AND client_token=? AND claim_id=? AND status=?
                    """,
                    (int(actor_id), str(client_token), claim_id,
                     STATUS_IN_PROGRESS),
                )
        except Exception as exc:  # noqa: BLE001 - 补偿失败不掩盖原异常
            logger.warning("释放幂等认领失败 token=%s: %s", client_token, exc)

    def peek(self, actor_id: int, client_token: str) -> Optional[Dict[str, Any]]:
        """只读查询（验收/排障用；不对调用方直接暴露）。"""
        return self._get(int(actor_id), str(client_token).strip())

    def purge_expired(self) -> int:
        conn = self._conn()
        try:
            return conn.execute(
                "DELETE FROM team_task_idempotency WHERE expires_at<=?",
                (time.time(),),
            ).rowcount
        finally:
            conn.close()

    # ---------------- 内部 ----------------
    def _get(self, actor_id: int, client_token: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM team_task_idempotency "
                "WHERE actor_id=? AND client_token=?",
                (actor_id, client_token),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def _purge_success(self, actor_id: int, client_token: str, now: float) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "DELETE FROM team_task_idempotency "
                "WHERE actor_id=? AND client_token=? AND status=? AND expires_at<=?",
                (actor_id, client_token, STATUS_SUCCESS, now),
            )
            conn.commit()
        finally:
            conn.close()
