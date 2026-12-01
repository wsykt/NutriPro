# -*- coding: utf-8 -*-
"""S2.4 跨来源对照的正反例（docs/167）。

四条不许越的线：
1. 同名不会自动对应
2. 不同成分不会混比
3. 未知不会变成相同
4. 换算不会覆盖原值（本模块不产生换算值）
"""

import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.cross_source_compare import (  # noqa: E402
    CONCEPT_GROUPS,
    _name_similarity,
    assess_group,
    build_comparison,
    food_identity_screen,
    unified_inventory,
)
from services.food_staging import init_schema  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
DB = REPO / "test_results" / "s1-staging" / "food_staging.db"
HAS_DB = DB.exists()


# ---------------------------------------------------------------- 1. 同名不自动对应

def test_name_similarity_is_conservative():
    """只是字符重合计数，不做模糊/音近匹配。"""
    assert _name_similarity("菠菜", "菠菜") == 1
    assert _name_similarity("菠菜", "Kale") == 0
    assert _name_similarity("玉米(鲜)", "小米") == 0


def test_identity_screen_never_auto_matches():
    """筛查只给线索，`autoMatched` 恒为 0。"""
    if not HAS_DB:
        pytest.skip("缺少 staging 库")
    screen = food_identity_screen(DB)
    assert screen["autoMatched"] == 0


@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_identity_screen_reports_no_candidate_for_this_batch():
    """本批三来源样本没有可配对的同名食物 —— 如实报告，不硬凑。"""
    screen = food_identity_screen(DB)
    assert screen["verdict"] == "no_candidate_in_this_sample"
    assert screen["nameSimilarPairs"] == []
    assert screen["pairsScreened"] > 0, "确实做过筛查，不是没查"


# ---------------------------------------------------------------- 2. 不同成分不混比

def test_fiber_components_group_has_only_one_source():
    """分项只有 USDA 提供；不能拿总量减分项补另一个。"""
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G2")
    assert group["labels"]["cn-cfcd-nlc"] == []
    assert group["labels"]["tw-tfda"] == []
    assert group["conceptVerdict"] == "related_but_different"


def test_carbohydrate_keeps_difference_and_summation_apart():
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G3")
    assert "Carbohydrate, by difference" in group["labels"]["us-usda-fdc"]
    assert "Carbohydrate, by summation" in group["labels"]["us-usda-fdc"]
    assert group["conceptVerdict"] != "same"


def test_crude_protein_is_not_same_as_protein():
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G4")
    assert "粗蛋白" in group["labels"]["tw-tfda"]
    assert group["conceptVerdict"] == "related_but_different"


# ---------------------------------------------------------------- 3. 未知不变成相同

def test_unknown_method_blocks_quantitative():
    """方法未知 → 定量比较必须为 False，即使概念相同、单位一致。"""
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G1")
    evidence = {d: {"status": "present", "unitsWithValue": ["g"], "labels": [],
                    "counts": {}, "basisKinds": ["per_100g"],
                    "edibleBasisValues": ["None"], "methodStatuses": ["not_provided"],
                    "sample": [{"method": "not_provided"}]}
                for d in ("cn-cfcd-nlc", "us-usda-fdc", "tw-tfda")}
    result = assess_group(group, evidence)
    assert result["layers"]["concept"]["verdict"] == "same"
    assert result["layers"]["unit"]["verdict"] == "convertible"
    assert result["layers"]["method"]["verdict"] == "not_found"
    assert result["layers"]["usage"]["quantitativeComparison"] is False


def test_unit_convertible_does_not_mean_basis_aligned():
    """单位一致 ≠ 基准已对应 —— 两个字段必须分开判。"""
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G1")
    evidence = {d: {"status": "present", "unitsWithValue": ["g"], "labels": [],
                    "counts": {}, "basisKinds": ["per_100g"],
                    "edibleBasisValues": ["None"],
                    "methodStatuses": ["not_provided"], "sample": []}
                for d in ("cn-cfcd-nlc", "us-usda-fdc", "tw-tfda")}
    result = assess_group(group, evidence)
    assert result["layers"]["unit"]["verdict"] == "convertible"
    assert result["layers"]["basis"]["verdict"] == "unknown"
    assert "可食部" in result["layers"]["basis"]["note"]


def test_unknown_unit_is_not_convertible():
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G1")
    evidence = {d: {"status": "present", "unitsWithValue": ["ppm"], "labels": [],
                    "counts": {}, "basisKinds": ["per_100g"],
                    "edibleBasisValues": ["None"],
                    "methodStatuses": ["not_provided"], "sample": []}
                for d in ("cn-cfcd-nlc", "us-usda-fdc", "tw-tfda")}
    result = assess_group(group, evidence)
    assert result["layers"]["unit"]["verdict"] == "unknown"
    assert result["layers"]["usage"]["quantitativeComparison"] is False


def test_blank_rows_do_not_force_unknown_units():
    """空白行单位为空，不能因此把整组判成单位未知。"""
    if not HAS_DB:
        pytest.skip("缺少 staging 库")
    comparison = build_comparison(DB)
    fiber = next(g for g in comparison["groups"] if g["id"] == "G1")
    assert fiber["layers"]["unit"]["verdict"] == "convertible"


# ---------------------------------------------------------------- 4. 不补值、不覆盖原值

@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_imputation_is_never_allowed():
    comparison = build_comparison(DB)
    assert comparison["summary"]["imputationAllowed"] == 0
    for group in comparison["groups"]:
        assert group["layers"]["usage"]["imputation"] is False


@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_evidence_keeps_raw_value_only():
    """证据里只有原值与单位，没有换算值字段。"""
    comparison = build_comparison(DB)
    for group in comparison["groups"]:
        for dataset, block in group["evidence"].items():
            for row in block.get("sample", []):
                assert "rawValue" in row
                assert "convertedValue" not in row


# ---------------------------------------------------------------- 5. 清点

@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_inventory_covers_three_sources():
    inv = unified_inventory(DB)
    assert set(inv["datasets"]) == {"cn-cfcd-nlc", "us-usda-fdc", "tw-tfda"}
    assert inv["totals"]["observations"] == inv["totals"]["observationsAll"]
    assert inv["totals"]["pending"] == inv["totals"]["observationsAll"]
    assert inv["orphans"]["total"] == 0


@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_inventory_explains_granularity_instead_of_comparing_counts():
    inv = unified_inventory(DB)
    granularity = inv["recordGranularity"]
    assert set(granularity) == {"cn-cfcd-nlc", "us-usda-fdc", "tw-tfda"}
    # 每个来源都给出"数量怎么来的"，而不是横向比大小
    for block in granularity.values():
        assert block["formula"]
        assert block["whyNotComparable"]


# ---------------------------------------------------------------- 6. 结论边界

@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_no_group_reaches_quantitative_comparison():
    """本批样本的结论：并列可以，定量不行。"""
    comparison = build_comparison(DB)
    assert comparison["summary"]["total"] == 10
    assert comparison["summary"]["quantitativeAllowed"] == 0
    assert comparison["summary"]["sideBySideAllowed"] >= 1
    for group in comparison["groups"]:
        assert group["blocking"], "每组都要写明阻断项"


@pytest.mark.skipif(not HAS_DB, reason="缺少 staging 库")
def test_every_group_has_six_layers():
    """六层：身份/概念/单位/基准/方法/用途 —— 不压成一个 unknown。"""
    comparison = build_comparison(DB)
    for group in comparison["groups"]:
        assert set(group["layers"]) == {
            "foodIdentity", "concept", "unit", "basis", "method", "usage"}


def test_energy_and_vitamin_e_are_split():
    """熱量/修正熱量、當量/質量 都不能合并成一组。"""
    ids = {g["id"] for g in CONCEPT_GROUPS}
    assert {"G6a", "G6b", "G8a", "G8b"} <= ids
    g6b = next(g for g in CONCEPT_GROUPS if g["id"] == "G6b")
    assert g6b["conceptVerdict"] == "unknown", "修正熱量没有对应依据，不能判 same"
    g8a = next(g for g in CONCEPT_GROUPS if g["id"] == "G8a")
    g8b = next(g for g in CONCEPT_GROUPS if g["id"] == "G8b")
    assert g8a["labels"]["us-usda-fdc"] == [], "USDA 不给当量表达"
    assert g8b["labels"]["cn-cfcd-nlc"] == [], "国内不给质量表达"


def test_method_unknown_still_allows_standalone_display():
    """方法未知不禁止一切展示：独立记录仍可展示。"""
    group = next(g for g in CONCEPT_GROUPS if g["id"] == "G1")
    evidence = {d: {"status": "present", "unitsWithValue": ["g"], "labels": [],
                    "counts": {}, "basisKinds": ["per_100g"],
                    "edibleBasisValues": ["None"],
                    "methodStatuses": ["not_provided"], "sample": []}
                for d in ("cn-cfcd-nlc", "us-usda-fdc", "tw-tfda")}
    usage = assess_group(group, evidence)["layers"]["usage"]
    assert usage["standaloneRecordDisplay"] is True
    assert usage["sideBySideEvidence"] is True
    assert usage["sameFoodReconciliation"] is False
    assert usage["quantitativeComparison"] is False
    assert usage["imputation"] is False
