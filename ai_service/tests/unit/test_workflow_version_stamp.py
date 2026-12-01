# -*- coding: utf-8 -*-
"""P03：workflow/profile/rule 版本绑定与预算快照。

零真实模型、零正式库：全部用临时 SQLite 与隔离工作流目录。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

from agent.team.budget_ledger import TaskBudgetLedger
from agent.team.roles.content.chain import load_content_specs
from agent.team.roles.content.spec import BudgetSpec
from agent.team.version_stamp import build_version_stamp
from agent.team.workflow_catalog import ARTICLE_WORKFLOW_ID, WorkflowCatalog
from agent.team.workflow_run_store import WorkflowRunStore


def _workflow():
    catalog = WorkflowCatalog.isolated([ARTICLE_WORKFLOW_ID])
    return catalog.require(ARTICLE_WORKFLOW_ID)


def _stamp():
    return build_version_stamp(_workflow(), load_content_specs())


def test_stamp_is_deterministic_and_splits_declared_from_effective():
    first = _stamp()
    second = _stamp()

    assert first == second
    versions = first["versions"]
    assert set(versions) == {"workflow_version", "profile_version", "rule_version"}
    assert all(versions.values())

    snapshot = first["budget_snapshot"]
    # 声明值（工作流）与生效值（链预算）必须分列，不能把 20 当成真实施加。
    assert snapshot["declared"] == {"max_tokens": 216000, "max_calls": 20}
    assert snapshot["effective"]["max_calls"] == 6
    assert snapshot["effective"]["max_tokens"] == 200000
    assert snapshot["roles"]["writing"]["max_calls"] == 8
    assert snapshot["roles"]["writing"]["max_tokens"] == 160000
    # 上限口径：本地 4 档 × 2 次、云端最多 3、router 最坏 3、SDK 重试 0。
    # 注意：chat_json 在 chat 抛异常时立即返回，故真实上限是 3 而非理论 9。
    assert snapshot["max_http_attempts"] == {
        "local_per_call": 8,
        "cloud_per_call": 3,
        "router_chat": 3,
        "router_chat_json": 3,
        "sdk_retries": 0,
    }
    assert snapshot["prompt_budget"]["llm_max_tokens"] > 0


def test_profile_version_changes_when_role_budget_changes():
    specs = load_content_specs()
    changed = dict(specs)
    changed["writing"] = replace(
        specs["writing"], budget=BudgetSpec(max_tokens=1, max_calls=1))

    baseline = build_version_stamp(_workflow(), specs)
    mutated = build_version_stamp(_workflow(), changed)

    assert baseline["versions"]["workflow_version"] == \
        mutated["versions"]["workflow_version"]
    assert baseline["versions"]["profile_version"] != \
        mutated["versions"]["profile_version"]


def test_run_store_persists_stamp_across_reopen(tmp_path):
    db_path = str(tmp_path / "team_workflows.db")
    store = WorkflowRunStore(db_path=db_path)
    stamp = _stamp()
    store.create({
        "run_id": "run-1",
        "workflow_id": ARTICLE_WORKFLOW_ID,
        "plan_json": "{}",
        "plan_digest": "d1",
        "workflow_version": stamp["versions"]["workflow_version"],
        "profile_version": stamp["versions"]["profile_version"],
        "rule_version": stamp["versions"]["rule_version"],
        "budget_snapshot_json": stamp["budget_snapshot"],
    })

    reopened = WorkflowRunStore(db_path=db_path)
    row = reopened.get("run-1")

    assert row["workflow_version"] == stamp["versions"]["workflow_version"]
    assert row["profile_version"] == stamp["versions"]["profile_version"]
    assert row["rule_version"] == stamp["versions"]["rule_version"]
    snapshot = json.loads(row["budget_snapshot_json"])
    assert snapshot["effective"]["max_calls"] == 6


def test_ensure_chain_binds_versions_without_resetting_caps(tmp_path):
    ledger = TaskBudgetLedger(db_path=str(tmp_path / "team_budget.db"))
    stamp = _stamp()

    row = ledger.ensure_chain(
        "chain-1", "team_chain_v1", account_group="content:101",
        versions=stamp["versions"], budget_snapshot=stamp["budget_snapshot"])
    assert row["max_calls"] == 6
    assert row["max_tokens"] == 200000
    assert row["workflow_version"] == stamp["versions"]["workflow_version"]

    # 再次登记不改上限、不覆盖已有版本。
    again = ledger.ensure_chain(
        "chain-1", "team_chain_v1", account_group="content:101",
        versions={"workflow_version": "other"},
        budget_snapshot={"effective": {"max_calls": 999}})
    assert again["max_calls"] == 6
    assert again["workflow_version"] == stamp["versions"]["workflow_version"]

    snap = ledger.chain_snapshot("chain-1")
    assert snap["budget"]["rule_version"] == stamp["versions"]["rule_version"]
    assert snap["calls"] == 0


def test_old_schema_is_migrated_without_backfill(tmp_path):
    ledger_db = str(tmp_path / "old_budget.db")
    with sqlite3.connect(ledger_db) as conn:
        conn.execute(
            """
            CREATE TABLE chain_budget (
                chain_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                account_group TEXT NOT NULL,
                max_tokens INTEGER,
                max_cents REAL,
                max_calls INTEGER,
                created_at REAL NOT NULL
            )
            """)
        conn.execute(
            "INSERT INTO chain_budget VALUES ('c-old','team_chain_v1','g',200000,NULL,6,1.0)")

    TaskBudgetLedger(db_path=ledger_db)
    with sqlite3.connect(ledger_db) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(chain_budget)")}
        assert {"workflow_version", "profile_version", "rule_version",
                "budget_snapshot_json"} <= columns
        row = conn.execute(
            "SELECT max_calls, workflow_version FROM chain_budget WHERE chain_id='c-old'"
        ).fetchone()
        assert row == (6, None), "旧行只能补列，不能改上限或伪造版本"

    store_db = str(tmp_path / "old_workflows.db")
    with sqlite3.connect(store_db) as conn:
        conn.execute(
            """
            CREATE TABLE team_workflow_run (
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
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                finished_at REAL
            )
            """)
    WorkflowRunStore(db_path=store_db)
    with sqlite3.connect(store_db) as conn:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(team_workflow_run)")}
        assert {"workflow_version", "profile_version", "rule_version",
                "budget_snapshot_json"} <= columns
