# -*- coding: utf-8 -*-
"""按任务 / 链路 / 角色的 token 与金额账本（预扣式硬上限）。

为什么不是"用完再记一笔"
------------------------
原来的 ``TokenTracker``（llm/router.py）只在**调用之后**记账，日额度靠
``is_over_limit`` 在下次调用前拦。它解决的是"日总量别再涨"，但没有回答
"这个任务还能不能花"。本模块补上任务级预扣：

1. 调用前先 ``reserve``：把这次可能的最大消耗（prompt + 输出上限）扣下来；
2. 调用后 ``settle``：用上游实测 usage 替换预扣值，多退少不补（超了记 overrun）；
3. 预扣失败 → **不发请求**，抛 ``BudgetExhausted``，错误码明确。

两种记账单元（docs/267 的 7 次只落 2 步）
------------------------------------------
- ``kind='step'``：执行器预扣的**步骤容器**（一次适配器执行）。它只用于步骤
  级上限与审计，**不算模型调用**——确定性角色没有出站调用时，真实调用数必须是 0。
- ``kind='http_attempt'``：LLMRouter 每次真正发出（含重试）的 HTTP 生成尝试，
  由 ``llm.router`` 在发请求前通过 ``llm.budget_context`` 预扣，usage 回填到同一行。

``snapshot()['calls']`` / ``daily_snapshot()['calls']`` 的口径 = 真实出站尝试；
``steps`` 单独暴露步骤执行次数。底座 runner 的 ``model='stub'`` 是模拟调用，
按真实调用记账（它不是确定性角色，也没有真实出站）。

链与角色双层上限
----------------
同一业务链（``generation_task.trace_id``）会同时受：

- 全链预算（``chain_budget``，来自 ``tasks/budget.py:chain_budget_for``）；
- 角色子预算（``role_budget``，取该角色任务首次出现时的 task 上限）；
- 任务预算（``task_budget``）。

三层都在**每次 HTTP 尝试前**判定，所以把同一角色拆成多个 task 也绕不过总上限。

复用了什么
----------
- 日上限：``settings.LLM_DAILY_TOKEN_LIMIT``（与 TokenTracker 同一个配置）；
  判定时取 ``max(账本今日用量, TokenTracker 今日用量)``，两个机制看的是同一批
  调用，取最大值避免重复计算，也避免任一方漏记时放宽上限。
- 任务类型上限：``tasks/budget.py`` 的 ``max_model_calls`` / ``max_tokens``。
- 金额口径：``observability/cost.py`` 的 ``price_config()``。单价未配置时
  金额是 ``None``（unknown），**不按 0 计**；此时若设了金额上限，直接拒绝
  并返回 ``BUDGET_COST_UNKNOWN``，而不是假装能守住一个测不出来的上限。
- 归属判定：与任务台账同一个实例 ID / PID / host（``generation_tasks``）。

边界（必须如实说明）
--------------------
预扣只能是"上限估计"。上游返回的实际 token 若大于预扣（估算偏低），这次调用
已经发生、钱已经花掉，账本只能记 ``overrun`` 并让**下一次**调用立刻被拒。
因此本账本保证"不会在明知超限时继续发起调用"，不承诺"总额永不越过上限一个
估计误差"。要用实测值完全消除这个误差，得让上游支持调用前精确计价。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from config.settings import settings
from llm.budget_context import AttemptScope, bind_scope
from utils.log_config import get_logger

logger = get_logger("team_budget")

STATUS_RESERVED = "reserved"
STATUS_SETTLED = "settled"
STATUS_UNKNOWN = "unknown"     # 持有者失联 / 上游执行结果未知，扣了预扣但不知道实际用量
STATUS_RELEASED = "released"   # 确认没发出去（或上游明确拒绝未计费），退还预扣
STATUS_TIMEOUT = "timeout"     # 客户端超时：请求已发出，上游是否执行未知

KIND_STEP = "step"             # 步骤容器：一次适配器执行，不是模型调用
KIND_HTTP = "http_attempt"     # 真实 HTTP 生成尝试（含重试）

# 组内执行器传入的 model 值 = 一次步骤容器；其余（stub/直调测试）按一次调用记账。
# 这个判定只影响"步骤"与"调用"两个口径，不改变任何上限的数值。
CONTAINER_MODELS = frozenset({"agent-adapter", "adapter"})

# 链 / 角色维度的错误码（contracts.py 由多路共用，这里只做增量常量，不改其内容）
ERR_BUDGET_CHAIN_EXHAUSTED = "BUDGET_CHAIN_EXHAUSTED"
ERR_BUDGET_ROLE_EXHAUSTED = "BUDGET_ROLE_EXHAUSTED"

DDL = """
CREATE TABLE IF NOT EXISTS task_budget (
    task_id       TEXT PRIMARY KEY,
    task_type     TEXT NOT NULL,
    account_group TEXT NOT NULL,
    actor_id      INTEGER,
    subject_id    INTEGER,
    max_tokens    INTEGER,
    max_cents     REAL,
    max_calls     INTEGER,
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_call_ledger (
    ledger_id          TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL,
    run_id             TEXT NOT NULL,
    step_id            TEXT,
    account_group      TEXT NOT NULL,
    day                TEXT NOT NULL,
    model              TEXT,
    source             TEXT,
    reserved_tokens    INTEGER NOT NULL,
    reserved_cents     REAL,
    actual_tokens      INTEGER,
    actual_cents       REAL,
    cost_known         INTEGER NOT NULL DEFAULT 0,
    overrun            INTEGER NOT NULL DEFAULT 0,
    status             TEXT NOT NULL,
    owner_instance_id  TEXT,
    owner_pid          INTEGER,
    owner_host         TEXT,
    created_at         REAL NOT NULL,
    settled_at         REAL,
    error_code         TEXT,
    kind               TEXT NOT NULL DEFAULT 'http_attempt',
    chain_id           TEXT,
    role_id            TEXT,
    attempt_no         INTEGER,
    http_status        INTEGER,
    request_id         TEXT,
    wait_ms            INTEGER,
    usage_status       TEXT,
    input_tokens       INTEGER,
    output_tokens      INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ledger_day ON llm_call_ledger(day, account_group);
CREATE INDEX IF NOT EXISTS idx_ledger_task ON llm_call_ledger(task_id);
CREATE INDEX IF NOT EXISTS idx_ledger_status ON llm_call_ledger(status);
CREATE INDEX IF NOT EXISTS idx_ledger_chain ON llm_call_ledger(chain_id, role_id);
CREATE TABLE IF NOT EXISTS chain_budget (
    chain_id      TEXT PRIMARY KEY,
    task_type     TEXT NOT NULL,
    account_group TEXT NOT NULL,
    max_tokens    INTEGER,
    max_cents     REAL,
    max_calls     INTEGER,
    workflow_version     TEXT,
    profile_version      TEXT,
    rule_version         TEXT,
    budget_snapshot_json TEXT,
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS role_budget (
    chain_id      TEXT NOT NULL,
    role_id       TEXT NOT NULL,
    max_tokens    INTEGER,
    max_cents     REAL,
    max_calls     INTEGER,
    created_at    REAL NOT NULL,
    PRIMARY KEY (chain_id, role_id)
);
"""

# 旧库补列（CREATE TABLE IF NOT EXISTS 不会给已存在的表加列）。
_LEDGER_MIGRATION_COLUMNS = (
    ("kind", "TEXT NOT NULL DEFAULT 'http_attempt'"),
    ("chain_id", "TEXT"),
    ("role_id", "TEXT"),
    ("attempt_no", "INTEGER"),
    ("http_status", "INTEGER"),
    ("request_id", "TEXT"),
    ("wait_ms", "INTEGER"),
    ("usage_status", "TEXT"),
    ("input_tokens", "INTEGER"),
    ("output_tokens", "INTEGER"),
)

# chain_budget 的版本列：旧库只补列，不重算既有上限。
_CHAIN_MIGRATION_COLUMNS = (
    ("workflow_version", "TEXT"),
    ("profile_version", "TEXT"),
    ("rule_version", "TEXT"),
    ("budget_snapshot_json", "TEXT"),
)


def today_key() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _begin_immediate(conn: sqlite3.Connection, attempts: int = 3) -> None:
    """与任务台账相同的写锁重试语义（busy 时短暂退避，其它错误原样抛）。"""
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


def _default_price_lookup() -> Dict[str, Any]:
    """单价来源复用 observability/cost.py：未配置就是 None，不是 0。"""
    try:
        from observability.cost import price_config
        return price_config()
    except Exception:  # noqa: BLE001 - 观测模块不可用不能影响记账口径
        return {"cloud": None, "local": None, "currency": "CNY"}


def _legacy_daily_used() -> int:
    """TokenTracker 今日用量（真实模型调用的日汇总）。不可用时按 0，但不放宽账本。"""
    try:
        from llm.router import llm
        return int(llm.daily_quota_state().get("used") or 0)
    except Exception:  # noqa: BLE001
        return 0


@dataclass
class Reservation:
    ledger_id: str
    task_id: str
    run_id: str
    step_id: str
    reserved_tokens: int
    reserved_cents: Optional[float]
    cost_known: bool
    day: str
    kind: str = KIND_HTTP
    role_id: str = ""
    attempt_no: Optional[int] = None
    chain_id: Optional[str] = None
    ledger: Any = None  # 供 LLMRouter 就地结算，不依赖全局单例


class BudgetLedgerError(RuntimeError):
    pass


class LedgerConflict(BudgetLedgerError):
    """预扣单状态已变（重复 settle / 已被放弃），拒绝覆盖。"""
    code = "LEDGER_CONFLICT"


class TaskBudgetLedger:
    """任务预算账本。所有写操作走 ``BEGIN IMMEDIATE``，并发下只有一笔能过。"""

    def __init__(self, db_path: Optional[str] = None, *,
                 daily_token_limit: Optional[int] = None,
                 daily_cents_limit: Optional[float] = None,
                 price_lookup: Optional[Callable[[], Dict[str, Any]]] = None,
                 legacy_daily_provider: Optional[Callable[[], int]] = None,
                 owner: Optional[Dict[str, Any]] = None) -> None:
        if db_path:
            self.db_path = str(db_path)
        else:
            data_dir = Path(getattr(settings, "DATA_DIR", "./data"))
            root = Path(__file__).resolve().parents[2]
            if not data_dir.is_absolute():
                data_dir = (root / data_dir).resolve()
            self.db_path = str(data_dir / "team_budget.db")
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._price_lookup = price_lookup or _default_price_lookup
        self._legacy_daily = legacy_daily_provider or _legacy_daily_used
        self._owner = owner or self._default_owner()
        if daily_token_limit is None:
            daily_token_limit = int(getattr(settings, "LLM_DAILY_TOKEN_LIMIT", 1000000))
        self.daily_token_limit = max(0, int(daily_token_limit))
        self.daily_cents_limit = daily_cents_limit
        raw_timeout = os.getenv("TEAM_BUDGET_DB_BUSY_TIMEOUT_MS", "15000")
        try:
            self.busy_timeout_ms = max(1000, int(raw_timeout))
        except ValueError:
            self.busy_timeout_ms = 15000
        conn = self._conn()
        try:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass  # 并发初始化时可能拿不到锁；WAL 是持久属性，不阻断建表
            conn.executescript(DDL)
            existing = {row["name"] for row in conn.execute(
                "PRAGMA table_info(llm_call_ledger)").fetchall()}
            for column, decl in _LEDGER_MIGRATION_COLUMNS:
                if column not in existing:
                    conn.execute(
                        f"ALTER TABLE llm_call_ledger ADD COLUMN {column} {decl}")
            chain_existing = {row["name"] for row in conn.execute(
                "PRAGMA table_info(chain_budget)").fetchall()}
            for column, decl in _CHAIN_MIGRATION_COLUMNS:
                if column not in chain_existing:
                    conn.execute(
                        f"ALTER TABLE chain_budget ADD COLUMN {column} {decl}")
            conn.commit()
        finally:
            conn.close()
        self._chain_ids: Dict[str, Optional[str]] = {}

    # ---------------- 基础设施 ----------------

    @staticmethod
    def _default_owner() -> Dict[str, Any]:
        from services.generation_tasks import current_instance
        return current_instance()

    def _conn(self) -> sqlite3.Connection:
        # 不用 get_conn：它每次连接都会执行 ``PRAGMA journal_mode=WAL``，
        # 而该 PRAGMA 在别的连接持锁时不遵守 busy_timeout，会直接抛
        # "database is locked"（并发预扣下的伪失败）。WAL 是库文件的持久
        # 属性，在 __init__ 里设置一次即可。
        conn = sqlite3.connect(self.db_path,
                               timeout=self.busy_timeout_ms / 1000.0)
        conn.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)}")
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None
        return conn

    @contextmanager
    def _tx(self):
        conn = self._conn()
        try:
            _begin_immediate(conn)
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

    # ---------------- 任务预算 ----------------

    def open_task(self, task_id: str, task_type: str, limits,
                  account_group: str = "default",
                  actor_id: Optional[int] = None,
                  subject_id: Optional[int] = None) -> Dict[str, Any]:
        """登记任务预算。幂等：同一 task_id 重复调用不重置已用额度。

        这正是"恢复"需要的语义——重试不能把上限重新充满。
        """
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM task_budget WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is not None:
                if row["task_type"] != task_type:
                    from agent.team.contracts import (
                        ERR_BUDGET_TASK_TYPE_CONFLICT, BudgetExhausted)
                    raise BudgetExhausted(
                        ERR_BUDGET_TASK_TYPE_CONFLICT, "task_type",
                        task_type, row["task_type"], task_id,
                        detail="同一 task_id 不允许更换任务类型")
                return dict(row)
            conn.execute(
                """
                INSERT INTO task_budget
                    (task_id, task_type, account_group, actor_id, subject_id,
                     max_tokens, max_cents, max_calls, created_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (task_id, task_type, account_group, actor_id, subject_id,
                 limits.max_tokens, limits.max_cents, limits.max_calls, time.time()),
            )
            return dict(conn.execute(
                "SELECT * FROM task_budget WHERE task_id=?", (task_id,)
            ).fetchone())

    def get_task_budget(self, task_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM task_budget WHERE task_id=?", (task_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    # ---------------- 预扣 / 结算 ----------------

    def price_for(self, source: str = "cloud") -> Optional[float]:
        """当前生效单价（币种/每 token）。未配置返回 None，**不是 0**。"""
        prices = self._price_lookup() or {}
        key = "local" if source == "local" else "cloud"
        value = prices.get(key)
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def estimate_cents(self, tokens: int, source: str = "cloud") -> Optional[float]:
        price = self.price_for(source)
        if price is None:
            return None
        return round(int(tokens) * price, 8)

    @staticmethod
    def _kind_for(step_id: str, model: str, kind: Optional[str]) -> str:
        """未显式指定时：执行器传 ``agent-adapter`` 的是步骤容器，其余按调用。"""
        if kind:
            return kind
        if step_id and (model or "").strip() in CONTAINER_MODELS:
            return KIND_STEP
        return KIND_HTTP

    def _resolve_chain_id(self, task_id: str) -> Optional[str]:
        """从服务端任务库取链路标识（``generation_task.trace_id``）。

        账本与任务库同目录部署；取不到就返回 None，宁可少一层链上限，
        也不采信请求体或模型自报的 chain（防止换 id 绕过总上限）。
        """
        if not task_id:
            return None
        if task_id in self._chain_ids:
            return self._chain_ids[task_id]
        chain_id: Optional[str] = None
        db = Path(self.db_path).with_name("generation_tasks.db")
        if db.exists():
            try:
                conn = sqlite3.connect(
                    f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2)
                try:
                    row = conn.execute(
                        "SELECT trace_id FROM generation_task WHERE task_id=?",
                        (task_id,)).fetchone()
                    chain_id = row[0] if row and row[0] else None
                finally:
                    conn.close()
            except sqlite3.Error:
                chain_id = None
        self._chain_ids[task_id] = chain_id
        return chain_id

    def _ensure_chain_budget(self, conn: sqlite3.Connection, chain_id: str,
                             task_type: str, account_group: str):
        row = conn.execute(
            "SELECT * FROM chain_budget WHERE chain_id=?", (chain_id,)
        ).fetchone()
        if row is not None:
            return row
        from tasks.budget import chain_budget_for
        limits = chain_budget_for(task_type or "_default")
        conn.execute(
            """
            INSERT INTO chain_budget
                (chain_id, task_type, account_group, max_tokens, max_cents,
                 max_calls, created_at)
            VALUES (?,?,?,?,?,?,?)
            """,
            (chain_id, task_type or "_default", account_group,
             limits.max_tokens, None, limits.max_model_calls, time.time()),
        )
        return conn.execute(
            "SELECT * FROM chain_budget WHERE chain_id=?", (chain_id,)
        ).fetchone()

    @staticmethod
    def _ensure_role_budget(conn: sqlite3.Connection, chain_id: str,
                            role_id: str, task_budget):
        if not chain_id or not role_id:
            return None
        row = conn.execute(
            "SELECT * FROM role_budget WHERE chain_id=? AND role_id=?",
            (chain_id, role_id)).fetchone()
        if row is not None:
            return row
        conn.execute(
            """
            INSERT INTO role_budget
                (chain_id, role_id, max_tokens, max_cents, max_calls, created_at)
            VALUES (?,?,?,?,?,?)
            """,
            (chain_id, role_id, task_budget["max_tokens"],
             task_budget["max_cents"], task_budget["max_calls"], time.time()),
        )
        return conn.execute(
            "SELECT * FROM role_budget WHERE chain_id=? AND role_id=?",
            (chain_id, role_id)).fetchone()

    def ensure_chain(self, chain_id: str, task_type: str,
                     account_group: str = "default", *,
                     versions: Optional[Dict[str, str]] = None,
                     budget_snapshot: Optional[Dict[str, Any]] = None
                     ) -> Optional[Dict[str, Any]]:
        """幂等登记链预算，并把 workflow/profile/rule 版本绑到该链。

        已存在的链只补版本列（NULL 时），不重置任何上限或已用额度；这正是
        "重启后还能对上哪一版算的"需要的行为。
        """

        cid = str(chain_id or "").strip()
        if not cid:
            return None
        from tasks.budget import chain_budget_for
        limits = chain_budget_for(task_type or "_default")
        snapshot = None
        if budget_snapshot is not None:
            snapshot = json.dumps(budget_snapshot, ensure_ascii=False,
                                  sort_keys=True, separators=(",", ":"),
                                  default=str)
        versions = dict(versions or {})
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM chain_budget WHERE chain_id=?", (cid,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO chain_budget
                        (chain_id, task_type, account_group, max_tokens, max_cents,
                         max_calls, workflow_version, profile_version, rule_version,
                         budget_snapshot_json, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (cid, task_type or "_default", account_group,
                     limits.max_tokens, None, limits.max_model_calls,
                     versions.get("workflow_version"),
                     versions.get("profile_version"),
                     versions.get("rule_version"), snapshot, time.time()),
                )
            elif versions and not row["workflow_version"]:
                conn.execute(
                    """
                    UPDATE chain_budget SET workflow_version = ?,
                        profile_version = ?, rule_version = ?,
                        budget_snapshot_json = ?
                    WHERE chain_id = ? AND workflow_version IS NULL
                    """,
                    (versions.get("workflow_version"),
                     versions.get("profile_version"),
                     versions.get("rule_version"), snapshot, cid),
                )
            fresh = conn.execute(
                "SELECT * FROM chain_budget WHERE chain_id=?", (cid,)).fetchone()
        return dict(fresh) if fresh is not None else None

    def reserve(self, task_id: str, *, run_id: str, tokens: int,
                cents: Optional[float] = None, step_id: str = "",
                model: str = "", source: str = "cloud",
                account_group: Optional[str] = None,
                kind: Optional[str] = None, chain_id: Optional[str] = None,
                role_id: str = "",
                attempt_no: Optional[int] = None) -> Reservation:
        """预扣一次消耗。额度不够 → 抛 ``BudgetExhausted``（不发请求）。

        参数 ``tokens`` 必须是**这次调用的上限**（prompt + max_tokens），
        不是期望值；否则预扣失去意义。

        ``kind='step'`` 只记步骤执行（不算调用、不算金额）；``kind='http_attempt'``
        才计入任务 / 角色 / 链 / 日四层上限。
        """
        from agent.team.contracts import (
            ERR_BUDGET_CALLS_EXHAUSTED,
            ERR_BUDGET_COST_EXHAUSTED,
            ERR_BUDGET_COST_UNKNOWN,
            ERR_BUDGET_DAILY_EXHAUSTED,
            ERR_BUDGET_TASK_EXHAUSTED,
            ERR_BUDGET_TASK_NOT_OPEN,
            BudgetExhausted,
        )

        tokens = max(0, int(tokens))
        effective_kind = self._kind_for(step_id, model, kind)
        if effective_kind == KIND_STEP:
            cents = None  # 步骤容器不是真实花费，金额留空
        elif cents is None:
            cents = self.estimate_cents(tokens, source)
        day = today_key()
        resolved_chain: Optional[str] = None
        with self._tx() as conn:
            budget = conn.execute(
                "SELECT * FROM task_budget WHERE task_id=?", (task_id,)
            ).fetchone()
            if budget is None:
                raise BudgetExhausted(
                    ERR_BUDGET_TASK_NOT_OPEN, "task", tokens, None, task_id,
                    detail="任务预算尚未登记，拒绝发起模型调用")
            group = account_group or budget["account_group"] or "default"
            resolved_chain = chain_id or self._resolve_chain_id(task_id)
            role = role_id or step_id or ""

            if effective_kind == KIND_STEP:
                # 步骤容器：只消耗"步骤"口径，不占调用/金额/日额度。
                step_used, _, step_calls, _ = self._aggregate(
                    conn, "task_id=?", (task_id,), kinds=(KIND_STEP,))
                if budget["max_tokens"] is not None and \
                        step_used + tokens > int(budget["max_tokens"]):
                    raise BudgetExhausted(
                        ERR_BUDGET_TASK_EXHAUSTED, "step_token",
                        step_used + tokens, budget["max_tokens"], task_id)
                if budget["max_calls"] is not None and \
                        step_calls + 1 > int(budget["max_calls"]):
                    raise BudgetExhausted(
                        ERR_BUDGET_CALLS_EXHAUSTED, "step_calls",
                        step_calls + 1, budget["max_calls"], task_id)
            else:
                # 任务已用：预扣中的按预扣值算，已结算的按实测值算。
                task_used_tokens, task_used_cents, task_calls, task_unknown_cost = \
                    self._aggregate(conn, "task_id=?", (task_id,))
                if budget["max_tokens"] is not None and \
                        task_used_tokens + tokens > int(budget["max_tokens"]):
                    raise BudgetExhausted(
                        ERR_BUDGET_TASK_EXHAUSTED, "token",
                        task_used_tokens + tokens, budget["max_tokens"], task_id)
                if budget["max_cents"] is not None:
                    if task_unknown_cost or cents is None:
                        raise BudgetExhausted(
                            ERR_BUDGET_COST_UNKNOWN, "cost_unknown",
                            task_used_cents, budget["max_cents"], task_id,
                            detail="已设金额上限但单价未配置，无法保证不超限")
                    if task_used_cents + float(cents) > float(budget["max_cents"]):
                        raise BudgetExhausted(
                            ERR_BUDGET_COST_EXHAUSTED, "cost",
                            round(task_used_cents + float(cents), 8),
                            budget["max_cents"], task_id)
                if budget["max_calls"] is not None and \
                        task_calls + 1 > int(budget["max_calls"]):
                    raise BudgetExhausted(
                        ERR_BUDGET_CALLS_EXHAUSTED, "calls",
                        task_calls + 1, budget["max_calls"], task_id)

                # 全链上限：同一条链下所有 task 的真实尝试合并计算。
                if resolved_chain:
                    chain = self._ensure_chain_budget(
                        conn, resolved_chain, budget["task_type"], group)
                    chain_tokens, _, chain_calls, _ = self._aggregate(
                        conn, "chain_id=?", (resolved_chain,))
                    if chain["max_tokens"] is not None and \
                            chain_tokens + tokens > int(chain["max_tokens"]):
                        raise BudgetExhausted(
                            ERR_BUDGET_CHAIN_EXHAUSTED, "chain_token",
                            chain_tokens + tokens, chain["max_tokens"],
                            resolved_chain,
                            detail="全链 token 上限，拆 task 不可绕过")
                    if chain["max_calls"] is not None and \
                            chain_calls + 1 > int(chain["max_calls"]):
                        raise BudgetExhausted(
                            ERR_BUDGET_CHAIN_EXHAUSTED, "chain_calls",
                            chain_calls + 1, chain["max_calls"], resolved_chain,
                            detail="全链调用上限，拆 task 不可绕过")
                    role_budget = self._ensure_role_budget(
                        conn, resolved_chain, role, budget)
                    if role_budget is not None:
                        role_tokens, _, role_calls, _ = self._aggregate(
                            conn, "chain_id=? AND role_id=?",
                            (resolved_chain, role))
                        if role_budget["max_tokens"] is not None and \
                                role_tokens + tokens > int(role_budget["max_tokens"]):
                            raise BudgetExhausted(
                                ERR_BUDGET_ROLE_EXHAUSTED, "role_token",
                                role_tokens + tokens, role_budget["max_tokens"],
                                f"{resolved_chain}/{role}")
                        if role_budget["max_calls"] is not None and \
                                role_calls + 1 > int(role_budget["max_calls"]):
                            raise BudgetExhausted(
                                ERR_BUDGET_ROLE_EXHAUSTED, "role_calls",
                                role_calls + 1, role_budget["max_calls"],
                                f"{resolved_chain}/{role}")

                # 日已用：全局口径（不按账号组切分，换组/换 key 不能绕过），
                # 并与 TokenTracker 口径取大（同一批调用，不能相加）。
                ledger_day_tokens, ledger_day_cents, _, day_unknown_cost = \
                    self._aggregate(conn, "day=?", (day,))
                legacy = 0
                try:
                    legacy = int(self._legacy_daily() or 0)
                except Exception:  # noqa: BLE001 - 取不到旧口径时仍由账本自己兜底
                    legacy = 0
                day_used_tokens = max(ledger_day_tokens, legacy)
                if day_used_tokens + tokens > self.daily_token_limit:
                    raise BudgetExhausted(
                        ERR_BUDGET_DAILY_EXHAUSTED, "daily_token",
                        day_used_tokens + tokens, self.daily_token_limit, task_id,
                        detail=f"day={day}")
                if self.daily_cents_limit is not None:
                    if day_unknown_cost or cents is None:
                        raise BudgetExhausted(
                            ERR_BUDGET_COST_UNKNOWN, "daily_cost_unknown",
                            ledger_day_cents, self.daily_cents_limit, task_id)
                    if ledger_day_cents + float(cents) > float(self.daily_cents_limit):
                        raise BudgetExhausted(
                            ERR_BUDGET_COST_EXHAUSTED, "daily_cost",
                            round(ledger_day_cents + float(cents), 8),
                            self.daily_cents_limit, task_id)

                if attempt_no is None:
                    attempt_no = int(conn.execute(
                        "SELECT COALESCE(MAX(attempt_no),0)+1 AS n "
                        "FROM llm_call_ledger WHERE task_id=? AND step_id=? "
                        "AND kind=?",
                        (task_id, step_id or "", KIND_HTTP)).fetchone()["n"])

            ledger_id = f"led-{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO llm_call_ledger
                    (ledger_id, task_id, run_id, step_id, account_group, day,
                     model, source, reserved_tokens, reserved_cents, cost_known,
                     status, owner_instance_id, owner_pid, owner_host, created_at,
                     kind, chain_id, role_id, attempt_no)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (ledger_id, task_id, run_id, step_id or "", group, day,
                 model or "", source or "cloud", tokens, cents,
                 1 if cents is not None else 0,
                 STATUS_RESERVED, self._owner.get("instance_id"),
                 self._owner.get("pid"), self._owner.get("host"), time.time(),
                 effective_kind, resolved_chain, role, attempt_no),
            )
            reservation = Reservation(
                ledger_id=ledger_id, task_id=task_id, run_id=run_id,
                step_id=step_id or "", reserved_tokens=tokens,
                reserved_cents=cents, cost_known=cents is not None, day=day,
                kind=effective_kind, role_id=role, attempt_no=attempt_no,
                chain_id=resolved_chain, ledger=self,
            )
        if effective_kind == KIND_STEP:
            # 把"当前步骤"传给同进程里的 LLMRouter：下一步的真实出站会挂到这条任务上。
            bind_scope(AttemptScope(
                ledger=self, task_id=task_id, run_id=run_id,
                step_id=step_id or "", chain_id=resolved_chain,
                account_group=group, envelope_id=ledger_id))
        return reservation

    def reserve_attempt(self, task_id: str, *, run_id: str, step_id: str,
                        tokens: int, model: str = "", source: str = "cloud",
                        chain_id: Optional[str] = None,
                        role_id: str = "",
                        attempt_no: Optional[int] = None) -> Reservation:
        """预扣一次真实 HTTP 生成尝试（由 LLMRouter 在发请求前调用）。"""
        return self.reserve(
            task_id, run_id=run_id, step_id=step_id, tokens=tokens,
            model=model, source=source, kind=KIND_HTTP, chain_id=chain_id,
            role_id=role_id or step_id, attempt_no=attempt_no)

    @staticmethod
    def _aggregate(conn: sqlite3.Connection, where: str, params: tuple,
                   kinds: tuple = (KIND_HTTP,)):
        """按条件汇总：token、金额、调用次数、是否存在金额未知的行。

        ``kinds`` 决定口径：默认只看真实出站尝试；步骤容器单独统计。
        """
        placeholders = ",".join("?" for _ in kinds)
        row = conn.execute(
            f"""
            SELECT
              COALESCE(SUM(COALESCE(actual_tokens, reserved_tokens)), 0)      AS tokens,
              COALESCE(SUM(CASE WHEN cost_known=1
                                THEN COALESCE(actual_cents, reserved_cents)
                                ELSE 0 END), 0)                              AS cents,
              COUNT(*)                                                       AS calls,
              COALESCE(SUM(CASE WHEN cost_known=0 THEN 1 ELSE 0 END), 0)     AS unknown_cost
            FROM llm_call_ledger
            WHERE status <> '{STATUS_RELEASED}' AND kind IN ({placeholders})
              AND {where}
            """,
            tuple(kinds) + tuple(params),
        ).fetchone()
        return int(row["tokens"]), float(row["cents"]), int(row["calls"]), \
            int(row["unknown_cost"]) > 0

    def settle(self, ledger_id: str, *, actual_tokens: int,
               actual_cents: Optional[float] = None,
               model: str = "",
               http_status: Optional[int] = None,
               request_id: Optional[str] = None,
               usage_status: str = "provider_reported",
               input_tokens: Optional[int] = None,
               output_tokens: Optional[int] = None,
               wait_ms: Optional[int] = None) -> Dict[str, Any]:
        """用实测值结算预扣。返回含 ``overrun`` 的记录。"""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM llm_call_ledger WHERE ledger_id=?", (ledger_id,)
            ).fetchone()
            if row is None:
                raise LedgerConflict(f"预扣单不存在：{ledger_id}")
            reserved_tokens = int(row["reserved_tokens"])
            actual_tokens = max(0, int(actual_tokens))
            overrun = 1 if actual_tokens > reserved_tokens else 0
            if overrun:
                # 调用已经发生，无法追回；标记出来，下一次预扣会被上限拦下。
                logger.warning(
                    "模型调用实测超出预扣 task=%s step=%s reserved=%s actual=%s",
                    row["task_id"], row["step_id"], reserved_tokens, actual_tokens)
            cents = actual_cents if actual_cents is not None else row["reserved_cents"]
            changed = conn.execute(
                """
                UPDATE llm_call_ledger SET
                    status=?, actual_tokens=?, actual_cents=?, cost_known=?,
                    overrun=?, model=COALESCE(NULLIF(?, ''), model), settled_at=?,
                    http_status=COALESCE(?, http_status),
                    request_id=COALESCE(?, request_id),
                    usage_status=COALESCE(?, usage_status),
                    input_tokens=COALESCE(?, input_tokens),
                    output_tokens=COALESCE(?, output_tokens),
                    wait_ms=COALESCE(?, wait_ms)
                WHERE ledger_id=? AND status=?
                """,
                (STATUS_SETTLED, actual_tokens, cents,
                 1 if cents is not None else 0, overrun, model or "",
                 time.time(), http_status, request_id, usage_status,
                 input_tokens, output_tokens, wait_ms,
                 ledger_id, STATUS_RESERVED),
            ).rowcount
            conn.commit()
            if not changed:
                raise LedgerConflict(f"预扣单状态已变（{row['status']}）：{ledger_id}")
            latest = conn.execute(
                "SELECT * FROM llm_call_ledger WHERE ledger_id=?", (ledger_id,)
            ).fetchone()
            return dict(latest)
        finally:
            conn.close()

    def settle_attempt(self, ledger_id: str, *, actual_tokens: int,
                       input_tokens: Optional[int] = None,
                       output_tokens: Optional[int] = None,
                       model: str = "",
                       http_status: Optional[int] = 200,
                       request_id: Optional[str] = None,
                       wait_ms: Optional[int] = None) -> Dict[str, Any]:
        """一次真实 HTTP 尝试成功返回：用上游 usage 结算。"""
        return self.settle(
            ledger_id, actual_tokens=actual_tokens, model=model,
            http_status=http_status, request_id=request_id,
            usage_status="provider_reported", input_tokens=input_tokens,
            output_tokens=output_tokens, wait_ms=wait_ms)

    def settle_unknown(self, ledger_id: str, *, reason: str = "USAGE_MISSING",
                       http_status: Optional[int] = None,
                       wait_ms: Optional[int] = None) -> bool:
        """上游返回成功但没给 usage：保留预扣，把实际用量标成 unknown。

        关键：**不写 0**。0 会被当成"实测没花钱"，从而错误地释放额度并把
        费用从报表里抹掉；unknown 则继续占用预扣，报表也单独可查。
        """
        conn = self._conn()
        try:
            changed = conn.execute(
                """
                UPDATE llm_call_ledger SET
                    status=?, usage_status='unknown',
                    actual_cents=NULL, cost_known=0,
                    http_status=COALESCE(?, http_status),
                    wait_ms=COALESCE(?, wait_ms),
                    error_code=?, settled_at=?
                WHERE ledger_id=? AND status=?
                """,
                (STATUS_UNKNOWN, http_status, wait_ms, reason, time.time(),
                 ledger_id, STATUS_RESERVED),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def mark_attempt_timeout(self, ledger_id: str, *, error_code: str = "TIMEOUT",
                             wait_ms: Optional[int] = None) -> bool:
        """客户端超时：请求已发出、结果未知，保留预扣（与 unknown 区分开）。"""
        return self._mark_attempt_status(
            ledger_id, STATUS_TIMEOUT, error_code=error_code, wait_ms=wait_ms)

    def mark_attempt_unknown(self, ledger_id: str, *,
                             error_code: str = "UPSTREAM_UNKNOWN",
                             http_status: Optional[int] = None,
                             wait_ms: Optional[int] = None) -> bool:
        """上游执行结果未知（连接中断 / 5xx / 无法判断是否计费），保留预扣。"""
        return self._mark_attempt_status(
            ledger_id, STATUS_UNKNOWN, error_code=error_code,
            http_status=http_status, wait_ms=wait_ms)

    def _mark_attempt_status(self, ledger_id: str, status: str, *,
                             error_code: str,
                             http_status: Optional[int] = None,
                             wait_ms: Optional[int] = None) -> bool:
        conn = self._conn()
        try:
            changed = conn.execute(
                """
                UPDATE llm_call_ledger SET
                    status=?, error_code=?,
                    actual_cents=NULL, cost_known=0,
                    http_status=COALESCE(?, http_status),
                    wait_ms=COALESCE(?, wait_ms),
                    settled_at=?
                WHERE ledger_id=? AND status=?
                """,
                (status, error_code, http_status, wait_ms, time.time(),
                 ledger_id, STATUS_RESERVED),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def cancel_reservation(self, ledger_id: str, reason: str = "not_sent") -> bool:
        """确认请求没有发出去时退还预扣（例如准备阶段就失败）。"""
        conn = self._conn()
        try:
            changed = conn.execute(
                "UPDATE llm_call_ledger SET status=?, settled_at=?, error_code=? "
                "WHERE ledger_id=? AND status=?",
                (STATUS_RELEASED, time.time(), reason, ledger_id, STATUS_RESERVED),
            ).rowcount
            conn.commit()
            return bool(changed)
        finally:
            conn.close()

    def abandon_dead_owners(self) -> int:
        """把"持有进程已死"的预扣标记为 unknown（不退还，保守计费）。

        为什么要做：进程被杀时预扣单停在 reserved，若一直不清，任务预算会被
        永久占住；若直接退还，又不知道上游是否已经计费。标记 unknown 并**保留
        预扣额度**是唯一不撒谎的处理方式——用量未知不等于没花钱。
        """
        try:
            from services.generation_tasks import _pid_alive
        except Exception:  # noqa: BLE001
            return 0
        conn = self._conn()
        try:
            rows = conn.execute(
                f"SELECT ledger_id, owner_pid, owner_host FROM llm_call_ledger "
                f"WHERE status=?", (STATUS_RESERVED,)
            ).fetchall()
            host_now = self._owner.get("host")
            abandoned = 0
            for row in rows:
                if row["owner_host"] and host_now and row["owner_host"] != host_now:
                    continue  # 跨机进程无法判断，保留 reserved
                if _pid_alive(row["owner_pid"]):
                    continue
                abandoned += conn.execute(
                    "UPDATE llm_call_ledger SET status=?, error_code='OWNER_LOST', "
                    "settled_at=? WHERE ledger_id=? AND status=?",
                    (STATUS_UNKNOWN, time.time(), row["ledger_id"], STATUS_RESERVED),
                ).rowcount
            conn.commit()
            if abandoned:
                logger.warning("预算账本：%s 笔预扣的持有进程已失联，标记 unknown", abandoned)
            return abandoned
        finally:
            conn.close()

    # ---------------- 查询 ----------------

    def chain_snapshot(self, chain_id: str) -> Dict[str, Any]:
        """链预算快照：上限、已用、版本戳一起返回，重启后可核对。"""

        cid = str(chain_id or "").strip()
        conn = self._conn()
        try:
            budget = conn.execute(
                "SELECT * FROM chain_budget WHERE chain_id=?", (cid,)
            ).fetchone()
            used_tokens, used_cents, calls, unknown_cost = self._aggregate(
                conn, "chain_id=?", (cid,))
        finally:
            conn.close()
        return {
            "chain_id": cid,
            "budget": dict(budget) if budget else None,
            "used_tokens": used_tokens,
            "used_cents": None if unknown_cost else round(used_cents, 8),
            "calls": calls,
            "http_attempts": calls,
        }

    def snapshot(self, task_id: str) -> Dict[str, Any]:
        """任务账本快照：用于验收、排障与对外查询。"""
        conn = self._conn()
        try:
            budget = conn.execute(
                "SELECT * FROM task_budget WHERE task_id=?", (task_id,)
            ).fetchone()
            used_tokens, used_cents, calls, unknown_cost = self._aggregate(
                conn, "task_id=?", (task_id,))
            step_tokens, step_cents, steps, step_unknown_cost = self._aggregate(
                conn, "task_id=?", (task_id,), kinds=(KIND_STEP,))
            overrun = conn.execute(
                "SELECT COALESCE(SUM(overrun), 0) AS n FROM llm_call_ledger WHERE task_id=?",
                (task_id,),
            ).fetchone()["n"]
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM llm_call_ledger WHERE task_id=? ORDER BY created_at ASC",
                (task_id,)).fetchall()]
        finally:
            conn.close()
        attempts = [r for r in rows if r.get("kind") == KIND_HTTP]
        return {
            "task_id": task_id,
            "budget": dict(budget) if budget else None,
            "used_tokens": used_tokens,
            "used_cents": None if unknown_cost else round(used_cents, 8),
            # calls = 真实出站尝试口径（不是步骤数）
            "calls": calls,
            "http_attempts": calls,
            "steps": steps,
            "step_tokens": step_tokens,
            "step_cents": None if step_unknown_cost else round(step_cents, 8),
            "attempts": [{
                "attempt_no": r.get("attempt_no"),
                "status": r.get("status"),
                "http_status": r.get("http_status"),
                "usage_status": r.get("usage_status"),
                "actual_tokens": r.get("actual_tokens"),
                "reserved_tokens": r.get("reserved_tokens"),
                "error_code": r.get("error_code"),
            } for r in attempts],
            "overrun_calls": int(overrun),
            "unknown_cost": unknown_cost,
            "rows": rows,
        }

    def daily_snapshot(self, account_group: Optional[str] = None,
                       day: Optional[str] = None) -> Dict[str, Any]:
        day = day or today_key()
        conn = self._conn()
        try:
            if account_group is None:
                tokens, cents, calls, unknown_cost = self._aggregate(conn, "day=?", (day,))
                steps = self._aggregate(conn, "day=?", (day,), kinds=(KIND_STEP,))[2]
            else:
                tokens, cents, calls, unknown_cost = self._aggregate(
                    conn, "day=? AND account_group=?", (day, account_group))
                steps = self._aggregate(
                    conn, "day=? AND account_group=?", (day, account_group),
                    kinds=(KIND_STEP,))[2]
        finally:
            conn.close()
        legacy = 0
        try:
            legacy = int(self._legacy_daily() or 0)
        except Exception:  # noqa: BLE001
            legacy = 0
        return {
            "day": day,
            "account_group": account_group,
            "ledger_tokens": tokens,
            "ledger_cents": None if unknown_cost else round(cents, 8),
            "calls": calls,
            "http_attempts": calls,
            "steps": steps,
            "legacy_tracker_tokens": legacy,
            "effective_tokens": max(tokens, legacy),
            "limit_tokens": self.daily_token_limit,
            "remaining_tokens": max(0, self.daily_token_limit - max(tokens, legacy)),
            "unknown_cost": unknown_cost,
        }

    def open_chain(self, chain_id: str, task_type: str = "team_chain_v1",
                   account_group: str = "default") -> Dict[str, Any]:
        """显式登记链路预算（幂等）。产线由首次真实尝试惰性登记。"""
        with self._tx() as conn:
            return dict(self._ensure_chain_budget(
                conn, chain_id, task_type, account_group))

    def chain_snapshot(self, chain_id: str) -> Dict[str, Any]:
        """整链口径：全链上限 + 已用 + 按角色的真实尝试分布。"""
        conn = self._conn()
        try:
            chain = conn.execute(
                "SELECT * FROM chain_budget WHERE chain_id=?", (chain_id,)
            ).fetchone()
            tokens, cents, calls, unknown_cost = self._aggregate(
                conn, "chain_id=?", (chain_id,))
            steps = self._aggregate(
                conn, "chain_id=?", (chain_id,), kinds=(KIND_STEP,))[2]
            roles = [dict(r) for r in conn.execute(
                """
                SELECT role_id,
                       COUNT(*) AS attempts,
                       COALESCE(SUM(COALESCE(actual_tokens, reserved_tokens)), 0) AS tokens
                FROM llm_call_ledger
                WHERE chain_id=? AND kind=? AND status <> ?
                GROUP BY role_id ORDER BY role_id
                """,
                (chain_id, KIND_HTTP, STATUS_RELEASED)).fetchall()]
        finally:
            conn.close()
        return {
            "chain_id": chain_id,
            "budget": dict(chain) if chain else None,
            "used_tokens": tokens,
            "used_cents": None if unknown_cost else round(cents, 8),
            "calls": calls,
            "http_attempts": calls,
            "steps": steps,
            "roles": roles,
            "unknown_cost": unknown_cost,
        }

    def list_tasks(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM task_budget ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
