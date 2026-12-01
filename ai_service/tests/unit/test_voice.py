# -*- coding: utf-8 -*-
"""voice 语音意图降级透传专测（docs/06 §2 B8 尾巴之三）。

语音降级是"用户点了麦克风还能继续用"的最后防线，坏法是静默的：
- 本地不可用 / 非 JSON / 缺 normalized_query → 原样透传
  （capability=none、normalized_query=原文、local=false）；
- 能力越界 → capability=none（不硬猜），但 normalized 保留；
- 空 transcript → 400。

不依赖 torch：llm 用 FakeLLM 注入，run_in_thread 改为直接调用。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from routers import voice as voice_mod  # noqa: E402


class FakeLLM:
    def __init__(self, raw="", parsed=None, boom=False):
        self._raw, self._parsed, self._boom = raw, parsed, boom

    def chat(self, *a, **k):
        if self._boom:
            raise RuntimeError("ollama down")
        return self._raw

    def safe_parse_json(self, raw):
        return self._parsed


@pytest.fixture
def client(monkeypatch):
    async def _direct(fn, *a, **k):
        return fn(*a, **k)
    monkeypatch.setattr(voice_mod, "run_in_thread", _direct)
    app = FastAPI()
    app.include_router(voice_mod.router)
    return TestClient(app)


def _post(client, llm):
    """注入 llm 后发一次语音意图请求。"""
    client.app  # ensure app
    voice_mod.llm and None
    # monkeypatch 由调用方通过 monkeypatch 完成；这里直接替换模块属性
    old = voice_mod.llm
    voice_mod.llm = llm
    try:
        return client.post("/api/v1/voice/intent",
                           json={"transcript": "帮我订这周的午饭"})
    finally:
        voice_mod.llm = old


# ============================================================
# 1. 空 transcript → 400
# ============================================================

def test_empty_transcript_400(client):
    r = client.post("/api/v1/voice/intent", json={"transcript": ""})
    assert r.json()["code"] == 400


# ============================================================
# 2. 三条降级路径 → none + 原文透传
# ============================================================

def test_llm_exception_fallback(client):
    r = _post(client, FakeLLM(boom=True))
    data = r.json()["data"]
    assert data["capability"] == "none"
    assert data["normalized_query"] == "帮我订这周的午饭"
    assert data["local"] is False


def test_non_json_fallback(client):
    r = _post(client, FakeLLM(raw="我不是JSON", parsed={}))
    data = r.json()["data"]
    assert data["capability"] == "none"
    assert data["normalized_query"] == "帮我订这周的午饭"
    assert data["local"] is False


def test_missing_normalized_fallback(client):
    r = _post(client, FakeLLM(
        parsed={"capability": "diet", "intent": "订计划"}))
    data = r.json()["data"]
    assert data["capability"] == "none"
    assert data["normalized_query"] == "帮我订这周的午饭"


# ============================================================
# 3. 能力越界 → none，但保留 normalized
# ============================================================

def test_capability_out_of_range(client):
    r = _post(client, FakeLLM(raw="json", parsed={
        "capability": "delete_database",
        "intent": "订计划",
        "normalized_query": "安排本周午餐"}))
    data = r.json()["data"]
    assert data["capability"] == "none"
    assert data["normalized_query"] == "安排本周午餐"
    assert data["local"] is True


# ============================================================
# 4. 正常有效结果
# ============================================================

def test_valid_result(client):
    r = _post(client, FakeLLM(raw="json", parsed={
        "capability": "diet",
        "intent": "订计划",
        "slots": {"时间范围": "本周"},
        "normalized_query": "安排本周午餐"}))
    data = r.json()["data"]
    assert data["capability"] == "diet"
    assert data["normalized_query"] == "安排本周午餐"
    assert data["slots"] == {"时间范围": "本周"}
    assert data["local"] is True
