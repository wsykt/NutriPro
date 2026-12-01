# -*- coding: utf-8 -*-
"""P3-P1 多轮任务闭环测试：任务卡存储 / 规则意图识别 / 回填 / 端到端 handle_turn。

设计纪律的测试固化：
- 意图识别**不调模型**（纯规则、确定性可断言）；
- 任何异常不得打断主链路（handle_turn / chat 挂载都要吞异常）；
- 任务卡每次变更都要过 P3-P0 回滚门（建卡 record / 改卡 replace）。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from agent import planner  # noqa: E402
from agent.planner import (  # noqa: E402
    detect_intent,
    fill_items_from_answer,
    handle_turn,
    normalize_day,
)
from generations.store import GenerationStore  # noqa: E402
from tasks.store import (  # noqa: E402
    STATUS_ACTIVE,
    STATUS_CANCELLED,
    TaskCardStore,
)


def _stores(tmp_path, monkeypatch):
    """把 planner 依赖的两个单例换成临时库实例（互不污染）。"""
    ts = TaskCardStore(db_path=str(tmp_path / "tasks.db"))
    gs = GenerationStore(db_path=str(tmp_path / "gen.db"))
    monkeypatch.setattr(planner, "task_card_store", ts)
    monkeypatch.setattr(planner, "generation_store", gs)
    return ts, gs


# ============================================================
# 1. 存储层
# ============================================================

def test_store_create_active_v1(tmp_path):
    s = TaskCardStore(db_path=str(tmp_path / "t.db"))
    card = s.create(conversation_id="c1", user_id=7, task_type="diet_plan",
                    title="本周降糖饮食计划",
                    items=[{"key": "周一", "content": "", "done": False}])
    assert card["status"] == STATUS_ACTIVE
    assert card["version"] == 1
    assert card["items"][0]["key"] == "周一"
    assert card["generation_id"] is None


def test_store_create_requires_conversation(tmp_path):
    s = TaskCardStore(db_path=str(tmp_path / "t.db"))
    with pytest.raises(ValueError):
        s.create(conversation_id="", task_type="diet_plan", title="x")


def test_store_update_bumps_version(tmp_path):
    s = TaskCardStore(db_path=str(tmp_path / "t.db"))
    card = s.create(conversation_id="c1", task_type="diet_plan", title="计划")
    updated = s.update(card["task_id"], items=[{"key": "周二", "content": "蒸鱼", "done": False}])
    assert updated["version"] == 2
    assert updated["items"][0]["content"] == "蒸鱼"


def test_store_terminal_state_is_frozen(tmp_path):
    """终态不可回退：取消后再 update 必须报错（防"悄悄复活"）。"""
    s = TaskCardStore(db_path=str(tmp_path / "t.db"))
    card = s.create(conversation_id="c1", task_type="diet_plan", title="计划")
    s.cancel(card["task_id"])
    with pytest.raises(ValueError):
        s.update(card["task_id"], items=[])


def test_store_cancel_idempotent_and_active_none(tmp_path):
    s = TaskCardStore(db_path=str(tmp_path / "t.db"))
    card = s.create(conversation_id="c1", task_type="diet_plan", title="计划")
    s.cancel(card["task_id"])
    again = s.cancel(card["task_id"])  # 幂等
    assert again["status"] == STATUS_CANCELLED
    assert s.active_for_conversation("c1") is None


def test_store_conversation_isolation(tmp_path):
    s = TaskCardStore(db_path=str(tmp_path / "t.db"))
    s.create(conversation_id="c1", task_type="diet_plan", title="甲")
    s.create(conversation_id="c2", task_type="diet_plan", title="乙")
    assert s.active_for_conversation("c1")["title"] == "甲"
    assert s.active_for_conversation("c2")["title"] == "乙"


# ============================================================
# 2. 意图识别（纯规则）
# ============================================================

def test_intent_create_week_diet():
    it = detect_intent("订本周降糖饮食计划")
    assert it["action"] == "create"
    assert it["week"] is True
    assert it["task_type"] == "diet_plan"
    assert it["title"] == "本周降糖饮食计划"


def test_intent_create_exercise_no_week():
    it = detect_intent("帮我制定一个运动方案")
    assert it["action"] == "create"
    assert it["week"] is False
    assert it["task_type"] == "exercise_plan"


def test_intent_modify_requires_active_task():
    assert detect_intent("周二换蒸鱼", has_active_task=False) is None
    it = detect_intent("周二换蒸鱼", has_active_task=True)
    assert it == {"action": "modify", "day": "周二", "new_content": "蒸鱼"}


def test_intent_modify_day_aliases():
    it = detect_intent("星期二换成蒸鱼", has_active_task=True)
    assert it["day"] == "周二"
    assert it["new_content"] == "蒸鱼"


def test_intent_cancel_requires_active_task():
    assert detect_intent("取消吧", has_active_task=False) is None
    assert detect_intent("取消吧", has_active_task=True)["action"] == "cancel"


def test_intent_none_for_unrelated():
    for text in ("今天天气怎么样", "你好", "苹果的热量是多少？", "做个好人"):
        assert detect_intent(text) is None, f"不应误判: {text}"


def test_normalize_day():
    assert normalize_day("星期天") == "周日"
    assert normalize_day("礼拜二") == "周二"
    assert normalize_day("周天") == "周日"


# ============================================================
# 3. 回答回填（只填空白槽）
# ============================================================

def test_fill_only_empty_slots():
    items = [{"key": "周一", "content": "已有内容", "done": False},
             {"key": "周二", "content": "", "done": False}]
    answer = "周一：杂粮粥\n周二：清蒸鱼配西兰花"
    filled, changed = fill_items_from_answer(items, answer)
    assert changed is True
    assert filled[0]["content"] == "已有内容", "不得覆盖已填内容（可能是用户改过的）"
    assert "清蒸鱼" in filled[1]["content"]


def test_fill_matches_day_aliases():
    items = [{"key": "周二", "content": "", "done": False}]
    filled, changed = fill_items_from_answer(items, "- 星期二 换成蒸鲈鱼")
    assert changed is True and filled[0]["content"]


def test_fill_noop_without_answer():
    items = [{"key": "周一", "content": "", "done": False}]
    filled, changed = fill_items_from_answer(items, "")
    assert changed is False and filled == items


# ============================================================
# 4. handle_turn 端到端（temp 库 + 回滚门联动）
# ============================================================

def test_handle_turn_create_fills_and_records(tmp_path, monkeypatch):
    ts, gs = _stores(tmp_path, monkeypatch)
    card = handle_turn(
        user_id=1, conversation_id="c1",
        message="订本周降糖饮食计划",
        answer="周一：燕麦杂粮粥\n周二：清蒸鲈鱼配西兰花",
    )
    assert card["status"] == STATUS_ACTIVE
    assert card["version"] == 1
    # 回答回填了周一/周二，其余空白
    by_key = {i["key"]: i["content"] for i in card["items"]}
    assert by_key["周一"] and by_key["周二"]
    assert not by_key["周日"]
    # 过回滚门：生成物已记录且与卡片关联
    assert card["generation_id"]
    gen = gs.get(card["generation_id"])
    assert gen["type"] == "task_card"
    assert gen["status"] == STATUS_ACTIVE
    assert gen["user_id"] == 1


def test_handle_turn_modify_bumps_version_and_replaces_generation(tmp_path, monkeypatch):
    ts, gs = _stores(tmp_path, monkeypatch)
    first = handle_turn(user_id=1, conversation_id="c1", message="订本周降糖饮食计划")
    old_gen = first["generation_id"]
    second = handle_turn(user_id=1, conversation_id="c1", message="周二换蒸鱼")
    assert second["version"] == 2
    day2 = [i for i in second["items"] if i["key"] == "周二"][0]
    assert day2["content"] == "蒸鱼"
    # 回滚门：旧版本 replaced、新版本 active，且互相链接
    assert second["generation_id"] != old_gen
    assert gs.get(old_gen)["status"] == "replaced"
    assert gs.get(old_gen)["replaced_by"] == second["generation_id"]
    assert gs.is_active(second["generation_id"]) is True


def test_handle_turn_cancel_freezes_and_syncs(tmp_path, monkeypatch):
    ts, gs = _stores(tmp_path, monkeypatch)
    handle_turn(user_id=1, conversation_id="c1", message="订本周降糖饮食计划")
    card = handle_turn(user_id=1, conversation_id="c1", message="算了，取消吧")
    assert card["status"] == STATUS_CANCELLED
    assert ts.active_for_conversation("c1") is None
    # 取消态也同步进回滚门（内容里 status=cancelled）
    import json as _json
    payload = _json.loads(gs.get(card["generation_id"])["content"])
    assert payload["status"] == STATUS_CANCELLED


def test_handle_turn_ignores_unrelated_message(tmp_path, monkeypatch):
    ts, gs = _stores(tmp_path, monkeypatch)
    handle_turn(user_id=1, conversation_id="c1", message="订本周降糖饮食计划")
    assert handle_turn(user_id=1, conversation_id="c1", message="苹果的热量是多少？") is None
    assert ts.active_for_conversation("c1")["version"] == 1, "无关消息不得动卡"


def test_handle_turn_requires_conversation(tmp_path, monkeypatch):
    _stores(tmp_path, monkeypatch)
    assert handle_turn(user_id=1, conversation_id="", message="订本周降糖饮食计划") is None


def test_handle_turn_never_raises(tmp_path, monkeypatch):
    """依赖故障（存储异常）→ 返回 None，绝不向上抛。"""
    ts, gs = _stores(tmp_path, monkeypatch)

    def boom(*a, **kw):
        raise RuntimeError("storage down")

    monkeypatch.setattr(ts, "active_for_conversation", boom)
    assert handle_turn(user_id=1, conversation_id="c1", message="订本周降糖饮食计划") is None


# ============================================================
# 5. chat.py 挂载（接线断言）
# ============================================================

def test_attach_task_card_attaches(monkeypatch):
    from routers.chat import _attach_task_card
    monkeypatch.setattr("agent.planner.handle_turn",
                        lambda **kw: {"task_id": "t1", "title": "本周计划"})
    out = _attach_task_card({"conversation_id": "c1", "response": "r"},
                            user_id=1, message="订本周降糖饮食计划")
    assert out["task_card"]["task_id"] == "t1"


def test_attach_task_card_swallows_errors(monkeypatch):
    from routers.chat import _attach_task_card

    def boom(**kw):
        raise RuntimeError("planner down")

    monkeypatch.setattr("agent.planner.handle_turn", boom)
    original = {"conversation_id": "c1", "response": "r"}
    out = _attach_task_card(dict(original), user_id=1, message="m")
    assert out == original, "任务功能故障不得影响对话结果"
