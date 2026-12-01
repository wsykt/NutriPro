# -*- coding: utf-8 -*-
"""SQLite 只读连接纪律测试。

背景（2026-10-18）：AI 服务的知识库统计接口会读 Java 侧的
``backend-health/data/health.db``。业务库的写权属于 Java 后端（唯一写入方，
带审核流与审计），AI 侧若以可写连接打开，任何一次误写/误迁移都会绕过 Java
直接污染业务库，且不留审计痕迹。

三条不变量：
1. ``readonly=True`` 时 **SELECT 正常、写入必须被 SQLite 拒绝**；
2. 只读打开不存在的文件必须**报错**，不能静默新建空库
   （否则"路径写错"会伪装成"库是空的、统计全是 0"）；
3. 默认（readonly=False）行为不变：仍可用、仍走 WAL。
"""
import os
import sqlite3
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from utils.sqlite_utils import get_conn  # noqa: E402


@pytest.fixture
def sample_db(tmp_path):
    path = str(tmp_path / "sample.db")
    conn = get_conn(path)
    try:
        conn.execute("CREATE TABLE food (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO food (name) VALUES ('苹果')")
        conn.commit()
    finally:
        conn.close()
    return path


def test_readonly_allows_select(sample_db):
    conn = get_conn(sample_db, readonly=True)
    try:
        rows = conn.execute("SELECT name FROM food").fetchall()
        assert rows == [("苹果",)]
    finally:
        conn.close()


def test_readonly_rejects_write(sample_db):
    conn = get_conn(sample_db, readonly=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO food (name) VALUES ('香蕉')")
    finally:
        conn.close()


def test_readonly_rejects_schema_change(sample_db):
    """DDL 同样必须被拒绝：防止"顺手建张表"污染业务库。"""
    conn = get_conn(sample_db, readonly=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE injected (id INTEGER)")
    finally:
        conn.close()


def test_readonly_missing_file_raises_not_creates(tmp_path):
    missing = str(tmp_path / "nope.db")
    with pytest.raises(sqlite3.OperationalError):
        get_conn(missing, readonly=True)
    assert not os.path.exists(missing), "只读连接不得新建文件"


def test_default_mode_still_writable(sample_db):
    conn = get_conn(sample_db)
    try:
        conn.execute("INSERT INTO food (name) VALUES ('香蕉')")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM food").fetchone()[0] == 2
    finally:
        conn.close()


def test_readonly_handles_unicode_path(tmp_path):
    """Windows 中文路径必须能正确转成 file URI（否则只读连接直接连不上）。"""
    d = tmp_path / "中文 目录"
    d.mkdir()
    path = str(d / "食物.db")
    conn = get_conn(path)
    try:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES ('值')")
        conn.commit()
    finally:
        conn.close()

    ro = get_conn(path, readonly=True)
    try:
        assert ro.execute("SELECT v FROM t").fetchone()[0] == "值"
    finally:
        ro.close()
