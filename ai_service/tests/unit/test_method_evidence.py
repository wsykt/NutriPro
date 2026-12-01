# -*- coding: utf-8 -*-
"""方法证据盘点的正反例（docs/168）。

三条要点：
1. "未发现"不等于"来源没有" —— 必须能说出查了哪些位置
2. 通用标准里的方法不能认定这批数值用了它
3. 只有 scope=observation 才算绑定成功
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.method_evidence import (  # noqa: E402
    SCOPES,
    build_inventory,
    scan_cn,
    scan_tfda,
    scan_usda,
)

REPO = Path(__file__).resolve().parents[3]
CN_DIR = REPO / "test_results" / "official-food-crawl-20261102"
USDA_DIR = REPO / "test_results" / "s2-usda-foundation-20261029"
TFDA_DIR = REPO / "test_results" / "s2-tfda-20261102"
HAS_ALL = (CN_DIR / "tool-batch-1.txt").exists() and \
    (USDA_DIR / "FoodData_Central_foundation_food_csv_2026-10-29").exists() and \
    (TFDA_DIR / "20_2.csv").exists()


# ---------------------------------------------------------------- 国内

@pytest.mark.skipif(not (CN_DIR / "tool-batch-1.txt").exists(), reason="缺少国内采集文本")
def test_cn_checks_declaration_header_and_footnote():
    """国内至少查过：页面声明、表头、基准声明、备注脚注。"""
    result = scan_cn([CN_DIR / "tool-batch-1.txt"])
    types = {e["locationType"] for e in result["evidence"]}
    assert {"page_declaration", "table_header", "footnote"} <= types
    locations = {s.get("location") for s in result["searchedLocations"]}
    assert {"页面声明", "表头", "备注脚注"} <= locations


@pytest.mark.skipif(not (CN_DIR / "tool-batch-1.txt").exists(), reason="缺少国内采集文本")
def test_cn_keeps_verbatim_text():
    """证据要带原文，不能只写"未发现"。"""
    result = scan_cn([CN_DIR / "tool-batch-1.txt"])
    assert all(e["verbatim"] for e in result["evidence"])
    footnote = next(e for e in result["evidence"] if e["locationType"] == "footnote")
    assert "未检测" in footnote["verbatim"]
    assert footnote["mentionsMethod"] is False


@pytest.mark.skipif(not (CN_DIR / "tool-batch-1.txt").exists(), reason="缺少国内采集文本")
def test_cn_conclusion_says_not_found_not_absent():
    """措辞必须是"未发现"，不能是"来源没有方法"。"""
    result = scan_cn([CN_DIR / "tool-batch-1.txt"])
    assert "未发现" in result["conclusion"]
    assert "来源没有方法" not in result["conclusion"]
    assert result["observationLevelEvidence"] == []


# ---------------------------------------------------------------- USDA

@pytest.mark.skipif(not (USDA_DIR / "FoodData_Central_foundation_food_csv_2026-10-29").exists(),
                    reason="缺少 USDA 采集产物")
def test_usda_method_is_component_level_not_observation():
    """USDA 有方法记录，但只到成分级；值级绑定未建立。"""
    csv_dir = USDA_DIR / "FoodData_Central_foundation_food_csv_2026-10-29"
    result = scan_usda(csv_dir / "Download API Field Descriptions.xlsx", csv_dir)

    findings = {e["finding"] for e in result["evidence"]}
    assert "method_present_but_component_level" in findings
    assert "binding_not_established" in findings

    component = [e for e in result["evidence"]
                 if e["finding"] == "method_present_but_component_level"]
    assert component and component[0]["scope"] == "component"
    assert component[0]["mentionsMethod"] is True


@pytest.mark.skipif(not (USDA_DIR / "FoodData_Central_foundation_food_csv_2026-10-29").exists(),
                    reason="缺少 USDA 采集产物")
def test_usda_no_observation_level_evidence():
    csv_dir = USDA_DIR / "FoodData_Central_foundation_food_csv_2026-10-29"
    result = scan_usda(csv_dir / "Download API Field Descriptions.xlsx", csv_dir)
    assert result["observationLevelEvidence"] == []
    assert "绑不上" in result["conclusion"] or "未建立" in result["conclusion"]


# ---------------------------------------------------------------- TFDA

@pytest.mark.skipif(not (TFDA_DIR / "20_2.csv").exists(), reason="缺少 TFDA 采集产物")
def test_tfda_has_no_method_column():
    result = scan_tfda(TFDA_DIR / "20_2.csv")
    header = next(e for e in result["evidence"] if e["locationType"] == "table_header")
    assert header["finding"] == "no_method_information"
    assert header["mentionsMethod"] is False
    assert "17" in header["interpretation"]


@pytest.mark.skipif(not (TFDA_DIR / "20_2.csv").exists(), reason="缺少 TFDA 采集产物")
def test_tfda_sample_count_is_not_method():
    """樣本數与標準差是离散度，不能当方法证据。"""
    result = scan_tfda(TFDA_DIR / "20_2.csv")
    assert "樣本數" in result["conclusion"]
    assert result["observationLevelEvidence"] == []


# ---------------------------------------------------------------- 汇总

@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_inventory_covers_three_sources_and_reports_zero_binding():
    inv = build_inventory(CN_DIR, USDA_DIR, TFDA_DIR)
    assert {s["source"] for s in inv["sources"]} == {
        "cn-cfcd-nlc", "us-usda-fdc", "tw-tfda"}
    assert inv["observationLevelEvidenceCount"] == 0
    assert inv["searchedLocationCount"] > 0


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_every_evidence_has_scope_and_artifact():
    inv = build_inventory(CN_DIR, USDA_DIR, TFDA_DIR)
    for source in inv["sources"]:
        for item in source["evidence"]:
            assert item["scope"] in SCOPES, item
            assert item["artifact"], item
            assert item["locator"], item


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_wording_and_standard_rules_are_recorded():
    inv = build_inventory(CN_DIR, USDA_DIR, TFDA_DIR)
    assert inv["wordingRule"]["doNotSay"] == "来源没有方法"
    assert "未发现" in inv["wordingRule"]["sayInstead"]
    assert "不能" in inv["generalStandardRule"]["rule"]
