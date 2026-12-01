"""检索阶段 deadline 的生效边界（docs/210 第 9 节）。

STAGE_DEADLINE_RETRIEVAL 只能拦住"是否继续发起下一个检索源"：
底层 Chroma/embedding/rerank 是同步调用，没有可中断参数。
本测试证明预算耗尽时不会再调用检索器（而不是假装配了一个硬超时）。
"""

import services.knowledge_router as kr


def test_expired_retrieval_budget_skips_remaining_sources(monkeypatch):
    called = []

    class FakeRetriever:
        def hybrid_retrieve(self, *args, **kwargs):
            called.append("hybrid")
            return []

        def search(self, *args, **kwargs):
            called.append("search")
            return []

    monkeypatch.setattr(kr, "retriever", FakeRetriever())
    monkeypatch.setattr(kr, "deadline_expired", lambda: True)

    hits = kr.KnowledgeRouter().parallel_retrieve("高血压能吃咸菜吗", top_k=5)

    assert hits == []
    assert called == [], "预算已耗尽时不应再发起检索调用"
