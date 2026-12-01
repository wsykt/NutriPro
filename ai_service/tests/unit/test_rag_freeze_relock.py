# -*- coding: utf-8 -*-
"""冻结评测重锁门禁测试。

重锁只能接受“语料变了、评测没变”；任何用例/阈值变化，或语料改动导致
holdout 的 gold_span 失效，都必须拒绝。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.relock_rag_freeze import _changed_entries, relock

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "knowledge/eval/rag-trust-holdout-v1.json"
V1 = ROOT / "knowledge/eval/rag-trust-freeze-v1.json"
REGISTRY = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"
CORRECTIONS = ROOT / "test_results/kb_corrections_20261114/corrections.json"


def test_relock_refuses_stale_gold_spans(tmp_path):
    with pytest.raises(SystemExit) as exc:
        relock(
            CASES, REGISTRY, V1, tmp_path / "never.json",
            reason="probe", authority="test", relocked_at="2026-11-14",
        )
    message = str(exc.value)
    assert "RELOCK_REFUSED" in message
    assert "ho_vegetable_daily" in message
    assert "ho_hyperlipidemia_oil" in message


def test_relock_refuses_threshold_change(tmp_path):
    payload = json.loads(V1.read_text(encoding="utf-8"))
    payload["thresholds_sha256"] = "0" * 64
    tampered = tmp_path / "tampered-freeze.json"
    tampered.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        relock(
            CASES, REGISTRY, tampered, tmp_path / "never.json",
            reason="probe", authority="test", relocked_at="2026-11-14",
        )
    assert "thresholds_sha256 changed" in str(exc.value)


def test_changed_entries_trace_five_rulings():
    entries = _changed_entries(CORRECTIONS)
    assert len(entries) == 5
    by_id = {item["document_id"]: item for item in entries}
    assert by_id["kb_crowd_hyperlipidemia"]["chunk_id_before"] != \
        by_id["kb_crowd_hyperlipidemia"]["chunk_id_after"]
    assert by_id["kb_guide_2022_rec4"]["tier_before"] == "A_official"
    assert by_id["kb_guide_2022_rec4"]["tier_after"] == "C_secondary"
    assert by_id["CDG_INFANT_2022"]["chunk_id_before"] == \
        by_id["CDG_INFANT_2022"]["chunk_id_after"]
