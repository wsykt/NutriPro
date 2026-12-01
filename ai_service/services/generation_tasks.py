# -*- coding: utf-8 -*-
"""长任务（文章母稿生成）的登记、单飞、取消与恢复。

为什么需要这一层
--------------
母稿生成跑在 AI 服务、记录落在 Java 后端，一次生成最长可以跑到几分钟。
原来的 `/api/v1/articles/mother-draft` 是纯同步调用：Python 进程重启、请求被
中断、Java 读超时之后，**没有任何地方知道这条任务到底还在跑、已经挂了，
还是已经生成完只是没交出去**。前端因此只能一直转圈。

本模块把"生成"变成一条有持久状态、可查询、可取消、重启后可判定的任务：

状态机（终态只有四个：succeeded / failed / cancelled / interrupted）
    queued           已登记，等待并发槽位或即将启动子进程
      ├─ cancel_requested → cancelled        （排队中被取消）
      └─ running
    running          子进程正在跑
      ├─ succeeded                           子进程写出完整结果，且取消未被请求
      ├─ failed                              queue/exec 超时、模型失败、流水线异常
      ├─ cancel_requested → cancelled        用户取消，结果一律丢弃
      └─ interrupted                         进程重启/崩溃，且没有可用的完整结果
    interrupted / failed / cancelled → queued （同一 task_id 重试，attempt+1）

重启恢复判定（不猜、不静默丢弃）
    1. 任务状态仍是 queued/running/cancel_requested，且登记它的进程已经不在了；
    2. 如果 cancel_requested → cancelled（结果丢弃）；
    3. 否则看子进程是否已经写出完整 result.json（必须是完整流水线产出，
       不是半截 checkpoint）：
         - 有 → succeeded(recovered=true)，调用方可用同一 task_id 直接取回结果，
           不必重新生成、不会二次计费；
         - 没有 → interrupted，并给出 retryable / action 供前端显示"重新发起"。

取消语义
    取消 = 记录 cancel_requested + 杀掉子进程（Windows 用 taskkill /T /F 杀进程树）。
    提交成功这一步用条件更新 ``WHERE status='running'`` 完成：只要取消先落地，
    成功提交必然失败，结果文件会被删除。因此不存在"取消了但结果还是写回去"。

并发重复提交
    task_id 唯一 + SQLite 事务内 INSERT ... ON CONFLICT DO NOTHING：
    同一 task_id 的第二次并发请求只会拿到 409 TASK_ALREADY_RUNNING，
    不会启动第二份生成；成功过的同一输入再次提交则直接回放结果（replay）。
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import sqlite3
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from config.settings import settings
from utils.log_config import get_logger
from utils.sqlite_utils import get_conn

logger = get_logger("generation_task")

# ---------------- 状态与错误码（对外契约，前端/Java 据此给不同动作） ----------------
ST_QUEUED = "queued"
ST_RUNNING = "running"
ST_CANCEL_REQUESTED = "cancel_requested"
ST_SUCCEEDED = "succeeded"
ST_FAILED = "failed"
ST_CANCELLED = "cancelled"
ST_INTERRUPTED = "interrupted"

ACTIVE_STATUSES = (ST_QUEUED, ST_RUNNING, ST_CANCEL_REQUESTED)
TERMINAL_STATUSES = (ST_SUCCEEDED, ST_FAILED, ST_CANCELLED, ST_INTERRUPTED)

ERR_QUEUE_TIMEOUT = "QUEUE_TIMEOUT"
ERR_EXECUTION_TIMEOUT = "EXECUTION_TIMEOUT"
ERR_MODEL_FAILED = "MODEL_FAILED"
ERR_PIPELINE_ERROR = "PIPELINE_ERROR"
ERR_CANCELLED = "CANCELLED"
ERR_INTERRUPTED = "INTERRUPTED"
ERR_RESULT_MISSING = "RESULT_MISSING"
ERR_ALREADY_RUNNING = "TASK_ALREADY_RUNNING"
ERR_INPUT_CONFLICT = "TASK_INPUT_CONFLICT"
ERR_NOT_FOUND = "TASK_NOT_FOUND"

ACT_WAIT = "WAIT"
ACT_REUSE_RESULT = "REUSE_RESULT"
ACT_RETRY_SAME_TASK = "RETRY_SAME_TASK"
ACT_RETRY_NEW_TASK = "RETRY_NEW_TASK"
ACT_NONE = "NONE"

TASK_TYPE_MOTHER_DRAFT = "article_mother_draft"
# 多 Agent 底座的任务类型（docs/264）：复用同一套状态机、租约与恢复语义，
# 只是结果文件的必填字段不同（team 任务的结果挂在 result 下）。
TASK_TYPE_TEAM_CHAIN = "team_chain_v1"

# ---------------- 子态（sub_status）----------------
# 只承载"主状态表达不了、但调用方需要区分"的语义。**不参与**任何 claim /
# recover / cancel 判定——主状态机语义一字不变，子态只是附加标注。
#
# 合法取值（docs/265 M09 / C02 / C16）：
#   waiting_user    等待用户补充或确认（主状态仍是 running/queued）
#   waiting_review  产物已生成、等待人工审核（主状态通常仍 running）
#   partial         部分完成（产物可用但不完整，不得当完整结果交付）
#   unknown         执行结果未知（例如上游回包丢失，禁止自动重发）
#
# 迁移顺序（本轮只做存储与接口层）：
#   1. 加可空列（旧行读出 NULL，不写默认值）；
#   2. 读接口原样透传 sub_status，NULL 就是"没有子态"；
#   3. 写入方只在确有子态时调用 set_sub_status()，不得由主状态反推；
#   4. 恢复/取消/超时逻辑继续只看主状态，不看 sub_status。
SUB_WAITING_USER = "waiting_user"
SUB_WAITING_REVIEW = "waiting_review"
SUB_PARTIAL = "partial"
SUB_UNKNOWN = "unknown"
SUB_STATUSES = (SUB_WAITING_USER, SUB_WAITING_REVIEW, SUB_PARTIAL, SUB_UNKNOWN)

# 结果文件"算完整"的判据：缺这个字段就说明子进程没跑完，不能当成功。
RESULT_REQUIRED_KEYS = {
    TASK_TYPE_MOTHER_DRAFT: "article",
    TASK_TYPE_TEAM_CHAIN: "result",
}

_AI_SERVICE_ROOT = Path(__file__).resolve().parents[1]
_OWNER_STARTED_AT = time.time()
_OWNER_PID = os.getpid()
# 实例身份（2026-11-14）：PID 只能在单机单进程内区分实例；多 uvicorn worker
# 或跨机部署时 PID 会重复/复用，恢复判定必须靠"实例 ID + 心跳租约"。
_OWNER_INSTANCE_ID = uuid.uuid4().hex
_OWNER_HOST = socket.gethostname()
# 心跳超过该时长没更新，就认为持有者已失联（默认 90s；必须远大于
# heartbeat_interval，也要大于排队等待上限 AI_TASK_QUEUE_TIMEOUT）。
DEFAULT_LEASE_SECONDS = 90.0

DDL = """
CREATE TABLE IF NOT EXISTS generation_task (
    task_id            TEXT PRIMARY KEY,
    task_type          TEXT NOT NULL,
    input_hash         TEXT NOT NULL,
    status             TEXT NOT NULL,
    stage              TEXT,
    attempt            INTEGER NOT NULL DEFAULT 1,
    -- 发起该任务的请求 trace（2026-11-14）：只有 task_id 时也能找到
    -- 输入版本→执行→结果/失败 的那一行请求记录。
    trace_id           TEXT,
    owner_pid          INTEGER,
    owner_started_at   REAL,
    -- 多 worker / 跨机时 PID 不再唯一：实例 ID 判定"是不是本进程"，
    -- 心跳租约判定"原持有者是否还活着"。
    owner_instance_id  TEXT,
    owner_host         TEXT,
    worker_pid         INTEGER,
    created_at         REAL NOT NULL,
    started_at         REAL,
    heartbeat_at       REAL,
    finished_at        REAL,
    cancel_requested_at REAL,
    terminal_reason    TEXT,
    error_code         TEXT,
    error_message      TEXT,
    result_path        TEXT,
    result_sha256      TEXT,
    recovered          INTEGER NOT NULL DEFAULT 0,
    -- 子态（2026-11-15）：主状态机保持 7 态不变，把"等待用户 / 等待审核 /
    -- 部分完成 / 未知"放在可空子态里承载。旧数据读出为 NULL。
    sub_status         TEXT,
    -- 任务归属（C01）：task_id 由服务端生成后，查询侧必须能按 actor 判定
    -- "这是不是你的任务"。subject 是数据归属人，代管读取按 docs/203 矩阵判。
    owner_actor_id     INTEGER,
    owner_subject_id   INTEGER,
    -- 文章归属（2026-11-15）：母稿任务的对象级作用域。
    -- task_id 可由调用方指定时，仅凭全局内部令牌不足以判定"这条任务是不是
    -- 这篇文章的"；查询/取消必须带上同一个 article_id，否则按不存在处理。
    -- 旧数据补列后为 NULL，fail-closed（带 scope 的查询一律读不到）。
    article_id         INTEGER,
    payload_json       TEXT
);
CREATE INDEX IF NOT EXISTS idx_generation_task_status ON generation_task(status);
CREATE INDEX IF NOT EXISTS idx_generation_task_created ON generation_task(created_at);
"""


# ---------------- 进程存活判断 ----------------
def _pid_alive(pid: Optional[int]) -> bool:
    """跨平台判断 pid 是否还活着。拿不到权限/异常时按"未知"处理为存活。"""
    if not pid:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) == 0:
                return True  # 查不到退出码：不敢判定成"死了"
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_tree(pid: Optional[int]) -> bool:
    """杀掉子进程（含其子进程）。返回是否发出过终止动作。"""
    if not pid:
        return False
    if not _pid_alive(pid):
        return False
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True, timeout=15,
            )
            return True
        except Exception as exc:  # noqa: BLE001 - 杀不掉要留下记录，不能吞
            logger.warning("taskkill 失败 pid=%s: %s", pid, exc)
            return False
    try:
        os.killpg(os.getpgid(int(pid)), signal.SIGKILL)
        return True
    except Exception:  # noqa: BLE001
        try:
            os.kill(int(pid), signal.SIGKILL)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("kill 失败 pid=%s: %s", pid, exc)
            return False


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> str:
    """原子写 JSON（tmp + fsync + replace），返回文件 sha256。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    data = json.dumps(payload, ensure_ascii=False)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def fingerprint(payload: Dict[str, Any]) -> str:
    """输入指纹：同一 task_id 换了输入必须拒绝，不能把旧结果冒充新结果。"""
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def current_instance() -> Dict[str, Any]:
    """当前进程的实例身份。

    预算账本与任务台账必须用同一套身份判定归属，否则会出现"任务被判成中断、
    但它预扣的额度还挂在旧实例名下"的不一致。
    """
    return {
        "instance_id": _OWNER_INSTANCE_ID,
        "pid": _OWNER_PID,
        "host": _OWNER_HOST,
        "started_at": _OWNER_STARTED_AT,
    }


def _required_result_key(task_type: Optional[str]) -> str:
    return RESULT_REQUIRED_KEYS.get(str(task_type or ""), "article")


def _read_result(path: Path, required_key: str = "article") -> Optional[Dict[str, Any]]:
    """读取并校验结果文件。只有完整流水线产出才算结果，半截文件一律当不存在。"""
    try:
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if not isinstance(payload, dict):
            return None
        if payload.get("error"):
            return None
        if not str(payload.get(required_key) or "").strip():
            return None
        return payload
    except Exception as exc:  # noqa: BLE001
        logger.warning("结果文件不可读，按缺失处理 %s: %s", path, exc)
        return None


@dataclass
class ClaimResult:
    kind: str  # claimed / running / replay / conflict
    row: Dict[str, Any]


class GenerationTaskStore:
    """SQLite 任务底账。所有状态跳转都是条件更新，避免两个线程同时改。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        data_dir = Path(getattr(settings, "DATA_DIR", "./data"))
        if not data_dir.is_absolute():
            data_dir = (_AI_SERVICE_ROOT / data_dir).resolve()
        self.db_path = str(db_path or (data_dir / "generation_tasks.db"))
        # 任务底账的写锁竞争比其它库更集中（claim 用 BEGIN IMMEDIATE）：
        # 5s 的全局默认在多 worker 下偏短，这里允许单独调大。
        raw_timeout = os.getenv("GENERATION_TASK_DB_BUSY_TIMEOUT_MS", "15000")
        try:
            self.busy_timeout_ms = max(1000, int(raw_timeout))
        except ValueError:
            self.busy_timeout_ms = 15000
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = self._conn()
        try:
            conn.executescript(DDL)
            self._ensure_columns(conn)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection) -> None:
        """自愈式补列：旧库缺少后加字段时补上（否则新字段永远写不进去）。"""
        try:
            existing = {row[1] for row in conn.execute(
                "PRAGMA table_info(generation_task)").fetchall()}
        except sqlite3.Error:
            return
        if not existing:
            return
        additions = {
            "trace_id": "TEXT",
            "owner_instance_id": "TEXT",
            "owner_host": "TEXT",
            # 可空列：旧库补列后历史行仍是 NULL，不需要回填、也不会改变
            # 任何既有状态判定。
            "sub_status": "TEXT",
            "owner_actor_id": "INTEGER",
            "owner_subject_id": "INTEGER",
            # 对象级归属：旧库补列后历史行为 NULL，不会改变任何既有状态判定。
            "article_id": "INTEGER",
        }
        for column, ddl_type in additions.items():
            if column in existing:
                continue
            try:
                conn.execute(f"ALTER TABLE generation_task ADD COLUMN {column} {ddl_type}")
            except sqlite3.Error:
                pass

    def _conn(self) -> sqlite3.Connection:
        conn = get_conn(self.db_path, busy_timeout_ms=self.busy_timeout_ms)
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None  # 手动控制 BEGIN IMMEDIATE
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
        """BEGIN IMMEDIATE；锁等待超时后做有限重试，避免并发 claim 直接失败。

        ``busy_timeout`` 已经会等待，但多 worker 同时抢写锁时仍可能耗尽等待。
        这里只在 "locked/busy" 上重试，其它 SQL 错误原样抛出。
        """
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

    # ---------- 读 ----------
    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM generation_task WHERE task_id=?", (task_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def active_rows(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM generation_task WHERE status IN (?,?,?)",
                ACTIVE_STATUSES,
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def list_recent(self, limit: int = 20,
                    article_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            if article_id is None:
                rows = conn.execute(
                    "SELECT * FROM generation_task ORDER BY created_at DESC LIMIT ?",
                    (max(1, min(int(limit), 100)),),
                ).fetchall()
            else:
                # 带作用域时只返回该文章的任务：列表不能成为按 id 枚举的入口。
                rows = conn.execute(
                    "SELECT * FROM generation_task WHERE article_id=? "
                    "ORDER BY created_at DESC LIMIT ?",
                    (int(article_id), max(1, min(int(limit), 100))),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def terminal_rows_with_result_before(self, cutoff: float) -> List[Dict[str, Any]]:
        """终态、且结果文件仍登记着的过期任务（用于清理旧结果文件）。"""
        conn = self._conn()
        try:
            marks = ",".join("?" for _ in TERMINAL_STATUSES)
            rows = conn.execute(
                f"""
                SELECT * FROM generation_task
                WHERE status IN ({marks})
                  AND result_path IS NOT NULL
                  AND COALESCE(finished_at, created_at) < ?
                """,
                (*TERMINAL_STATUSES, cutoff),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ---------- 写 ----------
    def claim(self, task_id: str, task_type: str, input_hash: str,
              payload: Dict[str, Any], trace_id: Optional[str] = None,
              owner_actor_id: Optional[int] = None,
              owner_subject_id: Optional[int] = None,
              article_id: Optional[int] = None) -> ClaimResult:
        """原子占用 task_id。

        返回 kind：
        - claimed  本次调用拿到执行权（首次，或从终态重试）
        - running  同输入的另一次执行仍在进行（调用方应返回 409）
        - replay   同输入已经成功，结果可回放（不重复生成）
        - conflict 同 task_id 换了输入（调用方应返回 409）

        ``owner_actor_id`` / ``owner_subject_id`` 只在首次插入时写入；终态重试
        沿用原归属（``COALESCE``），避免恢复时被另一个 actor 悄悄改掉。

        ``article_id`` 是对象级归属：给了就要求与已存在的行一致。
        不一致（含历史行 NULL 对本次非 NULL）一律按 ``conflict`` 处理，
        不返回任何任务内容 —— 否则拿别人的 task_id 配同样的输入就能回放正文。
        """
        now = time.time()
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._tx() as conn:
            inserted = conn.execute(
                """
                INSERT INTO generation_task
                    (task_id, task_type, input_hash, status, stage, attempt,
                     owner_pid, owner_started_at, owner_instance_id, owner_host,
                     created_at, heartbeat_at, payload_json, trace_id,
                     owner_actor_id, owner_subject_id, article_id)
                VALUES (?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(task_id) DO NOTHING
                """,
                (task_id, task_type, input_hash, ST_QUEUED, "queued",
                 _OWNER_PID, _OWNER_STARTED_AT, _OWNER_INSTANCE_ID, _OWNER_HOST,
                 now, now, payload_json, trace_id,
                 owner_actor_id, owner_subject_id, article_id),
            ).rowcount
            if inserted:
                row = conn.execute(
                    "SELECT * FROM generation_task WHERE task_id=?", (task_id,)
                ).fetchone()
                return ClaimResult("claimed", dict(row))

            row = conn.execute(
                "SELECT * FROM generation_task WHERE task_id=?", (task_id,)
            ).fetchone()
            row = dict(row)
            # 对象级归属：只要有一方带 article_id，就要求完全一致。
            # - 历史行 NULL / 本次带 scope：不一致（fail-closed）
            # - 行有 scope / 本次不带：也不一致——否则无 scope 的 POST 重放
            #   就能读到带归属任务的内容
            if (article_id is not None or row.get("article_id") is not None) \
                    and row.get("article_id") != article_id:
                return ClaimResult("conflict", {})
            if row["input_hash"] != input_hash:
                return ClaimResult("conflict", row)
            if row["status"] in ACTIVE_STATUSES:
                return ClaimResult("running", row)
            if row["status"] == ST_SUCCEEDED:
                return ClaimResult("replay", row)

            # 终态重试：条件更新，防止两个重试请求同时把同一条任务重新跑起来
            attempt = int(row["attempt"]) + 1
            updated = conn.execute(
                """
                UPDATE generation_task SET
                    status=?, stage=?, attempt=?, owner_pid=?, owner_started_at=?,
                    owner_instance_id=?, owner_host=?,
                    worker_pid=NULL, started_at=NULL, heartbeat_at=?, finished_at=NULL,
                    cancel_requested_at=NULL, terminal_reason=NULL, error_code=NULL,
                    error_message=NULL, result_path=NULL, result_sha256=NULL,
                    recovered=0, payload_json=?, trace_id=COALESCE(?, trace_id),
                    owner_actor_id=COALESCE(owner_actor_id, ?),
                    owner_subject_id=COALESCE(owner_subject_id, ?),
                    article_id=COALESCE(article_id, ?)
                WHERE task_id=? AND status=? AND attempt=?
                """,
                (ST_QUEUED, "queued", attempt, _OWNER_PID, _OWNER_STARTED_AT,
                 _OWNER_INSTANCE_ID, _OWNER_HOST, now,
                 payload_json, trace_id, owner_actor_id, owner_subject_id, article_id,
                 task_id, row["status"], row["attempt"]),
            ).rowcount
            if not updated:
                # 被别的重试抢先了：重新读，按当前状态返回
                latest = dict(conn.execute(
                    "SELECT * FROM generation_task WHERE task_id=?", (task_id,)
                ).fetchone())
                return ClaimResult("running" if latest["status"] in ACTIVE_STATUSES
                                   else "replay", latest)
            latest = dict(conn.execute(
                "SELECT * FROM generation_task WHERE task_id=?", (task_id,)
            ).fetchone())
            return ClaimResult("claimed", latest)

    def mark_running(self, task_id: str, worker_pid: int, stage: str = "running") -> int:
        conn = self._conn()
        try:
            return conn.execute(
                """
                UPDATE generation_task SET status=?, stage=?, worker_pid=?,
                    started_at=COALESCE(started_at, ?), heartbeat_at=?
                WHERE task_id=? AND status=?
                """,
                (ST_RUNNING, stage, int(worker_pid), time.time(), time.time(),
                 task_id, ST_QUEUED),
            ).rowcount
        finally:
            conn.close()

    def heartbeat(self, task_id: str, stage: Optional[str] = None) -> None:
        conn = self._conn()
        try:
            if stage:
                conn.execute(
                    "UPDATE generation_task SET heartbeat_at=?, stage=?, "
                    "status=CASE WHEN status=? THEN ? ELSE status END "
                    "WHERE task_id=? AND status IN (?,?,?)",
                    (time.time(), stage, ST_QUEUED, ST_RUNNING,
                     task_id, *ACTIVE_STATUSES),
                )
            else:
                conn.execute(
                    "UPDATE generation_task SET heartbeat_at=? "
                    "WHERE task_id=? AND status IN (?,?,?)",
                    (time.time(), task_id, *ACTIVE_STATUSES),
                )
            conn.commit()
        finally:
            conn.close()

    def mark_cancel_requested(self, task_id: str) -> bool:
        conn = self._conn()
        try:
            changed = conn.execute(
                "UPDATE generation_task SET status=?, cancel_requested_at=? "
                "WHERE task_id=? AND status IN (?,?)",
                (ST_CANCEL_REQUESTED, time.time(), task_id, ST_QUEUED, ST_RUNNING),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def finalize_success(self, task_id: str, result_path: str,
                         result_sha256: str, recovered: bool = False) -> bool:
        """仅当状态仍是 running 时才允许成功（取消优先）。"""
        conn = self._conn()
        try:
            now = time.time()
            changed = conn.execute(
                """
                UPDATE generation_task SET status=?, stage='done', finished_at=?,
                    heartbeat_at=?, result_path=?, result_sha256=?, recovered=?,
                    terminal_reason=?, error_code=NULL, error_message=NULL
                WHERE task_id=? AND status=?
                """,
                (ST_SUCCEEDED, now, now, result_path, result_sha256,
                 1 if recovered else 0, "completed_after_restart" if recovered else None,
                 task_id, ST_RUNNING),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def finalize_terminal(self, task_id: str, status: str, error_code: str,
                          message: str, expected: Tuple[str, ...],
                          stage: str = "done", reason: Optional[str] = None) -> bool:
        conn = self._conn()
        try:
            now = time.time()
            marks = ",".join("?" for _ in expected)
            changed = conn.execute(
                f"""
                UPDATE generation_task SET status=?, stage=?, finished_at=?,
                    heartbeat_at=?, error_code=?, error_message=?, terminal_reason=?
                WHERE task_id=? AND status IN ({marks})
                """,
                (status, stage, now, now, error_code, (message or "")[:1000],
                 reason or error_code, task_id, *expected),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def set_sub_status(self, task_id: str, sub_status: Optional[str]) -> bool:
        """设置子态（可空）。合法取值见模块常量 ``SUB_STATUSES``。

        只改标注，不碰主状态、心跳、归属：恢复与取消逻辑看不到这个字段。
        """
        if sub_status is not None and sub_status not in SUB_STATUSES:
            raise ValueError(f"非法 sub_status：{sub_status}")
        conn = self._conn()
        try:
            changed = conn.execute(
                "UPDATE generation_task SET sub_status=? WHERE task_id=?",
                (sub_status, task_id),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def clear_result(self, task_id: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE generation_task SET result_path=NULL, result_sha256=NULL "
                "WHERE task_id=?",
                (task_id,),
            )
            conn.commit()
        finally:
            conn.close()


class TaskAlreadyRunning(RuntimeError):
    code = ERR_ALREADY_RUNNING

    def __init__(self, task_id: str, row: Dict[str, Any]) -> None:
        super().__init__(f"任务 {task_id} 正在执行（状态 {row.get('status')}）")
        self.task_id = task_id
        self.row = row
        self.code = ERR_ALREADY_RUNNING


class TaskInputConflict(RuntimeError):
    code = ERR_INPUT_CONFLICT

    def __init__(self, task_id: str) -> None:
        super().__init__(f"任务 {task_id} 已有不同输入的记录，拒绝覆盖")
        self.task_id = task_id
        self.code = ERR_INPUT_CONFLICT


class TaskResultMissing(RuntimeError):
    code = ERR_RESULT_MISSING

    def __init__(self, task_id: str) -> None:
        super().__init__(f"任务 {task_id} 标记为成功但结果文件缺失")
        self.task_id = task_id
        self.code = ERR_RESULT_MISSING


class TaskCancelled(RuntimeError):
    code = ERR_CANCELLED

    def __init__(self, task_id: str) -> None:
        super().__init__(f"任务 {task_id} 已被取消")
        self.task_id = task_id
        self.code = ERR_CANCELLED


class TaskExecutionTimeout(RuntimeError):
    code = ERR_EXECUTION_TIMEOUT

    def __init__(self, task_id: str, timeout: float) -> None:
        super().__init__(f"任务 {task_id} 执行超时（{timeout:.0f}s）")
        self.task_id = task_id
        self.code = ERR_EXECUTION_TIMEOUT


class GenerationFailed(RuntimeError):
    """生成失败（模型失败 / 流水线异常）。带上子进程的错误详情供上游展示。"""

    def __init__(self, message: str, code: str = ERR_MODEL_FAILED,
                 payload: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload or {}


class GenerationTaskService:
    """任务执行与监督。真正的生成跑在子进程里，父进程只做登记/心跳/取消/终态判定。"""

    def __init__(self, store: Optional[GenerationTaskStore] = None,
                 timeout: Optional[float] = None,
                 runner_cmd: Optional[List[str]] = None,
                 poll_interval: float = 0.2,
                 heartbeat_interval: float = 1.0,
                 result_root: Optional[str] = None,
                 clock: Optional[Callable[[], float]] = None) -> None:
        self.store = store or GenerationTaskStore()
        self.timeout = float(
            timeout if timeout is not None
            else os.getenv("GENERATION_TASK_TIMEOUT", "600")
        )
        # 只用于执行超时判定；心跳/取消检查仍用真实时间，避免注入时钟后
        # 心跳停摆掩盖真实行为。测试注入可控时钟以摆脱墙钟依赖。
        self._clock = clock or time.time
        self.runner_cmd = runner_cmd
        self.poll_interval = poll_interval
        self.heartbeat_interval = heartbeat_interval
        data_dir = Path(getattr(settings, "DATA_DIR", "./data"))
        if not data_dir.is_absolute():
            data_dir = (_AI_SERVICE_ROOT / data_dir).resolve()
        self.result_root = Path(
            result_root or os.getenv("GENERATION_TASK_RESULT_ROOT")
            or (data_dir / "generation-tasks")
        )
        self._lock = threading.Lock()
        self._procs: Dict[str, subprocess.Popen] = {}
        try:
            self.lease_seconds = max(
                10.0, float(os.getenv("GENERATION_TASK_LEASE_SECONDS",
                                      str(DEFAULT_LEASE_SECONDS))))
        except ValueError:
            self.lease_seconds = DEFAULT_LEASE_SECONDS
        self.recovered = self.recover_stale()
        if self.recovered:
            logger.warning("启动恢复：%s 条中断任务已判定终态 %s",
                           len(self.recovered), self.recovered)
        # 启动时清一次过期结果文件：不清理会让 data 目录无限增长
        self.cleaned = self.cleanup_expired()
        if self.cleaned["rows"]:
            logger.info("启动清理：%s 条过期任务结果已删除（记录保留）", self.cleaned["rows"])

    # ---------- 路径 ----------
    def _run_dir(self, task_id: str, attempt: int) -> Path:
        return self.result_root / task_id / f"attempt-{attempt}"

    def _result_path(self, task_id: str, attempt: int) -> Path:
        return self._run_dir(task_id, attempt) / "result.json"

    # ---------- 恢复 ----------
    def _is_own_row(self, row: Dict[str, Any]) -> bool:
        """这条记录是否由当前进程实例登记。

        优先用实例 ID：多 worker / 跨机时 PID 会重复，不能拿 PID 认自己。
        旧记录没有实例 ID 时退回 PID + 启动时刻（兼容历史数据）。
        """
        instance_id = row.get("owner_instance_id")
        if instance_id:
            return instance_id == _OWNER_INSTANCE_ID
        return (
            row.get("owner_pid") == _OWNER_PID
            and abs(float(row.get("owner_started_at") or 0) - _OWNER_STARTED_AT) < 1e-6
        )

    def _lease_active(self, row: Dict[str, Any], now: Optional[float] = None) -> bool:
        """心跳租约是否仍有效。

        心跳是跨进程/跨机唯一可靠的存活信号：原持有者每个 heartbeat_interval
        更新一次；只要还在租约内就说明有实例在管，不能抢它的任务。
        """
        heartbeat = row.get("heartbeat_at")
        if heartbeat is None:
            return False
        return (now if now is not None else time.time()) - float(heartbeat) < self.lease_seconds

    @staticmethod
    def _owner_on_local_host(row: Dict[str, Any]) -> bool:
        """worker_pid 是否属于本机。

        跨机部署时对远程 PID 执行 taskkill/kill 可能误杀本机无关进程，
        因此只有同一台机器（或历史记录没有 host 字段）才允许杀子进程。
        """
        owner_host = row.get("owner_host")
        return not owner_host or owner_host == _OWNER_HOST

    def recover_stale(self) -> List[Dict[str, Any]]:
        """把"持有者已失联"的活动任务判定成终态。

        判定顺序：取消优先 → 有完整结果则 recovered 成功 → 否则 interrupted。
        是否"失联"以心跳租约为准，不再以 owner PID 是否存活为准：
        PID 会在多 worker / 跨机 / PID 复用时产生误判（docs/215 已知边界）。
        """
        recovered: List[Dict[str, Any]] = []
        now = time.time()
        for row in self.store.active_rows():
            if self._is_own_row(row):
                continue
            if self._lease_active(row, now):
                continue  # 另一个实例仍在心跳，别抢
            task_id = row["task_id"]
            attempt = int(row.get("attempt") or 1)
            result_path = self._result_path(task_id, attempt)
            payload = _read_result(result_path, _required_result_key(row["task_type"]))

            # 遗留子进程如果是孤儿，先杀掉，避免"没人收结果还在烧模型"。
            # 只杀本机 PID：跨机 PID 没有可比性。
            if self._owner_on_local_host(row):
                _kill_tree(row.get("worker_pid"))

            if row["status"] == ST_CANCEL_REQUESTED:
                if result_path.exists():
                    result_path.unlink(missing_ok=True)
                self.store.clear_result(task_id)
                self.store.finalize_terminal(
                    task_id, ST_CANCELLED, ERR_CANCELLED,
                    "cancel_requested_before_restart", (ST_CANCEL_REQUESTED,),
                    stage="cancelled", reason="cancel_requested_before_restart",
                )
                recovered.append({"task_id": task_id, "status": ST_CANCELLED})
                continue

            if payload is not None:
                sha = hashlib.sha256(
                    json.dumps(payload, ensure_ascii=False).encode("utf-8")
                ).hexdigest()
                ok = self.store.finalize_success(
                    task_id, str(result_path), sha, recovered=True,
                )
                recovered.append({
                    "task_id": task_id,
                    "status": ST_SUCCEEDED if ok else ST_INTERRUPTED,
                    "recovered": True,
                })
                continue

            self.store.finalize_terminal(
                task_id, ST_INTERRUPTED, ERR_INTERRUPTED,
                "service_restart_before_result_committed",
                (ST_QUEUED, ST_RUNNING),
                stage="interrupted",
                reason="service_restart_before_result_committed",
            )
            recovered.append({"task_id": task_id, "status": ST_INTERRUPTED})
        return recovered

    # ---------- 清理 ----------
    def cleanup_expired(self, retention_days: Optional[float] = None) -> Dict[str, int]:
        """删除过期终态任务的结果文件，**保留终态行**（docs/215 缺口 4）。

        - 只处理终态且已过保留期的任务；活动任务永远不动；
        - 只删 ``result_root`` 之下的文件：``result_path`` 来自数据库，仍要
          做边界检查，避免脏数据/人为篡改删到数据目录之外；
        - 行保留、只把 ``result_path`` 清空：过期后同一 task_id 重试会得到
          明确的 ``RESULT_MISSING``，而不是"文件悄悄没了"。

        :param retention_days: 覆盖配置的保留天数；``0`` 表示本次不清理。
        """
        days = float(getattr(settings, "GENERATION_TASK_RETENTION_DAYS", 30)
                     if retention_days is None else retention_days)
        stats = {"rows": 0, "files": 0}
        if days <= 0:
            return stats
        cutoff = time.time() - days * 86400
        root = self.result_root.resolve()
        for row in self.store.terminal_rows_with_result_before(cutoff):
            task_id = row["task_id"]
            raw = row.get("result_path") or ""
            path = Path(raw)
            try:
                path.resolve().relative_to(root)
            except (ValueError, OSError):
                logger.warning("跳过 result_root 之外的结果文件 task_id=%s path=%s", task_id, raw)
                continue
            try:
                if path.exists():
                    path.unlink()
                    stats["files"] += 1
                parent = path.parent
                if parent != root and parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError as exc:  # noqa: BLE001 - 删不掉要留记录，下轮再试
                logger.warning("清理结果文件失败 task_id=%s path=%s: %s", task_id, raw, exc)
                continue
            self.store.clear_result(task_id)
            stats["rows"] += 1
        return stats

    # ---------- 对外：执行 ----------
    def run_mother_draft(self, task_id: str, *, topic: str, group: str,
                         persona: str, keywords: Optional[List[str]] = None,
                         food_ids: Optional[List[str]] = None,
                         trace_id: Optional[str] = None,
                         article_id: Optional[int] = None) -> Dict[str, Any]:
        task_id = str(task_id or "").strip()
        if not task_id:
            raise ValueError("task_id 不能为空")
        payload = {
            "task_type": TASK_TYPE_MOTHER_DRAFT,
            "topic": topic, "group": group, "persona": persona,
            "keywords": list(keywords or []),
            "food_ids": list(food_ids or []),
        }
        return self.run_task(task_id, TASK_TYPE_MOTHER_DRAFT, payload,
                             trace_id=trace_id, article_id=article_id)

    def run_task(self, task_id: str, task_type: str, payload: Dict[str, Any],
                 trace_id: Optional[str] = None,
                 owner_actor_id: Optional[int] = None,
                 owner_subject_id: Optional[int] = None,
                 article_id: Optional[int] = None) -> Dict[str, Any]:
        """通用任务执行（复用同一状态机 / 租约 / 恢复）。

        ``payload`` 必须自带 ``task_type`` 字段且与参数一致——输入指纹算的是
        整个 payload，恢复时若任务类型被悄悄换掉，会得到 TASK_INPUT_CONFLICT
        而不是拿旧结果冒充新任务。

        ``owner_actor_id`` / ``owner_subject_id`` 是可选的归属标注：查询侧据此
        判定"谁能看这条任务"，不参与状态机判定。

        ``article_id`` 是文章维度的对象级归属，同样不参与状态机判定，只用于
        查询/取消时的作用域校验（见 ``claim``）。
        """
        task_id = str(task_id or "").strip()
        if not task_id:
            raise ValueError("task_id 不能为空")
        required_key = _required_result_key(task_type)
        input_hash = fingerprint(payload)
        claim = self.store.claim(task_id, task_type, input_hash,
                                 payload, trace_id=trace_id,
                                 owner_actor_id=owner_actor_id,
                                 owner_subject_id=owner_subject_id,
                                 article_id=article_id)

        if claim.kind == "running":
            raise TaskAlreadyRunning(task_id, claim.row)
        if claim.kind == "conflict":
            raise TaskInputConflict(task_id)
        if claim.kind == "replay":
            result = _read_result(Path(claim.row.get("result_path") or ""),
                                  required_key)
            if result is None:
                self.store.finalize_terminal(
                    task_id, ST_FAILED, ERR_RESULT_MISSING,
                    "succeeded_but_result_file_missing", (ST_SUCCEEDED,),
                )
                raise TaskResultMissing(task_id)
            return {
                "task_id": task_id, "status": ST_SUCCEEDED, "replayed": True,
                "recovered": bool(claim.row.get("recovered")),
                "result": result,
            }

        attempt = int(claim.row.get("attempt") or 1)
        return self._execute(task_id, attempt, payload, task_type=task_type,
                             required_key=required_key)

    def _execute(self, task_id: str, attempt: int, payload: Dict[str, Any],
                 task_type: str = TASK_TYPE_MOTHER_DRAFT,
                 required_key: str = "article") -> Dict[str, Any]:
        from services.async_task_service import (
            async_task_service, TaskQueueTimeoutError,
        )

        # 1) 有界准入：排队超时与执行超时必须是不同状态
        try:
            async_task_service._acquire_slot(
                async_task_service._queue_timeout, task_type=task_type)
        except TaskQueueTimeoutError as exc:
            self.store.finalize_terminal(
                task_id, ST_FAILED, ERR_QUEUE_TIMEOUT, str(exc),
                (ST_QUEUED,), stage="queue_timeout",
            )
            raise

        proc: Optional[subprocess.Popen] = None
        log_fh = None
        try:
            run_dir = self._run_dir(task_id, attempt)
            run_dir.mkdir(parents=True, exist_ok=True)
            result_path = run_dir / "result.json"
            job_path = run_dir / "job.json"
            log_path = run_dir / "runner.log"
            _atomic_write_json(job_path, {**payload, "task_id": task_id,
                                          "attempt": attempt,
                                          "result_path": str(result_path)})

            cmd = list(self.runner_cmd) if self.runner_cmd else [
                sys.executable, "-m", "tasks.mother_draft_runner",
            ]
            cmd.append(str(job_path))
            log_fh = open(log_path, "ab")
            proc = subprocess.Popen(
                cmd, cwd=str(_AI_SERVICE_ROOT), stdout=log_fh, stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, start_new_session=(os.name != "nt"),
            )
            with self._lock:
                self._procs[task_id] = proc

            started = self.store.mark_running(task_id, proc.pid)
            if not started:
                # 启动前就被取消
                _kill_tree(proc.pid)
                self._discard(run_dir, result_path)
                self.store.finalize_terminal(
                    task_id, ST_CANCELLED, ERR_CANCELLED, "cancelled_before_start",
                    (ST_CANCEL_REQUESTED,), stage="cancelled", reason="cancelled_before_start",
                )
                raise TaskCancelled(task_id)

            deadline = self._clock() + self.timeout
            last_beat = 0.0
            last_status_check = 0.0
            while True:
                rc = proc.poll()
                now = time.time()
                if now - last_beat >= self.heartbeat_interval:
                    self.store.heartbeat(task_id, stage="running")
                    last_beat = now
                if now - last_status_check >= 0.5:
                    row = self.store.get(task_id)
                    last_status_check = now
                    if row and row["status"] == ST_CANCEL_REQUESTED:
                        _kill_tree(proc.pid)
                        try:
                            proc.wait(timeout=10)
                        except Exception:  # noqa: BLE001
                            pass
                        self._discard(run_dir, result_path)
                        self.store.finalize_terminal(
                            task_id, ST_CANCELLED, ERR_CANCELLED, "user_cancelled",
                            (ST_CANCEL_REQUESTED,), stage="cancelled", reason="user_cancelled",
                        )
                        raise TaskCancelled(task_id)
                if rc is not None:
                    break
                if self._clock() > deadline:
                    _kill_tree(proc.pid)
                    try:
                        proc.wait(timeout=10)
                    except Exception:  # noqa: BLE001
                        pass
                    self._discard(run_dir, result_path)
                    if not self.store.finalize_terminal(
                            task_id, ST_FAILED, ERR_EXECUTION_TIMEOUT,
                            f"执行超过 {self.timeout:.0f}s 被终止", (ST_RUNNING,),
                            stage="timeout", reason="execution_timeout"):
                        # 取消与超时同时发生：取消优先，不能把失败盖在取消上
                        self._finalize_cancelled(task_id, run_dir, result_path)
                        raise TaskCancelled(task_id)
                    raise TaskExecutionTimeout(task_id, self.timeout)
                time.sleep(self.poll_interval)

            if rc == 0:
                result = _read_result(result_path, required_key)
                if result is None:
                    if not self.store.finalize_terminal(
                            task_id, ST_FAILED, ERR_RESULT_MISSING,
                            "子进程退出码 0 但结果不完整", (ST_RUNNING,), stage="failed"):
                        self._finalize_cancelled(task_id, run_dir, result_path)
                        raise TaskCancelled(task_id)
                    raise TaskResultMissing(task_id)
                sha = hashlib.sha256(
                    json.dumps(result, ensure_ascii=False).encode("utf-8")
                ).hexdigest()
                committed = self.store.finalize_success(task_id, str(result_path), sha)
                if not committed:
                    # 取消先落地：结果一律丢弃，绝不写回
                    self._discard(run_dir, result_path)
                    self.store.finalize_terminal(
                        task_id, ST_CANCELLED, ERR_CANCELLED,
                        "cancelled_before_commit", (ST_CANCEL_REQUESTED,),
                        stage="cancelled", reason="cancelled_before_commit",
                    )
                    raise TaskCancelled(task_id)
                return {"task_id": task_id, "status": ST_SUCCEEDED,
                        "replayed": False, "recovered": False, "result": result}

            error_payload = None
            try:
                if result_path.exists():
                    with open(result_path, "r", encoding="utf-8") as fh:
                        error_payload = json.load(fh)
            except Exception:  # noqa: BLE001
                error_payload = None
            message = ""
            if isinstance(error_payload, dict):
                message = str(error_payload.get("error") or "")[:800]
            if not message:
                message = self._log_tail(run_dir / "runner.log")
            error_code = ERR_MODEL_FAILED if rc == 2 else ERR_PIPELINE_ERROR
            # 子进程可以给出更具体的错误码（如 BUDGET_TASK_EXHAUSTED）：
            # 预算耗尽不是"模型失败"，调用方要按 code 区分是否重试。
            explicit_code = ""
            if isinstance(error_payload, dict):
                candidate = str(error_payload.get("error_code") or "").strip()
                if candidate.isupper() and len(candidate) <= 64:
                    explicit_code = candidate
            if explicit_code:
                error_code = explicit_code
            if not self.store.finalize_terminal(
                    task_id, ST_FAILED, error_code,
                    message or f"子进程异常退出（code={rc}）", (ST_RUNNING,),
                    stage="failed"):
                # 取消先落地（子进程被取消杀死后退出码非 0）：取消优先
                self._finalize_cancelled(task_id, run_dir, result_path)
                raise TaskCancelled(task_id)
            raise GenerationFailed(
                message or f"生成失败（code={rc}）", error_code,
                error_payload if isinstance(error_payload, dict) else {},
            )
        finally:
            # 确保任何异常路径都不会留下"running"
            row = self.store.get(task_id)
            if row and row["status"] in ACTIVE_STATUSES:
                self.store.finalize_terminal(
                    task_id, ST_INTERRUPTED, ERR_INTERRUPTED,
                    "supervisor_exception", (row["status"],), stage="interrupted",
                )
            if proc is not None and proc.poll() is None:
                _kill_tree(proc.pid)
            if log_fh is not None:
                log_fh.close()
            with self._lock:
                self._procs.pop(task_id, None)
            try:
                async_task_service._release_slot()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _log_tail(path: Path, limit: int = 600) -> str:
        try:
            data = path.read_text(encoding="utf-8", errors="replace")
            return data[-limit:].strip()
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _discard(run_dir: Path, result_path: Path) -> None:
        """取消/超时后删除结果，避免半截或已生成的结果被当成完成。"""
        try:
            result_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            tmp = result_path.with_name(result_path.name + ".tmp")
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass

    def _finalize_cancelled(self, task_id: str, run_dir: Path,
                            result_path: Path) -> None:
        """取消与超时/失败竞态时的收尾：取消优先，失败原因不覆盖取消。

        走到这里说明状态已经不在 `running`（通常是 cancel 先落成
        `cancel_requested`），因此条件更新的期望态是 `cancel_requested`，
        而不是 `running`。
        """
        self._discard(run_dir, result_path)
        self.store.clear_result(task_id)
        self.store.finalize_terminal(
            task_id, ST_CANCELLED, ERR_CANCELLED, "cancelled_before_commit",
            (ST_CANCEL_REQUESTED,), stage="cancelled",
            reason="cancelled_before_commit",
        )

    # ---------- 对外：取消 / 查询 ----------
    def cancel(self, task_id: str) -> Optional[Dict[str, Any]]:
        row = self.store.get(task_id)
        if not row:
            return None
        if row["status"] in TERMINAL_STATUSES:
            return row
        changed = self.store.mark_cancel_requested(task_id)
        worker_pid = row.get("worker_pid")
        if worker_pid and self._owner_on_local_host(row):
            _kill_tree(int(worker_pid))
        # 有实例在管（本进程或心跳仍有效的其它 worker）时，由它的监督循环收尾；
        # 否则说明持有者已失联，这里直接落终态，避免取消请求永远停在活动态。
        supervisor_alive = self._is_own_row(row) or self._lease_active(row)
        if not supervisor_alive:
            # 没有父进程来收尾（例如服务重启后的遗留任务）：直接落终态
            self.store.clear_result(task_id)
            self.store.finalize_terminal(
                task_id, ST_CANCELLED, ERR_CANCELLED, "user_cancelled_no_supervisor",
                (ST_CANCEL_REQUESTED,), stage="cancelled",
            )
        return self.store.get(task_id)

    def status(self, task_id: str, include_result: bool = False,
               article_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """任务视图。

        带了 ``article_id`` 就是母稿路由的作用域查询：行内归属必须与它一致，
        否则返回 ``None``（调用方按"不存在"响应，无法探测任务是否存在）。
        不带时保持原语义，由上层（如团队 dispatch）自行判定归属。
        """
        row = self.store.get(task_id)
        if not row:
            return None
        if article_id is not None and row.get("article_id") != article_id:
            logger.warning(
                f"任务查询不在文章作用域内 task_id={task_id} "
                f"article={article_id} owner_article={row.get('article_id')}")
            return None
        return self._view(row, include_result=include_result)

    def _view(self, row: Dict[str, Any], include_result: bool = False) -> Dict[str, Any]:
        created = row.get("created_at")
        started = row.get("started_at")
        finished = row.get("finished_at")
        # 队列等待 = 从入队到真正开始执行；执行耗时 = 开始到终态。
        # 两者分开才能回答"慢在排队还是慢在执行"。
        queue_ms = int((started - created) * 1000) if started and created else None
        exec_ms = int((finished - started) * 1000) if finished and started else None
        view = {
            "task_id": row["task_id"],
            "task_type": row["task_type"],
            "status": row["status"],
            # 子态：可空。旧数据（无此列时补列）读出来就是 None。
            "sub_status": row.get("sub_status"),
            "stage": row.get("stage"),
            "attempt": row.get("attempt"),
            "action": self._action_for(row),
            "retryable": row["status"] in (ST_FAILED, ST_INTERRUPTED, ST_CANCELLED),
            "recovered": bool(row.get("recovered")),
            "error_code": row.get("error_code"),
            "error_message": row.get("error_message"),
            "terminal_reason": row.get("terminal_reason"),
            "trace_id": row.get("trace_id"),
            "queue_ms": queue_ms,
            "exec_ms": exec_ms,
            "created_at": row.get("created_at"),
            "started_at": row.get("started_at"),
            "heartbeat_at": row.get("heartbeat_at"),
            "finished_at": row.get("finished_at"),
            "cancel_requested_at": row.get("cancel_requested_at"),
        }
        if include_result and row["status"] == ST_SUCCEEDED:
            view["result_available"] = _read_result(
                Path(row.get("result_path") or ""),
                _required_result_key(row.get("task_type")),
            ) is not None
        return view

    @staticmethod
    def _action_for(row: Dict[str, Any]) -> str:
        status = row["status"]
        if status in ACTIVE_STATUSES:
            return ACT_WAIT
        if status == ST_SUCCEEDED:
            return ACT_REUSE_RESULT
        if status == ST_FAILED:
            return ACT_RETRY_SAME_TASK
        if status == ST_INTERRUPTED:
            return ACT_RETRY_SAME_TASK
        if status == ST_CANCELLED:
            return ACT_RETRY_NEW_TASK
        return ACT_NONE

    def list_recent(self, limit: int = 20,
                    article_id: Optional[int] = None) -> List[Dict[str, Any]]:
        return [self._view(row) for row in self.store.list_recent(limit, article_id)]

    def shutdown(self) -> None:
        """服务正常退出：终止子进程并如实标记中断（不假装成功、不静默丢弃）。"""
        with self._lock:
            procs = list(self._procs.items())
        for task_id, proc in procs:
            _kill_tree(proc.pid)
            self.store.finalize_terminal(
                task_id, ST_INTERRUPTED, ERR_INTERRUPTED,
                "service_shutdown", (ST_QUEUED, ST_RUNNING, ST_CANCEL_REQUESTED),
                stage="interrupted",
            )


_service: Optional[GenerationTaskService] = None
_service_lock = threading.Lock()


def get_generation_task_service() -> GenerationTaskService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = GenerationTaskService()
    return _service
