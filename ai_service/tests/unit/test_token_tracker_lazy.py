# -*- coding: utf-8 -*-
"""TokenTracker 惰性加载回归测试（2026-10-16）。

守住的行为契约：`import llm.router` 不再触发 token_usage 库的建表/读库
（消除 import 期磁盘 I/O）；首次使用（record / is_over_limit / cache_hit_rate）
才触发建表 + 读今日计数，且语义不变。
"""
import os

import pytest


def test_token_tracker_not_loaded_at_import(tmp_path, monkeypatch):
    db = str(tmp_path / "tok.db")
    monkeypatch.setenv("TOKEN_USAGE_DB", db)

    from llm.router import TokenTracker
    tt = TokenTracker(db_path=db)

    # 构造后（等价于 import 期）不应建库、不应读库
    assert tt._loaded is False
    assert not os.path.exists(db)


def test_token_tracker_loads_on_first_use(tmp_path, monkeypatch):
    db = str(tmp_path / "tok.db")
    monkeypatch.setenv("TOKEN_USAGE_DB", db)

    from llm.router import TokenTracker
    tt = TokenTracker(db_path=db)

    # 首次访问任一读取入口触发惰性加载
    _ = tt.is_over_limit
    assert tt._loaded is True
    assert os.path.exists(db)


def test_token_tracker_record_still_accumulates(tmp_path, monkeypatch):
    db = str(tmp_path / "tok.db")
    monkeypatch.setenv("TOKEN_USAGE_DB", db)

    from llm.router import TokenTracker
    tt = TokenTracker(db_path=db)
    tt.record(100, cached_tokens=30, source="cloud")
    assert tt._daily_total == 100
    assert tt._daily_cached == 30
    # cache_hit_rate 语义不变
    assert abs(tt.cache_hit_rate - 0.3) < 1e-6
