# -*- coding: utf-8 -*-
"""语音口语测试用例（倒叙 / 含糊不清 / 省略 / 口误）回归。

数据在 ``eval/datasets/voice_cases.jsonl``（28 条真实口语转写 + 期望能力 + 期望归一化）。
本文件把"乱口语"这条链路钉死：

- ``T1`` 归一化→路由门禁：模型给出的干净 ``expect_normalized`` 必须能确定性路由到
  ``expect_capability``（对应生产链路"归一化后再判能力"）。
- ``T2`` 解析契约：桩掉本地模型，喂入"乱口语 transcript + 模型应返回的干净 JSON"，
  断言 ``voice_intent`` **不破坏**模型给的 ``normalized_query`` / ``capability``
  （核心：哪怕原话再乱，系统也不能把干净归一化覆写成乱文本）。
- ``T3`` 降级保原文：本地模型不可用 → 必须 ``capability=none`` 且
  ``normalized_query`` 原样保留 transcript（用户对着麦克风不能白等）。
"""

import asyncio
import json
import os

import pytest

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATASET = os.path.join(SERVICE_ROOT, "eval", "datasets", "voice_cases.jsonl")


def _load_cases():
    out = []
    with open(DATASET, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("//"):
                out.append(json.loads(line))
    return out


CASES = _load_cases()


def _run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------
# T1：归一化 → 路由门禁（确定性，不调模型）
# ----------------------------------------------------------------------
class TestNormalizedRouting:
    @pytest.mark.parametrize("case", CASES, ids=lambda c: c["transcript"][:12])
    def test_normalized_routes(self, case):
        from agent.dispatcher import dispatch
        d = dispatch(case["expect_normalized"], allow_local=False)
        actual = d.capability if d.mode == "capability" else "qa"
        assert actual == case["expect_capability"], (
            f"归一化句 {case['expect_normalized']!r} 期望 {case['expect_capability']} "
            f"实际 {actual}（source={d.source}）")


# ----------------------------------------------------------------------
# T2：解析契约（桩掉本地模型）
# ----------------------------------------------------------------------
def _fake_chat_factory(payload_per_transcript: dict):
    """返回一个 fake llm.chat：按 transcript 返回预定 JSON 字符串。"""
    def fake(messages, *args, **kwargs):
        # messages[-1] 是用户 transcript
        transcript = messages[-1]["content"]
        payload = payload_per_transcript.get(transcript)
        if payload is None:
            # 默认：把 transcript 直接当归一化、能力 none（兜底）
            payload = {"capability": "none", "normalized_query": transcript,
                       "intent": "其他", "slots": {}}
        return json.dumps(payload, ensure_ascii=False)
    return fake


class TestParseContract:
    @pytest.fixture
    def patch_llm(self, monkeypatch):
        from llm.router import llm as llm_obj
        captured = {}
        orig = llm_obj.chat

        def installer(payload_map):
            def fake(messages, *a, **k):
                captured["messages"] = messages
                transcript = messages[-1]["content"]
                return json.dumps(payload_map.get(transcript, {
                    "capability": "none", "normalized_query": transcript,
                    "intent": "其他", "slots": {}}), ensure_ascii=False)
            monkeypatch.setattr(llm_obj, "chat", fake)
            return captured
        yield installer
        monkeypatch.setattr(llm_obj, "chat", orig)

    def test_messy_transcript_not_mangled(self, patch_llm):
        """倒叙/含糊的 transcript，模型给了干净归一化 → 系统必须原样保留。"""
        from routers.voice import voice_intent
        # 倒叙句：先提昨天火锅，落脚明天午饭计划
        messy = "哦对先说今天，昨天我其实涮了火锅，然后你帮我琢磨琢磨明天午饭咋吃"
        payload = {messy: {"capability": "diet",
                           "normalized_query": "帮我安排这周的午饭食谱",
                           "intent": "订计划", "slots": {"时间范围": "本周"}}}
        patch_llm(payload)
        resp = _run(voice_intent({"transcript": messy}))
        data = resp["data"]
        assert data["capability"] == "diet"
        # 关键：normalized_query 是模型给的干净句，绝不是乱 transcript
        assert data["normalized_query"] == "帮我安排这周的午饭食谱"
        assert data["local"] is True
        assert messy not in data["normalized_query"]

    def test_vague_delegated_query_preserved(self, patch_llm):
        """含糊+授权（你看着办）的 transcript → 模型归一化为减脂食谱。"""
        from routers.voice import voice_intent
        messy = "嗯我也不太清楚，就吃点清淡的你看着办给整点吃的计划"
        payload = {messy: {"capability": "diet",
                           "normalized_query": "给我推荐一份减脂食谱",
                           "intent": "订计划", "slots": {}}}
        patch_llm(payload)
        resp = _run(voice_intent({"transcript": messy}))
        assert resp["data"]["capability"] == "diet"
        assert resp["data"]["normalized_query"] == "给我推荐一份减脂食谱"

    def test_out_of_scope_capability_rejected(self, patch_llm):
        """模型若越界返回非调度能力（如 article）→ 必须被钳为 none。"""
        from routers.voice import voice_intent
        messy = "帮我写篇控糖科普"
        payload = {messy: {"capability": "article",
                           "normalized_query": "帮我写一篇关于控糖的科普文章",
                           "intent": "其他", "slots": {}}}
        patch_llm(payload)
        resp = _run(voice_intent({"transcript": messy}))
        # DISPATCHABLE 不含 article → 钳制
        assert resp["data"]["capability"] == "none"


# ----------------------------------------------------------------------
# T3：降级保原文（本地模型不可用）
# ----------------------------------------------------------------------
class TestDegradation:
    @pytest.fixture
    def patch_llm_down(self, monkeypatch):
        from llm.router import llm as llm_obj
        orig = llm_obj.chat

        def boom(*a, **k):
            raise RuntimeError("Ollama 冷加载超时")
        monkeypatch.setattr(llm_obj, "chat", boom)
        yield
        monkeypatch.setattr(llm_obj, "chat", orig)

    @pytest.mark.parametrize("transcript", [
        "帮我整个这周的午饭吃啥",
        "哦对先说今天，昨天我其实涮了火锅，然后你帮我琢磨琢磨明天午饭咋吃",
        "嗯我也不太清楚，就吃点清淡的你看着办给整点吃的计划",
    ])
    def test_fallback_preserves_transcript(self, patch_llm_down, transcript):
        from routers.voice import voice_intent
        resp = _run(voice_intent({"transcript": transcript}))
        data = resp["data"]
        # 降级：能力 none + 原文透传 + 非本地
        assert data["capability"] == "none"
        assert data["normalized_query"] == transcript
        assert data["local"] is False

    def test_missing_transcript_errors(self):
        from routers.voice import voice_intent
        resp = _run(voice_intent({}))
        assert resp.status_code == 400
