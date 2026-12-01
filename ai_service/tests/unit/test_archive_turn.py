# -*- coding: utf-8 -*-
"""回答存档 + 标号 + 多分支的接线测试（07 §5）。

只测新接线逻辑 ``routers.chat._archive_turn`` / ``_archive_capability_goal``，
store 内部（分叉识别/路径回溯/标号单调）已由 ``test_turn_store.py`` 覆盖。

纪律：存档一律落到临时库，**绝不**污染真实 ``data/turns.db``。
"""
import pytest

from config.settings import settings


@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    """把 turn_store.store 重定向到临时库，并打开存档开关。"""
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "TURN_ARCHIVE_ENABLED", True)
    from conversation.turn_store import TurnStore, store as _real
    ts = TurnStore(db_path=str(tmp_path / "turns_test.db"))
    import conversation.turn_store as ts_mod
    monkeypatch.setattr(ts_mod, "store", ts)
    return ts


def test_empty_conversation_id_skipped(temp_store):
    from routers.chat import _archive_turn
    _archive_turn("", "你好", "Hi")
    assert temp_store.list_all("whatever") == []


def test_report_id_skipped(temp_store):
    from routers.chat import _archive_turn
    _archive_turn("report_1700000000", "你好", "Hi")
    assert temp_store.list_all("report_1700000000") == []


def test_disabled_skipped(temp_store, monkeypatch):
    from routers.chat import _archive_turn
    monkeypatch.setattr(settings, "TURN_ARCHIVE_ENABLED", False)
    _archive_turn("conv_off", "你好", "Hi")
    assert temp_store.list_all("conv_off") == []


def test_chain_and_parent_seq(temp_store):
    """两次调用应拼出 user→answer→user→answer 的链，parent_seq 正确。"""
    from routers.chat import _archive_turn
    _archive_turn("convA", "我想减脂", "好的，给你方案", capability="diet", goal="减脂")
    _archive_turn("convA", "那午餐呢", "午餐建议如下")
    rows = temp_store.list_all("convA")
    assert len(rows) == 4
    by = {r["seq"]: r for r in rows}
    assert by[1]["role"] == "user" and by[1]["parent_seq"] is None
    assert by[2]["role"] == "assistant" and by[2]["parent_seq"] == 1
    assert by[3]["role"] == "user" and by[3]["parent_seq"] == 2
    assert by[4]["role"] == "assistant" and by[4]["parent_seq"] == 3
    # capability/goal 落库
    assert by[2]["capability"] == "diet" and by[2]["goal"] == "减脂"


def test_two_conversations_independent(temp_store):
    from routers.chat import _archive_turn
    _archive_turn("c1", "u1", "a1")
    _archive_turn("c2", "u2", "a2")
    assert len(temp_store.list_all("c1")) == 2
    assert len(temp_store.list_all("c2")) == 2
    # 各自从根开始
    assert temp_store.list_all("c1")[0]["seq"] == 1
    assert temp_store.list_all("c2")[0]["seq"] == 1


def test_get_path_to_after_archive(temp_store):
    """存档后能从末轮回溯到根（验证接线产出的树可被既有回溯 API 消费）。"""
    from routers.chat import _archive_turn
    _archive_turn("convP", "u1", "a1")
    _archive_turn("convP", "u2", "a2")
    path = temp_store.get_path_to("convP", 4)
    assert [p["seq"] for p in path] == [1, 2, 3, 4]


def test_archive_capability_goal_extract():
    from routers.chat import _archive_capability_goal
    # meta.capability 优先
    assert _archive_capability_goal(
        {"meta": {"capability": "diet", "goal": "减脂"}}) == ("diet", "减脂")
    # route 前缀回退
    assert _archive_capability_goal(
        {"route": "capability_exercise"}) == ("exercise", "")
    # 普通 QA 全空
    assert _archive_capability_goal({"route": "qa", "mode": "A"}) == ("", "")
