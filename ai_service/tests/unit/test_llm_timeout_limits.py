"""LLM 超时配置真正生效（docs/210 第 9 节）。

改造前 LLM_CONNECT_TIMEOUT / LLM_READ_TIMEOUT / LLM_TOTAL_BUDGET 只定义、
无人读取；OpenAI SDK 收到单个数字 timeout 会把连接阶段也抬到同一值。
改造后：
- 连接超时取 LLM_CONNECT_TIMEOUT；
- 读取超时取 min(请求预算, LLM_READ_TIMEOUT)；
- LLM_TOTAL_BUDGET 给整次调用（含重试）设墙钟硬截止。
"""

import time

import pytest

from config.settings import settings
from llm.router import LLMTimeoutError, llm


def test_connect_and_read_timeout_are_split(monkeypatch):
    monkeypatch.setattr(settings, "LLM_CONNECT_TIMEOUT", 7.0)
    monkeypatch.setattr(settings, "LLM_READ_TIMEOUT", 120.0)

    timeout = llm._request_timeout(30.0)

    assert timeout.connect == 7.0
    assert timeout.read == 30.0


def test_read_timeout_is_capped_by_setting(monkeypatch):
    monkeypatch.setattr(settings, "LLM_CONNECT_TIMEOUT", 7.0)
    monkeypatch.setattr(settings, "LLM_READ_TIMEOUT", 20.0)

    timeout = llm._request_timeout(120.0)

    assert timeout.read == 20.0
    assert timeout.connect == 7.0


def test_total_budget_exhaustion_stops_before_calling_model(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TOTAL_BUDGET", 30.0)
    # 模拟"调用开始时预算已经用完"
    monkeypatch.setattr(llm, "_budget_deadline", lambda: time.monotonic() - 1.0)

    with pytest.raises(LLMTimeoutError) as exc:
        llm.chat([{"role": "user", "content": "你好"}], mode="cloud")

    assert "总预算" in str(exc.value)


def test_legacy_stream_budget_exhaustion_is_visible(monkeypatch):
    """流式预算耗尽必须给出可见的中止标记，不能静默返回半截回答。"""
    monkeypatch.setattr(settings, "LLM_TOTAL_BUDGET", 30.0)
    monkeypatch.setattr(settings, "RESPONSES_API_ENABLED", False)
    monkeypatch.setattr(llm, "_budget_deadline", lambda: time.monotonic() - 1.0)

    chunks = list(llm.chat_stream([{"role": "user", "content": "你好"}]))

    assert any("预算" in chunk and "中止" in chunk for chunk in chunks), chunks


def test_responses_stream_budget_exhaustion_is_visible(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TOTAL_BUDGET", 30.0)
    monkeypatch.setattr(settings, "RESPONSES_API_ENABLED", True)
    monkeypatch.setattr(llm, "_budget_deadline", lambda: time.monotonic() - 1.0)

    chunks = list(llm.chat_stream([{"role": "user", "content": "你好"}]))

    assert any("预算" in chunk and "中止" in chunk for chunk in chunks), chunks
