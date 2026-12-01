# -*- coding: utf-8 -*-
"""适配器行为测试：走真实检索/策略/清单代码，只桩掉模型推理与联网。

桩边界（详见同目录 README）
--------------------------
1. ``vector.retriever.retriever``：向量库/BM25 句柄（外部基础设施）。桩里返回
   固定命中，路由、合并、排序、用途门禁、来源分级全部走真实代码。
2. ``vector.reranker``：交叉编码精排模型（外部模型推理）。桩为"原样返回"。
3. ``pipeline_v32.search_literature_online``：唯一联网抓取边界。
4. ``KnowledgeReviewCatalog`` 指向空目录：构造"原件清单缺失"的真实降级分支。

没有桩掉任何被测实现：``retrieve_knowledge`` / ``filter_hits`` / ``resolve_record``
/ ``scan_article_impact`` / ``load_dataset`` / ``evaluate`` 都是仓库里的真实函数。
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

AI_SERVICE = Path(__file__).resolve().parents[4]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.roles.retrieval.adapters import consult, knowledge, research  # noqa: E402


def _hit(doc_id: str, content: str, **meta) -> dict:
    return {"id": doc_id, "content": content, "metadata": meta, "score": 0.9}


HITS = [
    _hit("g1", "成人每天应摄入蔬菜 300-500 克。",
         source="中国居民膳食指南（2022）", provenance="official_primary",
         review_status="approved", verification_status="verified",
         target_crowd="成人", locator="p.12", version="2022"),
    _hit("g2", "老年人蛋白质摄入建议每公斤体重 1.0-1.2 克。",
         source="中国居民膳食指南（2022）", provenance="official_primary",
         review_status="pending_review", verification_status="verified",
         target_crowd="老年人"),
    _hit("g3", "某社区讲座资料提到多吃粗粮有益。",
         source="社区讲座记录", provenance="secondary_transcription",
         review_status="approved", verification_status="verified"),
]


class FakeRetriever:
    """向量库/BM25 句柄桩：只负责把命中递出来。

    与真实 retriever 的元数据契约保持一致：真实实现会把 ``_document_id``
    注入每条命中的 metadata（vector/retriever.py:135、243），策略门禁的拦截
    记录也依赖这个字段，所以桩里同样注入，否则拦截条目会丢失可追溯 ID。
    """

    def __init__(self, hits):
        self.hits = hits

    def count(self) -> int:
        return len(self.hits)

    def _materialize(self):
        results = []
        for item in self.hits:
            clone = dict(item)
            meta = dict(clone.get("metadata") or {})
            meta.setdefault("_document_id", clone.get("id"))
            clone["metadata"] = meta
            results.append(clone)
        return results

    def hybrid_retrieve(self, query, **kwargs):
        return self._materialize()

    def search(self, query, **kwargs):
        return self._materialize()


class FakeReranker:
    def rerank(self, query, pool, top_k=10):
        return list(pool)[:top_k]


@pytest.fixture
def stub_external(monkeypatch):
    """只替换外部边界，保留全部真实实现。"""
    import services.knowledge_router as router
    import services.retrieval_service as retrieval_service

    fake = FakeRetriever(HITS)
    monkeypatch.setattr(router, "retriever", fake, raising=True)
    monkeypatch.setattr(retrieval_service, "retriever", fake, raising=True)

    reranker_module = types.ModuleType("vector.reranker")
    reranker_module.reranker = FakeReranker()
    monkeypatch.setitem(sys.modules, "vector.reranker", reranker_module)
    return fake


# ---------------------------------------------------------------- consult

def test_consult_returns_grounded_bundle(stub_external):
    envelope = consult.run({
        "question": "成人每天吃多少蔬菜", "usage": "assist_explanation",
        "population": "成人", "top_k": 5, "snapshot": {"age": 30},
    })
    assert envelope["role_id"] == "consult"
    assert envelope["usage"] == {"tokens": 0, "calls": 0}
    output = envelope["output"]

    assert output["answer_generated_by_model"] is False
    assert output["answer_mode"] == "grounded_extract"
    assert output["answer"], "有命中时 answer 应是原文摘录拼接"
    assert output["scope"]["snapshot_source"] == "server_injected"
    assert output["scope"]["write_actions"] is False
    assert output["safety"]["non_diagnostic_notice"] is True

    # 用途门禁的不变量：留下来的卡都必须允许该用途
    assert output["evidence_cards"], "应至少留下一张可用卡"
    for card in output["evidence_cards"]:
        assert "assist_explanation" in card["approved_usages"], card
    # 待审记录必须被拦截并给出原因
    excluded = {item["id"] for item in output["excluded_sources"]}
    assert "g2" in excluded
    assert output["retrieval_report"]["gate"]["usage"] == "assist_explanation"
    assert output["execution_notice"]["status"]


def test_consult_without_hits_reports_gap_not_fake_answer(monkeypatch):
    import services.knowledge_router as router
    import services.retrieval_service as retrieval_service

    empty = FakeRetriever([])
    monkeypatch.setattr(router, "retriever", empty, raising=True)
    monkeypatch.setattr(retrieval_service, "retriever", empty, raising=True)

    envelope = consult.run({"question": "不存在的问题", "top_k": 3})
    output = envelope["output"]
    assert output["answer"] == ""
    assert output["evidence_cards"] == []
    assert output["clarification_questions"], "无命中时应提出澄清问题"
    assert any("没有通过" in item for item in output["limitations"])
    assert output["execution_notice"]["status"] in (
        "empty_corpus", "no_matches", "not_routed", "failed", "unavailable")


def test_consult_rejects_unknown_usage(stub_external):
    with pytest.raises(ValueError):
        consult.run({"question": "任意问题", "usage": "make_it_up"})


# ---------------------------------------------------------------- research

def test_research_builds_cards_conflicts_and_gaps(stub_external):
    envelope = research.run({
        "question": "成人蔬菜摄入建议", "population": "成人", "top_k": 5,
    })
    assert envelope["role_id"] == "research"
    assert envelope["usage"]["calls"] == 0
    output = envelope["output"]

    assert output["evidence_cards"], "研究岗必须产出证据卡"
    first = output["evidence_cards"][0]
    for key in ("card_id", "source_ref", "locator", "version", "excerpt",
                "supports", "applies_to", "cannot_conclude", "unverified",
                "tier", "approved_usages"):
        assert key in first, key

    # 缺定位/版本时必须如实记录，不许补
    g3 = next(card for card in output["evidence_cards"] if card["record_id"] == "g3")
    assert "locator_missing" in g3["unverified"]
    assert "version_missing" in g3["unverified"]

    assert output["conflicts"]["method"] in ("local", "skipped", "error")
    assert output["literature"]["enabled"] is False, "未显式允许时不得联网"
    assert output["writes"] is False and output["approvals"] is False
    assert output["counts"]["evidence_cards"] == len(output["evidence_cards"])
    assert output["independence"]["status"] == "unknown"


def test_research_literature_branch_uses_allowlisted_function(stub_external, monkeypatch):
    import pipeline_v32

    calls = []

    def fake_search(keyword, max_results=3, exclude_ids=None, diagnostics=None):
        calls.append({"keyword": keyword, "max_results": max_results})
        return ([{"pmid": "12345678", "title": f"{keyword} 相关文献"}], "stub_pubmed")

    monkeypatch.setattr(pipeline_v32, "search_literature_online", fake_search)
    envelope = research.run({
        "question": "成人蔬菜摄入", "allow_literature": True,
        "keywords": ["vegetable intake adults"], "max_results_per_keyword": 2,
    })
    output = envelope["output"]
    assert calls == [{"keyword": "vegetable intake adults", "max_results": 2}]
    assert output["literature"]["enabled"] is True
    assert output["literature"]["rows"][0]["pmid"] == "12345678"
    assert output["literature"]["sources"] == ["stub_pubmed"]


# ---------------------------------------------------------------- knowledge

def test_knowledge_reads_real_review_catalog():
    envelope = knowledge.run({"page": 0, "size": 3})
    assert envelope["role_id"] == "knowledge"
    output = envelope["output"]

    package = output["candidate_package"]
    assert package["total"] > 0, "仓库里应有审阅批次记录"
    assert len(package["records"]) <= 3
    assert output["scope"]["read_only"] is True
    assert output["scope"]["approvals"] is False
    assert output["approval_requirements"]["performed_by_agent"] is False
    assert output["shadow_eval"]["status"] == "not_run"
    assert output["release_diff"]["computed"] is False
    # 缺 live 索引核对时必须自报缺口
    assert any(gap["kind"] == "live_index_not_checked" for gap in output["gaps"])


def test_knowledge_degrades_when_catalog_missing(tmp_path, monkeypatch):
    from services.knowledge_review_catalog import KnowledgeReviewCatalog

    class EmptyCatalog(KnowledgeReviewCatalog):
        def __init__(self, *args, **kwargs):
            super().__init__(directory=tmp_path / "no-batches")

    monkeypatch.setattr("services.knowledge_review_catalog.KnowledgeReviewCatalog",
                        EmptyCatalog)
    envelope = knowledge.run({})
    output = envelope["output"]
    assert output["candidate_package"]["records"] == []
    assert output["quality_findings"][0]["finding"] == "inventory_unavailable"
    assert output["approval_requirements"]["available"] is False
    assert envelope["notes"], "降级要写进 notes"


def test_knowledge_shadow_eval_runs_only_with_results(tmp_path):
    dataset = {
        "dataset": "unit-test", "version": "v3",
        "structure": {"evidence_total": 1, "evidence_usable": 1,
                      "refuse": 0, "hit_at_5_denominator": 1},
        "items": [{
            "id": "q1", "type": "evidence", "category": "diet",
            "query": "成人蔬菜摄入", "relevant_ids": ["g1"],
            "acceptable_ids": ["g1"], "risk_level": "normal",
        }],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")

    not_run = knowledge.run({"dataset_path": str(path)})["output"]["shadow_eval"]
    assert not_run["status"] == "not_run"

    evaluated = knowledge.run({
        "dataset_path": str(path),
        "results": {"q1": {"case_id": "q1", "retrieved_ids": ["g1"]}},
        "source_coverage": 1.0,
    })["output"]["shadow_eval"]
    assert evaluated["status"] == "evaluated"
    assert evaluated["dataset"]["items"] == 1
    assert "passed" in evaluated["gate"]
