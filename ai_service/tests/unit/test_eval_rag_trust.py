"""Deterministic checks for the RAG trust evaluator."""

import sys
from pathlib import Path

AI_SERVICE = Path(__file__).resolve().parents[2]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from scripts.eval_rag_trust import (  # noqa: E402
    check_citation,
    leakage_report,
    normalized,
    numbers_in,
    sha256_text,
)


def _row(collection="kb_guide", document_id="doc_1", text="成人蛋白质推荐65g。",
         metadata=None, locator=None, source_status="pending_review"):
    return {
        "collection_name": collection,
        "document_id": document_id,
        "chunk_id": sha256_text(normalized(text)),
        "original_document": text,
        "metadata_json": __import__("json").dumps(metadata or {}, ensure_ascii=False),
        "locator": locator,
        "source_status": source_status,
        "review_status": "pending_review",
        "source_id": sha256_text(collection + ":" + document_id),
    }


def _hit(text, collection="kb_guide", document_id="doc_1", locator=None,
         source_status="pending_review"):
    return {
        "collection": collection,
        "id": document_id,
        "text": text,
        "score": 1.0,
        "chunk_id": sha256_text(normalized(text)),
        "source_locator": locator,
        "source_status": source_status,
    }


def test_numbers_in_keeps_range_endpoints_positive():
    assert numbers_in("碳水化合物50%-65%") == {"50", "65"}
    assert numbers_in("蛋白质1.0-1.2g/kg") == {"1", "1.2"}
    assert numbers_in("钠<5g，油25-30g") == {"5", "25", "30"}


def test_population_accepts_span_or_explicit_metadata():
    case = {"required_population": "老年", "gold_span": "老年每日蛋白质1.0g"}
    assert check_citation(case, _hit("老年每日蛋白质1.0g"), None)["population_basis"] == "span"
    metadata_hit = _hit("每日蛋白质1.0g")
    metadata_row = _row(metadata={"target_crowd": "老年人"})
    assert check_citation(case, metadata_hit, metadata_row)["population_basis"] == "metadata"
    assert check_citation(case, metadata_hit, _row(metadata={"target_crowd": "普通人"}))[
        "checks"]["population_qualifier"] is False


def test_strict_requires_locator_but_partial_does_not():
    case = {
        "gold_span": "成人蛋白质推荐65g",
        "required_numbers": ["65"],
        "required_population": "成人",
    }
    text = "成人蛋白质推荐65g。"
    without_locator = check_citation(case, _hit(text), _row())
    assert without_locator["checks"]["span_verifiable"] is True
    assert without_locator["checks"]["population_qualifier"] is True
    assert without_locator["checks"]["numeric_consistent"] is True
    assert without_locator["checks"]["source_locator"] is False
    assert without_locator["strict"] is False
    assert without_locator["partial_span"] is True

    with_locator = check_citation(case, _hit(text, locator="pmid:123"), _row())
    assert with_locator["checks"]["source_locator"] is True
    assert with_locator["strict"] is True


def test_leakage_flags_document_text_query_and_holdout_reuse():
    dev_case = {"id": "dev", "scope": "core", "query": "成人蛋白质多少",
                "relevant_collection": "kb_guide", "relevant_ids": ["doc_1"]}
    holdout_case = {"id": "ho", "scope": "core", "query": "成人蛋白质多少",
                    "relevant_collection": "kb_guide", "relevant_ids": ["doc_1"],
                    "gold_span": "成人蛋白质推荐65g"}
    rows = [_row()]
    report = leakage_report([holdout_case], [dev_case], rows)
    types = {item["type"] for item in report["violations"]}
    assert "dev_document_overlap" in types
    assert "dev_text_overlap" in types
    assert "dev_query_overlap" in types


def test_leakage_is_clean_for_disjoint_documents():
    dev_case = {"id": "dev", "scope": "core", "query": "成人蛋白质多少",
                "relevant_collection": "kb_guide", "relevant_ids": ["doc_1"]}
    holdout_case = {"id": "ho", "scope": "core", "query": "老年人钙多少",
                    "relevant_collection": "kb_guide", "relevant_ids": ["doc_2"],
                    "gold_span": "老年人每日钙1000mg"}
    rows = [_row(), _row(document_id="doc_2", text="老年人每日钙1000mg。")]
    report = leakage_report([holdout_case], [dev_case], rows)
    assert report["violation_count"] == 0
