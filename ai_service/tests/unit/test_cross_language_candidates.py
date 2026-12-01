# -*- coding: utf-8 -*-
"""跨语言候选筛查的正反例（docs/170）。

本轮新增四条反例：
1. 上位名与具体品种不误判冲突
2. 未声明与冷冻不误判冲突
3. 同义/近似品种名不凭字面判冲突
4. 末字不同不直接拒绝

另加：判定尺度四态、名称证据单列、字形转换与语义别名分开。
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.cross_language_candidates as mod  # noqa: E402
from services.cross_language_candidates import (  # noqa: E402
    FIELD_VERDICTS,
    IDENTITY_FIELDS,
    SEMANTIC_ALIASES,
    build_report,
    check_field,
    check_part,
    check_product_form,
    check_variety,
    identity_review,
    load_cn,
    load_tfda,
    load_usda,
    name_evidence,
    to_simplified,
)

REPO = Path(__file__).resolve().parents[3]
CN_FILES = [REPO / "test_results" / "official-food-crawl-20261102" / "tool-batch-1.txt",
            REPO / "test_results" / "official-food-crawl-20261102" / "tool-batch-2.txt"]
USDA_JSON = REPO / "test_results" / "s2-usda-foundation-20261029" / \
    "FoodData_Central_foundation_food_json_2026-10-29.json"
TFDA_CSV = REPO / "test_results" / "s2-tfda-20261102" / "20_2.csv"
HAS_ALL = all(p.exists() for p in CN_FILES) and USDA_JSON.exists() and TFDA_CSV.exists()


def food(source, id_, name, name_en=None, data_category="单条记录"):
    return {"source": source, "id": id_, "name": name, "nameEn": name_en,
            "alias": None, "description": None, "category": None,
            "dataCategory": data_category, "locator": "test"}


# ---------------------------------------------------------------- 判定尺度

def test_verdict_scale_has_four_states():
    assert set(FIELD_VERDICTS) == {"match", "conflict", "scope_mismatch", "unknown"}


def test_identity_fields_exclude_record_type():
    """「是否平均记录」不在身份字段里 —— 它是统计对象差异。"""
    assert "是否平均记录" not in IDENTITY_FIELDS
    assert len(IDENTITY_FIELDS) == 7
    assert "保存状态" in IDENTITY_FIELDS


# ---------------------------------------------------------------- 反例 1：上位名 vs 具体品种

def test_broad_vs_specific_is_scope_mismatch_not_conflict():
    """玉米（宽）vs 甜玉米（具体）→ 范围不一致，不是冲突。"""
    left = food("cn-cfcd-nlc", "292", "玉米(鲜)")
    right = food("tw-tfda", "A0400301", "甜玉米", "Corn; Maize; Sweat corn")
    verdict = check_variety(left, right)
    assert verdict["verdict"] == "scope_mismatch"
    assert "较宽" in verdict["detail"] and "较具体" in verdict["detail"]


# ---------------------------------------------------------------- 反例 2：未声明 vs 冷冻

def test_frozen_is_preservation_not_conflict_with_undeclared():
    """冷冻属保存状态；与"干鲜"不是同一维度，一侧未声明不构成冲突。"""
    left = food("cn-cfcd-nlc", "473", "菠菜[赤根菜](鲜)")
    right = food("tw-tfda", "E5000301", "冷凍菠菜", "Spinach: frozen")
    assert check_field(left, right, "干鲜")["verdict"] == "unknown"
    assert check_field(left, right, "保存状态")["verdict"] == "unknown"


def test_both_explicit_fresh_vs_dried_is_conflict():
    """两侧都明确且互斥时才判冲突：鲜 vs 干。"""
    left = food("cn-cfcd-nlc", "674", "枣(鲜)")
    right = food("tw-tfda", "D3100401", "紅棗(乾)", "Chinese jujube")
    verdict = check_field(left, right, "干鲜")
    assert verdict["verdict"] == "conflict"
    assert "均明确且互斥" in verdict["detail"]


# ---------------------------------------------------------------- 反例 3：品种名不凭字面

def test_similar_variety_names_are_not_conflict():
    """栗面 vs 栗子：字面不同不证明品种不同，记未知。"""
    left = food("cn-cfcd-nlc", "435", "南瓜(栗面)")
    right = food("tw-tfda", "E6300103", "栗子南瓜", "Pumpkin")
    verdict = check_variety(left, right)
    assert verdict["verdict"] == "unknown"
    assert "字面不同不证明品种不同" in verdict["detail"]


# ---------------------------------------------------------------- 反例 4：末字不同

def test_different_last_char_alone_does_not_reject():
    """末字不同本身不构成拒绝或冲突（玉米 vs 玉米筍）。"""
    left = food("cn-cfcd-nlc", "292", "玉米(鲜)")
    right = food("tw-tfda", "E1300201", "玉米筍", "Baby corn")
    # 筍不是产品后缀，也不是部位词表里的词 → 加工未知
    assert check_product_form(left, right)["verdict"] == "unknown"


def test_processed_product_suffix_is_scope_mismatch_not_conflict():
    """一侧是加工品、另一侧不是 → **范围不一致**，不是加工状态互斥。"""
    left = food("cn-cfcd-nlc", "292", "玉米(鲜)")
    right = food("tw-tfda", "M1200101", "玉米油", "Corn oil; Maize oil")
    verdict = check_product_form(left, right)
    assert verdict["verdict"] == "scope_mismatch"
    assert "产品范围不同" in verdict["detail"]
    # 明确写出不能推出"未加工"
    assert "不等于另一侧是" in verdict["detail"]
    assert "不构成加工状态互斥" in verdict["detail"]


def test_two_different_products_is_conflict():
    """两侧都是明确的**不同**加工品 → 才是冲突。"""
    left = food("tw-tfda", "1", "玉米油", "Corn oil")
    right = food("tw-tfda", "2", "玉米粉", "Corn starch")
    verdict = check_product_form(left, right)
    assert verdict["verdict"] == "conflict"


def test_product_form_is_not_processing_state():
    """产品形态与加工状态必须分开：玉米 vs 玉米油 时加工状态仍全未知。"""
    left = food("cn-cfcd-nlc", "292", "玉米(鲜)")
    right = food("tw-tfda", "M1200101", "玉米油", "Corn oil")
    result = identity_review({"left": left, "right": right})
    assert result["fields"]["产品形态"]["verdict"] == "scope_mismatch"
    state = result["processingState"]
    assert state["dimensions"]["生熟"] == "unknown"
    assert state["dimensions"]["保存状态"] == "unknown"
    assert "不能推出加工状态互斥" in state["note"]


def test_compound_word_is_not_a_state_marker():
    """餅乾 里的"乾"不是干燥状态。"""
    from services.cross_language_candidates import _detect
    assert _detect("玉米餅乾(原味)", "干鲜") == {}
    assert _detect("乾玉米粒", "干鲜") == {"干": ["乾"]}


def test_texture_word_is_not_product_suffix():
    """栗面南瓜的"面"是口感形容，不是面制品。"""
    left = food("cn-cfcd-nlc", "435", "南瓜(栗面)")
    right = food("tw-tfda", "E6300103", "栗子南瓜", "Pumpkin")
    assert check_product_form(left, right)["verdict"] == "unknown"


# ---------------------------------------------------------------- 平均记录单列

def test_average_record_is_separate_from_identity():
    """平均记录是统计对象差异，不算身份冲突。"""
    left = food("cn-cfcd-nlc", "426", "南瓜[倭瓜，番瓜](鲜)")
    right = food("tw-tfda", "E63001", "南瓜平均值", "Pumkin",
                 data_category="樣品平均值")
    result = identity_review({"left": left, "right": right})
    assert result["recordType"]["verdict"] == "different"
    assert "统计对象差异" in result["recordType"]["detail"]
    # 身份字段里不应出现 conflict
    assert all(v["verdict"] != "conflict" for v in result["fields"].values())


# ---------------------------------------------------------------- 名称证据

def test_same_name_is_moderate_evidence_not_confirmation():
    """名称相同是身份线索，但强度有限，不足以确认。"""
    left = food("cn-cfcd-nlc", "473", "菠菜[赤根菜](鲜)")
    right = food("tw-tfda", "E5000101", "菠菜", "Spinach")
    evidence = name_evidence(left, right)
    assert evidence["type"] == "exact_name"
    assert evidence["strength"] == "moderate"
    assert "不足以确认" in evidence["note"]


def test_name_evidence_does_not_create_field_match():
    """名称证据单列，不会让身份字段变成 match。"""
    left = food("cn-cfcd-nlc", "473", "菠菜[赤根菜](鲜)")
    right = food("tw-tfda", "E5000101", "菠菜", "Spinach")
    result = identity_review({"left": left, "right": right})
    assert result["counts"]["match"] == 0
    assert result["nameEvidence"]["strength"] == "moderate"


# ---------------------------------------------------------------- 简繁与别名

def test_glyph_conversion_keeps_original_and_tool():
    result = to_simplified("山藥")
    assert result["original"] == "山藥"
    assert result["converted"] == "山药"
    assert result["changedChars"] == ["藥→药"]
    assert result["toolVersion"]
    assert result["type"] == "glyph_conversion"


def test_glyph_and_semantic_alias_are_separate():
    """字形转换与语义别名必须分开：枣→棗 是字形，枣→紅棗 是语义。"""
    assert to_simplified("棗")["type"] == "glyph_conversion"
    aliases = [a for a in SEMANTIC_ALIASES if a["type"] == "semantic_alias"]
    assert aliases
    for alias in aliases:
        assert alias["provenance"], "语义别名必须有出处"
        assert alias["type"] == "semantic_alias"


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_traditional_chars_are_recalled_with_conversion_record():
    """山药 经字形转换可召回，且转换记录随候选保存。"""
    report = build_report(load_cn(CN_FILES), load_usda(USDA_JSON), load_tfda(TFDA_CSV))
    yam = [c for c in report["candidates"] if c["left"]["id"] == "525"]
    assert yam, "山药 应被召回"
    assert any(c["scriptConversion"] and c["scriptConversion"]["changedChars"]
               for c in yam)


# ---------------------------------------------------------------- 汇总

@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_review_pairs_have_no_unfounded_conflict():
    """本轮不应再有"一侧未声明"造成的冲突。"""
    report = build_report(load_cn(CN_FILES), load_usda(USDA_JSON), load_tfda(TFDA_CSV))
    for pair in report["reviewPairs"]:
        for field, verdict in pair["fields"].items():
            if verdict["verdict"] == "conflict":
                assert "均明确且互斥" in verdict["detail"] or "加工产品" in verdict["detail"], \
                    f"{pair['left']['name']} × {pair['right']['name']} {field}: {verdict['detail']}"


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_changes_from_previous_are_recorded():
    report = build_report(load_cn(CN_FILES), load_usda(USDA_JSON), load_tfda(TFDA_CSV))
    changed = [p for p in report["reviewPairs"] if p["changesFromPrevious"]]
    assert len(changed) >= 3, "上一版判冲突的几对应当记录到变化"
    for pair in changed:
        assert pair["changesFromPrevious"]


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_no_nutrient_values_are_read():
    source = Path(mod.__file__).read_text(encoding="utf-8")
    assert "nutrient_observation" not in source
    assert "value_text" not in source


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_diagnostic_rules_are_fixed_before_running():
    """诊断集选样只看名称文本，不读判定结果。"""
    from services.cross_language_candidates import (DIAGNOSTIC_RULES,
                                                    select_diagnostic_pairs)
    report = build_report(load_cn(CN_FILES), load_usda(USDA_JSON), load_tfda(TFDA_CSV))
    diag = select_diagnostic_pairs(report["candidates"],
                                   per_rule={"R1": 2, "R2": 1, "R3": 1, "R4": 1})
    assert 4 <= len(diag) <= 6
    assert {r["id"] for r in DIAGNOSTIC_RULES} == {"R1", "R2", "R3", "R4"}
    for item in diag:
        assert item["ruleId"] in {"R1", "R2", "R3", "R4"}
        assert item["expected"] and item["actual"]
        assert item["match"] == (item["expected"] == item["actual"])


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_diagnostic_selection_is_deterministic():
    from services.cross_language_candidates import select_diagnostic_pairs
    report = build_report(load_cn(CN_FILES), load_usda(USDA_JSON), load_tfda(TFDA_CSV))
    a = [(d["ruleId"], d["left"]["id"], d["right"]["id"])
         for d in select_diagnostic_pairs(report["candidates"], per_rule=1)]
    b = [(d["ruleId"], d["left"]["id"], d["right"]["id"])
         for d in select_diagnostic_pairs(report["candidates"], per_rule=1)]
    assert a == b


@pytest.mark.skipif(not HAS_ALL, reason="缺少采集产物")
def test_multi_record_foods_all_listed():
    report = build_report(load_cn(CN_FILES), load_usda(USDA_JSON), load_tfda(TFDA_CSV))
    assert len(report["multiRecordFoods"].get("292", [])) >= 5
    assert not any("selected" in c for c in report["candidates"])
