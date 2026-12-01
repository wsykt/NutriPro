# -*- coding: utf-8 -*-
"""裁定 B：``public_citation_eligible`` 接线与审计字段防误用。"""
from __future__ import annotations

import inspect
import json
import sqlite3
from pathlib import Path

import pytest

import services.knowledge_policy as policy_module
from services.knowledge_policy import filter_hits, is_usage_allowed, resolve_record

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "test_results" / "kb_shadow" / "20261114-182933-549266" / "registry.sqlite3"
CONFIG = ROOT / "config" / "knowledge_source_policy.json"

A_OFFICIAL = {
    "source_tier": "A_official",
    "provenance_type": "official_primary",
    "status": "approved",
    "review_status": "approved",
}

ALL_TIERS = ["A_official", "B_peer_reviewed", "C_secondary", "D_internal", "U_unclassified"]
TEST_POLICY = {
    "default_tier": "A_official",
    "rules": [],
    "provenance_tiers": {
        "official_primary": "A_official",
        "peer_reviewed": "B_peer_reviewed",
        "secondary_transcription": "C_secondary",
        "internal_draft": "D_internal",
        "unknown": "U_unclassified",
    },
    "usages": {
        "public_citation": {"allowed_tiers": ["A_official"]},
        "assist_explanation": {"allowed_tiers": ALL_TIERS},
        "numeric_basis": {"allowed_tiers": ["A_official"]},
        "individual_advice": {"allowed_tiers": ["A_official"]},
        "internal_reference": {"allowed_tiers": ALL_TIERS},
        "template": {"allowed_tiers": ALL_TIERS},
    },
}


def decide(meta, usage="public_citation"):
    return is_usage_allowed(meta, usage, policy=TEST_POLICY)


def test_false_blocks_public_citation_and_is_auditable() -> None:
    meta = dict(A_OFFICIAL, public_citation_eligible=False)
    allowed, decision = decide(meta)
    assert allowed is False
    assert decision["public_citation_eligible"] is False
    assert decision["basis"] == "fail_closed_public_citation_ineligible"
    assert "public_citation_eligible=false" in decision["reason"]
    assert "public_citation" in decision["blocked_usages"]
    assert "public_citation" not in decision["allowed_usages"]
    # 同层 fail-closed，但不影响其他用途。
    assert "internal_reference" in decision["allowed_usages"]


@pytest.mark.parametrize("value", [False, "false", "False", "0", "no", "off"])
def test_string_and_bool_false_both_block(value) -> None:
    meta = dict(A_OFFICIAL, public_citation_eligible=value)
    allowed, decision = decide(meta)
    assert allowed is False
    assert decision["public_citation_eligible"] is False


def test_true_allows_public_citation_when_other_conditions_hold() -> None:
    meta = dict(A_OFFICIAL, public_citation_eligible=True)
    allowed, decision = decide(meta)
    assert allowed is True
    assert decision["public_citation_eligible"] is True
    assert "public_citation" in decision["allowed_usages"]


def test_absent_field_keeps_historical_behaviour() -> None:
    allowed, decision = decide(dict(A_OFFICIAL))
    assert allowed is True
    assert decision["public_citation_eligible"] is None


@pytest.mark.parametrize("value", ["maybe", "pending", "", "  "])
def test_unrecognized_value_fails_closed(value) -> None:
    meta = dict(A_OFFICIAL, public_citation_eligible=value)
    allowed, decision = decide(meta)
    assert allowed is False
    assert decision["public_citation_eligible"] is False


def test_true_cannot_override_unverifiable_gate() -> None:
    meta = dict(A_OFFICIAL, public_citation_eligible=True, verification_status="unverifiable")
    allowed, decision = decide(meta)
    assert allowed is False
    assert "待核原件" in decision["reason"]
    assert "public_citation" not in decision["allowed_usages"]


def test_filter_hits_reports_public_citation_ineligible() -> None:
    class Lifecycle:
        def decision(self, **_kwargs):
            return None

    hits = [{
        "document_id": "doc_a",
        "_collection": "kb_guide",
        "metadata": dict(A_OFFICIAL, public_citation_eligible=False),
    }]
    kept, report = filter_hits(
        hits, usage="public_citation", lifecycle=Lifecycle(), policy=TEST_POLICY
    )
    assert kept == []
    assert report["by_reason"]["usage_not_allowed"] == 1
    dropped = report["dropped_items"][0]
    assert dropped["public_citation_eligible"] is False
    assert "public_citation_eligible=false" in dropped["policy_reason"]


def test_registry_records_with_flag_false_were_already_not_public() -> None:
    """接线后不应有任何条目从“可用”变“不可用”。"""
    conn = sqlite3.connect(f"file:{REGISTRY}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "select collection_name, document_id, metadata_json from alias"
        ).fetchall()
    finally:
        conn.close()
    affected = []
    for collection, document_id, raw in rows:
        meta = json.loads(raw or "{}")
        if meta.get("public_citation_eligible") not in (False, "false", "False", 0):
            continue
        affected.append(f"{collection}:{document_id}")
        decision = resolve_record(meta, collection=collection, record_id=document_id)
        # public_citation 只对 A/B 开放；这些记录在此前就已不可对外引用。
        assert decision["tier"] not in ("A_official", "B_peer_reviewed"), document_id
        assert "public_citation" not in decision["allowed_usages"]
    assert affected, "expected at least one record with public_citation_eligible=false"


def test_audit_fields_do_not_appear_in_decision_code() -> None:
    audit_fields = ("approval_state", "usage_review", "verified_source_tier", "is_official_guide")
    functions = [
        policy_module.resolve_record,
        policy_module._apply_verification_gate,
        policy_module._apply_public_citation_gate,
        policy_module._apply_usage_gates,
        policy_module.resolve_provenance_state,
        policy_module._apply_provenance_gate,
        policy_module.is_usage_allowed,
        policy_module.filter_hits,
        policy_module.resolve_review_state,
    ]
    for function in functions:
        source = inspect.getsource(function)
        for field in audit_fields:
            assert field not in source, f"{field} referenced in {function.__name__}"


def test_config_declares_the_same_audit_fields() -> None:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    declared = set(config["audit_only_fields"])
    assert declared == set(policy_module._AUDIT_ONLY_FIELDS)
    assert set(config["fail_closed_usage_fields"]) == {
        "verification_status",
        "public_citation_eligible",
    }


def test_config_declares_provenance_fail_closed_policy() -> None:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    block = config["provenance_policy"]
    assert tuple(block["fail_closed_usages"]) == policy_module._PROVENANCE_BLOCKED_USAGES
    assert block["reason_codes"]["absent"] == policy_module._PROVENANCE_ABSENT_REASON
    assert block["reason_codes"]["unrecognized"] == policy_module._PROVENANCE_UNRECOGNIZED_REASON
    assert block["tagged_usages"] == ["assist_explanation", "internal_reference"]
