#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生产库迁移执行器（SQLite）。

背景
----
生产 ``application-prod.yml`` 使用 ``ddl-auto: none``，但 2026-10/11 的几份迁移
散落在 ``backend-health/db/migration``、``deploy/migrations`` 和 docs/205 中，
其中 2026-10-26 / 2026-10-27 两份脚本直接 ``ALTER TABLE ... ADD COLUMN``，
重复执行会因"列已存在"失败；docs/205 要求的 nutrition_report 三列还没有独立脚本。

本执行器把上述迁移收敛成一份**有序、可重复执行**的清单：

1. SQLite 不支持 ``ADD COLUMN IF NOT EXISTS``，所以每条加列前先查 ``PRAGMA table_info``；
2. 所有步骤在**一个事务**内执行，任一步失败整体 ROLLBACK，数据库回到执行前状态；
3. 执行前可选一致性备份（sqlite3 backup API，含 WAL 未 checkpoint 内容）；
4. 执行后做结构 / 索引 / 行数 / integrity_check 校验，并可用 ``--check`` 只读复核；
5. 第二次执行应输出 ``APPLIED 0``，这是幂等性的直接证据。

用法
----
    # 只读检查（生产巡检）
    python run_migrations.py --db /app/data/health.db --check

    # 备份 + 执行
    python run_migrations.py --db /app/data/health.db \
        --backup /app/data/health.db.bak-$(date +%Y%m%d-%H%M%S)

    # 打印清单
    python run_migrations.py --list

注意
----
- 生产执行前必须停写（或确认维护窗口），本工具不会阻止其它进程写入；
- 本工具只做加法迁移（建表 / 加列 / 补索引 / 可空列回填），不删列、不改类型；
- 失败回滚优先依赖事务；若进程被强杀导致事务未回滚，用执行前的备份恢复。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 迁移清单（顺序即执行顺序）
# ---------------------------------------------------------------------------

STEP_ORDER: Sequence[Tuple[str, str, str]] = (
    (
        "01_article_candidate_base",
        "deploy/migrations/20261024_article_candidate.sql",
        "article_candidate 基线表 + idx_article_candidate_article_created",
    ),
    (
        "02_article_candidate_review_fields",
        "deploy/migrations/20261024_article_candidate_review_upgrade.sql",
        "article_candidate.version / reviewed_by / reviewed_at / review_note",
    ),
    (
        "03_article_candidate_three_states",
        "backend-health/db/migration/2026-10-26-s2-candidate-three-states.sql",
        "审核/发布三态、article 内容版本、article_publication 事件表与历史回填",
    ),
    (
        "04_food_basis_columns",
        "backend-health/db/migration/2026-10-27-t8-food-basis-columns.sql",
        "food 生熟/基准字段（按 JPA 列名 basis_massg）",
    ),
    (
        "05_password_audit_log",
        "backend-health/db/migration/2026-11-13-wp08-password-audit-log.sql",
        "password_audit_log 表 + 两个索引",
    ),
    (
        "06_tool_write_idempotency",
        "backend-health/db/migration/2026-11-13-wp11-tool-write-idempotency.sql",
        "tool_write_idempotency 表（含 request_hash）+ 唯一/过期索引",
    ),
    (
        "07_nutrition_report_version_columns",
        "docs/205-营养计算可追溯-2026-11-14.md",
        "nutrition_report.calc_version / food_data_digest / coverage_json",
    ),
    (
        "08_article_evidence_review_ledger",
        "backend-health/db/migration/2026-11-14-article-claim-binding-review-ledger.sql",
        "article.evidence_json + article_review_ledger 表与两个索引",
    ),
    (
        "09_diet_meal_revision",
        "docs/221-饮食记录并发控制与幂等-2026-11-14.md §2.4 + DataInitializer.applyDietMealRevisionSchema()",
        "diet_meal.revision（Hibernate @Version 乐观并发版本号）+ 历史行回填 0",
    ),
    (
        "10_snapshot_and_claim_columns",
        "NutritionReportService 实算快照（docs/209）+ docs/execution-prompts/2026-11-14/T02 认领凭证",
        "nutrition_report.snapshot_json / record_digest + tool_write_idempotency.claim_id",
    ),
    (
        "11_article_generation_and_chart_tables",
        "docs/141-文章生成产物落库-2026-11-01.md + docs/174-图表证据固定与引用-2026-11-02.md",
        "article_candidate.generation_id + article_generation_artifact / chart_evidence / article_candidate_chart_ref 三表与索引",
    ),
    (
        "12_profile_correction_log",
        "backend-health/db/migration/2026-11-14-t05-profile-correction-log.sql + docs/228",
        "profile_correction_log 表（档案更正留痕）与两个索引",
    ),
    (
        "13_generation_artifact_trace",
        "backend-health/db/migration/2026-11-14-r04-generation-artifact-trace.sql + docs/215",
        "article_generation_artifact.trace_id（跨服务恢复沿用原链路 trace）",
    ),
    (
        "14_delegation_scope_audit",
        "backend-health/db/migration/2026-11-22-delegation-scope-audit.sql + docs/308",
        "family_relation 授权范围/生效期/授权与撤销时间 + delegation_audit 审计表",
    ),
)

KEY_TABLES = (
    "user",
    "food",
    "diet_meal",
    "diet_item",
    "exercise_record",
    "article",
    "article_candidate",
    "article_publication",
    "article_review_ledger",
    "body_metrics_history",
    "nutrition_report",
    "tool_write_idempotency",
    "password_audit_log",
    "article_generation_artifact",
    "chart_evidence",
    "article_candidate_chart_ref",
    "profile_correction_log",
    "family_relation",
    "delegation_audit",
)

REQUIRED_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "article_candidate": (
        "version",
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "technical_status",
        "review_status",
        "publish_status",
        "publish_at",
        "previous_article_json",
        "base_article_revision",
        "base_article_hash",
        "candidate_payload_hash",
        "reviewed_payload_hash",
        "generation_id",
    ),
    "article": ("content_revision", "content_hash", "evidence_json"),
    "article_review_ledger": (
        "article_id",
        "candidate_id",
        "kind",
        "decision",
        "reviewer",
        "reviewed_at",
        "payload_hash",
        "granularity",
        "note",
        "items_json",
        "ai_precheck_json",
        "schema_version",
    ),
    "article_publication": (
        "article_id",
        "idempotency_key",
        "request_hash",
        "event_type",
    ),
    "food": (
        "food_state",
        "preparation_method",
        "basis_massg",
        "edible_basis",
        "source_version",
        "basis_review_status",
    ),
    "password_audit_log": (
        "actor_id",
        "actor_username",
        "target_user_id",
        "target_username",
        "success",
        "reason_code",
        "client_ip",
        "created_at",
    ),
    "tool_write_idempotency": (
        "user_id",
        "connector",
        "client_token",
        "status",
        "result_json",
        "request_hash",
        "claim_id",
        "created_at",
        "expires_at",
    ),
    "nutrition_report": (
        "calc_version",
        "food_data_digest",
        "coverage_json",
        "snapshot_json",
        "record_digest",
    ),
    "diet_meal": ("revision",),
    "article_generation_artifact": (
        "generation_id",
        "article_id",
        "base_article_revision",
        "base_article_hash",
        "request_hash",
        "pipeline_config_version",
        "food_ids_json",
        "payload_json",
        "payload_sha256",
        "mother_draft_sha256",
        "checkpoint_id",
        "status",
        "candidate_id",
        "last_error",
        "trace_id",
        "created_at",
        "updated_at",
    ),
    "chart_evidence": (
        "chart_id",
        "evidence_digest",
        "evidence_version",
        "payload_json",
        "payload_sha256",
        "chart_asset_sha256",
        "chart_asset",
        "status",
        "created_at",
    ),
    "article_candidate_chart_ref": (
        "candidate_id",
        "chart_id",
        "evidence_digest",
        "evidence_version",
        "created_at",
    ),
    "profile_correction_log": (
        "user_id",
        "actor_id",
        "field",
        "old_value",
        "new_value",
        "source_text",
        "source_channel",
        "conversation_id",
        "turn_ref",
        "trace_id",
        "created_at",
    ),
    "family_relation": (
        "scope",
        "effective_from",
        "effective_until",
        "authorized_at",
        "authorized_by",
        "revoked_at",
        "revoked_by",
    ),
    "delegation_audit": (
        "relation_id",
        "actor_id",
        "subject_id",
        "action",
        "decision",
        "reason",
        "request_id",
        "detail",
        "created_at",
    ),
}

REQUIRED_INDEXES: Dict[str, Tuple[str, ...]] = {
    "article_candidate": ("idx_article_candidate_article_created",),
    "article_publication": ("idx_pub_article", "idx_pub_idem"),
    "article_review_ledger": ("idx_review_ledger_candidate", "idx_review_ledger_article"),
    "password_audit_log": ("idx_pwd_audit_created", "idx_pwd_audit_target"),
    "tool_write_idempotency": ("uq_tool_write_idem", "idx_tool_write_idem_expires"),
    "nutrition_report": ("idx_nutrition_user_date",),
    "article_generation_artifact": ("uk_generation_id", "idx_generation_article"),
    "chart_evidence": ("uq_chart_evidence_digest",),
    "article_candidate_chart_ref": ("uq_candidate_chart_ref",),
    "delegation_audit": (
        "idx_delegation_audit_relation",
        "idx_delegation_audit_actor",
    ),
    "profile_correction_log": (
        "idx_profile_correction_user",
        "idx_profile_correction_turn",
    ),
}


class MigrationError(RuntimeError):
    """迁移步骤失败（事务已回滚）。"""


class Reporter:
    def __init__(self) -> None:
        self.actions: List[Dict[str, str]] = []

    def add(self, step: str, action: str, detail: str = "") -> None:
        self.actions.append({"step": step, "action": action, "detail": detail})
        print(f"[{step}] {action}" + (f"：{detail}" if detail else ""))

    @property
    def applied(self) -> int:
        return sum(1 for a in self.actions if a["action"] == "applied")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def open_db(path: Path, read_only: bool = False) -> sqlite3.Connection:
    if not path.exists():
        raise MigrationError(f"数据库不存在：{path}")
    if read_only:
        uri = f"file:{path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def column_names(conn: sqlite3.Connection, table: str) -> Dict[str, str]:
    return {
        str(r[1]): str(r[2] or "")
        for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    }


def index_names(conn: sqlite3.Connection, table: str) -> List[str]:
    return [
        str(r[1])
        for r in conn.execute(f'PRAGMA index_list("{table}")').fetchall()
    ]


def add_column(
    conn: sqlite3.Connection,
    reporter: Reporter,
    step: str,
    table: str,
    column: str,
    decl: str,
) -> None:
    if not table_exists(conn, table):
        raise MigrationError(f"{step}: 依赖表 {table} 不存在")
    if column in column_names(conn, table):
        reporter.add(step, "skip", f"{table}.{column} 已存在")
        return
    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {decl}')
    reporter.add(step, "applied", f"{table}.{column}")


def execute_script(
    conn: sqlite3.Connection, sql: str, name: str
) -> None:
    # 注意：不能用 executescript —— 它会先隐式 COMMIT，
    # 从而绕过外层“单事务、失败整体回滚”的保证。
    try:
        conn.execute(sql)
    except sqlite3.Error as exc:  # noqa: PERF203
        raise MigrationError(f"{name}: {exc}") from exc


def report_backfill(
    reporter: Reporter, step: str, label: str, cursor: sqlite3.Cursor
) -> None:
    """回填语句带 WHERE：影响 0 行记为 skip，保证第二次执行 applied=0。"""
    rows = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    if rows:
        reporter.add(step, "applied", f"{label} {rows} 行")
    else:
        reporter.add(step, "skip", f"{label} 0 行")


def ensure_index(
    conn: sqlite3.Connection, reporter: Reporter, step: str, sql: str, index: str
) -> None:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (index,)
    ).fetchone()
    if exists:
        reporter.add(step, "skip", f"索引 {index} 已存在")
        return
    conn.execute(sql)
    reporter.add(step, "applied", f"索引 {index}")


# ---------------------------------------------------------------------------
# 各迁移步骤
# ---------------------------------------------------------------------------


def step_01_article_candidate_base(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "01_article_candidate_base"
    if table_exists(conn, "article_candidate"):
        reporter.add(step, "skip", "article_candidate 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE article_candidate (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id INTEGER NOT NULL,
                status VARCHAR(32) NOT NULL,
                quality_score INTEGER,
                created_at BIGINT NOT NULL,
                original_json TEXT NOT NULL,
                candidate_json TEXT NOT NULL,
                report_json TEXT NOT NULL,
                version BIGINT NOT NULL DEFAULT 0,
                reviewed_by VARCHAR(255),
                reviewed_at BIGINT,
                review_note TEXT
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 article_candidate")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_article_candidate_article_created "
        "ON article_candidate(article_id, created_at)",
        "idx_article_candidate_article_created",
    )


def step_02_review_fields(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "02_article_candidate_review_fields"
    add_column(conn, reporter, step, "article_candidate", "version", "BIGINT NOT NULL DEFAULT 0")
    add_column(conn, reporter, step, "article_candidate", "reviewed_by", "VARCHAR(255)")
    add_column(conn, reporter, step, "article_candidate", "reviewed_at", "BIGINT")
    add_column(conn, reporter, step, "article_candidate", "review_note", "TEXT")


def step_03_three_states(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "03_article_candidate_three_states"
    for col in ("technical_status", "review_status", "publish_status"):
        add_column(conn, reporter, step, "article_candidate", col, "TEXT")
    add_column(conn, reporter, step, "article_candidate", "publish_at", "INTEGER")
    add_column(conn, reporter, step, "article_candidate", "previous_article_json", "TEXT")
    add_column(conn, reporter, step, "article_candidate", "base_article_revision", "INTEGER")
    add_column(conn, reporter, step, "article_candidate", "base_article_hash", "TEXT")
    add_column(conn, reporter, step, "article_candidate", "candidate_payload_hash", "TEXT")
    add_column(conn, reporter, step, "article_candidate", "reviewed_payload_hash", "TEXT")

    add_column(conn, reporter, step, "article", "content_revision", "INTEGER DEFAULT 0")
    add_column(conn, reporter, step, "article", "content_hash", "TEXT")

    if table_exists(conn, "article_publication"):
        reporter.add(step, "skip", "article_publication 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE article_publication (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id INTEGER NOT NULL,
                candidate_id INTEGER,
                from_revision INTEGER,
                to_revision INTEGER,
                before_snapshot TEXT,
                after_snapshot TEXT,
                before_hash TEXT,
                after_hash TEXT,
                review_reference TEXT,
                publisher_id TEXT,
                published_at INTEGER,
                idempotency_key TEXT,
                request_hash TEXT,
                rollback_of INTEGER,
                rollback_reason TEXT,
                event_type TEXT
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 article_publication")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_pub_article ON article_publication(article_id)",
        "idx_pub_article",
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pub_idem "
        "ON article_publication(idempotency_key)",
        "idx_pub_idem",
    )

    # 历史数据回填：全部带 WHERE，重复执行影响 0 行
    cursor = conn.execute(
        "UPDATE article_candidate SET publish_status='draft' WHERE publish_status IS NULL"
    )
    report_backfill(reporter, step, "回填 publish_status", cursor)
    cursor = conn.execute(
        "UPDATE article_candidate SET review_status='pending' WHERE review_status IS NULL"
    )
    report_backfill(reporter, step, "回填 review_status", cursor)
    cursor = conn.execute(
        """
        UPDATE article_candidate
           SET technical_status = CASE
                 WHEN report_json LIKE '%"gateStatus":"published"%'      THEN 'passed'
                 WHEN report_json LIKE '%"gateStatus":"pending_review"%' THEN 'passed'
                 WHEN report_json LIKE '%"gateStatus":"rejected"%'
                      AND (reviewed_by IS NULL OR TRIM(reviewed_by) = '') THEN 'failed'
                 WHEN report_json LIKE '%"gateStatus":"rejected"%'        THEN 'passed'
                 ELSE 'error'
               END
         WHERE technical_status IS NULL
        """
    )
    report_backfill(reporter, step, "回填 technical_status", cursor)
    cursor = conn.execute(
        """
        UPDATE article_candidate
           SET review_note = COALESCE(review_note, '')
               || '〔迁移说明：历史审核记录未绑定审核对象哈希，已置为待复核〕'
         WHERE status = 'reviewed'
           AND (review_note IS NULL OR review_note NOT LIKE '%迁移说明%')
        """
    )
    report_backfill(reporter, step, "补审核说明", cursor)
    cursor = conn.execute(
        "UPDATE article SET content_revision = 1 WHERE content_revision IS NULL"
    )
    report_backfill(reporter, step, "回填 article.content_revision", cursor)


def step_04_food_basis(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "04_food_basis_columns"
    # 注意：实体 Food.basisMassG 的 JPA 列名是 basis_massg；
    # 2026-10-27 脚本写的是 basis_mass_g，直接执行会建出实体不读的"孤儿列"。
    if "basis_mass_g" in column_names(conn, "food") and "basis_massg" not in column_names(conn, "food"):
        reporter.add(
            step,
            "warn",
            "food 存在旧脚本列 basis_mass_g，但实体读 basis_massg；将补建 basis_massg（不删旧列）",
        )
    add_column(conn, reporter, step, "food", "food_state", "TEXT DEFAULT 'unknown'")
    add_column(conn, reporter, step, "food", "preparation_method", "TEXT")
    add_column(conn, reporter, step, "food", "basis_massg", "NUMERIC(19,2)")
    add_column(conn, reporter, step, "food", "edible_basis", "INTEGER")
    add_column(conn, reporter, step, "food", "source_version", "TEXT")
    add_column(conn, reporter, step, "food", "basis_review_status", "TEXT DEFAULT 'pending'")
    cursor = conn.execute(
        "UPDATE food SET food_state='unknown' WHERE food_state IS NULL"
    )
    report_backfill(reporter, step, "回填 food_state", cursor)
    cursor = conn.execute(
        "UPDATE food SET basis_review_status='pending' WHERE basis_review_status IS NULL"
    )
    report_backfill(reporter, step, "回填 basis_review_status", cursor)


def step_05_password_audit(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "05_password_audit_log"
    if table_exists(conn, "password_audit_log"):
        reporter.add(step, "skip", "password_audit_log 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE password_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_id INTEGER,
                actor_username VARCHAR(64),
                target_user_id INTEGER,
                target_username VARCHAR(64),
                success INTEGER NOT NULL,
                reason_code VARCHAR(64) NOT NULL,
                client_ip VARCHAR(64),
                created_at INTEGER NOT NULL
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 password_audit_log")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_pwd_audit_created ON password_audit_log(created_at)",
        "idx_pwd_audit_created",
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_pwd_audit_target ON password_audit_log(target_username)",
        "idx_pwd_audit_target",
    )


def step_06_idempotency(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "06_tool_write_idempotency"
    if table_exists(conn, "tool_write_idempotency"):
        reporter.add(step, "skip", "tool_write_idempotency 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE tool_write_idempotency (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                connector VARCHAR(32) NOT NULL,
                client_token VARCHAR(64) NOT NULL,
                status VARCHAR(16) NOT NULL,
                result_json TEXT,
                request_hash VARCHAR(64),
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 tool_write_idempotency")
    add_column(
        conn, reporter, step, "tool_write_idempotency", "request_hash", "VARCHAR(64)"
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_tool_write_idem "
        "ON tool_write_idempotency(user_id, connector, client_token)",
        "uq_tool_write_idem",
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_tool_write_idem_expires "
        "ON tool_write_idempotency(expires_at)",
        "idx_tool_write_idem_expires",
    )


def step_07_nutrition_columns(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "07_nutrition_report_version_columns"
    add_column(conn, reporter, step, "nutrition_report", "calc_version", "VARCHAR(255)")
    add_column(conn, reporter, step, "nutrition_report", "food_data_digest", "VARCHAR(255)")
    add_column(conn, reporter, step, "nutrition_report", "coverage_json", "VARCHAR(2000)")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_nutrition_user_date "
        "ON nutrition_report(user_id, report_date)",
        "idx_nutrition_user_date",
    )


def step_08_evidence_review_ledger(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "08_article_evidence_review_ledger"
    # 与 2026-11-14-article-claim-binding-review-ledger.sql 等价。
    # 这两项同时是 /api/health/ready 的必需项（docs/210 §9.3、docs/212 §4.4），
    # 漏掉会"迁移校验通过、就绪检查 503"，所以必须由执行器正式登记。
    add_column(conn, reporter, step, "article", "evidence_json", "TEXT")

    if table_exists(conn, "article_review_ledger"):
        reporter.add(step, "skip", "article_review_ledger 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE article_review_ledger (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id        INTEGER,
                candidate_id      INTEGER,
                kind              VARCHAR(24) NOT NULL,
                decision          VARCHAR(16),
                reviewer          VARCHAR(128),
                reviewed_at       INTEGER,
                payload_hash      VARCHAR(64),
                granularity       VARCHAR(24),
                note              TEXT,
                items_json        TEXT,
                ai_precheck_json  TEXT,
                schema_version    INTEGER
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 article_review_ledger")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_review_ledger_candidate "
        "ON article_review_ledger(candidate_id, reviewed_at)",
        "idx_review_ledger_candidate",
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_review_ledger_article "
        "ON article_review_ledger(article_id, reviewed_at)",
        "idx_review_ledger_article",
    )


def step_09_diet_meal_revision(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "09_diet_meal_revision"
    # docs/221：Hibernate @Version。缺列时 PUT/DELETE /api/diet/meal/{id} 会因
    # "no such column: revision" 直接 500，这是生产 ddl-auto=none 下最直接的阻断。
    # 已有数据的表不能加 NOT NULL，所以先加可空列，再把历史行回填为 0
    # （客户端读到 0，与"新建记录 revision=0"一致）。
    add_column(conn, reporter, step, "diet_meal", "revision", "BIGINT DEFAULT 0")
    cursor = conn.execute("UPDATE diet_meal SET revision = 0 WHERE revision IS NULL")
    report_backfill(reporter, step, "回填 diet_meal.revision", cursor)


def step_10_snapshot_and_claim_columns(conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "10_snapshot_and_claim_columns"
    # NutritionReportService 写报告时会 setSnapshotJson / setRecordDigest，
    # 两列缺失会让保存营养报告直接失败（与 docs/205 的三列同属"漏了才报错"）。
    add_column(conn, reporter, step, "nutrition_report", "snapshot_json", "TEXT")
    add_column(conn, reporter, step, "nutrition_report", "record_digest", "VARCHAR(80)")
    # docs/222 T02：认领凭证。ToolWriteIdempotencyStore 的 INSERT/SELECT/UPDATE
    # 全部引用 claim_id；缺失时写回幂等直接返回 503，所有写端点不可用。
    # 历史行为 NULL：无法被任何执行者标记成功，只能按租约过期回收（有意的 fail-closed）。
    add_column(conn, reporter, step, "tool_write_idempotency", "claim_id", "VARCHAR(64)")


def step_11_article_generation_and_chart_tables(
        conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "11_article_generation_and_chart_tables"
    # docs/141 / docs/174：文章生成产物与图表证据链。这三张表和 generation_id
    # 此前只靠开发库 ddl-auto=update 建，生产 ddl-auto=none 下相关端点首发即失败，
    # 所以正式纳入执行器。列名/长度按实体注解与 Spring 命名策略（generationId ->
    # generation_id）。主键统一用 INTEGER PRIMARY KEY AUTOINCREMENT：SQLite 只允许
    # 自增挂在 INTEGER 主键上（rowid 本身是 64 位），实体里的 Long/String 读回无影响。
    add_column(conn, reporter, step, "article_candidate", "generation_id", "VARCHAR(64)")

    if table_exists(conn, "article_generation_artifact"):
        reporter.add(step, "skip", "article_generation_artifact 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE article_generation_artifact (
                id                     INTEGER PRIMARY KEY AUTOINCREMENT,
                generation_id          VARCHAR(64) NOT NULL,
                article_id             INTEGER NOT NULL,
                base_article_revision  INTEGER,
                base_article_hash      VARCHAR(255),
                request_hash           VARCHAR(64),
                pipeline_config_version VARCHAR(64),
                food_ids_json          TEXT,
                payload_json           TEXT,
                payload_sha256         VARCHAR(64),
                mother_draft_sha256    VARCHAR(64),
                checkpoint_id          VARCHAR(128),
                status                 VARCHAR(32),
                candidate_id           INTEGER,
                last_error             TEXT,
                created_at             BIGINT,
                updated_at             BIGINT
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 article_generation_artifact")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE UNIQUE INDEX IF NOT EXISTS uk_generation_id "
        "ON article_generation_artifact(generation_id)",
        "uk_generation_id",
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_generation_article "
        "ON article_generation_artifact(article_id)",
        "idx_generation_article",
    )

    if table_exists(conn, "chart_evidence"):
        reporter.add(step, "skip", "chart_evidence 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE chart_evidence (
                id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                chart_id           VARCHAR(64) NOT NULL,
                evidence_digest    VARCHAR(64) NOT NULL,
                evidence_version   VARCHAR(32) NOT NULL,
                payload_json       TEXT,
                payload_sha256     VARCHAR(64),
                chart_asset_sha256 VARCHAR(64) NOT NULL,
                chart_asset        BLOB NOT NULL,
                status             VARCHAR(16) NOT NULL,
                created_at         VARCHAR(32) NOT NULL
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 chart_evidence")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_chart_evidence_digest "
        "ON chart_evidence(chart_id, evidence_digest)",
        "uq_chart_evidence_digest",
    )

    if table_exists(conn, "article_candidate_chart_ref"):
        reporter.add(step, "skip", "article_candidate_chart_ref 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE article_candidate_chart_ref (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id     INTEGER NOT NULL,
                chart_id         VARCHAR(64) NOT NULL,
                evidence_digest  VARCHAR(64) NOT NULL,
                evidence_version VARCHAR(32) NOT NULL,
                created_at       VARCHAR(32) NOT NULL
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 article_candidate_chart_ref")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_candidate_chart_ref "
        "ON article_candidate_chart_ref(candidate_id, chart_id)",
        "uq_candidate_chart_ref",
    )


def step_12_profile_correction_log(
        conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "12_profile_correction_log"
    # docs/228：对话中的档案更正必须留痕。表缺失时 ProfileCorrectionService
    # 的事务会失败并回滚（档案保持原值），属于有意的 fail-closed，
    # 不能让"改了但没记"的半状态出现。
    if table_exists(conn, "profile_correction_log"):
        reporter.add(step, "skip", "profile_correction_log 已存在")
    else:
        execute_script(
            conn,
            """
            CREATE TABLE profile_correction_log (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id         INTEGER NOT NULL,
                actor_id        INTEGER NOT NULL,
                field           VARCHAR(32) NOT NULL,
                old_value       VARCHAR(64),
                new_value       VARCHAR(64) NOT NULL,
                source_text     VARCHAR(200),
                source_channel  VARCHAR(16) NOT NULL,
                conversation_id VARCHAR(64),
                turn_ref        VARCHAR(96),
                trace_id        VARCHAR(64),
                created_at      VARCHAR(40) NOT NULL
            );
            """,
            step,
        )
        reporter.add(step, "applied", "创建 profile_correction_log")
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_profile_correction_user "
        "ON profile_correction_log(user_id, id)",
        "idx_profile_correction_user",
    )
    ensure_index(
        conn,
        reporter,
        step,
        "CREATE INDEX IF NOT EXISTS idx_profile_correction_turn "
        "ON profile_correction_log(user_id, turn_ref, field)",
        "idx_profile_correction_turn",
    )


def step_13_generation_artifact_trace(
        conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "13_generation_artifact_trace"
    # docs/215 跨服务恢复：补偿线程没有请求 MDC，只能把首次调用的 traceId
    # 存在产物行上；旧库缺列时补齐（SQLite 的 CREATE TABLE IF NOT EXISTS 不会补列）。
    add_column(conn, reporter, step,
               "article_generation_artifact", "trace_id", "VARCHAR(64)")


def step_14_delegation_scope_audit(
        conn: sqlite3.Connection, reporter: Reporter) -> None:
    step = "14_delegation_scope_audit"
    # docs/308：关系不能只是一个布尔开关，必须能证明授权范围、生效期与撤销时间。
    # 历史行没有原始值，只能按旧的全量范围与创建时间做最保守回填；撤销时间不猜。
    if table_exists(conn, "family_relation"):
        add_column(conn, reporter, step, "family_relation", "scope", "VARCHAR(255)")
        add_column(conn, reporter, step, "family_relation", "effective_from", "DATETIME")
        add_column(conn, reporter, step, "family_relation", "effective_until", "DATETIME")
        add_column(conn, reporter, step, "family_relation", "authorized_at", "DATETIME")
        add_column(conn, reporter, step, "family_relation", "authorized_by", "INTEGER")
        add_column(conn, reporter, step, "family_relation", "revoked_at", "DATETIME")
        add_column(conn, reporter, step, "family_relation", "revoked_by", "INTEGER")

        report_backfill(
            reporter, step, "family_relation.scope 回填",
            conn.execute(
                "UPDATE family_relation SET scope='READ,WRITE,UPDATE,DELETE,EXPORT' "
                "WHERE scope IS NULL OR TRIM(scope)=''"
            ),
        )
        report_backfill(
            reporter, step, "family_relation.authorized_at 回填",
            conn.execute(
                "UPDATE family_relation SET authorized_at=created_at "
                "WHERE status='confirmed' AND authorized_at IS NULL"
            ),
        )
        report_backfill(
            reporter, step, "family_relation.authorized_by 回填",
            conn.execute(
                "UPDATE family_relation SET authorized_by=ward_id "
                "WHERE status='confirmed' AND authorized_by IS NULL"
            ),
        )
        report_backfill(
            reporter, step, "family_relation.effective_from 回填",
            conn.execute(
                "UPDATE family_relation SET effective_from=created_at "
                "WHERE status='confirmed' AND effective_from IS NULL"
            ),
        )

    execute_script(
        conn,
        "CREATE TABLE IF NOT EXISTS delegation_audit ("
        "audit_id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "relation_id INTEGER NOT NULL,"
        "actor_id INTEGER NOT NULL,"
        "subject_id INTEGER,"
        "action VARCHAR(32) NOT NULL,"
        "decision VARCHAR(16) NOT NULL,"
        "reason VARCHAR(64),"
        "request_id VARCHAR(64),"
        "detail TEXT,"
        "created_at DATETIME NOT NULL)",
        step,
    )
    ensure_index(
        conn, reporter, step,
        "CREATE INDEX IF NOT EXISTS idx_delegation_audit_relation "
        "ON delegation_audit(relation_id, audit_id)",
        "idx_delegation_audit_relation",
    )
    ensure_index(
        conn, reporter, step,
        "CREATE INDEX IF NOT EXISTS idx_delegation_audit_actor "
        "ON delegation_audit(actor_id, audit_id)",
        "idx_delegation_audit_actor",
    )


STEPS = (
    step_01_article_candidate_base,
    step_02_review_fields,
    step_03_three_states,
    step_04_food_basis,
    step_05_password_audit,
    step_06_idempotency,
    step_07_nutrition_columns,
    step_08_evidence_review_ledger,
    step_09_diet_meal_revision,
    step_10_snapshot_and_claim_columns,
    step_11_article_generation_and_chart_tables,
    step_12_profile_correction_log,
    step_13_generation_artifact_trace,
    step_14_delegation_scope_audit,
)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def schema_fingerprint(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        "SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    blob = "\n".join("|".join(str(x) for x in row) for row in rows)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def data_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for table in KEY_TABLES:
        if table_exists(conn, table):
            out[table] = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    return out


def verify(conn: sqlite3.Connection) -> List[str]:
    issues: List[str] = []
    tables = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    for table, required in REQUIRED_COLUMNS.items():
        if table not in tables:
            issues.append(f"缺表：{table}")
            continue
        cols = column_names(conn, table)
        for col in required:
            if col not in cols:
                issues.append(f"缺列：{table}.{col}")
        for index in REQUIRED_INDEXES.get(table, ()):
            if index not in index_names(conn, table):
                issues.append(f"缺索引：{index}")

    if "article_candidate" in tables:
        cols = column_names(conn, "article_candidate")
        if {"technical_status", "review_status", "publish_status"} <= cols.keys():
            n = conn.execute(
                "SELECT COUNT(*) FROM article_candidate WHERE technical_status IS NULL "
                "OR review_status IS NULL OR publish_status IS NULL"
            ).fetchone()[0]
            if n:
                issues.append(f"article_candidate 仍有 {n} 行三态为 NULL")
            bad = conn.execute(
                "SELECT COUNT(*) FROM article_candidate "
                "WHERE technical_status IN ('failed','error') AND review_status='approved'"
            ).fetchone()[0]
            if bad:
                issues.append(f"article_candidate 有 {bad} 行非法状态组合（failed/error + approved）")

    integrity = conn.execute("PRAGMA integrity_check").fetchone()
    if not integrity or str(integrity[0]).lower() != "ok":
        issues.append(f"integrity_check 失败：{integrity}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        issues.append(f"foreign_key_check 发现 {len(fk)} 条违规")

    return issues


# ---------------------------------------------------------------------------
# 备份
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def consistent_backup(src: Path, dest: Path, overwrite: bool = False) -> None:
    if dest.exists() and not overwrite:
        raise MigrationError(f"备份目标已存在，拒绝覆盖：{dest}（如确认请加 --overwrite-backup）")
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = open_db(src, read_only=True)
    target = sqlite3.connect(str(dest))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    check = sqlite3.connect(str(dest))
    try:
        result = check.execute("PRAGMA integrity_check").fetchone()
        if not result or str(result[0]).lower() != "ok":
            raise MigrationError(f"备份完整性校验失败：{result}")
    finally:
        check.close()


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def print_manifest() -> None:
    print("迁移清单（按顺序执行）：")
    for idx, (step, source, desc) in enumerate(STEP_ORDER, 1):
        print(f"  {idx}. {step}")
        print(f"     来源：{source}")
        print(f"     内容：{desc}")
    print("\n每步均为条件迁移：表/列/索引已存在则跳过；回填语句带 WHERE，重复执行影响 0 行。")


def run_check(db: Path) -> int:
    conn = open_db(db, read_only=True)
    try:
        issues = verify(conn)
        print(f"数据库：{db}")
        print(f"一致性：{sha256_file(db)}")
        print(f"schema_fingerprint：{schema_fingerprint(conn)}")
        print(f"关键表行数：{json.dumps(data_counts(conn), ensure_ascii=False)}")
        if issues:
            print("\n待处理项：")
            for issue in issues:
                print(f"  - {issue}")
            return 1
        print("\n校验通过：所有必需表 / 列 / 索引均存在，integrity_check=ok。")
        return 0
    finally:
        conn.close()


def run_migrate(db: Path, backup: Optional[Path], overwrite_backup: bool) -> int:
    print(f"目标数据库：{db}")
    print(f"执行前 SHA256：{sha256_file(db)}")

    if backup is not None:
        consistent_backup(db, backup, overwrite=overwrite_backup)
        print(f"一致性备份：{backup}")
        print(f"备份 SHA256：{sha256_file(backup)}")

    conn = open_db(db)
    try:
        before_fp = schema_fingerprint(conn)
        before_counts = data_counts(conn)
        reporter = Reporter()
        conn.execute("BEGIN IMMEDIATE")
        try:
            for step in STEPS:
                step(conn, reporter)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        after_fp = schema_fingerprint(conn)
        after_counts = data_counts(conn)
        issues = verify(conn)

        print(f"\n本次 applied={reporter.applied} skipped={sum(1 for a in reporter.actions if a['action'] == 'skip')}")
        print(f"schema_fingerprint：{before_fp} -> {after_fp}")
        print(f"关键表行数：{json.dumps(after_counts, ensure_ascii=False)}")

        changed = {
            table: (before_counts[table], after_counts[table])
            for table in before_counts
            if before_counts.get(table) != after_counts.get(table)
        }
        new_tables = sorted(set(after_counts) - set(before_counts))
        if changed:
            print(f"已有表行数变化：{json.dumps(changed, ensure_ascii=False)}")
        else:
            print("已有业务表行数未变化（首次执行可能回填可空列，但不增删行）。")
        if new_tables:
            print(f"新增表：{', '.join(new_tables)}（新表行数为 0 属预期）")

        if issues:
            print("\n校验失败：")
            for issue in issues:
                print(f"  - {issue}")
            return 1
        print("\n校验通过：表 / 列 / 索引齐全，integrity_check=ok，foreign_key_check 无违规。")
        return 0
    finally:
        conn.close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="SQLite 生产迁移执行器（幂等 / 有序 / 可校验）")
    parser.add_argument("--db", type=Path, help="目标 SQLite 数据库路径")
    parser.add_argument("--check", action="store_true", help="只读校验，不执行迁移")
    parser.add_argument("--list", action="store_true", help="打印迁移清单")
    parser.add_argument("--backup", type=Path, help="执行前一致性备份到该路径")
    parser.add_argument(
        "--overwrite-backup",
        action="store_true",
        help="允许覆盖已存在的备份文件（默认拒绝）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果摘要")
    args = parser.parse_args(argv)

    if args.list:
        print_manifest()
        return 0
    if args.db is None:
        parser.error("需要 --db（或使用 --list）")

    try:
        if args.check:
            code = run_check(args.db)
        else:
            code = run_migrate(args.db, args.backup, args.overwrite_backup)
    except MigrationError as exc:
        print(f"迁移失败：{exc}", file=sys.stderr)
        print("事务已回滚；若进程被强杀，请用执行前备份恢复后重试。", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        print(f"SQLite 错误：{exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"ok": code == 0, "at": datetime.now().isoformat()}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
