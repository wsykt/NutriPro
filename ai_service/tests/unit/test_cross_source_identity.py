# -*- coding: utf-8 -*-
"""跨来源身份层证据的正反例（WP-09 / docs/179 §10）。

守四件事：
1. 对照表每条含七列，缺字段显式写「未提供/未匹配」，不猜；
2. 声明与来源原件不一致时判 `mismatch`，本地找不到编号判 `unmatched`；
3. 至少一个来源闭环（TFDA 核心三项都有独立字段）；
4. 报告不产出跨来源数值比较结论。
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.cross_source_identity_audit import (  # noqa: E402
    CORE_DIMENSIONS,
    FIELD_FORM,
    MATCH_LABELS,
    REQUIRED_COLUMNS,
    SOURCES,
    audit_closure,
    build_map,
    build_report,
    declare_entry,
    render_markdown,
    verify_entry,
)

REPO = Path(__file__).resolve().parents[3]
MAP_PATH = REPO / "ai_service" / "config" / "source_identity_map.json"

TFDA_CSV = REPO / "test_results" / "s2-tfda-20261102" / "20_2.csv"
USDA_JSON = REPO / "test_results" / "s2-usda-foundation-20261029" / \
    "FoodData_Central_foundation_food_json_2026-10-29.json"
CN_FILES = [REPO / "test_results" / "official-food-crawl-20261102" / "tool-batch-1.txt",
            REPO / "test_results" / "official-food-crawl-20261102" / "tool-batch-2.txt"]
HAS_ALL = TFDA_CSV.exists() and USDA_JSON.exists() and all(p.exists() for p in CN_FILES)

needs_sources = pytest.mark.skipif(not HAS_ALL, reason="本地来源原件缺失")


def tfda_record(**overrides):
    record = {
        "name": "胡蘿蔔",
        "aliasRaw": "紅蘿蔔,紅菜頭",
        "nameEn": "Carrot",
        "scientificName": None,
        "description": "樣品狀態:生; 前處理描述:去蒂及皮,混合均勻打碎",
        "dataCategory": "樣品基本資料",
        "category": "蔬菜類",
        "ndbNumber": None,
        "locator": "test",
    }
    record.update(overrides)
    return record


# ---------------------------------------------------------------- 声明结构

def test_map_file_declares_seven_columns_and_rules():
    assert MAP_PATH.exists(), "身份声明文件应已生成"
    identity_map = json.loads(MAP_PATH.read_text(encoding="utf-8"))
    assert identity_map["schemaVersion"] == "source-identity-map/v1"
    assert len(identity_map["entries"]) > 0
    assert "noNumericComparison" in identity_map["rules"]
    assert len(identity_map["rules"]) >= 5
    for entry in identity_map["entries"]:
        declared = entry["declared"]
        for field in ("officialCode", "originalName", "aliases", "englishName",
                      "scientificName", "productForm", "processingState"):
            assert field in declared, f"{entry['entryId']} 缺少声明字段 {field}"


def test_required_columns_are_the_agreed_seven():
    assert REQUIRED_COLUMNS == ("来源", "原始名", "别名", "学名/官方名",
                                "加工状态", "官方编号", "匹配状态")


def test_unmatched_is_explicit_and_not_filled():
    """找不到编号时判「未匹配」，且不填充任何声称值。"""
    entry = declare_entry("tw-tfda", "NO-SUCH-CODE", None)
    result = verify_entry(entry, {})

    assert result["matchStatus"] == "unmatched"
    assert result["matchLabel"] == MATCH_LABELS["unmatched"] == "未匹配"
    assert result["declared"] is None
    assert "不填充" in result["reason"]


# ---------------------------------------------------------------- 证据不一致

def test_fabricated_scientific_name_is_mismatch():
    """TFDA 没有学名字段：手工补一个学名必须被判成不一致，而不是静默通过。"""
    record = tfda_record()
    entry = declare_entry("tw-tfda", "E0200101", record)
    assert entry["declared"]["scientificNameStatus"] == "not_provided"

    entry["declared"]["scientificName"] = "Daucus carota"
    result = verify_entry(entry, {"E0200101": record})

    assert result["matchStatus"] == "mismatch"
    assert any("学名" in diff for diff in result["diffs"])
    assert any("疑似猜测填充" in diff for diff in result["diffs"])


def test_processing_state_drift_is_mismatch():
    record = tfda_record(name="白玉米", description="樣品狀態:生; 前處理描述:取玉米粒")
    entry = declare_entry("tw-tfda", "A0400101", record)
    assert entry["declared"]["processingState"]["生熟"] == ["生"]

    entry["declared"]["processingState"]["干鲜"] = ["干"]
    result = verify_entry(entry, {"A0400101": record})

    assert result["matchStatus"] == "mismatch"
    assert any("processingState.干鲜" in diff for diff in result["diffs"])


def test_verified_when_declaration_matches_source():
    record = tfda_record()
    entry = declare_entry("tw-tfda", "E0200101", record)
    result = verify_entry(entry, {"E0200101": record})

    assert result["matchStatus"] == "verified"
    assert result["matchLabel"] == MATCH_LABELS["verified"] == "已核"
    assert result["diffs"] == []


# ---------------------------------------------------------------- 别名口径

def test_cn_parentheses_are_not_aliases():
    """CN 圆括号是状态/口感，方括号才是别名（docs/170 §1 的「栗面」不是品种）。"""
    paren = declare_entry("cn-cfcd-nlc", "435", {
        "name": "南瓜(栗面)", "aliasRaw": None, "nameEn": None, "scientificName": None,
        "description": None, "dataCategory": "单条记录", "category": None,
        "ndbNumber": None, "locator": "test",
    })
    bracket = declare_entry("cn-cfcd-nlc", "473", {
        "name": "菠菜[赤根菜](鲜)", "aliasRaw": None, "nameEn": None,
        "scientificName": None, "description": None, "dataCategory": "单条记录",
        "category": None, "ndbNumber": None, "locator": "test",
    })

    assert paren["declared"]["aliases"] == []
    assert bracket["declared"]["aliases"] == ["赤根菜"]
    # 圆括号里的「鲜」仍要作为干鲜状态被读到
    assert bracket["declared"]["processingState"]["干鲜"] == ["鲜"]


def test_cn_official_code_is_not_guessed():
    entry = declare_entry("cn-cfcd-nlc", "292", {
        "name": "玉米(鲜)", "aliasRaw": None, "nameEn": None, "scientificName": None,
        "description": "食物类：谷类及制品", "dataCategory": "单条记录",
        "category": "谷类及制品", "ndbNumber": None, "locator": "test",
    })

    assert entry["declared"]["officialCode"] is None
    assert entry["declared"]["officialCodeStatus"] == "not_provided"
    assert entry["declared"]["stateEvidence"]["localPageId"] == "292"


# ---------------------------------------------------------------- 真实来源闭环

@pytest.fixture(scope="module")
def real_report():
    identity_map = build_map()
    return identity_map, build_report(identity_map)


@needs_sources
def test_tfda_closes_the_loop(real_report):
    _, report = real_report
    tfda = report["closure"]["tw-tfda"]

    assert tfda["closedLoop"] is True
    assert tfda["verified"] == tfda["entries"] == 17
    assert tfda["unmatched"] == 0 and tfda["mismatch"] == 0
    for name in CORE_DIMENSIONS:
        assert tfda["fieldForm"][name] == "field"
    # 学名是真实缺口，必须显式列出，不能因为闭环就隐藏
    assert any("学名" in gap for gap in tfda["dimensionGaps"])


@needs_sources
def test_other_sources_report_field_gaps_instead_of_guessing(real_report):
    _, report = real_report
    closure = report["closure"]

    assert closure["cn-cfcd-nlc"]["closedLoop"] is False
    assert any("官方编号" in gap for gap in closure["cn-cfcd-nlc"]["dimensionGaps"])
    assert closure["us-usda-fdc"]["closedLoop"] is False
    assert closure["us-usda-fdc"]["fieldForm"]["加工状态"] == "text_only"
    assert any("别名" in gap for gap in closure["us-usda-fdc"]["dimensionGaps"])


@needs_sources
def test_scientific_name_only_where_source_provides_it(real_report):
    _, report = real_report
    owners = {entry["source"] for entry in report["entries"]
              if (entry["declared"] or {}).get("scientificName")}
    assert owners <= {"us-usda-fdc"}
    for entry in report["entries"]:
        declared = entry["declared"] or {}
        if declared.get("scientificNameStatus") == "not_provided":
            assert declared.get("scientificName") in (None, "")


# ---------------------------------------------------------------- 不产出数值比较

@needs_sources
def test_no_numeric_comparison_is_produced(real_report):
    _, report = real_report

    assert report["summary"]["quantitativeComparisons"] == 0
    assert report["summary"]["pairsWithSameFoodConfirmed"] == 0
    assert "跨来源数值比较结论" in report["notProduced"]
    for pair in report["pairs"]:
        assert pair["quantitativeComparison"] is False
        assert pair["sameFoodConfirmed"] is False
        assert pair["identityConclusion"].startswith(("未建立对应", "可能对应"))
        assert pair["blockers"], "每对都必须写清阻断项，不能只给结论"


@needs_sources
def test_markdown_table_has_all_columns(real_report):
    _, report = real_report
    text = render_markdown(report)

    assert "| " + " | ".join(REQUIRED_COLUMNS) + " |" in text
    assert "不产出跨来源数值比较结论" in text
    for source in SOURCES:
        assert source in text


# ---------------------------------------------------------------- 可重放

@needs_sources
def test_map_and_audit_are_replayable(real_report):
    identity_map, _ = real_report
    assert build_map() == identity_map


def test_every_source_declares_field_form():
    for source in SOURCES:
        assert set(FIELD_FORM[source]) == {
            "官方编号", "原始名", "别名", "官方英文名", "学名", "加工状态"}
        assert set(FIELD_FORM[source].values()) <= {"field", "text_only", "not_provided"}


def test_closure_requires_core_fields_at_source_level():
    """核心三项缺字段时不闭环，即便每条记录都「已核」。"""
    results = [{"source": "cn-cfcd-nlc", "matchStatus": "verified",
                "sourceRecord": {"officialCode": None, "originalName": "玉米(鲜)",
                                 "aliases": [], "englishName": None,
                                 "scientificName": None,
                                 "processingState": {"生熟": [], "干鲜": ["鲜"],
                                                     "保存状态": []}}}]
    info = audit_closure("cn-cfcd-nlc", results)

    assert info["closedLoop"] is False
    assert any("官方编号" in gap for gap in info["dimensionGaps"])
