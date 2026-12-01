# -*- coding: utf-8 -*-
"""修库回归校验的防回归测试（S 线，2026-10-18）。

背景：N 线用权威值修库时踩过一个坑——权威源缺碳水/脂肪，只补热量
会造出「19kcal 却反算 64kcal」的新矛盾。当时靠人眼复检才发现 3 条。
``repair_food_db.py::verify_after_apply`` 把这个发现固化成自动校验。

这里用一个内存 SQLite 复刻 food 表结构，直接测校验函数本身。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import repair_food_db as R
from agent.food_quality import SUSPECT


@pytest.fixture()
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE food (
            food_id INTEGER PRIMARY KEY,
            food_name TEXT, food_category TEXT, status TEXT,
            calorie REAL, protein REAL, carb REAL, fat REAL
        )""")
    conn.execute("""
        CREATE TABLE food_repair_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT NOT NULL,
            food_id INTEGER, food_name TEXT,
            old_calorie REAL, old_protein REAL, old_carb REAL, old_fat REAL,
            new_calorie REAL, new_protein REAL, new_carb REAL, new_fat REAL,
            match_how TEXT, cfcd_name TEXT, created_at TEXT
        )""")
    return conn


def _insert(conn, fid, name, cat, kcal, p, c, f, status="approved"):
    conn.execute(
        "INSERT INTO food (food_id, food_name, food_category, status,"
        " calorie, protein, carb, fat) VALUES (?,?,?,?,?,?,?,?)",
        (fid, name, cat, status, kcal, p, c, f))


class TestCountSuspect:
    def test_counts_only_inconsistent(self, db):
        _insert(db, 1, "好菜", "蔬菜", 28, 2.6, 4.5, 0.3)      # 自洽
        _insert(db, 2, "脏菜", "蔬菜", 168, 4.5, 40.1, 0.4)    # 菠菜型：自洽但离谱
        _insert(db, 3, "烂菜", "蔬菜", 19, 10, 5, 1)           # 反算 69，差 263%
        assert R._count_suspect(db) == 1

    def test_alcohol_exempt(self, db):
        """酒类能量大头是酒精，4/4/9 反算必然偏低——不算脏。"""
        _insert(db, 1, "黄酒", "调味料", 66, 1.6, 2, 0)
        assert R._count_suspect(db) == 0

    def test_ignores_non_approved(self, db):
        _insert(db, 1, "下架菜", "蔬菜", 19, 10, 5, 1, status="rejected")
        assert R._count_suspect(db) == 0


class TestVerifyAfterApply:
    def _change(self, fid, name):
        return {"food_id": fid, "food_name": name,
                "old": {"calorie": 0}, "new": {"calorie": 0}}

    def test_good_change_passes(self, db, capsys):
        """改成自洽的值 → 校验通过。"""
        _insert(db, 1, "烂菜", "蔬菜", 19, 10, 5, 1)      # 修前不自洽
        pre = R._count_suspect(db)
        db.execute("UPDATE food SET calorie=69 WHERE food_id=1")   # 改成反算值
        ok = R.verify_after_apply(db, [self._change(1, "烂菜")], "b1", pre)
        assert ok is True
        assert "通过" in capsys.readouterr().out

    def test_change_introducing_inconsistency_fails(self, db, capsys):
        """★ 核心：改完仍不自洽 → 校验失败（N 线踩坑的固化）。"""
        _insert(db, 1, "某菜", "蔬菜", 100, 2, 3, 4)      # 修前自洽
        pre = R._count_suspect(db)
        # 只改热量不动宏量 → 反算 44 vs 标称 10，差 341%
        db.execute("UPDATE food SET calorie=10 WHERE food_id=1")
        ok = R.verify_after_apply(db, [self._change(1, "某菜")], "b2", pre)
        assert ok is False
        out = capsys.readouterr().out
        assert "未通过" in out and "--rollback b2" in out

    def test_plan_change_that_breaks_row_fails(self, db, capsys):
        """★ 真实场景：本次计划里有条改动把行改坏了 → 必须抓住。"""
        _insert(db, 1, "甲", "蔬菜", 19, 10, 5, 1)        # 修前不自洽
        _insert(db, 2, "乙", "蔬菜", 100, 2, 3, 4)       # 修前自洽
        pre = R._count_suspect(db)
        db.execute("UPDATE food SET calorie=69 WHERE food_id=1")   # 甲修好
        db.execute("UPDATE food SET calorie=10 WHERE food_id=2")   # 乙被改坏
        ok = R.verify_after_apply(
            db, [self._change(1, "甲"), self._change(2, "乙")], "b3", pre)
        assert ok is False
        out = capsys.readouterr().out
        assert "乙" in out and "未通过" in out

    def test_report_status_exit_code(self, db):
        """有可疑 → 1；全自洽 → 0；空库 → 1（不能静默放过）。"""
        _insert(db, 1, "烂菜", "蔬菜", 19, 10, 5, 1)
        assert R.report_status(db) == 1
        db.execute("DELETE FROM food")
        _insert(db, 1, "好菜", "蔬菜", 28, 2.6, 4.5, 0.3)
        assert R.report_status(db) == 0
        db.execute("DELETE FROM food")
        assert R.report_status(db) == 1        # 空库也要报警


class TestPlanChangesWithExtra:
    def test_extra_source_priority(self, db):
        """人工核实补充源优先于 CFCD 参照集。"""
        _insert(db, 1, "羽衣甘蓝", "蔬菜", 69, 5.0, 5.7, 0.4)
        extra = {"羽衣甘蓝": {"calorie": 39, "protein": 5.0,
                              "carb": 5.7, "fat": 0.4}}
        changes, _ = R.plan_changes(db, extra=extra)
        assert len(changes) == 1
        assert changes[0]["new"]["calorie"] == 39
        assert changes[0]["match_how"] == "cdc-verified"

    def test_extra_requires_all_four_fields(self, db):
        """补充源也必须四要素齐全（否则会造出新矛盾）。"""
        _insert(db, 1, "某菜", "蔬菜", 94, 0.9, None, 0.1)
        extra = {"某菜": {"calorie": 24}}       # 只有热量
        changes, skipped = R.plan_changes(db, extra=extra)
        assert changes == []
        assert skipped[0]["reason"] == "权威值字段不全"

    def test_no_extra_no_crash(self, db):
        _insert(db, 1, "菠菜", "蔬菜", 168, 4.5, 40.1, 0.4)
        changes, _ = R.plan_changes(db, extra=None)
        assert isinstance(changes, list)
