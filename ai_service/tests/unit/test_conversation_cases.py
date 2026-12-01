# -*- coding: utf-8 -*-
"""多轮对话测试用例（dispatch / planner / memory 跨轮回归）。

数据在 ``eval/datasets/conversation_cases.jsonl``（5 个场景：订→改→取消、
忌口陈述+后续提问、含糊→澄清、运动订→改、闲聊+周报+无任务不改单）。

门禁钉死三件事：
1. 每一轮用户的**能力路由**正确（capability），不管前面聊了什么；
2. **任务意图状态机**正确：有活跃任务时"周二换X"=modify、"算了"=cancel，
   且无活跃任务时这些句子**绝不误判** modify/cancel（返回 None）；
3. **记忆抽取**在陈述句命中、在问句不误记（如"那香菜还能吃吗"不再写 constraint）。

active_state 由测试按轮推进：create→置 True，cancel→置 False，其余不变。
"""

import json
import os

import pytest

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATASET = os.path.join(SERVICE_ROOT, "eval", "datasets", "conversation_cases.jsonl")


def _load():
    out = []
    with open(DATASET, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("//"):
                out.append(json.loads(line))
    return out


SCENARIOS = _load()


def _cap_of(text):
    from agent.dispatcher import dispatch
    d = dispatch(text, allow_local=False)
    return d.capability if d.mode == "capability" else "qa"


class TestMultiTurnScenarios:
    @pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["scenario"][:14])
    def test_scenario(self, scenario):
        from agent.planner import detect_intent
        from memory.extractor import extract

        active = False  # 跨轮累积的"是否有活跃任务"
        for turn in scenario["turns"]:
            if turn["role"] != "user":
                continue
            text = turn["text"]

            # 1) 能力路由
            if "expect_capability" in turn:
                assert _cap_of(text) == turn["expect_capability"], (
                    f"[{scenario['scenario']}] 轮 {text!r} 能力期望 "
                    f"{turn['expect_capability']} 实际 {_cap_of(text)}")

            # 2) 任务意图状态机（用当前 active 判定）
            if "expect_intent" in turn:
                det = detect_intent(text, has_active_task=active)
                exp = turn["expect_intent"]
                if exp is None:
                    assert det is None, (
                        f"[{scenario['scenario']}] {text!r} 不应被判意图，实际 {det}")
                else:
                    assert det is not None and det.get("action") == exp, (
                        f"[{scenario['scenario']}] {text!r} 期望意图 {exp} 实际 {det}")

            # 3) 记忆抽取
            if "expect_memory_kinds" in turn:
                kinds = {i["kind"] for i in extract(text)}
                assert kinds == set(turn["expect_memory_kinds"]), (
                    f"[{scenario['scenario']}] {text!r} 记忆期望 "
                    f"{set(turn['expect_memory_kinds'])} 实际 {kinds}")

            # 推进 active 状态
            det = detect_intent(text, has_active_task=active)
            if det:
                if det["action"] == "create":
                    active = True
                elif det["action"] == "cancel":
                    active = False


class TestModifyCancelRequiresActiveTask:
    """负例：没有活跃任务时，改/取类句子不得误判（避免把闲聊当改单）。"""

    @pytest.mark.parametrize("text", [
        "周二换成蒸鱼", "周三改成瑜伽", "周五大虾",
        "算了不用了", "取消吧", "不做了",
    ])
    def test_no_active_task_no_modify_cancel(self, text):
        from agent.planner import detect_intent
        assert detect_intent(text, has_active_task=False) is None

    def test_modify_needs_day_and_change_verb(self):
        from agent.planner import detect_intent
        # 有活跃任务 + 周几 + 变更动词 → modify
        det = detect_intent("周二换成蒸鱼", has_active_task=True)
        assert det is not None and det["action"] == "modify"
        assert det["day"] == "周二"
        assert "蒸鱼" in det["new_content"]

    def test_cancel_with_active_task(self):
        from agent.planner import detect_intent
        assert detect_intent("算了不用了", has_active_task=True)["action"] == "cancel"
