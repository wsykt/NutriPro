# -*- coding: utf-8 -*-
"""P0 能力路由测试：三级判定 / 参数适配 / 文本格式化 / chat 集成。

分四层：
1. 判定层（规则直通、问句降级、信号门、本地模型各态、异常兜底）—— 全部注入假
   registry/llm，不碰网络与真实模型。
2. 适配层（build_capability_call：人群口径补齐、各能力取参）。
3. 格式化层（capability_text：各能力产物 → Markdown；失败返回 None）。
4. 集成层（orchestrator._try_capability：dispatch → process → 文本，含任务
   修改消息的让行）。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.dispatcher import (  # noqa: E402
    DISPATCHABLE,
    DispatchResult,
    _infer_goal,
    build_capability_call,
    capability_text,
    default_goal,
    dispatch,
)


class FakeRegistry:
    """最小 registry：只实现 dispatch 用到的 names()/route()/all()。"""

    def __init__(self, route_map=None, names=None):
        self._route_map = route_map or {}
        self._names = names or list(DISPATCHABLE) + [
            "judge", "voice", "food_audit", "article",
            "reflect", "reflect_health", "nlu_parse",
        ]

    def names(self):
        return list(self._names)

    def route(self, query, *, exclude=()):
        for kw, cap in self._route_map.items():
            if kw in query and cap not in exclude:
                return cap
        return None

    def all(self):
        from agent.registry import AgentSpec

        def _noop():
            pass

        specs = []
        for name in self._names:
            if name in DISPATCHABLE:
                specs.append(AgentSpec(name=name, func=_noop,
                                       description=f"{name} 描述",
                                       scenarios=("场景A", "场景B")))
        return specs


def _fake_llm(payload, calls=None):
    def call(messages, timeout):
        if calls is not None:
            calls.append({"messages": messages, "timeout": timeout})
        if isinstance(payload, Exception):
            raise payload
        return payload
    return call


# ============================================================
# 1. 判定层
# ============================================================

def test_rule_unique_hit_exits_without_local():
    """规则唯一命中且非问句 → 直接执行；不得调用本地模型。"""
    reg = FakeRegistry(route_map={"运动": "exercise"})
    calls = []
    d = dispatch("我想运动一下", registry=reg, llm_call=_fake_llm("{}", calls))
    assert d.mode == "capability" and d.capability == "exercise"
    assert d.source == "rule" and d.confidence == 1.0
    assert calls == []          # 本地模型未被调用（规则直通）


def test_rule_hit_but_question_form_demoted_to_local():
    """问句形态降级：'运动后吃什么好' 不该被'运动'关键词硬路由。"""
    reg = FakeRegistry(route_map={"运动": "exercise"})
    calls = []
    d = dispatch("运动后吃什么好", registry=reg,
                 llm_call=_fake_llm('{"capability": "none", "confidence": 0.9}', calls))
    assert d.mode == "qa" and d.source == "local_llm"
    assert len(calls) == 1      # 降级后确实走了本地模型


def test_rule_hit_question_form_local_rescues():
    """问句但确实是'要做事'（要食谱）→ 本地模型救回。"""
    reg = FakeRegistry(route_map={"食谱": "diet"})
    d = dispatch("有适合糖尿病的一周食谱吗", registry=reg,
                 llm_call=_fake_llm('{"capability": "diet", "confidence": 0.85}'))
    assert d.mode == "capability" and d.capability == "diet"
    assert d.source == "local_llm"


def test_no_signal_skips_local_call():
    """无规则命中且无行动信号（闲聊/知识提问）→ 直接 QA，不烧本地推理。"""
    reg = FakeRegistry()
    calls = []
    d = dispatch("糖尿病能吃香蕉吗", registry=reg,
                 llm_call=_fake_llm("{}", calls))
    assert d.mode == "qa" and d.source == "no_signal"
    assert calls == []


def test_internal_scenarios_excluded():
    """内部流水线的场景词（午餐/吃了→nlu_parse）不得触发能力路由。"""
    reg = FakeRegistry(route_map={"午餐": "nlu_parse"})
    calls = []
    d = dispatch("今天午餐吃了米饭", registry=reg, llm_call=_fake_llm("{}", calls))
    assert d.mode == "qa" and d.source == "no_signal"
    assert calls == []


def test_action_marker_triggers_local():
    """无规则命中但有行动信号 → 进本地模型兜底。"""
    reg = FakeRegistry()
    d = dispatch("帮我安排一下这周的饭菜", registry=reg,
                 llm_call=_fake_llm('{"capability": "diet", "confidence": 0.8}'))
    assert d.mode == "capability" and d.capability == "diet"
    assert d.source == "local_llm" and d.confidence == 0.8


def test_local_low_confidence_rejected():
    reg = FakeRegistry()
    d = dispatch("帮我弄个饭", registry=reg,
                 llm_call=_fake_llm('{"capability": "diet", "confidence": 0.3}'))
    assert d.mode == "qa"


def test_local_invalid_capability_rejected():
    """越界能力名（article 不在调度子集）→ 拒绝（不硬猜）。"""
    reg = FakeRegistry()
    d = dispatch("帮我写篇文章", registry=reg,
                 llm_call=_fake_llm('{"capability": "article", "confidence": 0.95}'))
    assert d.mode == "qa"


def test_local_error_falls_back():
    reg = FakeRegistry()
    d = dispatch("帮我安排饭菜", registry=reg,
                 llm_call=_fake_llm(RuntimeError("ollama down")))
    assert d.mode == "qa" and d.source == "local_error"


def test_local_bad_json_falls_back():
    reg = FakeRegistry()
    d = dispatch("帮我安排饭菜", registry=reg, llm_call=_fake_llm("这不是 JSON"))
    assert d.mode == "qa"


def test_allow_local_false():
    reg = FakeRegistry()
    d = dispatch("帮我安排饭菜", registry=reg, allow_local=False)
    assert d.mode == "qa" and d.source == "local_disabled"


def test_empty_message():
    d = dispatch("   ")
    assert d.mode == "qa" and d.source == "empty"


def test_goal_inference_and_defaults():
    assert _infer_goal("帮我排一周降糖午餐") == "控制血糖的降糖饮食"
    assert _infer_goal("想减脂") == "减脂"
    assert _infer_goal("随便聊聊") == ""
    assert default_goal("diet", "糖尿病") == "控制血糖的均衡饮食"
    # 长名写法必须同样命中（档案/前端可能传展示名）——E-3 归一
    assert default_goal("diet", "糖尿病患者") == "控制血糖的均衡饮食"
    assert default_goal("diet", "健身人群") == "高蛋白增肌饮食"
    assert default_goal("diet", "老年人") == "易消化、护骨护心的均衡饮食"
    assert default_goal("diet", "") == "健康均衡饮食"
    assert default_goal("exercise", "") == "保持健康"


def test_goal_from_chronic_fills_silent_gap():
    """慢病档案必须参与 goal 兜底（人群表没命中时）。

    背景：crowd_type 被 DB CHECK 锁在 6 个值内，高血压/高血脂只能走
    chronic_diseases。用户说"帮我排一周饮食"不提病名时，旧实现只能拿到
    "健康均衡饮食"——对慢病人群没有针对性，且不报错（静默缺口）。
    """
    # 普通人 + 高血压档案 → 控血压（旧实现这里是"健康均衡饮食"）
    assert default_goal("diet", "普通人", ["高血压"]) == "控制血压"
    assert default_goal("exercise", "普通人", ["高血压"]) == "控制血压"
    # 逗号串形态（Java 侧 chronic_diseases 可能是字符串）
    assert default_goal("diet", "普通人", "高血脂,脂肪肝") == "控制血脂"
    # 痛风等词表外慢病：抽不到就老实回退，不瞎猜
    assert default_goal("diet", "普通人", ["痛风"]) == "健康均衡饮食"
    # 行为保持：已登记人群优先于慢病，既有结论一律不变
    assert default_goal("diet", "糖尿病", ["高血压"]) == "控制血糖的均衡饮食"
    assert default_goal("diet", "青少年", ["糖尿病"]) == "支持生长发育的均衡营养"
    # 没有慢病信息时与旧实现完全一致
    assert default_goal("diet", "普通人", []) == "健康均衡饮食"
    assert default_goal("diet", "普通人", None) == "健康均衡饮食"


def test_build_capability_call_uses_chronic_goal():
    """接线层：chronic_diseases 必须真的流进 goal（不只是 default_goal 单测）。"""
    args, _ = build_capability_call(
        "diet", message="帮我排一周饮食",
        user_profile={"crowd_type": "普通人", "chronic_diseases": ["高血压"]},
        snapshot={}, user_id=7)
    assert args[1] == "控制血压"


def test_local_goal_prefers_model_output():
    reg = FakeRegistry()
    d = dispatch("帮我排一周午餐", registry=reg,
                 llm_call=_fake_llm('{"capability": "diet", "confidence": 0.9, "goal": "控糖"}'))
    assert d.goal == "控糖"


# ============================================================
# 2. 参数适配层
# ============================================================

def _snapshot():
    return {
        "profile": {"username": "t", "crowdType": "糖尿病", "age": 52},
        "today_diet": [{"meal_type": "午餐"}],
        "today_diet_total": {"total_calories": 1800},
        "recent_exercise": {"total_sessions": 2},
        "today_body_metrics": {"bmi": 24.0},
    }


def test_build_call_diet_fills_crowd_and_data():
    args, kwargs = build_capability_call(
        "diet", message="帮我排餐", user_profile={"crowdType": "糖尿病"},
        snapshot=_snapshot(), user_id=19)
    assert args[0]["crowd_type"] == "糖尿病"      # camelCase → snake_case 补齐
    assert args[1] == "控制血糖的均衡饮食"          # 用户没给目标 → 按人群兜底
    assert kwargs["user_id"] == 19
    assert kwargs["today_diet_total"] == {"total_calories": 1800}
    assert kwargs["recent_exercise"] == {"total_sessions": 2}


def test_build_call_exercise_splits_chronic_string():
    args, _ = build_capability_call(
        "exercise", message="想运动", goal="控糖",
        user_profile={"crowd_type": "糖尿病", "chronic_diseases": "糖尿病,低糖"},
        snapshot={}, user_id=1)
    assert args[1] == "控糖" and args[3] == ["糖尿病", "低糖"]


def test_build_call_nutrition_uses_totals():
    args, _ = build_capability_call(
        "nutrition", message="分析营养", user_profile={},
        snapshot=_snapshot(), user_id=1)
    assert args[1] == {"total_calories": 1800}
    assert args[2] == {"total_sessions": 2}


def test_build_call_food_recommend_passes_message_as_ingredients():
    args, _ = build_capability_call(
        "food_recommend", message="冰箱里有鸡蛋和番茄，做什么菜",
        user_profile={"crowdType": "普通人"}, snapshot={}, user_id=1)
    assert args[0] == ["冰箱里有鸡蛋和番茄，做什么菜"]
    assert args[1] == "普通人"


def test_build_call_weekly_compacts_snapshot():
    args, _ = build_capability_call(
        "weekly", message="生成本周周报", user_profile={},
        snapshot=_snapshot(), user_id=1)
    ws = args[1]
    assert "recent_exercise" in ws and "today_diet_total" in ws


def test_build_call_unknown_capability_returns_empty():
    args, kwargs = build_capability_call("nope", message="x", user_profile={})
    assert args == ()
    assert "user_id" in kwargs


# ============================================================
# 3. 格式化层
# ============================================================

def test_fmt_diet():
    text = capability_text("diet", {
        "goal": "控糖", "total_calories": 1800,
        "daily_plan": {"早餐": [{"food": "燕麦", "portion": "50g"}],
                       "午餐": [{"food": "糙米饭", "portion": "150g"}]},
        "nutrition_breakdown": {"protein": 80, "carbohydrate": 200, "fat": 50},
        "tips": ["少油少盐"],
        "avoided_foods": ["糖果"],
    })
    assert "一日膳食方案" in text and "1800" in text
    assert "**早餐**" in text and "燕麦 50g" in text
    assert "少油少盐" in text and "糖果" in text


def test_fmt_diet_empty_returns_none():
    assert capability_text("diet", {}) is None
    assert capability_text("diet", {"error": "boom"}) is None


def test_fmt_nutrition_renders_dict_suggestions_not_python_repr():
    """结构化建议必须渲染成中文条目，不能把 dict 字面量漏进 Markdown。

    2026-10-18 实测：营养分析回复里出现了

        - {'suggestion': '保证每日基本热量和营养素的摄入', 'priority': 'high'}

    原因是 ``_fmt_nutrition`` 直接 ``f"- {x}"``，而 ``recommendations`` 按
    JSON 契约是 ``[{"suggestion","priority"}]``。
    """
    text = capability_text("nutrition", {
        "nutrition_score": 45,
        "summary": "今日未摄入任何营养素。",
        "recommendations": [
            {"suggestion": "保证每日基本热量和营养素的摄入", "priority": "high"},
            {"text": "增加蔬菜摄入", "priority": "medium"},
            {"priority": "high"},   # 无文本 → 丢弃，不渲染成空条目
            "",                     # 空项 → 丢弃
        ],
        "tips": [{"tip": "少油少盐"}],
    })
    assert text is not None
    assert "保证每日基本热量和营养素的摄入（高优先级）" in text
    assert "增加蔬菜摄入（中优先级）" in text
    assert "少油少盐" in text
    assert "{'suggestion'" not in text, "dict 字面量漏进了用户可见的 Markdown"
    assert "priority" not in text
    assert capability_text("diet", None) is None


def test_fmt_exercise():
    text = capability_text("exercise", {
        "goal": "减脂", "weekly_total_minutes": 150, "weekly_total_calories": 900,
        "weekly_schedule": [{"day": "周一", "exercise_type": "快走",
                             "duration": "30分钟", "intensity": "中",
                             "description": "保持心率 120"}],
        "precautions": ["慢病请遵医嘱"],
    })
    assert "一周运动方案" in text and "周一" in text and "快走" in text
    assert "150" in text and "慢病请遵医嘱" in text


def test_fmt_weekly():
    text = capability_text("weekly", {
        "health_score": 82, "summary": "本周整体不错",
        "highlights": ["运动达标"], "tips": ["多喝水"], "suggestions": ["增加蔬菜"],
    })
    assert "健康分 82" in text and "运动达标" in text and "增加蔬菜" in text


def test_fmt_nutrition():
    text = capability_text("nutrition", {
        "nutrition_score": 76, "summary": "蛋白偏低",
        "energy_score": 90, "protein_score": 60,
        "recommendations": ["加一份鸡胸肉"],
        "risk_items": ["钠偏高"],
    })
    assert "76" in text and "加一份鸡胸肉" in text and "钠偏高" in text


def test_fmt_food_recommend():
    text = capability_text("food_recommend", {
        "meal_plan": [{"meal_type": "早餐", "name": "燕麦鸡蛋",
                       "ingredients": [{"name": "燕麦", "amount": "80克"}],
                       "cook_method": "煮", "calories_estimate": 350}],
        "tips": ["备餐建议"], "missing_ingredients": ["牛奶"],
    })
    assert "燕麦鸡蛋" in text and "80克" in text and "牛奶" in text


def test_capability_text_string_passthrough():
    assert capability_text("diet", "  已有文本  ") == "已有文本"
    assert capability_text("diet", "  ") is None


# ============================================================
# 4. 集成层（orchestrator._try_capability）
# ============================================================

def _get_orchestrator():
    """返回**全新实例**，不要返回模块单例。

    原因（踩过的坑）：monkeypatch.setattr(单例, "process", fake) 撤消时，
    getattr 拿到的是**绑定方法**，撤消会把它写回实例 __dict__ ——
    从此单例身上永久带一个 process 实例属性，**遮蔽后续任何对类的 patch**。
    曾导致 test_weekly_stats_fill 的类级 patch 静默失效（真实 process 被调用）。
    全新实例随用随建，污染随实例一起被回收。
    """
    from agent.orchestrator import AgentOrchestrator
    return AgentOrchestrator()


def test_try_capability_executes_and_formats(monkeypatch):
    orch = _get_orchestrator()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda *a, **k: DispatchResult(mode="capability", capability="diet",
                                       goal="控糖", source="rule", confidence=1.0))
    seen = {}

    def fake_process(name, *args, **kwargs):
        seen["name"] = name
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"goal": "控糖", "total_calories": 1600,
                "daily_plan": {"早餐": [{"food": "燕麦", "portion": "50g"}]},
                "nutrition_breakdown": {}, "tips": []}

    monkeypatch.setattr(orch, "process", fake_process)
    out = orch._try_capability(
        "帮我排一周降糖午餐", user_id=19, conversation_id="",
        user_profile={"crowdType": "糖尿病"}, health_snapshot={})
    assert out is not None
    text, name, meta = out
    assert name == "diet" and "燕麦" in text
    assert seen["name"] == "diet"
    assert seen["kwargs"]["user_id"] == 19
    assert meta["source"] == "rule"


def test_try_capability_falls_back_on_empty_product(monkeypatch):
    orch = _get_orchestrator()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda *a, **k: DispatchResult(mode="capability", capability="diet",
                                       source="rule", confidence=1.0))
    monkeypatch.setattr(orch, "process", lambda *a, **k: {"error": "boom"})
    out = orch._try_capability("帮我排餐", user_id=1, conversation_id="",
                               user_profile={}, health_snapshot={})
    assert out is None


def test_try_capability_qa_passthrough(monkeypatch):
    orch = _get_orchestrator()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda *a, **k: DispatchResult(mode="qa", source="no_signal"))
    monkeypatch.setattr(orch, "process",
                        lambda *a, **k: pytest.fail("QA 模式不得执行能力"))
    out = orch._try_capability("糖尿病能吃香蕉吗", user_id=1, conversation_id="",
                               user_profile={}, health_snapshot={})
    assert out is None


def test_try_capability_skips_task_edit(monkeypatch):
    """任务修改消息（有活跃任务 + 周X+换）→ 让行给 planner/QA，不执行能力。"""
    orch = _get_orchestrator()
    # 伪造"该会话存在活跃任务" → 真实 planner.detect_intent("周二换蒸鱼") 判为 modify
    from tasks.store import task_card_store
    monkeypatch.setattr(task_card_store, "active_for_conversation",
                        lambda cid: {"task_id": "t1", "status": "active"})
    monkeypatch.setattr("agent.dispatcher.dispatch",
                        lambda *a, **k: pytest.fail("任务修改消息不该走能力判定"))
    monkeypatch.setattr(orch, "process",
                        lambda *a, **k: pytest.fail("任务修改消息不得重建产物"))
    out = orch._try_capability("周二换蒸鱼", user_id=1, conversation_id="c1",
                               user_profile={}, health_snapshot={})
    assert out is None


def test_try_capability_swallows_exceptions(monkeypatch):
    """dispatch 抛异常 → 返回 None（回退 QA），绝不冒泡。"""
    orch = _get_orchestrator()
    monkeypatch.setattr("agent.dispatcher.dispatch",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    out = orch._try_capability("帮我排餐", user_id=1, conversation_id="",
                               user_profile={}, health_snapshot={})
    assert out is None


def test_try_capability_fills_missing_data_from_tools(monkeypatch):
    """快照缺数据 → 经 P1 数据工具补拉（形状映射到 total_* 键）。"""
    orch = _get_orchestrator()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda *a, **k: DispatchResult(mode="capability", capability="diet",
                                       source="rule", confidence=1.0))
    from agent import data_tools
    monkeypatch.setattr(data_tools, "diet_recent",
                        lambda uid, days=1: {"totals": {"kcal": 1234.5, "protein_g": 60,
                                                        "fat_g": 30, "carb_g": 150}})
    monkeypatch.setattr(data_tools, "exercise_recent",
                        lambda uid, days=7: {"summary": {"approved_sessions": 3,
                                                         "approved_duration_min": 100,
                                                         "approved_calories_burned": 320}})
    seen = {}

    def fake_process(name, *args, **kwargs):
        seen.update(kwargs)
        return {"goal": "g", "total_calories": 1,
                "daily_plan": {"早餐": [{"food": "x", "portion": "1"}]},
                "nutrition_breakdown": {}, "tips": []}

    monkeypatch.setattr(orch, "process", fake_process)
    out = orch._try_capability("帮我排餐", user_id=9, conversation_id="",
                               user_profile={}, health_snapshot={})
    assert out is not None
    assert seen["today_diet_total"]["total_calories_kcal"] == 1234.5
    assert seen["today_diet_total"]["total_carb_g"] == 150
    assert seen["recent_exercise"]["total_sessions"] == 3
    assert seen["recent_exercise"]["total_duration_min"] == 100
    # 键名对齐 Java 快照（total_calories_burned）——错一个词派生文本就显示 0
    assert seen["recent_exercise"]["total_calories_burned"] == 320


def test_try_capability_zero_totals_not_filled(monkeypatch):
    """今日无餐（0 值）不填 today_diet_total——避免"今日合计：0.0kcal"误导文本。"""
    orch = _get_orchestrator()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda *a, **k: DispatchResult(mode="capability", capability="diet",
                                       source="rule", confidence=1.0))
    from agent import data_tools
    monkeypatch.setattr(data_tools, "diet_recent",
                        lambda uid, days=1: {"totals": {"kcal": 0.0, "protein_g": 0.0}})
    monkeypatch.setattr(data_tools, "exercise_recent",
                        lambda uid, days=7: {"summary": {}})
    seen = {}

    def fake_process(name, *args, **kwargs):
        seen.update(kwargs)
        return {"goal": "g", "total_calories": 1,
                "daily_plan": {"早餐": [{"food": "x", "portion": "1"}]},
                "nutrition_breakdown": {}, "tips": []}

    monkeypatch.setattr(orch, "process", fake_process)
    out = orch._try_capability("帮我排餐", user_id=1, conversation_id="",
                               user_profile={}, health_snapshot={})
    assert out is not None
    assert "today_diet_total" not in seen
    assert "recent_exercise" not in seen


def test_try_capability_snapshot_prevents_tool_calls(monkeypatch):
    """快照已有数据 → 一个工具请求都不发（不覆盖、不浪费）。"""
    orch = _get_orchestrator()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda *a, **k: DispatchResult(mode="capability", capability="diet",
                                       source="rule", confidence=1.0))
    from agent import data_tools
    tool_calls = []
    # 注意：不能用 pytest.fail 当哨兵——补数层有 except Exception 兜底，
    # Failed 会被吞掉造成假绿；用调用记录断言。
    monkeypatch.setattr(data_tools, "diet_recent",
                        lambda *a, **k: tool_calls.append("diet") or {})
    monkeypatch.setattr(data_tools, "exercise_recent",
                        lambda *a, **k: tool_calls.append("exercise") or {})
    seen = {}

    def fake_process(name, *args, **kwargs):
        seen.update(kwargs)
        return {"goal": "g", "total_calories": 1,
                "daily_plan": {"早餐": [{"food": "x", "portion": "1"}]},
                "nutrition_breakdown": {}, "tips": []}

    monkeypatch.setattr(orch, "process", fake_process)
    out = orch._try_capability(
        "帮我排餐", user_id=9, conversation_id="", user_profile={},
        health_snapshot={"today_diet_total": {"total_calories_kcal": 800},
                         "recent_exercise": {"total_sessions": 1}})
    assert out is not None
    assert tool_calls == []
    assert seen["today_diet_total"]["total_calories_kcal"] == 800
    assert seen["recent_exercise"]["total_sessions"] == 1


# ============================================================
# 5. 语音意图 prompt（能力清单版）
# ============================================================

def test_voice_prompt_contains_capability_manifest():
    from routers.voice import intent_prompt
    p = intent_prompt()
    assert "capability" in p
    for cap in DISPATCHABLE:
        assert cap in p          # 12 能力清单里的调度子集必须都在 prompt 里
    assert "none" in p


# ============================================================
# A1 参数映射归一：防"两份映射漂移"的回归
# ============================================================

class TestMappingSingleSource:
    """build_capability_call 与 route_kwargs_from_args 必须永远一致。

    背景：2026-10-15 orchestrator 侧自建映射漏传 user_id，导致记忆注入与
    按用户 prompt 覆盖静默失效。归一后（dispatcher 唯一事实源），
    本测试锁定：① 组装→解包 round-trip 语义一致；② user_id 必达 route。
    """

    @pytest.mark.parametrize("capability,message", [
        ("diet", "帮我排一周午餐"),
        ("exercise", "我想开始运动"),
        ("food_recommend", "冰箱里有鸡蛋和西红柿"),
    ])
    def test_roundtrip_semantics(self, capability, message):
        from agent.dispatcher import build_capability_call, route_kwargs_from_args
        profile = {"crowd_type": "健身", "chronic_diseases": ["高血压"]}
        args, kwargs = build_capability_call(
            capability, message=message, goal="增肌",
            user_profile=profile, user_id=7)
        rk = route_kwargs_from_args(capability, args, kwargs)
        # user_id 必须到达 route（今天的 bug 就是它没到）
        assert rk.get("user_id") == 7
        if capability == "diet":
            assert rk["user_profile"]["crowd_type"] == "健身"
            assert rk["goal"] == "增肌"
        elif capability == "exercise":
            assert rk["user_profile"]["crowd_type"] == "健身"
            assert rk["goal"] == "增肌"
            assert rk["chronic_diseases"] == ["高血压"]
        else:
            assert rk["ingredients"] == [message]
            assert rk["crowd_type"] == "健身"
            assert rk["goal"] == "增肌"

    def test_user_id_reaches_route_for_all_capabilities(self):
        """三个能力的 user_id 都必须透传到 route（接线断言）。"""
        from agent.dispatcher import build_capability_call, route_kwargs_from_args
        for capability in ("diet", "exercise", "food_recommend"):
            args, kwargs = build_capability_call(
                capability, message="测试", user_profile={}, user_id=99)
            rk = route_kwargs_from_args(capability, args, kwargs)
            assert rk.get("user_id") == 99, f"{capability} 漏传 user_id"

    def test_snapshot_fields_passthrough(self):
        from agent.dispatcher import build_capability_call, route_kwargs_from_args
        snap = {"today_diet_total": {"total_calories_kcal": 800},
                "recent_exercise": {"total_sessions": 3}}
        args, kwargs = build_capability_call(
            "diet", message="测试", user_profile={}, snapshot=snap, user_id=1)
        rk = route_kwargs_from_args("diet", args, kwargs)
        assert rk["today_diet_total"]["total_calories_kcal"] == 800
        assert rk["recent_exercise"]["total_sessions"] == 3

    def test_orchestrator_delegates_to_dispatcher(self):
        """orchestrator._extract_router_kwargs 必须是薄委托（不再自建映射）。"""
        from agent.orchestrator import orchestrator
        from agent.dispatcher import route_kwargs_from_args
        args = ({"crowd_type": "普通人"}, "均衡饮食")
        kwargs = {"user_id": 5}
        assert orchestrator._extract_router_kwargs("diet", args, kwargs) == \
            route_kwargs_from_args("diet", args, kwargs)

    def test_unknown_capability_passthrough(self):
        """未登记能力：命名参数原样透传，不猜、不崩。"""
        from agent.dispatcher import route_kwargs_from_args
        rk = route_kwargs_from_args("mystery", (), {"foo": "bar", "high_performance": True})
        assert rk == {"foo": "bar"}


# ============================================================
# A1 参数映射归一：防"两份映射漂移"的回归
# ============================================================

class TestMappingSingleSource:
    """build_capability_call 与 route_kwargs_from_args 必须永远一致。

    背景：2026-10-15 orchestrator 侧自建映射漏传 user_id，导致记忆注入与
    按用户 prompt 覆盖静默失效。归一后（dispatcher 唯一事实源），
    本测试锁定：① 组装→解包 round-trip 语义一致；② user_id 必达 route。
    """

    @pytest.mark.parametrize("capability,message", [
        ("diet", "帮我排一周午餐"),
        ("exercise", "我想开始运动"),
        ("food_recommend", "冰箱里有鸡蛋和西红柿"),
    ])
    def test_roundtrip_semantics(self, capability, message):
        from agent.dispatcher import build_capability_call, route_kwargs_from_args
        profile = {"crowd_type": "健身", "chronic_diseases": ["高血压"]}
        args, kwargs = build_capability_call(
            capability, message=message, goal="增肌",
            user_profile=profile, user_id=7)
        rk = route_kwargs_from_args(capability, args, kwargs)
        # user_id 必须到达 route（今天的 bug 就是它没到）
        assert rk.get("user_id") == 7
        if capability == "diet":
            assert rk["user_profile"]["crowd_type"] == "健身"
            assert rk["goal"] == "增肌"
        elif capability == "exercise":
            assert rk["user_profile"]["crowd_type"] == "健身"
            assert rk["goal"] == "增肌"
            assert rk["chronic_diseases"] == ["高血压"]
        else:
            assert rk["ingredients"] == [message]
            assert rk["crowd_type"] == "健身"
            assert rk["goal"] == "增肌"

    def test_user_id_reaches_route_for_all_capabilities(self):
        """三个能力的 user_id 都必须透传到 route（接线断言）。"""
        from agent.dispatcher import build_capability_call, route_kwargs_from_args
        for capability in ("diet", "exercise", "food_recommend"):
            args, kwargs = build_capability_call(
                capability, message="测试", user_profile={}, user_id=99)
            rk = route_kwargs_from_args(capability, args, kwargs)
            assert rk.get("user_id") == 99, f"{capability} 漏传 user_id"

    def test_snapshot_fields_passthrough(self):
        from agent.dispatcher import build_capability_call, route_kwargs_from_args
        snap = {"today_diet_total": {"total_calories_kcal": 800},
                "recent_exercise": {"total_sessions": 3}}
        args, kwargs = build_capability_call(
            "diet", message="测试", user_profile={}, snapshot=snap, user_id=1)
        rk = route_kwargs_from_args("diet", args, kwargs)
        assert rk["today_diet_total"]["total_calories_kcal"] == 800
        assert rk["recent_exercise"]["total_sessions"] == 3

    def test_orchestrator_delegates_to_dispatcher(self):
        """orchestrator._extract_router_kwargs 必须是薄委托（不再自建映射）。"""
        from agent.orchestrator import orchestrator
        from agent.dispatcher import route_kwargs_from_args
        args = ({"crowd_type": "普通人"}, "均衡饮食")
        kwargs = {"user_id": 5}
        assert orchestrator._extract_router_kwargs("diet", args, kwargs) == \
            route_kwargs_from_args("diet", args, kwargs)

    def test_unknown_capability_passthrough(self):
        """未登记能力：命名参数原样透传，不猜、不崩。"""
        from agent.dispatcher import route_kwargs_from_args
        rk = route_kwargs_from_args("mystery", (), {"foo": "bar", "high_performance": True})
        assert rk == {"foo": "bar"}
