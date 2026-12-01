# -*- coding: utf-8 -*-
"""knowledge_router 专测（B8：今天修过 bug 的模块必须有回归锁定）。

核心锁定 2026-10-14 修复的**合并排序静默失效**：hybrid（RRF）结果只有
``score`` 没有 ``similarity``，旧排序 ``-x.get("similarity", 0)`` 全部按 0
排 → 候选池按集合遍历顺序截断、排在后面的库整体被砍（"营养标签怎么看"
的新条目因此召不回）。修复后 ``_rank_key`` 优先 similarity、兜底 score。

观测点选 top_k=1：候选池=2 条，旧实现会把高分条挤出池外（可观测），
新实现按 score 正确入选。
"""

import os
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from services.knowledge_router import KnowledgeRouter  # noqa: E402


def _hit(cid, content, similarity=None, score=None):
    h = {"id": cid, "content": content}
    if similarity is not None:
        h["similarity"] = similarity
    if score is not None:
        h["score"] = score
    return h


def _patch_router(monkeypatch, router, fake_hybrid):
    """三处打桩：route（控集合）/ retriever（控命中）/ reranker（恒等）。"""
    route_info = {"intent": "qa", "crowd": "", "doc_level": "paragraph",
                  "collections": ["kb_food", "kb_guide"],
                  "top_k": {"kb_food": 4, "kb_guide": 4}}
    monkeypatch.setattr(router, "route", lambda q, agent=None: dict(route_info))
    monkeypatch.setattr("services.knowledge_router.retriever",
                        type("R", (), {"hybrid_retrieve": staticmethod(fake_hybrid)})())
    monkeypatch.setattr("vector.reranker.reranker",
                        type("RR", (), {"rerank": staticmethod(
                            lambda q, pool, k: pool)})())


class TestMergeRanking:
    """跨库合并排序：similarity 优先、score 兜底（防静默失效复发）。"""

    def test_score_only_results_still_rank(self, monkeypatch):
        """hybrid 结果只有 score（无 similarity）→ 必须按 score 截断。

        旧实现全按 0 排 → kb_guide 的高分条被挤出候选池（静默失效）。
        """
        router = KnowledgeRouter.__new__(KnowledgeRouter)

        def fake_hybrid(query, top_k=4, target_crowd=None,
                        collections=None, doc_level=None, use_rerank=False):
            col = (collections or ["x"])[0]
            if col == "kb_food":
                return [_hit("f1", "食物A", score=0.10),
                        _hit("f2", "食物B", score=0.30)]
            return [_hit("g1", "指南A", score=0.90)]

        _patch_router(monkeypatch, router, fake_hybrid)
        res = router.parallel_retrieve("测试", top_k=1, agent="qa")
        assert res and res[0]["id"] == "g1", \
            "score 兜底排序失效：高分条被集合顺序挤出池（旧 bug 复发）"

    def test_similarity_preferred_over_score(self, monkeypatch):
        """两种字段并存时 similarity 优先（量纲不同不可混排）。"""
        router = KnowledgeRouter.__new__(KnowledgeRouter)

        def fake_hybrid(query, top_k=4, target_crowd=None,
                        collections=None, doc_level=None, use_rerank=False):
            col = (collections or ["x"])[0]
            if col == "kb_food":
                return [_hit("f1", "食物", similarity=0.20, score=99.0)]
            return [_hit("g1", "指南", similarity=0.80, score=1.0)]

        _patch_router(monkeypatch, router, fake_hybrid)
        res = router.parallel_retrieve("测试", top_k=1, agent="qa")
        assert res[0]["id"] == "g1"

    def test_empty_results_safe(self, monkeypatch):
        router = KnowledgeRouter.__new__(KnowledgeRouter)
        _patch_router(monkeypatch, router,
                      lambda **kw: [])
        assert router.parallel_retrieve("测试", top_k=3, agent="qa") == []

    def test_retriever_failure_degrades(self, monkeypatch):
        """单库检索异常 → 该库跳过、其余库照常（不静默丢全部）。"""
        router = KnowledgeRouter.__new__(KnowledgeRouter)

        def fake_hybrid(query, top_k=4, target_crowd=None,
                        collections=None, doc_level=None, use_rerank=False):
            col = (collections or ["x"])[0]
            if col == "kb_food":
                raise RuntimeError("collection unavailable")
            return [_hit("g1", "指南A", score=0.90)]

        _patch_router(monkeypatch, router, fake_hybrid)
        res = router.parallel_retrieve("测试", top_k=2, agent="qa")
        assert [h["id"] for h in res] == ["g1"]
