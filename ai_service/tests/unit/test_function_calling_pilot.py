# -*- coding: utf-8 -*-
"""function-calling 试点单测（WP-06）。

四层：
1. 开关层：默认关闭 + 关闭时零模型调用、判定与现状逐字一致；
2. 目录层：只导出可调度能力、只暴露 goal、写回工具与内部能力绝不出现；
3. 校验层：越界工具 / 低置信 / 坏 JSON / 原生 tool_calls 形态 / 执行参数丢弃；
4. 接线层：试点成功接管判定、失败与空结论回退既有二级判定、20 条基线不回归。
"""

import json
import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent import function_calling  # noqa: E402
from agent.dispatcher import DISPATCHABLE, dispatch  # noqa: E402
from agent.registry import AgentSpec  # noqa: E402


# ============================================================
# 测试替身
# ============================================================

class FakeRegistry:
    """最小注册表：route 用关键词表；selection_schemas 与真实实现同口径。"""

    def __init__(self, route_map=None):
        self._route_map = route_map or {}
        self._names = list(DISPATCHABLE) + [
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
        def _noop():
            pass
        return [AgentSpec(name=n, func=_noop, description=f"{n} 描述",
                          scenarios=("场景A",))
                for n in self._names if n in DISPATCHABLE]

    def selection_schemas(self, names, *, goal_field="goal"):
        allowed = set(names)
        return [
            {"name": n, "description": f"{n} 描述",
             "parameters": {"type": "object",
                            "properties": {goal_field: {"type": "string"}},
                            "required": []}}
            for n in self._names if n in allowed
        ]


def _llm(payload, calls=None):
    """能力判定②的假模型。"""
    def call(messages, timeout):
        if calls is not None:
            calls.append(messages)
        if isinstance(payload, Exception):
            raise payload
        return payload
    return call


def _fc_llm(payload_fn, calls=None):
    """试点规划用的假模型（payload_fn 接收 messages，返回文本）。"""
    def call(messages, timeout):
        if calls is not None:
            calls.append({"messages": messages, "timeout": timeout})
        return payload_fn(messages)
    return call


ABSTAIN = json.dumps({"tool": "none", "arguments": {}, "confidence": 0.0},
                     ensure_ascii=False)


def _enable(monkeypatch, enabled=True, min_confidence=0.6):
    from config.settings import settings
    monkeypatch.setattr(settings, "FUNCTION_CALLING_PILOT_ENABLED", enabled)
    monkeypatch.setattr(settings, "FUNCTION_CALLING_MIN_CONFIDENCE", min_confidence)


# ============================================================
# 1. 开关层
# ============================================================

def test_switch_is_off_by_default():
    from config.settings import settings
    if os.getenv("FUNCTION_CALLING_PILOT_ENABLED"):
        pytest.skip("环境变量显式开启，出厂默认断言不适用")
    assert settings.FUNCTION_CALLING_PILOT_ENABLED is False
    assert function_calling.pilot_enabled() is False


def test_off_makes_zero_pilot_calls(monkeypatch):
    """关闭时连试点模块都不进：不建目录、不发请求、判定结果与现状一致。"""
    _enable(monkeypatch, False)

    def _boom(*a, **kw):
        raise AssertionError("开关关闭时不应调用试点规划")

    monkeypatch.setattr(function_calling, "plan_tool_call", _boom)
    calls = []
    d = dispatch("帮我安排饭菜", registry=FakeRegistry(),
                 llm_call=_llm('{"capability": "none", "confidence": 0.0}', calls))
    assert d.mode == "qa"
    assert d.source == "local_llm"      # 仍走既有二级判定，一个分支都没变
    assert len(calls) == 1              # 只调用了②，试点没有额外调用


def test_rule_hit_never_reaches_pilot(monkeypatch):
    """规则唯一命中直接返回 —— 开不开试点都不改变规则判定。"""
    _enable(monkeypatch, True)
    monkeypatch.setattr(function_calling, "plan_tool_call",
                        lambda *a, **kw: pytest.fail("规则命中不应进入试点"))
    reg = FakeRegistry({"食谱": "diet"})
    d = dispatch("给我一份减脂食谱", registry=reg, llm_call=_llm(ABSTAIN))
    assert d.mode == "capability" and d.capability == "diet"
    assert d.source == "rule"


def test_no_signal_never_reaches_pilot(monkeypatch):
    """无能力关键词且无行动信号 —— 直接回 QA，不花一次规划调用。"""
    _enable(monkeypatch, True)
    monkeypatch.setattr(function_calling, "plan_tool_call",
                        lambda *a, **kw: pytest.fail("无信号消息不应进入试点"))
    d = dispatch("今天天气怎么样", registry=FakeRegistry(), llm_call=_llm(ABSTAIN))
    assert d.mode == "qa" and d.source == "no_signal"


# ============================================================
# 2. 目录层
# ============================================================

def _real_registry():
    from agent.registry import build_registry
    return build_registry(None)


def test_catalog_only_dispatchable_and_selection_only():
    reg = _real_registry()
    catalog = function_calling.build_tool_catalog(reg, DISPATCHABLE)
    names = {s["name"] for s in catalog}
    assert names == set(DISPATCHABLE)
    for schema in catalog:
        params = schema["parameters"]
        assert set(params["properties"]) == {"goal"}   # 不暴露执行参数
        assert params["required"] == []


def test_catalog_excludes_write_and_internal_tools():
    reg = _real_registry()
    catalog = function_calling.build_tool_catalog(reg, DISPATCHABLE)
    names = {s["name"] for s in catalog}
    for forbidden in ("judge", "voice", "food_audit", "article",
                      "reflect", "reflect_health", "nlu_parse",
                      "add_diet_record", "add_exercise_record",
                      "diet_add", "exercise_add"):
        assert forbidden not in names


def test_prompt_contains_no_write_or_identity_params():
    reg = _real_registry()
    catalog = function_calling.build_tool_catalog(reg, DISPATCHABLE)
    text = "\n".join(m["content"] for m in
                     function_calling._build_messages("帮我安排饭菜", catalog))
    for forbidden in ("add_diet_record", "add_exercise_record",
                      "client_token", "user_id", "health_snapshot", "food_id"):
        assert forbidden not in text


# ============================================================
# 3. 校验层
# ============================================================

def test_parse_accepts_valid_tool():
    plan = function_calling.parse_plan(
        '{"tool": "diet", "arguments": {"goal": "减脂"}, "confidence": 0.9}',
        DISPATCHABLE)
    assert plan is not None
    assert (plan.capability, plan.goal) == ("diet", "减脂")
    assert plan.confidence == pytest.approx(0.9)


@pytest.mark.parametrize("tool", [
    "article", "judge", "add_diet_record", "add_exercise_record",
    "delete_user", "diet_add",
])
def test_parse_rejects_out_of_catalog_tool(tool):
    raw = json.dumps({"tool": tool, "arguments": {}, "confidence": 0.99})
    assert function_calling.parse_plan(raw, DISPATCHABLE) is None


def test_parse_drops_execution_arguments():
    raw = json.dumps({
        "tool": "exercise",
        "arguments": {"goal": "增肌", "user_id": 999, "food_id": 12,
                      "client_token": "x", "record_date": "2026-01-01"},
        "confidence": 0.8,
    }, ensure_ascii=False)
    plan = function_calling.parse_plan(raw, DISPATCHABLE)
    assert plan is not None and plan.goal == "增肌"
    assert "999" not in plan.goal and "12" not in plan.goal
    assert not hasattr(plan, "user_id")


def test_parse_rejects_low_confidence(monkeypatch):
    _enable(monkeypatch, True, min_confidence=0.7)
    raw = json.dumps({"tool": "diet", "arguments": {}, "confidence": 0.5})
    assert function_calling.parse_plan(raw, DISPATCHABLE) is None


@pytest.mark.parametrize("raw", [
    "", None, "这不是 JSON", "{}",
    '{"tool": "none", "arguments": {}, "confidence": 0.9}',
    '{"tool": "", "arguments": {}, "confidence": 0.9}',
    '{"tool": "diet", "confidence": "high"}',
])
def test_parse_rejects_unusable_output(raw, monkeypatch):
    _enable(monkeypatch, True)
    assert function_calling.parse_plan(raw, DISPATCHABLE) is None


def test_parse_supports_native_tool_calls_shape():
    raw = json.dumps({"function": {"name": "exercise",
                                   "arguments": '{"goal": "增肌"}'},
                      "confidence": 0.88})
    plan = function_calling.parse_plan(raw, DISPATCHABLE)
    assert plan is not None
    assert (plan.capability, plan.goal) == ("exercise", "增肌")


# ============================================================
# 4. 接线层
# ============================================================

def test_pilot_fills_only_after_level2_abstains(monkeypatch):
    """② 明确判 none 之后才补位；补位成功即采用试点能力。"""
    _enable(monkeypatch, True)
    calls = []
    monkeypatch.setattr(
        function_calling, "_default_llm_call",
        _fc_llm(lambda m: json.dumps(
            {"tool": "diet", "arguments": {"goal": "减脂"}, "confidence": 0.9},
            ensure_ascii=False), calls))
    level2 = []
    d = dispatch("帮我弄点吃的", registry=FakeRegistry(),
                 llm_call=_llm(ABSTAIN, level2))
    assert d.mode == "capability" and d.capability == "diet"
    assert d.source == "function_calling"
    assert d.goal == "减脂"
    assert len(level2) == 1            # 先问②
    assert len(calls) == 1             # ② 弃权后才问试点


def test_pilot_uses_bounded_timeout(monkeypatch):
    _enable(monkeypatch, True)
    from config.settings import settings
    seen = []
    monkeypatch.setattr(function_calling, "_default_llm_call",
                        _fc_llm(lambda m: ABSTAIN, seen))
    dispatch("帮我弄点吃的", registry=FakeRegistry(), llm_call=_llm(ABSTAIN))
    assert seen[0]["timeout"] == pytest.approx(settings.FUNCTION_CALLING_TIMEOUT)

    # 调用方预算比配置更紧时，以调用方为准，试点不得拖长整条请求
    dispatch("帮我弄点吃的", registry=FakeRegistry(), llm_call=_llm(ABSTAIN),
             timeout=2)
    assert seen[1]["timeout"] == pytest.approx(2)


def test_pilot_error_falls_back_to_level2(monkeypatch):
    _enable(monkeypatch, True)

    def _raise(messages, timeout):
        raise TimeoutError("模拟超时")

    monkeypatch.setattr(function_calling, "_default_llm_call", _raise)
    calls = []
    d = dispatch("帮我弄点吃的", registry=FakeRegistry(),
                 llm_call=_llm('{"capability": "none", "confidence": 0.0}', calls))
    assert d.mode == "qa" and d.source == "local_llm"
    assert len(calls) == 1              # 异常被吞，既有②照常兜底


def test_pilot_out_of_catalog_falls_back_to_level2(monkeypatch):
    _enable(monkeypatch, True)
    monkeypatch.setattr(
        function_calling, "_default_llm_call",
        _fc_llm(lambda m: '{"tool": "add_diet_record", "confidence": 0.99}'))
    d = dispatch("帮我弄点吃的", registry=FakeRegistry(), llm_call=_llm(ABSTAIN))
    assert d.mode == "qa" and d.source == "local_llm"


def test_level2_capability_never_reaches_pilot(monkeypatch):
    """② 判出能力时试点连调用都不发生 —— 结构性保证不覆盖既有判定。"""
    _enable(monkeypatch, True)
    monkeypatch.setattr(function_calling, "plan_tool_call",
                        lambda *a, **kw: pytest.fail("② 已判出能力，不应进入试点"))
    d = dispatch("帮我弄点吃的", registry=FakeRegistry(),
                 llm_call=_llm('{"capability": "weekly", "confidence": 0.9}'))
    assert d.mode == "capability" and d.capability == "weekly"
    assert d.source == "local_llm"


def test_pilot_abstain_keeps_level2_qa(monkeypatch):
    """② 弃权且试点也弃权 → 保持原 qa/local_llm 判定。"""
    _enable(monkeypatch, True)
    monkeypatch.setattr(function_calling, "_default_llm_call",
                        _fc_llm(lambda m: ABSTAIN))
    d = dispatch("帮我弄点吃的", registry=FakeRegistry(), llm_call=_llm(ABSTAIN))
    assert d.mode == "qa" and d.source == "local_llm"


def test_local_error_never_calls_pilot(monkeypatch):
    """② 超时/异常不再追加一次试点调用（用户已经等过一次超时）。"""
    _enable(monkeypatch, True)
    monkeypatch.setattr(function_calling, "plan_tool_call",
                        lambda *a, **kw: pytest.fail("local_error 不应进入试点"))
    d = dispatch("帮我弄点吃的", registry=FakeRegistry(),
                 llm_call=_llm(TimeoutError("模拟本地超时")))
    assert d.mode == "qa" and d.source == "local_error"


# ---- 20 条基线：开关打开（模型弃权）与关闭的判定必须逐条一致 ----

BASELINE = [
    "帮我安排一下这周的饭菜",
    "给我制定一份减脂食谱",
    "帮我排一周降糖午餐",
    "我想运动一下",
    "运动后吃什么好",
    "帮我写一篇关于蛋白质的科普",
    "今天天气怎么样",
    "我昨天吃了什么",
    "帮我分析一下今天的营养",
    "有适合糖尿病的一周食谱吗",
    "帮我推荐几个菜",
    "冰箱里有鸡蛋和西红柿，做什么菜",
    "帮我出个一周运动计划",
    "我想减脂，怎么吃比较好",
    "帮我总结这周",
    "帮我生成周报",
    "早上吃了两个鸡蛋",
    "帮我订一份孕妇餐",
    "帮我看看今天吃了多少热量",
    "推荐一份增肌的高蛋白食谱",
]


def _decision(d):
    return (d.mode, d.capability, d.source)


def test_baseline_parity_when_pilot_abstains(monkeypatch):
    reg = _real_registry()
    _enable(monkeypatch, False)
    off = [_decision(dispatch(text, registry=reg, llm_call=_llm(ABSTAIN)))
           for text in BASELINE]

    _enable(monkeypatch, True)
    monkeypatch.setattr(function_calling, "_default_llm_call",
                        _fc_llm(lambda m: ABSTAIN))
    on = [_decision(dispatch(text, registry=reg, llm_call=_llm(ABSTAIN)))
          for text in BASELINE]

    assert off == on, [(t, a, b) for t, a, b in zip(BASELINE, off, on) if a != b]


def test_baseline_pilot_only_fills_rule_gaps(monkeypatch):
    """试点只在规则无结论时补位；规则已命中的判定一条都不改。"""
    reg = _real_registry()
    _enable(monkeypatch, False)
    off = [(t, dispatch(t, registry=reg, llm_call=_llm(ABSTAIN)))
           for t in BASELINE]

    _enable(monkeypatch, True)
    fill = {
        "帮我安排一下这周的饭菜": "diet",
        "帮我排一周降糖午餐": "diet",
        "帮我推荐几个菜": "food_recommend",
        "帮我订一份孕妇餐": "diet",
    }
    monkeypatch.setattr(
        function_calling, "_default_llm_call",
        _fc_llm(lambda m: json.dumps(
            {"tool": fill.get(m[-1]["content"], "none"),
             "arguments": {"goal": ""}, "confidence": 0.85}, ensure_ascii=False)
            if fill.get(m[-1]["content"]) else ABSTAIN))

    for text, before in off:
        after = dispatch(text, registry=reg, llm_call=_llm(ABSTAIN))
        if before.source == "rule":
            assert _decision(after) == _decision(before), text
        elif text in fill:
            assert after.mode == "capability", text
            assert after.capability == fill[text], text
            assert after.source == "function_calling", text
        else:
            assert _decision(after) == _decision(before), text
