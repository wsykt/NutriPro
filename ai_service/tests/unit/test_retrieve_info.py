# -*- coding: utf-8 -*-
"""`orchestrator._build_retrieve_info` 的分数回退契约。

背景（2026-10-18 实测）：hybrid 检索命中的文档只有 ``score``（RRF 融合分），
没有 ``similarity``。原实现只读 ``similarity``，导致前端「依据」面板里每条
命中都显示「相似度 0.0000」—— 用户会以为检索坏了，其实是取错了字段。

契约：
- 三种分数键按 similarity → rerank_score → score 顺序取第一个可用的；
- ``score_kind`` 把分数的**量纲**带出去（相似度 / 精排分 / 融合分不可比）；
- 一个都没有时是 0.0 + "none"，不得抛异常。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.orchestrator import AgentOrchestrator  # noqa: E402


def _orch():
    # 不触发重依赖：直接用对象的方法（_build_retrieve_info 只用 self 做命名空间）
    return AgentOrchestrator.__new__(AgentOrchestrator)


def _hit(**kw):
    d = {"content": "每日食盐不超过 5g", "metadata": {"source": "膳食指南", "category": "高血压"}}
    d.update(kw)
    return d


def test_similarity_takes_priority():
    info = _orch()._build_retrieve_info([_hit(similarity=0.8123, score=0.03, rerank_score=2.5)])
    assert info[0]["similarity"] == 0.8123
    assert info[0]["score_kind"] == "similarity"


def test_falls_back_to_rerank_then_rrf():
    assert _orch()._build_retrieve_info([_hit(rerank_score=2.5, score=0.03)])[0]["score_kind"] == "rerank"
    assert _orch()._build_retrieve_info([_hit(score=0.03)])[0]["score_kind"] == "rrf"


def test_hybrid_hits_no_longer_show_zero():
    """回归：hybrid 路径只有 score，从前会被渲染成相似度 0。"""
    info = _orch()._build_retrieve_info([_hit(score=0.0625)])
    assert info[0]["similarity"] == 0.0625
    assert info[0]["similarity"] > 0


def test_no_score_key_is_none_not_crash():
    info = _orch()._build_retrieve_info([_hit()])
    assert info[0]["similarity"] == 0.0
    assert info[0]["score_kind"] == "none"


def test_empty_returns_none():
    assert _orch()._build_retrieve_info([]) is None
    assert _orch()._build_retrieve_info(None) is None
