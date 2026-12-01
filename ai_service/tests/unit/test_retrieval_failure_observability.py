# -*- coding: utf-8 -*-
"""检索主链路「静默吞异常」修复的防回归测试（P0）。

背景
----
``AgentOrchestrator._get_knowledge_context`` 原实现的整段检索逻辑包在
``try: ... except Exception: pass`` 里。任何异常（向量库连接失败、模型加载失败、
ACL 越权）都会**无声地**退化成 ``return "", []``。

后果是线上无法区分两种完全不同的情况：

- 「库里确实没有相关资料」→ 正常，回答不带引用是对的；
- 「检索服务挂了」        → 故障，回答静默降级且无人知晓。

这两种情况的表现**完全一致**，排障只能靠猜。修复保留降级行为（检索是增益，
不该阻断主链路），但补 warning 日志 + trace 字段。

本组测试钉死两条契约：
1. 降级行为不变 —— 异常时仍然返回 ``("", [])``，主链路不被拖垮；
2. 异常必须可见 —— 打出 warning 日志（排障可查）。
"""

import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from agent.orchestrator import AgentOrchestrator  # noqa: E402


class _StubRetriever:
    """最小检索器桩：只提供 ``count()``，让方法走进检索分支。"""

    def __init__(self, count: int = 5):
        self._count = count

    def count(self) -> int:
        return self._count


@pytest.fixture()
def orch():
    o = AgentOrchestrator()
    o._retriever = _StubRetriever()
    return o


def test_empty_index_short_circuits(orch):
    """知识库为空时直接短路，不进入检索分支（零成本）。"""
    orch._retriever = _StubRetriever(count=0)
    assert orch._get_knowledge_context("吃什么好") == ("", [])


def test_no_retriever_short_circuits():
    """未注入检索器时安全返回空（依赖缺失不应抛异常）。"""
    o = AgentOrchestrator()
    o._retriever = None
    assert o._get_knowledge_context("吃什么好") == ("", [])


def test_retrieval_exception_degrades_to_empty(orch, monkeypatch):
    """检索抛异常时降级为空上下文 —— 主链路不被拖垮（行为与修复前一致）。"""
    import agent.retrieve_judge as rj

    def boom(query):
        raise RuntimeError("chroma 连接被拒绝")

    monkeypatch.setattr(rj.agent, "judge", boom)

    text, raw = orch._get_knowledge_context("早餐吃什么好？")
    assert text == ""
    assert raw == []


def test_retrieval_exception_logs_warning(orch, monkeypatch, caplog):
    """修复的核心：异常必须留下 warning 日志，否则故障永远不可见。"""
    import agent.retrieve_judge as rj

    def boom(query):
        raise RuntimeError("向量库不可用: database is locked")

    monkeypatch.setattr(rj.agent, "judge", boom)

    with caplog.at_level(logging.WARNING, logger="agent.orchestrator"):
        orch._get_knowledge_context("早餐吃什么好？")

    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings, "检索失败未留下任何 WARNING 日志，故障仍不可见"
    assert any("检索失败" in r.getMessage() for r in warnings)
    # 异常原因必须出现在日志里，否则只知道"失败了"却不知道为什么
    assert any("database is locked" in r.getMessage() for r in warnings)


def test_vector_error_type_is_visible(orch, monkeypatch, caplog):
    """不同异常类型都要可见（连接类、权限类、解析类）。"""
    import agent.retrieve_judge as rj

    for exc in (ConnectionError("connection refused"),
                PermissionError("ACL denied"),
                ValueError("bad payload")):
        monkeypatch.setattr(rj.agent, "judge", lambda q, e=exc: (_ for _ in ()).throw(e))
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agent.orchestrator"):
            text, raw = orch._get_knowledge_context("吃什么")
        assert text == "" and raw == []
        assert caplog.records, f"{type(exc).__name__} 未留下日志"
        assert type(exc).__name__ in caplog.records[-1].getMessage() or \
               str(exc) in caplog.records[-1].getMessage()
