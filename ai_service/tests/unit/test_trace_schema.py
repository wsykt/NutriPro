# -*- coding: utf-8 -*-
"""trace 表 schema 不变量测试。

守住的坑
--------
``TraceStore._write`` 按字段白名单动态拼 INSERT，且**写入异常被静默吞掉**
（可观测性不能影响业务）。于是存在一种非常隐蔽的故障：

    往 ``_FIELDS`` 里加了字段，却忘了在 ``_SCHEMA`` 里加对应列
    → 该列不存在 → SQL 报错 → 异常被吞 → 字段永远为 NULL 且无人察觉

本文件把「白名单 ⊆ 列类型表 ⊆ 建表语句」固化为不变量，并验证旧库能被自愈迁移。
"""

import os
import re
import sqlite3
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from observability import trace as trace_mod  # noqa: E402


def _schema_columns() -> set:
    """从 _SCHEMA 的 CREATE TABLE 语句里解析出列名。

    跳过 ``--`` 开头的 SQL 注释行：注释不是列名，把注释当列会误报
    "这一列无法写入"。之前真的踩到过 —— 在 DDL 里加了一行说明性注释，
    本测试立刻报 ``这些列无法通过 record() 写入: ['--']``。
    测试报警是对的（它本来就该警惕异常列），但解析器也要能区分注释与列。
    """
    body = re.search(r"CREATE TABLE IF NOT EXISTS traces \((.*?)\);",
                     trace_mod._SCHEMA, re.S).group(1)
    columns = set()
    for line in body.splitlines():
        line = line.strip().rstrip(",")
        if not line or line.startswith("--"):
            continue
        columns.add(line.split()[0])
    return columns


def test_every_writable_field_has_a_column_type():
    """白名单里的每个字段都必须在 _COLUMN_TYPES 中登记类型。"""
    missing = set(trace_mod._FIELDS) - set(trace_mod._COLUMN_TYPES)
    assert not missing, f"字段无类型登记，迁移将无法补列: {sorted(missing)}"


def test_every_writable_field_exists_in_create_table():
    """白名单 ⊆ 建表语句列集 —— 否则写入会静默失败、字段永远为 NULL。"""
    missing = set(trace_mod._FIELDS) - _schema_columns()
    assert not missing, (
        f"这些字段在 _FIELDS 中但建表语句里没有对应列: {sorted(missing)}；"
        f"写入时会因 unknown column 静默失败"
    )


def test_schema_has_no_unwritable_columns():
    """反向检查：建表语句里的列（除主键与时间戳）都应可从白名单写入。"""
    structural = {"trace_id", "ts"}
    extra = _schema_columns() - structural - set(trace_mod._FIELDS)
    assert not extra, f"这些列无法通过 record() 写入: {sorted(extra)}"


# ----------------------------------------------------------------------
# 自愈迁移
# ----------------------------------------------------------------------

def test_migration_adds_missing_columns_to_legacy_db(tmp_path):
    """模拟旧库：只有最初的列，迁移后应能写入新字段且不丢数据。"""
    db_path = tmp_path / "legacy.db"

    legacy = sqlite3.connect(str(db_path))
    legacy.execute("""
        CREATE TABLE traces (
            trace_id TEXT PRIMARY KEY, ts TEXT NOT NULL, method TEXT, path TEXT,
            status INTEGER, elapsed_ms INTEGER
        )
    """)
    # 用当前时间：trace 初始化时会按 TRACE_RETENTION_DAYS 清理过期记录，
    # 写一个很久以前的 ts 会被留存策略删掉，导致本用例误报。
    recent_ts = datetime.now().isoformat(timespec="seconds")
    legacy.execute("INSERT INTO traces (trace_id, ts, method) VALUES ('old-1', ?, 'GET')",
                   (recent_ts,))
    legacy.commit()
    legacy.close()

    store = trace_mod.TraceStore(db_path=str(db_path))
    store.record("new-1", route="C_direct_fallback_local", degraded=1,
                 guard_func_type="qa", guard_masked_count=2, prompt_version="v1:abcd1234")
    store.flush()   # 写入是异步的，断言前必须排空

    row = store.fetch("new-1")
    assert row is not None, "迁移后写入失败（字段没有对应列）"
    assert row["route"] == "C_direct_fallback_local"
    assert row["degraded"] == 1
    assert row["guard_func_type"] == "qa"
    assert row["guard_masked_count"] == 2
    assert row["prompt_version"] == "v1:abcd1234"

    # 旧数据必须还在
    assert store.fetch("old-1")["method"] == "GET"


def test_stats_reports_degraded_breakdown(tmp_path):
    store = trace_mod.TraceStore(db_path=str(tmp_path / "s.db"))
    store.record("t1", route="C_direct_stream", degraded=0, elapsed_ms=100, status=200)
    store.record("t2", route="C_direct_fallback_local", degraded=1, elapsed_ms=9000, status=200)
    store.flush()

    stats = store.stats(since_hours=24)
    assert stats["total"] == 2
    assert stats["latency_ms"]["p50"] > 0
    routes = {item["route"]: item["calls"] for item in stats["by_route"]}
    assert routes["C_direct_fallback_local"] == 1
