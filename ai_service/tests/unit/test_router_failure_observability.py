# -*- coding: utf-8 -*-
"""主链路可观测化回归测试（2026-10-16）。

守住的行为契约：`orchestrator.process` 里 ModeRouter 路由失败时——
1. 仍回退旧流水线（行为不变，绝不能因可观测化改造而中断用户回答）；
2. 新增 `router_fails` 计数（/health 可见）；
3. 打出 warning 日志（此前是 `except Exception: pass` 完全静默）。

本测试零污染：不 init 编排器（不碰真实 mode_router/validator/DB），
用裸 AgentOrchestrator + 桩 route 直接驱动失败分支。
"""
import logging

import pytest


@pytest.fixture
def bare_orchestrator(monkeypatch):
    from agent.orchestrator import AgentOrchestrator
    import agent.orchestrator as om

    o = AgentOrchestrator()
    o._agents = {"diet": lambda *a, **kw: {"response": "legacy-ok"}}
    o._validator = None
    o._local_engine = None

    class _BoomRouter:
        def route(self, **kw):
            raise RuntimeError("router exploded")

    o._mode_router = _BoomRouter()

    # 旁路参数解包 / 三组件校验 / 缓存，聚焦"路由失败→回退"本身
    monkeypatch.setattr(o, "_extract_router_kwargs", lambda *a, **kw: {})
    monkeypatch.setattr(o, "_validate_and_guard", lambda *a, **kw: a[2])
    monkeypatch.setattr(om, "get_cached_agent_result", lambda *a, **kw: None)
    monkeypatch.setattr(om, "cache_agent_result", lambda *a, **kw: None)
    return o


def test_router_failure_falls_back_and_preserves_answer(bare_orchestrator):
    """路由失败必须仍然返回旧流水线的结果（可观测化不得破坏降级）。"""
    r = bare_orchestrator.process("diet", "减脂")
    assert r == {"response": "legacy-ok"}


def test_router_failure_increments_counter(bare_orchestrator):
    bare_orchestrator.process("diet", "减脂")
    assert bare_orchestrator._stats["diet"]["router_fails"] == 1
    # /health 的 stats 输出必须带上该计数
    assert bare_orchestrator.get_stats()["diet"]["router_fails"] == 1


def test_router_failure_emits_warning_log(bare_orchestrator, caplog):
    with caplog.at_level(logging.WARNING, logger="agent.orchestrator"):
        bare_orchestrator.process("diet", "减脂")
    assert any("ModeRouter 路由失败" in rec.message for rec in caplog.records), \
        "静默回退必须补 warning 日志"


def test_router_error_is_writable_trace_field():
    """router_error 已登记进 trace 白名单（否则写入会静默丢键）。"""
    from observability import trace as trace_mod
    assert "router_error" in trace_mod._FIELDS
    assert "router_error" in trace_mod._COLUMN_TYPES
