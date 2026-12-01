# -*- coding: utf-8 -*-
"""B5 能力补数扩展 + 注册表 kwarg 容忍回归测试。

覆盖两层修复：
1. **注册表 lambda 必须容忍 kwargs**（root cause）：能力路径必传 user_id 等
   kwargs，严格位置参数会 TypeError → process() 捕获后静默走本地兜底，
   weekly/nutrition 的 LLM agent 从来走不到（B5 实锤，2026-10-15）。
2. **_fill_missing_capability_data 两层补数**：
   - kwargs 透明字段层（diet/exercise/food_recommend）
   - 位置参数层（weekly 的 weekly_stats / nutrition 的 daily_*）
   只填空白、绝不覆盖；失败静默降级（用调用记录断言，不用 pytest.fail——
   补数层有 except 兜底，fail 会被吞）。
"""

import inspect

import pytest

from agent.registry import build_registry
from agent.orchestrator import AgentOrchestrator


# ----------------------------------------------------------------------
# 第一层：注册表 lambda 容忍 kwargs（防 weekly/nutrition 静默降级复发）
# ----------------------------------------------------------------------

def test_all_registered_funcs_accept_extra_kwargs():
    """每个注册 func 都要有 VAR_KEYWORD——能力路径会传 user_id 等元数据。"""
    reg = build_registry(None)
    for name, fn in reg.callables().items():
        sig = inspect.signature(fn)
        has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD
                         for p in sig.parameters.values())
        assert has_var_kw, (
            f"{name} 的 func 不接受 **kwargs——能力路径传 user_id 会 TypeError，"
            "被 process() 静默降级到本地兜底（B5 实锤的坑）"
        )


def test_weekly_reaches_llm_agent_with_user_id_kwarg(monkeypatch):
    """行为级验证：weekly 带 user_id 调用时真的走到 LLM agent。"""
    reg = build_registry(None)
    seen = {}

    def fake_generate(user_profile, weekly_stats):
        seen["called"] = True
        seen["ws"] = weekly_stats
        return {"summary": "本周不错", "health_score": 85}

    monkeypatch.setattr("agent.weekly_report.agent.generate", fake_generate)
    result = reg.callables()["weekly"](
        {"crowd_type": "普通人"}, {"recent_exercise": {}}, user_id=7)
    assert seen.get("called"), "weekly 没走到 LLM agent（又降级了）"
    assert result["health_score"] == 85


def test_nutrition_reaches_llm_agent_with_user_id_kwarg(monkeypatch):
    reg = build_registry(None)
    seen = {}

    def fake_analyze(up, dn, de):
        seen["called"] = True
        return {"summary": "ok", "nutrition_score": 80}

    monkeypatch.setattr("agent.nutrition_analysis.agent.analyze", fake_analyze)
    reg.callables()["nutrition"]({"crowd_type": "普通人"}, {}, {}, user_id=7)
    assert seen.get("called"), "nutrition 没走到 LLM agent（又降级了）"


# ----------------------------------------------------------------------
# 第一层·补：补数计划槽位表 与 build_capability_call 实际顺序的一致性
# ----------------------------------------------------------------------
# 为什么需要：改造前 `_ARGS_FILL_PLAN` 直接写裸下标 ``(1, "recent_exercise", ...)``。
# 只要有人调整 `build_capability_call` 的返回顺序，补数就会**静默写进错误的 dict**——
# 不报错、不告警，数据永远到不了模型手里。下面这两个测试把两者钉在一起。

def _probe_snapshot():
    """造一个各字段都非空的快照，让 build_capability_call 填满所有位置参数。"""
    return {
        "today_diet": [{"meal_type": "早餐", "foods": []}],
        "today_diet_total": {"total_calories_kcal": 1500},
        "recent_exercise": {"total_sessions": 3},
        "today_body_metrics": {"weight_kg": 70},
        "body_metrics_trend": {"trend_points": []},
    }


def test_fill_plan_slots_registered_for_every_capability():
    """计划里引用的每个槽位，都必须在 dispatcher 的槽位表里登记。"""
    from agent.dispatcher import _CAPABILITY_ARG_SLOTS, capability_arg_index

    plan = AgentOrchestrator._ARGS_FILL_PLAN
    for capability, entries in plan.items():
        for slot, _key, _source in entries:
            assert capability_arg_index(capability, slot) is not None, (
                f"{capability} 的补数计划引用了未登记槽位 '{slot}'；"
                "若不登记，补数会被静默跳过（数据永远到不了模型）"
            )
    # 顺带钉住：能力集合与可调度子集一致，不会出现悬空计划
    from agent.dispatcher import DISPATCHABLE
    assert set(plan) <= set(DISPATCHABLE)


def test_fill_plan_slot_index_matches_build_capability_call():
    """槽位表下标必须等于 build_capability_call 的真实返回位置。

    直接构造一次真实调用来比对，而不是复制一份常量——这样任一侧改动都会立刻报警。
    """
    from agent.dispatcher import _CAPABILITY_ARG_SLOTS, build_capability_call

    snapshot = _probe_snapshot()
    up = {"crowd_type": "普通人"}
    for capability, slots in _CAPABILITY_ARG_SLOTS.items():
        args, _kwargs = build_capability_call(
            capability, message="测", goal="测目标",
            user_profile=up, snapshot=snapshot)
        for slot, idx in slots.items():
            assert idx < len(args), (
                f"{capability}.{slot} 声明下标 {idx}，"
                f"但 build_capability_call 只返回了 {len(args)} 个位置参数"
            )
        # 语义核对：user_profile 槽位就是传进去的画像（build 内部会 copy 一份）
        if "user_profile" in slots:
            assert args[slots["user_profile"]] == up

    # 具名槽位必须真的落在"数据形状"上（这是补数焊接口的地方）
    w_args, _ = build_capability_call(
        "weekly", message="测", goal="测", user_profile=up, snapshot=snapshot)
    assert w_args[_CAPABILITY_ARG_SLOTS["weekly"]["weekly_stats"]]["today_diet_total"] \
        == snapshot["today_diet_total"]

    n_args, _ = build_capability_call(
        "nutrition", message="测", goal="测", user_profile=up, snapshot=snapshot)
    assert n_args[_CAPABILITY_ARG_SLOTS["nutrition"]["daily_nutrition"]] \
        == snapshot["today_diet_total"]
    assert n_args[_CAPABILITY_ARG_SLOTS["nutrition"]["daily_exercise"]] \
        == snapshot["recent_exercise"]


def test_fill_plan_covers_weekly_and_nutrition_slots():
    """补数计划覆盖到的槽位 = 槽位表里声明的（不漏、不多）。"""
    from agent.dispatcher import _CAPABILITY_ARG_SLOTS

    plan = AgentOrchestrator._ARGS_FILL_PLAN
    assert set(plan) == {"weekly", "nutrition"}
    for capability, entries in plan.items():
        used = {slot for slot, _key, _source in entries}
        assert used <= set(_CAPABILITY_ARG_SLOTS[capability]), (
            f"{capability} 计划引用了槽位表外的槽位: {used - set(_CAPABILITY_ARG_SLOTS[capability])}"
        )
        assert used, f"{capability} 计划为空——补数整层失效却不报错"


# ----------------------------------------------------------------------
# 第二层：_fill_missing_capability_data 两层补数
# ----------------------------------------------------------------------

def _orch():
    o = AgentOrchestrator()
    o._init_agent_registry()  # 只需 _agents 形状，不触 LLM
    return o


DIET_TOTALS = {"totals": {"kcal": 1800, "protein_g": 90, "fat_g": 60, "carb_g": 220}}
EXERCISE_SUMMARY = {"summary": {"approved_sessions": 4, "approved_duration_min": 180,
                                "approved_calories_burned": 1200}}
BODY_TREND = {"series": [{"date": "2026-10-15", "weight_kg": 70.0, "bmi": 23.5, "bmr": 1500}],
              "summary": {"points": 7, "first_weight_kg": 71.0, "last_weight_kg": 70.0,
                          "delta_weight_kg": -1.0}}


def test_fill_kwargs_layer_for_diet(monkeypatch):
    """diet/exercise 走 kwargs 透明字段层，键名对齐 Java 快照。"""
    monkeypatch.setattr("agent.data_tools.diet_recent", lambda uid, days=7: DIET_TOTALS)
    monkeypatch.setattr("agent.data_tools.exercise_recent",
                        lambda uid, days=30: EXERCISE_SUMMARY)
    kwargs = _orch()._fill_missing_capability_data({}, (), "diet", user_id=7)
    assert kwargs["today_diet_total"]["total_calories_kcal"] == 1800
    assert kwargs["recent_exercise"]["total_calories_burned"] == 1200


def test_fill_weekly_positional_args(monkeypatch):
    """weekly：weekly_stats 里的空键被补上，含 body_metrics_trend 新映射。"""
    monkeypatch.setattr("agent.data_tools.diet_recent", lambda uid, days=7: DIET_TOTALS)
    monkeypatch.setattr("agent.data_tools.exercise_recent",
                        lambda uid, days=30: EXERCISE_SUMMARY)
    monkeypatch.setattr("agent.data_tools.body_trend", lambda uid, days=90: BODY_TREND)
    args = ({"crowd_type": "普通人"}, {})
    _orch()._fill_missing_capability_data({}, args, "weekly", user_id=7)
    ws = args[1]
    assert ws["today_diet_total"]["total_calories_kcal"] == 1800
    assert ws["recent_exercise"]["total_sessions"] == 4
    # body_trend 形状对齐 Java 快照 buildBodyMetricsTrend
    assert ws["body_metrics_trend"]["trend_points"][0]["weight_kg"] == 70.0
    assert ws["body_metrics_trend"]["weight_change_kg"] == -1.0
    assert ws["body_metrics_trend"]["weight_trend"] == "下降"


def test_fill_nutrition_positional_args(monkeypatch):
    """nutrition：daily_nutrition / daily_exercise 两个位置参数分别补。"""
    monkeypatch.setattr("agent.data_tools.diet_recent", lambda uid, days=7: DIET_TOTALS)
    monkeypatch.setattr("agent.data_tools.exercise_recent",
                        lambda uid, days=30: EXERCISE_SUMMARY)
    args = ({"crowd_type": "普通人"}, {}, {})
    _orch()._fill_missing_capability_data({}, args, "nutrition", user_id=7)
    assert args[1]["total_calories_kcal"] == 1800
    assert args[2]["total_duration_min"] == 180


def test_fill_never_overwrites_existing(monkeypatch):
    """只填空白：快照已有的值绝不被工具数据覆盖。"""
    calls = []
    monkeypatch.setattr("agent.data_tools.diet_recent",
                        lambda uid, days=7: calls.append("diet") or DIET_TOTALS)
    monkeypatch.setattr("agent.data_tools.exercise_recent",
                        lambda uid, days=30: calls.append("ex") or EXERCISE_SUMMARY)
    existing = {"today_diet_total": {"total_calories_kcal": 999},
                "recent_exercise": {"total_sessions": 77}}
    # weekly_stats 三项全有 → 位置参数层无缺口
    args = ({"crowd_type": "普通人"},
            {"recent_exercise": {"total_sessions": 99},
             "today_diet_total": {"total_calories_kcal": 888},
             "body_metrics_trend": {"weight_trend": "平稳"}})
    kwargs = _orch()._fill_missing_capability_data(dict(existing), args, "weekly", user_id=7)
    assert kwargs["today_diet_total"]["total_calories_kcal"] == 999
    assert args[1]["recent_exercise"]["total_sessions"] == 99
    assert args[1]["today_diet_total"]["total_calories_kcal"] == 888
    # 处处有值 → 一次工具都不该调
    assert calls == []


def test_fill_zero_kcal_not_filled(monkeypatch):
    """0 值不填：'没记录'不是'没吃'，填了会渲染出 0.0kcal 幻觉。"""
    monkeypatch.setattr("agent.data_tools.diet_recent",
                        lambda uid, days=7: {"totals": {"kcal": 0}})
    kwargs = _orch()._fill_missing_capability_data({}, (), "diet", user_id=7)
    assert "today_diet_total" not in kwargs


def test_fill_tool_failure_silent(monkeypatch):
    """工具失败：静默降级（调用记录断言，pytest.fail 会被 except 吞）。"""
    def boom(uid, days=7):
        raise ConnectionError("java down")
    monkeypatch.setattr("agent.data_tools.diet_recent", boom)
    monkeypatch.setattr("agent.data_tools.exercise_recent", boom)
    args = ({"crowd_type": "普通人"}, {})
    kwargs = _orch()._fill_missing_capability_data({}, args, "weekly", user_id=7)
    assert kwargs == {} and args[1] == {}  # 原样返回，不炸主链路


def test_try_capability_weekly_end_to_end(monkeypatch):
    """能力路径 E2E：dispatch→weekly→补数→LLM agent→格式化，全程不走兜底。"""
    from agent.dispatcher import DispatchResult
    orch = _orch()
    monkeypatch.setattr(
        "agent.dispatcher.dispatch",
        lambda message, **kw: DispatchResult(
            mode="capability", capability="weekly", goal="看周报",
            confidence=0.9, source="rule", reason="测试", elapsed_ms=1))
    monkeypatch.setattr("agent.data_tools.exercise_recent",
                        lambda uid, days=30: EXERCISE_SUMMARY)
    monkeypatch.setattr("agent.data_tools.body_trend", lambda uid, days=90: BODY_TREND)
    seen = {}

    def fake_generate(user_profile, weekly_stats):
        seen["ws"] = weekly_stats
        return {"summary": "本周运动 4 次，继续保持", "health_score": 88,
                "highlights": [], "tips": [], "suggestions": []}

    monkeypatch.setattr("agent.weekly_report.agent.generate", fake_generate)
    out = orch._try_capability(
        "帮我生成本周总结", user_id=7, conversation_id="",
        user_profile={"crowd_type": "普通人"}, health_snapshot={})
    assert out is not None, "weekly 能力路径没产出（疑似又走兜底/QA）"
    text, capability, meta = out
    assert capability == "weekly"
    assert "本周运动 4 次" in text
    # 补数确实焊进了 weekly_stats
    assert seen["ws"]["recent_exercise"]["total_sessions"] == 4
    assert seen["ws"]["body_metrics_trend"]["weight_trend"] == "下降"
