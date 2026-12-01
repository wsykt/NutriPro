# -*- coding: utf-8 -*-
"""工作流 run 的持久化（三张表）。

为什么单独一个库
----------------
任务台账（``generation_tasks.db``）记录"每个角色一个任务"；workflow run 记录
"这条编排走到哪一步、用的哪份计划、人工复核过没有"。两者生命周期不同，
放在一起会让任务台账承担它不负责的语义。

写失败必须是可识别的结局
------------------------
``create`` / ``upsert_step`` / ``finish`` 任何一处抛 ``RunStoreError``，协调器
都必须停下并如实报 ``RUN_STORE_WRITE_FAILED``：不能假装 run 已存在，也不能
在"任务已经派发、run 行没写"时继续往下跑。重试路径靠幂等 token 取回同一任务，
不重新调用模型。
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from config.settings import settings

ERR_RUN_STORE_WRITE_FAILED = "RUN_STORE_WRITE_FAILED"

_RUN_COLUMNS = {
    "status", "display_state", "stage", "revision_count", "result_json",
    "summary_json", "error_code", "message", "finished_at", "updated_at",
    "plan_json", "plan_digest", "chain_id", "client_token",
    "workflow_version", "profile_version", "rule_version",
    "budget_snapshot_json",
}

_STEP_COLUMNS = {
    "role_id", "status", "state", "task_id", "token", "payload_json",
    "payload_fingerprint", "output_json", "blockers_json", "artifact_valid",
    "publishable", "error_code", "error_message", "attempt", "updated_at",
}


class RunStoreError(RuntimeError):
    """持久化失败（磁盘/锁/约束）。协调器据此停止并保留可恢复状态。"""

    code = ERR_RUN_STORE_WRITE_FAILED

    def __init__(self, operation: str, detail: str) -> None:
        super().__init__(f"工作流 run 写入失败（{operation}）：{detail}")
        self.operation = operation
        self.code = ERR_RUN_STORE_WRITE_FAILED


class WorkflowRunStore:
    """SQLite 三表：run / step / review。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        data_dir = Path(getattr(settings, "DATA_DIR", "./data"))
        if not data_dir.is_absolute():
            data_dir = (Path(__file__).resolve().parents[2] / data_dir).resolve()
        self.db_path = str(db_path or (data_dir / "team_workflows.db"))
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    # ---------------- 基础设施 ----------------

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _session(self):
        """一次事务一个连接：退出时先提交/回滚，再确定关闭。

        ``with sqlite3.connect(...)`` 只负责提交，不关闭连接；在 Windows 上
        残留句柄会让临时库无法删除/改名（WinError 32）。这里显式 close。
        """
        conn = self._conn()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        with self._session() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS team_workflow_run (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    entry TEXT NOT NULL,
                    actor_id INTEGER,
                    subject_id INTEGER,
                    status TEXT NOT NULL,
                    display_state TEXT NOT NULL,
                    stage TEXT,
                    chain_id TEXT,
                    plan_json TEXT NOT NULL,
                    plan_digest TEXT NOT NULL,
                    revision_count INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT,
                    summary_json TEXT,
                    error_code TEXT,
                    message TEXT,
                    client_token TEXT,
                    workflow_version TEXT,
                    profile_version TEXT,
                    rule_version TEXT,
                    budget_snapshot_json TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS ux_team_workflow_run_token
                    ON team_workflow_run (actor_id, client_token);
                CREATE TABLE IF NOT EXISTS team_workflow_step (
                    run_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    role_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    state TEXT,
                    task_id TEXT,
                    token TEXT,
                    payload_json TEXT,
                    payload_fingerprint TEXT,
                    output_json TEXT,
                    blockers_json TEXT,
                    artifact_valid INTEGER NOT NULL DEFAULT 0,
                    publishable INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    error_message TEXT,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (run_id, revision, step_id)
                );
                CREATE TABLE IF NOT EXISTS team_workflow_review (
                    review_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    actor_id INTEGER NOT NULL,
                    decision TEXT NOT NULL,
                    note TEXT,
                    created_at REAL NOT NULL,
                    content_sha256 TEXT,
                    content_version TEXT,
                    evidence_version TEXT,
                    evidence_pack_id TEXT,
                    evidence_digest TEXT,
                    source_status_digest TEXT,
                    claim_snapshot_json TEXT,
                    gate_snapshot_json TEXT,
                    review_scope TEXT NOT NULL DEFAULT 'coordinator_adoption',
                    professional_reviewer TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    invalidated_reason TEXT,
                    invalidated_at REAL
                );
                CREATE TABLE IF NOT EXISTS team_workflow_claim_review (
                    review_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    claim_id TEXT NOT NULL,
                    actor_id INTEGER NOT NULL,
                    decision TEXT NOT NULL,
                    reason TEXT,
                    content_sha256 TEXT NOT NULL,
                    content_version TEXT,
                    evidence_version TEXT,
                    claim_fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    invalidated_reason TEXT,
                    created_at REAL NOT NULL,
                    superseded_at REAL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS ux_team_workflow_claim_review_active
                    ON team_workflow_claim_review (run_id, claim_id)
                    WHERE status = 'active';
                """
            )
            # 旧库平滑补列：只补缺失列，不 backfill、不改既有数据。
            existing = {row[1] for row in conn.execute(
                "PRAGMA table_info(team_workflow_run)")}
            for column in ("workflow_version", "profile_version",
                           "rule_version", "budget_snapshot_json"):
                if column not in existing:
                    conn.execute(
                        f"ALTER TABLE team_workflow_run ADD COLUMN {column} TEXT")

            # P07：复核记录绑定正文/证据版本。旧库平滑补列，默认 active，
            # 不在迁移时判定失效（遗留行没有绑定信息，读取时按“无绑定”处理）。
            review_columns = {
                "content_sha256": "TEXT",
                "content_version": "TEXT",
                "evidence_version": "TEXT",
                "evidence_pack_id": "TEXT",
                "evidence_digest": "TEXT",
                "source_status_digest": "TEXT",
                "claim_snapshot_json": "TEXT",
                "gate_snapshot_json": "TEXT",
                "review_scope": "TEXT NOT NULL DEFAULT 'coordinator_adoption'",
                "professional_reviewer": "TEXT",
                "status": "TEXT NOT NULL DEFAULT 'active'",
                "invalidated_reason": "TEXT",
                "invalidated_at": "REAL",
            }
            existing_review = {row[1] for row in conn.execute(
                "PRAGMA table_info(team_workflow_review)")}
            for column, sql_type in review_columns.items():
                if column not in existing_review:
                    conn.execute(
                        f"ALTER TABLE team_workflow_review ADD COLUMN "
                        f"{column} {sql_type}")

    # ---------------- run ----------------

    def create(self, run: Dict[str, Any]) -> None:
        now = time.time()
        try:
            with self._session() as conn:
                conn.execute(
                    """
                    INSERT INTO team_workflow_run (
                        run_id, workflow_id, entry, actor_id, subject_id,
                        status, display_state, stage, chain_id, plan_json,
                        plan_digest, revision_count, result_json, summary_json,
                        error_code, message, client_token, workflow_version,
                        profile_version, rule_version, budget_snapshot_json,
                        created_at, updated_at, finished_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        run["run_id"], run["workflow_id"], run.get("entry") or "admin",
                        run.get("actor_id"), run.get("subject_id"),
                        run.get("status") or "running",
                        run.get("display_state") or "running",
                        run.get("stage") or "planning",
                        run.get("chain_id") or run["run_id"],
                        run["plan_json"], run["plan_digest"],
                        int(run.get("revision_count") or 0),
                        run.get("result_json"), run.get("summary_json"),
                        run.get("error_code"), run.get("message"),
                        run.get("client_token"),
                        run.get("workflow_version"), run.get("profile_version"),
                        run.get("rule_version"),
                        _snapshot_json(run.get("budget_snapshot_json")),
                        now, now, None,
                    ),
                )
        except sqlite3.Error as exc:
            raise RunStoreError("create", str(exc)) from exc

    def get(self, run_id: str) -> Optional[Dict[str, Any]]:
        rid = str(run_id or "").strip()
        if not rid:
            return None
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM team_workflow_run WHERE run_id = ?", (rid,)
            ).fetchone()
        return dict(row) if row else None

    def find_by_token(self, actor_id: int, client_token: str) -> Optional[Dict[str, Any]]:
        token = str(client_token or "").strip()
        if not token:
            return None
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM team_workflow_run "
                "WHERE actor_id = ? AND client_token = ?",
                (int(actor_id), token),
            ).fetchone()
        return dict(row) if row else None

    def latest_for(self, actor_id: int, subject_id: int,
                   workflow_id: str) -> Optional[Dict[str, Any]]:
        """同一账号（actor+subject）在某条工作流下的最近一条 run。

        必须同时按 actor 与 subject 过滤：切账号后不能看到上一账号的任务；
        代管人看被代管人的任务也不能串到自己的记录上。
        """

        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM team_workflow_run "
                "WHERE actor_id = ? AND subject_id = ? AND workflow_id = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (int(actor_id), int(subject_id), str(workflow_id)),
            ).fetchone()
        return dict(row) if row else None

    def find_by_meal(self, actor_id: int, subject_id: int,
                     workflow_id: str, meal_id: int
                     ) -> Optional[Dict[str, Any]]:
        """按已保存餐次反查任务（只读，不改表结构）。

        ``meal_id`` 只存在于 ``summary_json``，这里按账号过滤后倒序扫描；
        同一餐次对应多条任务时取最近创建的一条。扫描范围始终包含
        actor+subject，不会因为按餐次查询而放宽可见性。
        """

        try:
            target = int(meal_id)
        except (TypeError, ValueError):
            return None
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM team_workflow_run "
                "WHERE actor_id = ? AND subject_id = ? AND workflow_id = ? "
                "ORDER BY created_at DESC",
                (int(actor_id), int(subject_id), str(workflow_id)),
            ).fetchall()
        for row in rows:
            summary = loads(row["summary_json"]) or {}
            if summary.get("meal_id") is None:
                continue
            try:
                if int(summary["meal_id"]) == target:
                    return dict(row)
            except (TypeError, ValueError):
                continue
        return None

    def update_run(self, run_id: str, **fields: Any) -> None:
        payload = dict(fields)
        payload["updated_at"] = time.time()
        unknown = sorted(set(payload) - _RUN_COLUMNS)
        if unknown:
            raise RunStoreError("update_run", f"未知字段：{', '.join(unknown)}")
        assignments = ", ".join(f"{key} = ?" for key in payload)
        try:
            with self._session() as conn:
                conn.execute(
                    f"UPDATE team_workflow_run SET {assignments} WHERE run_id = ?",
                    (*payload.values(), str(run_id)),
                )
        except sqlite3.Error as exc:
            raise RunStoreError("update_run", str(exc)) from exc

    def finish(self, run_id: str, *, status: str, display_state: str,
               result: Optional[Dict[str, Any]] = None,
               summary: Optional[Dict[str, Any]] = None,
               error_code: str = "", message: str = "",
               revision_count: int = 0, stage: str = "finished") -> None:
        now = time.time()
        try:
            with self._session() as conn:
                conn.execute(
                    """
                    UPDATE team_workflow_run SET
                        status = ?, display_state = ?, stage = ?,
                        result_json = ?, summary_json = ?, error_code = ?,
                        message = ?, revision_count = ?, updated_at = ?,
                        finished_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        status, display_state, stage,
                        _dump(result) if result is not None else None,
                        _dump(summary) if summary is not None else None,
                        error_code or None, message or None,
                        int(revision_count), now, now, str(run_id),
                    ),
                )
        except sqlite3.Error as exc:
            raise RunStoreError("finish", str(exc)) from exc

    # ---------------- step ----------------

    def upsert_step(self, run_id: str, revision: int, step_id: str,
                    *, preserve_valid: bool = False, **fields: Any) -> None:
        role_id = str(fields.get("role_id") or step_id)
        payload = {key: value for key, value in fields.items() if key != "role_id"}
        payload["updated_at"] = time.time()
        unknown = sorted(set(payload) - _STEP_COLUMNS)
        if unknown:
            raise RunStoreError("upsert_step", f"未知字段：{', '.join(unknown)}")
        for key in ("payload_json", "output_json", "blockers_json"):
            if key in payload and payload[key] is not None and not isinstance(
                    payload[key], str):
                payload[key] = _dump(payload[key])
        columns = ["run_id", "revision", "step_id", "role_id", "status", *(
            key for key in payload if key != "status")]
        values = [str(run_id), int(revision), step_id, role_id,
                  payload.get("status", "pending"), *(
                      value for key, value in payload.items() if key != "status")]
        placeholders = ", ".join("?" for _ in columns)
        assignments = ", ".join(f"{key} = excluded.{key}" for key in payload)
        condition = "WHERE COALESCE(team_workflow_step.artifact_valid, 0) = 0" if preserve_valid else ""
        try:
            with self._session() as conn:
                conn.execute(
                    f"INSERT INTO team_workflow_step ({', '.join(columns)}) VALUES ({placeholders}) "
                    f"ON CONFLICT (run_id, revision, step_id) DO UPDATE SET {assignments} {condition}",
                    values,
                )
        except sqlite3.Error as exc:
            raise RunStoreError("upsert_step", str(exc)) from exc

    def get_step(self, run_id: str, revision: int, step_id: str
                 ) -> Optional[Dict[str, Any]]:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM team_workflow_step "
                "WHERE run_id = ? AND revision = ? AND step_id = ?",
                (str(run_id), int(revision), step_id),
            ).fetchone()
        return dict(row) if row else None

    def steps(self, run_id: str) -> List[Dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM team_workflow_step WHERE run_id = ? "
                "ORDER BY revision, step_id",
                (str(run_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------------- review ----------------

    def add_review(self, run_id: str, *, actor_id: int, decision: str,
                   note: str = "", content_sha256: str = "",
                   content_version: str = "", evidence_version: str = "",
                   evidence_pack_id: str = "", evidence_digest: str = "",
                   source_status_digest: str = "",
                   claim_snapshot: Any = None, gate_snapshot: Any = None,
                   review_scope: str = "coordinator_adoption",
                   professional_reviewer: Optional[str] = None
                   ) -> Dict[str, Any]:
        """写入一条复核记录。

        ``coordinator_adoption`` 作用域内，同一 run 的旧 active 记录先置为
        ``superseded``，保证重复采用不会留下多条有效批准。绑定字段由调用方
        传入，存储层不替调用方推断版本。
        """

        now = time.time()
        review = {
            "review_id": uuid.uuid4().hex,
            "run_id": str(run_id),
            "actor_id": int(actor_id),
            "decision": decision,
            "note": note,
            "created_at": now,
            "content_sha256": content_sha256 or None,
            "content_version": content_version or None,
            "evidence_version": evidence_version or None,
            "evidence_pack_id": evidence_pack_id or None,
            "evidence_digest": evidence_digest or None,
            "source_status_digest": source_status_digest or None,
            "claim_snapshot_json": _dump(claim_snapshot) if claim_snapshot else None,
            "gate_snapshot_json": _dump(gate_snapshot) if gate_snapshot else None,
            "review_scope": review_scope,
            "professional_reviewer": professional_reviewer or None,
            "status": "active",
            "invalidated_reason": None,
            "invalidated_at": None,
        }
        try:
            with self._session() as conn:
                if review_scope == "coordinator_adoption":
                    conn.execute(
                        "UPDATE team_workflow_review SET status = 'superseded' "
                        "WHERE run_id = ? AND status = 'active' "
                        "AND review_scope = 'coordinator_adoption'",
                        (review["run_id"],),
                    )
                conn.execute(
                    """
                    INSERT INTO team_workflow_review (
                        review_id, run_id, actor_id, decision, note, created_at,
                        content_sha256, content_version, evidence_version,
                        evidence_pack_id, evidence_digest, source_status_digest,
                        claim_snapshot_json, gate_snapshot_json, review_scope,
                        professional_reviewer, status, invalidated_reason,
                        invalidated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        review["review_id"], review["run_id"], review["actor_id"],
                        review["decision"], review["note"], review["created_at"],
                        review["content_sha256"], review["content_version"],
                        review["evidence_version"], review["evidence_pack_id"],
                        review["evidence_digest"], review["source_status_digest"],
                        review["claim_snapshot_json"], review["gate_snapshot_json"],
                        review["review_scope"], review["professional_reviewer"],
                        review["status"], review["invalidated_reason"],
                        review["invalidated_at"],
                    ),
                )
        except sqlite3.Error as exc:
            raise RunStoreError("add_review", str(exc)) from exc
        return review

    def reviews(self, run_id: str) -> List[Dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM team_workflow_review WHERE run_id = ? "
                "ORDER BY created_at DESC",
                (str(run_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_review(self, run_id: str) -> Optional[Dict[str, Any]]:
        rows = self.reviews(run_id)
        return rows[0] if rows else None

    def active_review(self, run_id: str,
                      review_scope: str = "coordinator_adoption"
                      ) -> Optional[Dict[str, Any]]:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM team_workflow_review WHERE run_id = ? "
                "AND status = 'active' AND review_scope = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (str(run_id), review_scope),
            ).fetchone()
        return dict(row) if row else None

    def invalidate_reviews(self, run_id: str, reason: str,
                           review_scope: Optional[str] = None) -> int:
        """把该 run 的 active 批准持久化为失效；返回受影响行数。"""

        now = time.time()
        sql = ("UPDATE team_workflow_review SET status = 'invalidated', "
               "invalidated_reason = ?, invalidated_at = ? "
               "WHERE run_id = ? AND status = 'active'")
        params: List[Any] = [reason, now, str(run_id)]
        if review_scope:
            sql += " AND review_scope = ?"
            params.append(review_scope)
        try:
            with self._session() as conn:
                cursor = conn.execute(sql, tuple(params))
                return int(cursor.rowcount or 0)
        except sqlite3.Error as exc:
            raise RunStoreError("invalidate_reviews", str(exc)) from exc

    # ---------------- claim review ----------------

    def add_claim_review(self, run_id: str, *, claim_id: str, actor_id: int,
                         decision: str, reason: str = "",
                         content_sha256: str = "", content_version: str = "",
                         evidence_version: str = "",
                         claim_fingerprint: str = "") -> Dict[str, Any]:
        """写入逐论断决定；同一 claim 的旧 active 先置为 superseded。"""

        now = time.time()
        review = {
            "review_id": uuid.uuid4().hex,
            "run_id": str(run_id),
            "claim_id": str(claim_id),
            "actor_id": int(actor_id),
            "decision": decision,
            "reason": reason,
            "content_sha256": content_sha256,
            "content_version": content_version,
            "evidence_version": evidence_version,
            "claim_fingerprint": claim_fingerprint,
            "status": "active",
            "invalidated_reason": None,
            "created_at": now,
            "superseded_at": None,
        }
        try:
            with self._session() as conn:
                conn.execute(
                    "UPDATE team_workflow_claim_review SET status = 'superseded', "
                    "superseded_at = ? WHERE run_id = ? AND claim_id = ? "
                    "AND status = 'active'",
                    (now, review["run_id"], review["claim_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO team_workflow_claim_review (
                        review_id, run_id, claim_id, actor_id, decision, reason,
                        content_sha256, content_version, evidence_version,
                        claim_fingerprint, status, invalidated_reason,
                        created_at, superseded_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        review["review_id"], review["run_id"],
                        review["claim_id"], review["actor_id"],
                        review["decision"], review["reason"],
                        review["content_sha256"], review["content_version"],
                        review["evidence_version"], review["claim_fingerprint"],
                        review["status"], review["invalidated_reason"],
                        review["created_at"], review["superseded_at"],
                    ),
                )
        except sqlite3.Error as exc:
            raise RunStoreError("add_claim_review", str(exc)) from exc
        return review

    def claim_reviews(self, run_id: str) -> List[Dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM team_workflow_claim_review WHERE run_id = ? "
                "ORDER BY created_at DESC",
                (str(run_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def active_claim_reviews(self, run_id: str) -> List[Dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM team_workflow_claim_review WHERE run_id = ? "
                "AND status = 'active' ORDER BY claim_id",
                (str(run_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def invalidate_claim_reviews(self, run_id: str, reason: str) -> int:
        try:
            with self._session() as conn:
                cursor = conn.execute(
                    "UPDATE team_workflow_claim_review SET status = 'invalidated', "
                    "invalidated_reason = ? WHERE run_id = ? AND status = 'active'",
                    (reason, str(run_id)),
                )
                return int(cursor.rowcount or 0)
        except sqlite3.Error as exc:
            raise RunStoreError("invalidate_claim_reviews", str(exc)) from exc


def loads(raw: Optional[str]) -> Optional[Any]:
    """容错解析：库里存的是规范化 JSON；坏数据按 None 处理，不抛给调用方。"""

    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _snapshot_json(value: Any) -> Optional[str]:
    """预算快照既接受已序列化字符串，也接受字典；空值保持 NULL。"""

    if value is None or value == "":
        return None
    if isinstance(value, str):
        return value
    return _dump(value)
