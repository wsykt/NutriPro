# -*- coding: utf-8 -*-
"""知识入库字段模板与校验器的正反例。"""

import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.knowledge_ingest import validate_batch, validate_record  # noqa: E402

SNAPSHOT = "a" * 64


def source(sid="src-review", **overrides):
    data = {
        "source_id": sid,
        "source_type": "journal_paper",
        "title": "膳食纤维与普通成人健康结局的系统综述",
        "source_version": "2019",
        "doi": "10.1000/test.2019.001",
        "pmid": "30000001",
        "canonical_url": "https://pubmed.ncbi.nlm.nih.gov/30000001/",
        "publication_status": "published",
        "entry_points": [
            {"kind": "pubmed", "id": "30000001", "url": "https://pubmed.ncbi.nlm.nih.gov/30000001/"},
            {"kind": "doi", "id": "10.1000/test.2019.001", "url": "https://doi.org/10.1000/test.2019.001"},
        ],
        "included_studies": ["src-primary"],
        "version_relations": [],
    }
    data.update(overrides)
    return data


def record(**overrides):
    data = {
        "id": "rec-review-1",
        "source_id": "src-review",
        "kind": "source_excerpt",
        "title": "膳食纤维与普通成人健康结局的系统综述",
        "text": "在普通成人中，较高的膳食纤维摄入与较低的全因死亡风险相关。",
        "supported_claim": "普通成人提高膳食纤维摄入与较低的全因死亡风险相关。",
        "population_tags": ["普通成人"],
        "target_crowd": "普通成人",
        "allowed_usages": ["public_citation", "assist_explanation", "internal_reference"],
        "provenance_type": "peer_reviewed",
        "verification_status": "verified",
        "public_citation_eligible": True,
        "review_status": "approved",
        "reviewed_by": "unit-test",
        "reviewed_at": "2026-11-22",
        "study_design": "systematic_review",
        "evidence_certainty": "moderate",
        "included_studies": ["src-primary"],
        "locator": {"kind": "section_paragraph", "section": "Results", "paragraph": "3"},
        "claim_group": "fiber-mortality",
    }
    data.update(overrides)
    return data


def code_set(report):
    codes = {item["code"] for item in report.get("issues", [])}
    for key in ("relation_issues", "duplicate_issues", "review_primary_overlap_issues"):
        codes.update(item["code"] for item in report.get(key, []))
    return codes


class TestPositiveCases:
    def test_valid_journal_systematic_review(self):
        batch = {"sources": [source()], "records": [record()]}
        report = validate_batch(batch)
        assert report["ok"] is True
        assert report["counts"]["records_ok"] == 1
        assert report["records"][0]["ingest_status"] == "ready_for_review"
        assert report["records"][0]["usage_decisions"]["public_citation"]["eligible"] is True

    def test_valid_official_webpage_with_snapshot(self):
        src = source(
            sid="src-web",
            source_type="official_webpage",
            doi="", pmid="",
            canonical_url="https://www.example.org/fiber",
            title="中国营养学会 普通成人膳食纤维推荐量",
        )
        rec = record(
            id="rec-web-1", source_id="src-web", source_type="official_webpage",
            title="普通成人膳食纤维推荐量",
            text="建议普通成人每日摄入 25 至 30 克膳食纤维。",
            supported_claim="普通成人每日膳食纤维推荐量为 25 至 30 克。",
            publisher="示例卫生机构",
            published_at="2024-01-01",
            retrieved_at="2026-11-22",
            provenance_type="official_primary",
            allowed_usages=["public_citation", "numeric_basis", "individual_advice", "internal_reference"],
            scope_inclusion="普通成人",
            numeric_basis={
                "context": "dietary_recommendation", "value": "25-30",
                "unit": "g/day", "denominator": "per_day", "applies_to": "普通成人",
            },
            locator={
                "kind": "snapshot", "section": "膳食纤维", "paragraph": "2",
                "snapshot_sha256": SNAPSHOT,
            },
        )
        report = validate_batch({"sources": [src], "records": [rec]})
        assert report["ok"] is True
        assert report["records"][0]["usage_decisions"]["numeric_basis"]["eligible"] is True
        assert report["records"][0]["usage_decisions"]["individual_advice"]["eligible"] is True

    def test_valid_dataset_food_composition(self):
        src = source(
            sid="src-food", source_type="dataset", doi="", pmid="",
            canonical_url="https://www.example.org/food.csv", title="中国食物成分表 2024",
        )
        rec = record(
            id="rec-food-1", source_id="src-food", source_type="dataset",
            title="熟燕麦膳食纤维含量",
            text="按中国食物成分表，熟燕麦每 100 克含膳食纤维 1.7 克。",
            supported_claim="熟燕麦每 100 克含膳食纤维 1.7 克。",
            dataset_version="2024", license_status="open",
            provenance_type="official_primary",
            allowed_usages=["numeric_basis", "internal_reference"],
            numeric_basis={
                "context": "food_composition", "state": "cooked", "edible_portion": "100%",
                "basis": "per_100g", "unit": "g", "denominator": "per_100g",
                "table": "食物成分表", "row": "12",
            },
            locator={"kind": "table_row", "table": "食物成分表", "row": "12", "column": "膳食纤维"},
        )
        report = validate_batch({"sources": [src], "records": [rec]})
        assert report["ok"] is True
        assert report["records"][0]["usage_decisions"]["numeric_basis"]["eligible"] is True


class TestMissingFields:
    def test_missing_locator_names_the_field(self):
        rec = record()
        rec.pop("locator")
        report = validate_record(rec)
        assert "locator_missing" in code_set(report)
        assert report["ok"] is False
        assert report["usage_decisions"]["public_citation"]["eligible"] is False
        assert "record_validation_failed" in report["usage_decisions"]["public_citation"]["blockers"]

    def test_missing_population_names_the_field(self):
        rec = record()
        for key in ("population_tags", "target_crowd", "applies_to", "population"):
            rec.pop(key, None)
        report = validate_record(rec)
        assert "population_missing" in code_set(report)

    def test_missing_usage_names_the_field(self):
        rec = record()
        rec.pop("allowed_usages")
        report = validate_record(rec)
        assert "allowed_usages_missing" in code_set(report)

    def test_journal_source_without_stable_identifier_is_blocked(self):
        src = source(doi="", pmid="", entry_points=[])
        report = validate_batch({"sources": [src], "records": [record()]})
        assert not report["ok"]
        assert "source_identifier_missing" in code_set(report["records"][0])

    def test_dataset_numeric_basis_lists_each_missing_condition(self):
        rec = record(
            id="rec-food-bad", source_type="dataset", source_id="src-food",
            allowed_usages=["numeric_basis"],
            dataset_version="2024", license_status="open",
            numeric_basis={"context": "food_composition", "unit": "g"},
            locator={"kind": "table_row", "table": "食物成分表", "row": "12"},
        )
        report = validate_record(rec)
        codes = code_set(report)
        for code in (
            "numeric_state_missing", "numeric_edible_portion_missing",
            "numeric_basis_missing", "numeric_denominator_missing",
            "numeric_table_missing", "numeric_row_missing",
        ):
            assert code in codes


class TestRelationsAndDuplicates:
    def test_same_paper_split_into_two_sources(self):
        src_a = source(sid="src-a", doi="10.1000/dup", pmid="30000002")
        src_b = source(sid="src-b", doi="10.1000/dup", pmid="30000002")
        report = validate_batch({"sources": [src_a, src_b], "records": []})
        assert "same_paper_split_into_multiple_sources" in code_set(report)
        assert report["ok"] is False

    def test_duplicate_content_counted_as_independent(self):
        rec_a = record(id="rec-a", source_id="src-review")
        rec_b = record(id="rec-b", source_id="src-primary")
        report = validate_batch({
            "sources": [source(), source(sid="src-primary", doi="10.1000/test.primary", pmid="30000003")],
            "records": [rec_a, rec_b],
        })
        assert "duplicate_content_counted_as_independent" in {
            item["code"] for item in report["duplicate_issues"]
        }
        assert report["counts"]["records_blocked"] == 0
        assert report["ok"] is False

    def test_declared_fingerprints_cannot_hide_identical_excerpts(self):
        batch = validate_batch({
            "sources": [source()],
            "records": [
                record(id="rec-a", content_hash="a" * 64),
                record(id="rec-b", content_hash="b" * 64),
            ],
        })
        first, second = batch["records"]
        assert first["content_hash"] == second["content_hash"]
        assert "content_hash_mismatch" in code_set(first)
        assert "content_hash_mismatch" in code_set(second)
        assert "duplicate_content_counted_as_independent" in code_set(batch)

    def test_review_and_included_study_counted_twice(self):
        review_record = record(id="rec-review", source_id="src-review", claim_group="fiber-cvd")
        primary_record = record(
            id="rec-primary", source_id="src-primary", claim_group="fiber-cvd",
            study_design="cohort", relation_type="association", causal_claim=False,
            text="在普通成人队列中，膳食纤维摄入较高者的心血管事件发生率较低。",
            supported_claim="普通成人膳食纤维摄入与心血管事件发生率呈关联。",
            allowed_usages=["assist_explanation", "internal_reference"],
        )
        report = validate_batch({
            "sources": [
                source(),
                source(sid="src-primary", doi="10.1000/test.primary", pmid="30000003",
                       included_studies=[]),
            ],
            "records": [review_record, primary_record],
        })
        assert "review_and_included_study_counted_twice" in {
            item["code"] for item in report["review_primary_overlap_issues"]
        }
        assert report["counts"]["records_blocked"] == 0
        assert report["ok"] is False

    def test_source_retraction_cannot_be_overridden_by_record_status(self):
        report = validate_record(
            record(publication_status="published"),
            sources={"src-review": source(publication_status="retracted")},
        )
        assert report["ok"] is False
        assert report["ingest_status"] == "blocked"
        assert "publication_inactive" in code_set(report)
        for decision in report["usage_decisions"].values():
            assert not decision["eligible"]
            assert "publication_status=retracted" in decision["blockers"]

    def test_retraction_relation_blocks_all_usage_even_when_statuses_are_published(self):
        notice = source(
            sid="src-retraction", doi="10.1000/notice", pmid="30000200",
            version_relations=[{"relation": "retraction_of", "target_source_id": "src-review"}],
        )
        batch = validate_batch({
            "sources": [source(), notice], "records": [record(publication_status="published")],
        })
        assert batch["ok"] is False
        report = batch["records"][0]
        assert "retraction_status_conflict" in code_set(report)
        for decision in report["usage_decisions"].values():
            assert not decision["eligible"]
            assert "retraction_of_relation" in decision["blockers"]


class TestUsageAndDesign:
    def test_cohort_causal_language_is_blocked(self):
        rec = record(
            source_type="journal_paper",
            study_design="cohort", relation_type="association", causal_claim=True,
            source="PubMed",
            text="在普通成人队列中，膳食纤维摄入较高者全因死亡风险降低。",
            supported_claim="提高膳食纤维摄入可降低普通成人全因死亡风险。",
        )
        report = validate_record(rec)
        codes = code_set(report)
        assert "cohort_causal_overclaim" in codes
        assert "cohort_causal_language" in codes

    def test_abstract_only_cannot_request_public_citation(self):
        rec = record(source_type="abstract_only", access_level="abstract",
                     allowed_usages=["public_citation", "internal_reference"])
        report = validate_record(rec)
        assert report["usage_decisions"]["public_citation"]["eligible"] is False
        assert "access_level=abstract_only" in report["usage_decisions"]["public_citation"]["blockers"]
        assert report["ingest_status"] in ("abstract_only", "blocked")

    def test_abstract_access_at_source_blocks_all_three_usage_types(self):
        report = validate_record(
            record(access_level="full_text"),
            sources={"src-review": source(access_level="abstract")},
        )
        assert report["ingest_status"] == "abstract_only"
        for decision in report["usage_decisions"].values():
            assert not decision["eligible"]
            assert "access_level=abstract" in decision["blockers"]

    def test_relative_interval_requires_unit(self):
        rec = record(
            allowed_usages=["numeric_basis", "internal_reference"],
            provenance_type="official_primary",
            source="中国营养学会",
            numeric_basis={
                "context": "study_effect", "measure": "RR", "value": "0.85",
                "ci_low": "0.75", "ci_high": "0.95", "unit": "ratio",
                "denominator": "highest vs lowest intake",
            },
        )
        report = validate_record(rec)
        assert report["usage_decisions"]["numeric_basis"]["eligible"] is True
        assert "numeric_unit_missing" not in code_set(report)


def test_valid_record_copy_is_independent():
    rec = record()
    clone = copy.deepcopy(rec)
    clone["locator"] = {}
    assert validate_record(rec)["ok"] is True
    assert validate_record(clone)["ok"] is False
