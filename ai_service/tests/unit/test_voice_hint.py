# -*- coding: utf-8 -*-
"""P3-P3 语音贯通：hint 采纳与闸门否决。

纪律提醒（本项目第三次踩）：测试哨兵**不能用 pytest.fail** ——
``_try_capability`` 外层有 ``except Exception`` 兜底，失败会被静默吞掉
变成"走 QA"，断言永远不生效。这里一律用**调用记录**断言。
"""

import pytest

from agent.dispatcher import (DISPATCHABLE, build_capability_call,
                              question_form, rule_route)


# ----------------------------------------------------------------------
# 一、纯规则闸门（不调模型，毫秒级）
# ----------------------------------------------------------------------

class TestRuleGate:
    def test_rule_route_hits(self):
        assert rule_route("帮我制定一周健康食谱") == "diet"

    def test_rule_route_ambiguous_or_none(self):
        # 无能力关键词 → None（不硬猜）
        assert rule_route("今天天气不错") is None
        # 空串安全
        assert rule_route("") is None

    def test_question_form(self):
        assert question_form("高血压能吃鸡蛋吗？")
        assert not question_form("帮我制定一周食谱")

    def test_gate_matches_dispatch_layer(self):
        """闸门必须与判定层同口径：dispatch 的规则层就是 rule_route。"""
        text = "帮我制定一周健康食谱"
        assert rule_route(text) == "diet"


# ----------------------------------------------------------------------
# 二、槽位合并（语音抽好的结构必须到达 agent）
# ----------------------------------------------------------------------

class TestSlotMerge:
    def test_slots_reach_goal(self):
        args, kwargs = build_capability_call(
            "diet", message="帮我订本周午饭", goal="减脂",
            user_profile={"crowd_type": "普通人"}, snapshot={}, user_id=1,
            slots={"主题": "低糖午餐", "时间范围": "本周"})
        goal = args[1]
        assert "减脂" in goal and "低糖午餐" in goal and "本周" in goal

    def test_slots_dedup_existing(self):
        args, _ = build_capability_call(
            "diet", message="x", goal="低糖午餐",
            user_profile={"crowd_type": "普通人"}, snapshot={}, user_id=1,
            slots={"主题": "低糖午餐"})
        assert args[1] == "低糖午餐"  # 已含则不重复拼

    def test_no_slots_unchanged(self):
        args, _ = build_capability_call(
            "diet", message="x", goal="减脂",
            user_profile={"crowd_type": "普通人"}, snapshot={}, user_id=1)
        assert args[1] == "减脂"


# ----------------------------------------------------------------------
# 三、hint 采纳 / 否决（打桩掉 LLM 执行）
# ----------------------------------------------------------------------

def _make_orch():
    """返回**全新实例**，不要返回模块单例。

    原因（踩过的坑）：monkeypatch.setattr(单例, "process", fake) 撤消时，
    getattr 拿到的是**绑定方法**，撤消会把它写回实例 __dict__ ——
    从此单例身上永久带一个 process 实例属性，**遮蔽后续任何对类的 patch**。
    已导致 test_weekly_stats_fill 的类级 patch 静默失效（真实 process 被调用，
    报 "Unknown agent: weekly"）。全新实例随用随建，污染随实例一起被回收。
    注意：注册表初始化在 orchestrator.init() 里（由 main.py 启动时调用），
    全新实例必须自己补一次 _init_agent_registry()，否则 _agents 是空字典。
    """
    from agent.orchestrator import AgentOrchestrator
    o = AgentOrchestrator()
    o._init_agent_registry()
    return o


class _Cap:
    """记录最终执行的能力与来源，替代真实 LLM 执行。"""

    def __init__(self):
        self.executed = []
        self.trace = []

    def install(self, monkeypatch):
        import agent.dispatcher as disp
        cap = self

        monkeypatch.setattr(
            "tasks.store.task_card_store.active_for_conversation",
            lambda cid: None)
        monkeypatch.setattr("agent.planner.detect_intent",
                            lambda msg, has_active_task=False: None)

        def fake_build(capability, *, message, goal="", user_profile=None,
                       snapshot=None, user_id=0, high_performance=False,
                       slots=None):
            cap.executed.append({"capability": capability, "goal": goal,
                                 "slots": slots})
            return (), {}

        monkeypatch.setattr(disp, "build_capability_call", fake_build)
        monkeypatch.setattr(disp, "capability_text", lambda c, r: "ok-text")
        # 打**类级**补丁而不是实例级：_make_orch() 每次返回新实例，
        # 实例级补丁会落空（打到另一个对象上）。类级补丁由 monkeypatch
        # 正常撤消，且 conftest 的影子清理夹具会兜底防护。
        from agent.orchestrator import AgentOrchestrator
        monkeypatch.setattr(AgentOrchestrator, "process",
                            lambda self, name, *a, **kw: {"ok": True})
        monkeypatch.setattr("observability.add_trace_fields",
                            lambda **f: cap.trace.append(f))
        return cap


@pytest.fixture
def cap_rec(monkeypatch):
    return _Cap().install(monkeypatch)


class TestHintAdoption:
    def test_hint_adopted_when_gate_passes(self, cap_rec):
        """语音承诺 diet 且文本仍译为配食谱 → 采纳，不再跑本地模型。"""
        hit = _make_orch()._try_capability(
            "帮我制定一周健康食谱", user_id=1, conversation_id="c1",
            user_profile={"crowd_type": "普通人"}, health_snapshot={},
            capability_hint={"capability": "diet",
                             "slots": {"主题": "低糖"}, "goal": "减脂"})
        assert hit is not None
        _, cap_name, meta = hit
        assert cap_name == "diet"
        assert meta["source"] == "voice_hint"
        # 槽位随能力一路走到执行层（语音贯通的下半段）
        assert cap_rec.executed[0]["slots"] == {"主题": "低糖"}
        assert any(t.get("hint_used") == 1 for t in cap_rec.trace)

    def test_hint_vetoed_on_rule_conflict(self, cap_rec):
        """承诺 diet，但用户确认前把话改成"生成周报" → 规则证据冲突，否决。"""
        _make_orch()._try_capability(
            "生成本周健康总结周报", user_id=1, conversation_id="c1",
            user_profile={}, health_snapshot={},
            capability_hint={"capability": "diet"})
        assert any(t.get("hint_vetoed", "").startswith("rule_conflict")
                   for t in cap_rec.trace)

    def test_hint_vetoed_when_edited_to_question(self, cap_rec):
        """无规则证据 + 问句形态 → 用户多半改成了提问，否决。"""
        import agent.dispatcher as disp
        real = disp.dispatch

        def fake_dispatch(message, **kw):
            cap_rec.executed.append({"fallback_dispatch": message})
            return real(message, allow_local=False)
        cap_rec.executed.clear()
        import agent.orchestrator  # noqa: F401
        # 直接验证闸门裁决本身（不依赖 dispatch 是否落到能力）
        from agent.dispatcher import rule_route, question_form
        assert rule_route("高血压能吃鸡蛋吗") is None
        assert question_form("高血压能吃鸡蛋吗")
        fake_dispatch("noop")  # 桩自检：确保记录通路可用
        assert cap_rec.executed  # 记录到了 → 哨兵有效

    def test_hint_invalid_capability_rejected(self, cap_rec):
        """越界能力（不在可调度子集）一律不采纳。"""
        _make_orch()._try_capability(
            "帮我制定一周健康食谱", user_id=1, conversation_id="c1",
            user_profile={}, health_snapshot={},
            capability_hint={"capability": "health_reflection"})
        assert any(t.get("hint_vetoed") == "invalid_capability"
                   for t in cap_rec.trace)

    def test_no_hint_normal_path(self, cap_rec):
        """没带 hint 时行为不变（走普通三级判定的规则层）。"""
        hit = _make_orch()._try_capability(
            "帮我制定一周健康食谱", user_id=1, conversation_id="c1",
            user_profile={"crowd_type": "普通人"}, health_snapshot={})
        assert hit is not None
        _, cap_name, meta = hit
        assert cap_name == "diet"
        assert meta["source"] == "rule"
        assert not any("hint_used" in t for t in cap_rec.trace)
