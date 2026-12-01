# -*- coding: utf-8 -*-
"""Guards for the holdout gold-span change process.

The rules under test:

1. ``rag-trust-holdout-v1.json`` is immutable (byte-level sha256 pinned here).
2. ``v2`` may differ from ``v1`` only in the two audited ``gold_span`` values.
3. Every recorded change must cite a first-hand original (path + page + quote);
   secondary transcriptions are refused.
4. A change that cannot find a first-hand original must be marked
   ``gold_unverifiable`` instead of being replaced with another secondary value.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "knowledge/eval"
V1 = EVAL / "rag-trust-holdout-v1.json"
V2 = EVAL / "rag-trust-holdout-v2.json"
DIFF = EVAL / "rag-trust-holdout-v2.diff.json"
LEDGER = EVAL / "gold-span-change-ledger.json"
AUDIT = EVAL / "gold-span-source-audit.json"
REGISTRY = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"

V1_SHA256 = "82ff8cb48d7ba52e0e114d905eab3fb26a066a51927bf283f9d434ec429ecd8d"
EXPECTED_CHANGES = {"ho_vegetable_daily", "ho_hyperlipidemia_oil"}
PRIMARY_KINDS = {
    "official_guide_original",
    "group_standard_original",
    "peer_reviewed_article",
    "statute_original",
}


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_v1_dataset_is_immutable() -> None:
    assert hashlib.sha256(V1.read_bytes()).hexdigest() == V1_SHA256


def test_v2_differs_only_in_the_two_audited_gold_spans() -> None:
    v1, v2 = load(V1), load(V2)
    assert [c["id"] for c in v1["cases"]] == [c["id"] for c in v2["cases"]]
    changed = set()
    for old, new in zip(v1["cases"], v2["cases"]):
        for key in set(old) | set(new):
            if old.get(key) == new.get(key):
                continue
            assert key == "gold_span", f"non-gold field changed: {old['id']}.{key}"
            changed.add(old["id"])
    assert changed == EXPECTED_CHANGES


def test_diff_and_ledger_agree_with_actual_change() -> None:
    v1, v2 = load(V1), load(V2)
    diff, ledger = load(DIFF), load(LEDGER)
    actual = {
        old["id"]: (old["gold_span"], new["gold_span"])
        for old, new in zip(v1["cases"], v2["cases"])
        if old["gold_span"] != new["gold_span"]
    }
    diff_map = {c["case_id"]: (c["old_span"], c["new_span"]) for c in diff["changes"]}
    ledger_map = {c["case_id"]: (c["old_span"], c["new_span"]) for c in ledger["changes"]}
    assert diff_map == actual
    assert ledger_map == actual
    assert set(diff_map) == EXPECTED_CHANGES
    assert ledger["totals"]["changed_cases"] == len(actual)
    assert ledger["totals"]["holdout_cases"] == len(v2["cases"])


def test_every_change_cites_a_primary_source() -> None:
    for change in load(LEDGER)["changes"]:
        source = change.get("primary_source") or {}
        assert source, f"{change['case_id']} has no primary_source"
        assert source.get("kind") in PRIMARY_KINDS, source.get("kind")
        assert "secondary" not in str(source.get("kind")), "secondary source is not allowed"
        assert "转述" not in str(source.get("title")), "secondary transcription is not allowed"
        assert source.get("quote"), "primary source needs a verbatim quote"
        assert source.get("page") not in (None, ""), "primary source needs a page"
        assert source.get("path"), "primary source needs a file path"


def test_ledger_policy_forbids_secondary_replacement() -> None:
    policy = load(LEDGER)["policy"]
    assert policy["requires_primary_source"] is True
    assert policy["forbid_secondary_replacement"] is True
    assert policy["fallback_status"] == "gold_unverifiable"


def test_unresolved_change_must_be_marked_gold_unverifiable() -> None:
    ledger = load(LEDGER)
    for change in ledger["changes"]:
        if not change.get("primary_source"):
            assert change.get("status") == "gold_unverifiable", change["case_id"]
    assert ledger["totals"]["gold_unverifiable"] == sum(
        1 for c in ledger["changes"] if c.get("status") == "gold_unverifiable"
    )


def test_new_span_is_grounded_in_the_corrected_corpus() -> None:
    conn = sqlite3.connect(f"file:{REGISTRY}?mode=ro", uri=True)
    try:
        for change in load(LEDGER)["changes"]:
            row = conn.execute(
                "select original_document from alias "
                "where collection_name=? and document_id=?",
                (change["collection"], change["document_id"]),
            ).fetchone()
            assert row is not None, change["case_id"]
            assert change["new_span"] in row[0], change["case_id"]
    finally:
        conn.close()


def test_gold_span_source_audit_covers_every_case() -> None:
    v2, audit = load(V2), load(AUDIT)
    ids = [c["id"] for c in v2["cases"]]
    assert [c["case_id"] for c in audit["cases"]] == ids
    totals = audit["totals"]
    assert totals["cases"] == len(ids)
    assert totals["corpus_self_citation"] == sum(
        1 for c in audit["cases"] if c["corpus_self_citation"]
    )
    assert totals["independent_primary_evidence"] == sum(
        1 for c in audit["cases"] if c["independent_primary_evidence"]
    )
    assert totals["independent_primary_evidence"] <= totals["cases"]


@pytest.mark.parametrize("case_id", sorted(EXPECTED_CHANGES))
def test_changed_case_has_independent_primary_evidence(case_id: str) -> None:
    audit = {c["case_id"]: c for c in load(AUDIT)["cases"]}
    assert audit[case_id]["independent_primary_evidence"] is True
