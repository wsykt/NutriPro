# -*- coding: utf-8 -*-
"""防回归：数字相同但对象/人群不同的错配检查。"""
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "ai_service"))

from kb_forge.numeric_object_check import detect_numeric_object_mismatches  # noqa: E402

REGISTRY = REPO / "ai_service" / "test_results" / "kb_shadow" / "20261114-182933-549266" / "registry.sqlite3"


def load_infant_claim() -> str:
    conn = sqlite3.connect(f"file:{REGISTRY}?mode=ro", uri=True)
    row = conn.execute(
        "select original_document from alias "
        "where collection_name='kb_literature' and document_id='CDG_INFANT_2022'"
    ).fetchone()
    conn.close()
    assert row is not None, "CDG_INFANT_2022 不在 registry 中"
    return row[0]


def test_infant_milk_vs_water_is_detected():
    claim = load_infant_claim()
    evidence = (
        "2～5岁儿童每天饮奶350～500ml，饮水600～800ml。"
        "6～17岁儿童青少年每天应摄入300ml以上液态奶。"
    )
    findings = detect_numeric_object_mismatches(claim, evidence)
    assert findings, "应识别出 600-800ml 的奶量/饮水对象错配"
    assert any(item["object_mismatch"] for item in findings)
    assert any(item["population_mismatch"] for item in findings)


def test_same_object_is_not_flagged():
    claim = "成年男性每天喝水1700ml"
    evidence = "低身体活动水平的成年人每天饮水1700ml"
    assert detect_numeric_object_mismatches(claim, evidence) == []


def test_different_numbers_are_not_flagged():
    claim = "成人每天饮水1700ml"
    evidence = "儿童每天饮水600～800ml"
    assert detect_numeric_object_mismatches(claim, evidence) == []


def test_value_conflict_with_same_object_is_not_flagged():
    claim = "高血脂每日烹调油25-30g"
    evidence = "高血脂每日烹调油不超过25g"
    assert detect_numeric_object_mismatches(claim, evidence) == []
