# -*- coding: utf-8 -*-
"""Structural invariants for every published holdout version.

Invariant: every number a case requires to appear (``required_numbers``) must
actually be present in that case's ``gold_span``. If this had existed earlier,
the silent 17->16 ``partial_span`` drop caused by v2 would have been caught.

``v1`` and ``v2`` are immutable, so their known historical violation is pinned
explicitly instead of being hidden: any new violation fails the test.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List, Set

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "knowledge/eval"
VERSIONS = {
    "v1": EVAL / "rag-trust-holdout-v1.json",
    "v2": EVAL / "rag-trust-holdout-v2.json",
    "v3": EVAL / "rag-trust-holdout-v3.json",
}
DIFF_V3 = EVAL / "rag-trust-holdout-v3.diff.json"
LEDGER = EVAL / "gold-span-change-ledger.json"

# Immutable bytes of the two earlier versions.
PINNED_SHA256 = {
    "v1": "82ff8cb48d7ba52e0e114d905eab3fb26a066a51927bf283f9d434ec429ecd8d",
    "v2": "9219796714cefae865221f66a0b25478bcc1dcb78ea55256977d16d3c5e9843e",
}

# Historical violations that cannot be fixed without mutating immutable files.
KNOWN_VIOLATIONS = {
    ("v2", "ho_hyperlipidemia_oil"): {"30"},
}

NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def numbers(text: str) -> Set[float]:
    return {float(match) for match in NUMBER_RE.findall(text or "")}


def violations(version: str) -> Dict[str, Set[str]]:
    data = json.loads(VERSIONS[version].read_text(encoding="utf-8"))
    result: Dict[str, Set[str]] = {}
    for case in data["cases"]:
        span_numbers = numbers(case.get("gold_span") or "")
        missing = {
            str(value) for value in case.get("required_numbers") or []
            if float(value) not in span_numbers
        }
        if missing:
            result[case["id"]] = missing
    return result


@pytest.mark.parametrize("version", sorted(VERSIONS))
def test_required_numbers_must_exist_in_gold_span(version: str) -> None:
    expected = {
        case_id: missing
        for (known_version, case_id), missing in KNOWN_VIOLATIONS.items()
        if known_version == version
    }
    assert violations(version) == expected


def test_latest_version_has_no_structural_violation() -> None:
    assert violations("v3") == {}


def test_immutable_versions_are_untouched() -> None:
    for version, expected in PINNED_SHA256.items():
        assert hashlib.sha256(VERSIONS[version].read_bytes()).hexdigest() == expected


def test_v3_changes_only_the_audited_case_statement() -> None:
    v2 = json.loads(VERSIONS["v2"].read_text(encoding="utf-8"))
    v3 = json.loads(VERSIONS["v3"].read_text(encoding="utf-8"))
    assert [c["id"] for c in v2["cases"]] == [c["id"] for c in v3["cases"]]
    changed: List[str] = []
    for old, new in zip(v2["cases"], v3["cases"]):
        for key in set(old) | set(new):
            if old.get(key) == new.get(key):
                continue
            assert old["id"] == "ho_hyperlipidemia_oil", old["id"]
            assert key in ("claim_text", "required_numbers"), key
            changed.append(f"{old['id']}.{key}")
    assert sorted(changed) == [
        "ho_hyperlipidemia_oil.claim_text",
        "ho_hyperlipidemia_oil.required_numbers",
    ]


def test_v3_keeps_the_gold_span_and_the_diff_matches() -> None:
    v2 = {c["id"]: c for c in json.loads(VERSIONS["v2"].read_text(encoding="utf-8"))["cases"]}
    v3 = {c["id"]: c for c in json.loads(VERSIONS["v3"].read_text(encoding="utf-8"))["cases"]}
    assert v3["ho_hyperlipidemia_oil"]["gold_span"] == v2["ho_hyperlipidemia_oil"]["gold_span"]
    diff = json.loads(DIFF_V3.read_text(encoding="utf-8"))
    assert [c["case_id"] for c in diff["changes"]] == ["ho_hyperlipidemia_oil"]
    entry = diff["changes"][0]
    assert entry["gold_span_unchanged"] is True
    assert entry["fields"]["claim_text"]["old"] == v2["ho_hyperlipidemia_oil"]["claim_text"]
    assert entry["fields"]["claim_text"]["new"] == v3["ho_hyperlipidemia_oil"]["claim_text"]
    assert entry["fields"]["required_numbers"]["new"] == v3["ho_hyperlipidemia_oil"]["required_numbers"]
    assert entry.get("primary_source"), "case change must cite a primary source"


def test_ledger_separates_gold_changes_from_case_changes() -> None:
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    assert ledger["totals"]["changed_cases"] == len(ledger["changes"]) == 2
    assert ledger["totals"]["case_changed_cases"] == len(ledger["case_changes"]) == 1
    assert ledger["policy"]["requires_primary_source_for_case_changes"] is True
    for change in ledger["case_changes"]:
        source = change.get("primary_source") or {}
        assert source.get("quote") and source.get("page") and source.get("path")
        assert "transcription" not in str(source.get("kind"))
        assert "转述" not in str(source.get("title"))
