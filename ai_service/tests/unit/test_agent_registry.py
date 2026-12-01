# -*- coding: utf-8 -*-
"""P2-1 编排注册表化自检。

对应验收标准：

- ① 新增一个 agent 只需加注册项 + 实现类，**不改 orchestrator**；
- ② 注册表驱动的路由与现有硬编码路由**行为一致**（回归测试保证）。
"""

import inspect
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from agent.registry import (  # noqa: E402
    COST_HIGH,
    COST_LOW,
    COST_MID,
    MIN_RULE_SCORE,
    AgentRegistry,
    AgentSpec,
    build_registry,
    get_registry,
)

ORCHESTRATOR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "agent", "orchestrator.py")

# 改造前的 12 个能力名（即硬编码字典的键）。注册表必须一个不少。
LEGACY_AGENTS = (
    "judge", "voice", "nutrition", "food_audit", "diet", "weekly",
    "article", "reflect", "reflect_health", "food_recommend",
    "exercise", "nlu_parse",
)

# 特征化基准：每个能力的入参名。
# 这不是"照抄实现"，而是**钉住外部契约** —— lambda 的参数顺序一旦被改动，
# 调用时会按位置把参数传错，且不报类型错误、只是结果悄悄不对。
EXPECTED_PARAMS = {
    "judge": ("q",),
    "voice": ("text",),
    "nutrition": ("up", "dn", "de"),
    "food_audit": ("fd",),
    "diet": ("up", "g"),
    "weekly": ("up", "ws"),
    "article": ("tp", "tc"),
    "reflect": ("q", "r", "rating", "reason"),
    "reflect_health": ("up", "hd", "c"),
    "food_recommend": ("ings", "ct", "g"),
    "exercise": ("up", "g", "pref", "cd"),
    "nlu_parse": ("text", "meal_type"),
}


# ----------------------------------------------------------------------
# 注册表完整性
# ----------------------------------------------------------------------

def test_all_legacy_agents_are_registered():
    """12 个能力一个不少 —— 少一个意味着某条链路会抛 Unknown agent。"""
    reg = get_registry()
    missing = set(LEGACY_AGENTS) - set(reg.names())
    assert not missing, f"未注册的能力：{sorted(missing)}"


def test_params_match_the_contract():
    """入参名与特征化基准一致（防止 lambda 参数被重排）。"""
    reg = get_registry()
    for name, expected in EXPECTED_PARAMS.items():
        spec = reg.spec(name)
        assert spec is not None, f"{name} 未注册"
        assert spec.params == expected, (
            f"{name} 入参变了：{spec.params} != {expected}；"
            f"参数顺序错位会静默传错参数")


def test_params_are_derived_from_signature_not_declared():
    """``params`` 必须是从签名**推导**的，不是另外声明的字段。

    手工维护"参数名列表"迟早会和真实签名对不上，而对不上的后果是
    按位置传错参数 —— 不报类型错误，只是结果悄悄不对。
    """
    spec = AgentSpec(name="x", func=lambda a, b, c=1: None,
                     description="d")
    assert spec.params == ("a", "b", "c")
    assert spec.required == ("a", "b"), "带默认值的参数不应算必需"


def test_tool_schema_lists_required_params():
    spec = AgentSpec(name="diet", func=lambda up, g: None, description="生成食谱")
    schema = spec.tool_schema()
    assert schema["name"] == "diet"
    assert schema["parameters"]["required"] == ["up", "g"]
    assert set(schema["parameters"]["properties"]) == {"up", "g"}


def test_duplicate_registration_is_rejected():
    """重复注册要报错，不能静默覆盖 —— 否则两个同名能力谁生效取决于顺序。"""
    reg = AgentRegistry()
    spec = AgentSpec(name="a", func=lambda: None, description="d")
    reg.register(spec)
    with pytest.raises(ValueError, match="已注册"):
        reg.register(spec)
    reg.register(spec, replace=True)   # 显式覆盖才允许


def test_registry_exposes_callables_and_fallbacks():
    reg = get_registry()
    callables = reg.callables()
    assert set(callables) == set(LEGACY_AGENTS)
    assert all(callable(f) for f in callables.values())
    fallbacks = reg.fallbacks()
    assert isinstance(fallbacks, dict)
    assert all(callable(h) for h in fallbacks.values())


# ----------------------------------------------------------------------
# 验收标准①：新增能力不改 orchestrator
# ----------------------------------------------------------------------

def test_adding_an_agent_does_not_touch_orchestrator():
    """新增一个能力后，orchestrator 源码里**不应出现**它的名字。

    这是"加能力从改代码变成加注册项"的可执行形式。
    做法：注册一个虚构能力，然后断言 orchestrator 源码与之无关 ——
    如果哪天有人把新能力又写回 orchestrator，这个测试会立刻失败。
    """
    reg = get_registry()
    fake = AgentSpec(name="_fake_probe_agent", func=lambda x: x,
                     description="仅用于本测试的探针能力",
                     scenarios=("探针",), func_type="")
    reg.register(fake, replace=True)
    try:
        assert "_fake_probe_agent" in reg.callables()
        src = open(ORCHESTRATOR, encoding="utf-8").read()
        assert "_fake_probe_agent" not in src, (
            "orchestrator 出现了新能力的名字 —— 说明又回到硬编码了")
    finally:
        reg.unregister("_fake_probe_agent")


def test_orchestrator_has_no_agent_lambdas_left():
    """orchestrator 里不应再残留 agent 映射的 lambda。

    抽取前是两个各 12 项的 lambda 字典。用 **AST** 判断而不是字符串匹配 ——
    字符串匹配会把注释和 docstring 里提到的 "lambda" 也算成代码
    （第一版就是这么误报的）。
    """
    import ast
    tree = ast.parse(open(ORCHESTRATOR, encoding="utf-8").read())
    lambdas = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Lambda)]
    assert not lambdas, (
        f"orchestrator 第 {lambdas} 行仍有 lambda（说明硬编码映射回来了）")


def test_orchestrator_builds_agents_from_registry():
    """orchestrator 必须从注册表装配，而不是自己再维护一份字典。"""
    src = open(ORCHESTRATOR, encoding="utf-8").read()
    assert "build_registry(" in src
    assert "registry.callables()" in src
    assert "registry.fallbacks()" in src


def test_wiring_produces_the_same_key_set_as_the_registry():
    """装配结果与注册表一致（验收标准②的行为面）。"""
    from agent.orchestrator import AgentOrchestrator
    o = AgentOrchestrator()
    o._init_agent_registry()
    reg = get_registry()
    assert set(o._agents) == set(reg.names())
    # 兜底只覆盖有实现的能力，不能凭空多出键
    assert set(o._fallback_handlers) <= set(reg.names())


def test_fallback_handlers_are_wired_when_local_engine_present():
    """有本地引擎时，兜底处理器必须真的接上（而不是字典为空）。"""

    class FakeEngine:
        def fallback_diet_plan(self, profile, goal):
            return {"ok": "diet", "profile": profile, "goal": goal}

        def fallback_nutrition_analysis(self, up, dn, de):
            return {"ok": "nutrition"}

        def fallback_weekly_report(self, up, ws):
            return {"ok": "weekly"}

        def fallback_food_audit(self, fd):
            return {"ok": "audit"}

        def fallback_voice_parse(self, text):
            return {"ok": "voice"}

        def fallback_article_generate(self, topic, crowd):
            return {"ok": "article"}

        def fallback_food_recommend(self, ings, ct, g):
            return {"ok": "rec"}

        def fallback_exercise_advice(self, up, g, pref, cd):
            return {"ok": "exercise"}

        def fallback_health_reflection(self, up, hd, c):
            return {"ok": "reflect_health"}

    reg = build_registry(FakeEngine())
    assert set(reg.fallbacks()) >= {"diet", "nutrition", "exercise", "voice"}
    # 兜底按"先位置、再关键字、最后默认值"取参
    assert reg.fallbacks()["diet"](({"u": 1}, "减脂"), {})["goal"] == "减脂"
    assert reg.fallbacks()["diet"]((), {"user_profile": {"u": 2},
                                        "goal": "增肌"})["goal"] == "增肌"


def test_agents_without_local_fallback_still_have_handlers():
    """reflect / nlu_parse 没有本地引擎实现，但必须有**明确标注**的占位结果。

    返回 None 会让调用方拿到空的"分析结论"还以为成功了 ——
    这比明确报错更糟。
    """
    reg = build_registry(None)
    for name in ("reflect", "nlu_parse"):
        handler = reg.fallbacks().get(name)
        assert handler, f"{name} 缺兜底占位"
        result = handler((), {})
        assert isinstance(result, dict) and result.get("fallback") is True


# ----------------------------------------------------------------------
# 注册表与评测网格不脱节
# ----------------------------------------------------------------------

def test_func_type_values_are_known_to_eval_schema():
    """``func_type`` 必须是评测网格认识的类型。

    写错的后果：评测时该能力的样本落进一个不存在的网格格子，
    而报告显示"该能力没有样本" —— 看起来像"还没补样本"，
    实际是**类型名拼错了**。
    """
    from eval.schema import FUNC_TYPES
    reg = get_registry()
    unknown = {s.name: s.func_type for s in reg.all()
               if s.func_type and s.func_type not in FUNC_TYPES}
    assert not unknown, f"这些 func_type 不在评测网格里：{unknown}"
    # 同时反向检查：不能因为怕报错就把 func_type 全清空（那样测试变成空的）
    declared = {s.name for s in reg.all() if s.func_type}
    assert declared >= {"diet", "food_recommend", "exercise"}, (
        f"评测网格已覆盖的能力必须声明 func_type，当前只声明了 {declared}")


def test_cost_levels_are_valid():
    reg = get_registry()
    for spec in reg.all():
        assert spec.cost in (COST_LOW, COST_MID, COST_HIGH), spec.name


def test_article_is_marked_as_cloud_only():
    """文章是云端专有（长文，本地小模型不承担）—— 成本等级要反映这一点。"""
    assert get_registry().spec("article").cost == COST_HIGH


# ----------------------------------------------------------------------
# 验收标准②：规则路由行为
# ----------------------------------------------------------------------

def test_rule_route_picks_obvious_cases():
    reg = get_registry()
    assert reg.route("给我一份孕期食谱") == "diet"
    assert reg.route("我想运动一下") == "exercise"
    assert reg.route("帮我看看这周周报") == "weekly"
    assert reg.route("用冰箱里的食材推荐个菜") == "food_recommend"


def test_rule_route_refuses_to_guess_when_tied():
    """并列第一 → 返回 None。

    "猜一个"在这里是最差的选择：路由错了用户看到的是**答非所问**，
    而不是一个明确的错误。宁可返回 None 让调用方追问。
    """
    reg = get_registry()
    ranked = reg.route_by_rules("营养和运动都要")
    assert len(ranked) >= 2 and ranked[0][1] == ranked[1][1]
    assert reg.route("营养和运动都要") is None


def test_rule_route_returns_none_on_no_match():
    reg = get_registry()
    assert reg.route("你好呀") is None
    assert reg.route("") is None
    assert reg.route_by_rules("你好呀") == []


def test_min_rule_score_is_low_but_tiebreak_guards():
    """最低分是 1 ——真正的防误判机制是并列检查，不是抬高门槛。

    曾设为 2，实测"给我一份孕期食谱""我想运动一下"都只命中一个词，
    于是几乎全部返回 None：路由能力整体失效，而**并列检查**本就是精确的。
    """
    assert MIN_RULE_SCORE == 1


def test_latin_keywords_match_on_word_boundary():
    """拉丁关键词按词边界匹配，避免子串误命中。"""
    reg = AgentRegistry()
    reg.register(AgentSpec(name="qa", func=lambda: None, description="d",
                           scenarios=("qa",)))
    assert reg.route_by_rules("qa is needed") == [("qa", 1)]
    assert reg.route_by_rules("quality matters") == []


def test_exclude_skips_agents():
    reg = get_registry()
    assert reg.route("给我一份孕期食谱", exclude=("diet",)) != "diet"


def test_describe_lists_every_agent():
    text = get_registry().describe()
    for name in LEGACY_AGENTS:
        assert name in text
    assert "入参" in text and "适用" in text


# ----------------------------------------------------------------------
# 兼容性：旧方法名仍可用
# ----------------------------------------------------------------------

def test_legacy_registration_methods_still_work():
    """旧的 ``_register_agents`` / ``_register_fallback_handlers`` 仍是薄封装。

    外部（或历史）调用方直接调它们不该断裂 —— 但也**不该**因此多装配一份。
    """
    from agent.orchestrator import AgentOrchestrator
    o = AgentOrchestrator()
    o._register_agents()
    first = dict(o._agents)
    o._register_fallback_handlers()
    assert dict(o._agents) == first
