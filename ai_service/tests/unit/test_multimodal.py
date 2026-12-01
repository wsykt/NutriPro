# -*- coding: utf-8 -*-
"""P3-P3 多模态测试：视觉（llm.vision / chat.py 视觉分支）+ 语音意图端点。

外部依赖（OpenAI 客户端 / Ollama）全部 mock —— 这组测试验证
"结构正确 + 失败可降级"；真实的图片识别与本地意图分析由真机 E2E 覆盖。
"""

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from llm.router import LLMRouter  # noqa: E402


def _router_with_mock_client(content="识别结果", usage=None):
    """构造只挂 mock OpenAI client 的 LLMRouter（不触发真实初始化/真实库）。"""
    r = LLMRouter.__new__(LLMRouter)
    r._client = MagicMock()
    r._mode = "cloud"
    tracker = MagicMock()
    tracker.is_over_limit = False
    r._token_tracker = tracker
    resp = MagicMock()
    resp.choices[0].message.content = content
    resp.usage = usage
    r._client.chat.completions.create.return_value = resp
    return r


# ============================================================
# 1. llm.vision：多模态请求构造与记账
# ============================================================

class TestVision:

    def test_builds_multimodal_parts_and_records_tokens(self):
        usage = SimpleNamespace(total_tokens=150, prompt_tokens=120,
                                completion_tokens=30, prompt_tokens_details=None)
        r = _router_with_mock_client("一碗燕麦粥配蓝莓", usage=usage)
        out = r.vision(["data:image/jpeg;base64,AAAA"], "描述这张图")
        assert out == "一碗燕麦粥配蓝莓"
        kwargs = r._client.chat.completions.create.call_args.kwargs
        parts = kwargs["messages"][0]["content"]
        assert parts[0] == {"type": "text", "text": "描述这张图"}
        assert parts[1] == {"type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,AAAA"}}
        r._token_tracker.record.assert_called_once()  # 视觉调用必须进 token 账本

    def test_model_comes_from_settings(self):
        from config.settings import settings
        r = _router_with_mock_client()
        r.vision(["data:image/png;base64,BB"], "x")
        kwargs = r._client.chat.completions.create.call_args.kwargs
        assert kwargs["model"] == settings.DEEPSEEK_VISION_MODEL

    def test_empty_images_short_circuits(self):
        r = _router_with_mock_client()
        assert r.vision([], "x") == ""
        r._client.chat.completions.create.assert_not_called()

    def test_caps_images_at_four(self):
        """单请求最多 4 张图 —— 防一次请求烧爆预算（Java 层同上限兜底）。"""
        r = _router_with_mock_client()
        r.vision([f"data:image/jpeg;base64,{i}" for i in range(6)], "x")
        parts = r._client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        assert len(parts) == 5  # 1 段文字 + 4 张图

    def test_all_blank_urls_returns_empty(self):
        r = _router_with_mock_client()
        assert r.vision(["", "   "], "x") == ""
        r._client.chat.completions.create.assert_not_called()

    def test_failure_raises_for_caller_degrade(self):
        """失败向上抛（由 chat.py 降级为纯文本）—— 这里只验证不吞异常。"""
        r = _router_with_mock_client()
        r._client.chat.completions.create.side_effect = RuntimeError("api down")
        with pytest.raises(Exception):
            r.vision(["data:image/jpeg;base64,A"], "x", max_retries=0)

    def test_token_limit_blocks(self):
        r = _router_with_mock_client()
        r._token_tracker.is_over_limit = True
        with pytest.raises(Exception):
            r.vision(["data:image/jpeg;base64,A"], "x")


# ============================================================
# 2. chat.py 视觉分支：合并 / 降级
# ============================================================

class TestChatVisionBranch:

    def test_merges_description_before_question(self, monkeypatch):
        from routers import chat as chat_router
        monkeypatch.setattr(chat_router.llm, "vision",
                            lambda images, prompt: "一碗燕麦粥配蓝莓")
        merged, meta = asyncio.run(
            chat_router._augment_with_vision("这顿热量高吗", ["data:img"]))
        assert "一碗燕麦粥配蓝莓" in merged
        assert "这顿热量高吗" in merged
        assert merged.index("一碗燕麦粥配蓝莓") < merged.index("这顿热量高吗")
        assert meta["used"] is True

    def test_failure_degrades_to_text_only(self, monkeypatch):
        from routers import chat as chat_router

        def boom(images, prompt):
            raise RuntimeError("vision api down")

        monkeypatch.setattr(chat_router.llm, "vision", boom)
        merged, meta = asyncio.run(
            chat_router._augment_with_vision("问题", ["data:img"]))
        assert merged == "问题", "识别失败必须退回原文，不做任何改写"
        assert meta["used"] is False

    def test_no_images_no_meta(self):
        from routers import chat as chat_router
        merged, meta = asyncio.run(chat_router._augment_with_vision("问题", []))
        assert merged == "问题" and meta is None


# ============================================================
# 3. 语音意图端点（本地 Ollama，全 mock）
# ============================================================

class TestVoiceIntent:

    def _client(self, monkeypatch, chat_impl):
        from routers import voice
        fake = MagicMock()
        fake.chat.side_effect = chat_impl
        fake.safe_parse_json.side_effect = lambda t: json.loads(t) if t else {}
        monkeypatch.setattr(voice, "llm", fake)
        app = FastAPI()
        app.include_router(voice.router)
        return TestClient(app)

    def test_happy_path(self, monkeypatch):
        payload = {"intent": "订计划", "slots": {"时间范围": "本周"},
                   "normalized_query": "帮我安排本周午餐"}
        client = self._client(monkeypatch, lambda *a, **k: json.dumps(payload, ensure_ascii=False))
        r = client.post("/api/v1/voice/intent", json={"transcript": "帮我订一下这周午饭"})
        data = r.json()["data"]
        assert data["intent"] == "订计划"
        assert data["normalized_query"] == "帮我安排本周午餐"
        assert data["local"] is True

    def test_invalid_intent_coerced_to_other(self, monkeypatch):
        payload = {"intent": "胡写的", "normalized_query": "晚饭吃什么好"}
        client = self._client(monkeypatch, lambda *a, **k: json.dumps(payload, ensure_ascii=False))
        r = client.post("/api/v1/voice/intent", json={"transcript": "晚饭吃啥"})
        assert r.json()["data"]["intent"] == "其他"

    def test_missing_transcript_400(self, monkeypatch):
        client = self._client(monkeypatch, lambda *a, **k: "{}")
        assert client.post("/api/v1/voice/intent", json={}).status_code == 400

    def test_local_failure_degrades_to_transcript(self, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("ollama down")

        client = self._client(monkeypatch, boom)
        r = client.post("/api/v1/voice/intent", json={"transcript": "你好呀"})
        data = r.json()["data"]
        assert data["local"] is False
        assert data["normalized_query"] == "你好呀", "降级必须原样透传，不编造意图"

    def test_unparsable_output_degrades(self, monkeypatch):
        client = self._client(monkeypatch, lambda *a, **k: "嗯…我想想，这个我还真不确定")
        r = client.post("/api/v1/voice/intent", json={"transcript": "苹果热量"})
        data = r.json()["data"]
        assert data["local"] is False
        assert data["normalized_query"] == "苹果热量"

    def test_missing_normalized_query_degrades(self, monkeypatch):
        """JSON 合法但缺关键字段 → 透传原文（拿残缺结果去提问更糟）。"""
        client = self._client(monkeypatch, lambda *a, **k: '{"intent": "咨询"}')
        r = client.post("/api/v1/voice/intent", json={"transcript": "燕麦怎么吃"})
        data = r.json()["data"]
        assert data["local"] is False
        assert data["normalized_query"] == "燕麦怎么吃"
