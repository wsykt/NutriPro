# -*- coding: utf-8 -*-
"""S2.0 来源字段字典的正反例（docs/164）。

要点：
1. 每个字段都有依据，依据都能追到 URL
2. 原件摘要没取就是没取，显式记为 warning，不假装有 hash
3. USDA 的 `lab_method` 按成分挂，不等于"这条值是测出来的"
4. TFDA 没有方法列 —— 方法未知
5. **方法未知 ≠ 方法不同**：跨来源比较默认 unknown
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.food_source_dictionary import (  # noqa: E402
    EVIDENCE,
    FIELD_TO_CONCEPT_CANDIDATES,
    METHOD_AVAILABILITY,
    TFDA_DATASET,
    TFDA_FIELDS,
    USDA_DATA_TYPE_VALUES,
    USDA_DATASETS,
    USDA_TABLES,
    errors_only,
    inventory,
    method_evidence_for,
    validate,
)
from services.food_mapping import method_comparability  # noqa: E402


# ---------------------------------------------------------------- 1. 字段都有依据

def test_dictionary_has_no_errors():
    problems = validate()
    assert errors_only(problems) == []


def test_every_field_has_a_definition_and_origin():
    for table, spec in USDA_TABLES.items():
        for field, meta in spec["fields"].items():
            assert meta["def"], f"{table}.{field} 缺定义"
            assert meta["origin"] in EVIDENCE, f"{table}.{field} 依据未知"
    for field, meta in TFDA_FIELDS.items():
        assert meta["def"], f"TFDA.{field} 缺定义"
        assert meta["origin"] in EVIDENCE


def test_every_evidence_has_a_url():
    for key, ev in EVIDENCE.items():
        assert ev["url"].startswith("https://"), key
        assert ev["retrievedAt"], key


def test_missing_hash_is_reported_not_hidden():
    """没下载原件 → 摘要为空，必须显式警告，不能留空当"已取"。"""
    warnings = [p for p in validate() if p.get("warning")]
    assert warnings, "未下载原件时应当有警告"
    assert all(p["code"] == "W_EVIDENCE_NO_HASH" for p in warnings)
    assert all(EVIDENCE[k]["sha256"] is None for k in EVIDENCE)


# ---------------------------------------------------------------- 2. 数据类型不混用

def test_usda_data_types_are_distinct_values():
    """适配器必须按 food.data_type 分流，不能把 Branded 混进 Foundation。"""
    assert "Foundation" in USDA_DATA_TYPE_VALUES
    assert "Branded" in USDA_DATA_TYPE_VALUES
    assert len(set(USDA_DATA_TYPE_VALUES)) == len(USDA_DATA_TYPE_VALUES)
    assert USDA_TABLES["food"]["fields"]["data_type"]["origin"] == "usda_field_pdf"


def test_sr_legacy_is_marked_frozen_not_suitable_first():
    sr = USDA_DATASETS["sr_legacy"]
    assert sr["updating"] is False
    assert "will not be updated" in sr["whyNotFirst"]
    # 但也不说"不适用"
    assert "年代旧不自动等于不适用" in sr["whyNotFirst"]


def test_foundation_is_the_first_batch():
    assert USDA_DATASETS["foundation"]["updating"] is True
    assert "whyThisFirst" in USDA_DATASETS["foundation"]


# ---------------------------------------------------------------- 3. lab_method 是按成分挂的

def test_lab_method_caveat_is_recorded():
    """有 lab_method 不等于这条值是测出来的。"""
    caveat = USDA_TABLES["lab_method"]["caveat"]
    assert "按成分" in caveat
    assert "derivation_id" in caveat


def test_derivation_id_is_separate_from_lab_method():
    """derivation_id 按值挂，lab_method 按成分挂 —— 两个字段都要保留。"""
    assert "derivation_id" in USDA_TABLES["food_nutrient"]["fields"]
    assert "lab_method_id" in USDA_TABLES["lab_method_nutrient"]["fields"]


def test_analytical_and_lab_method_are_both_required():
    """只有 analytical + 有 lab_method 才谈得上方法记录；但仍不给具体方法名。"""
    ok = method_evidence_for("us-usda-fdc", "A", True)
    assert ok["evidence"], "analytical 且有 lab_method 时应有证据定位"
    # 但方法名不能预设成某个 AOAC 编号
    assert ok["method"] is None
    assert "不能预设为某个 AOAC 编号" in ok["note"]
    assert ok["recordPresent"] is True
    assert ok["recordPresent"] is True

    not_analytical = method_evidence_for("us-usda-fdc", "C", True)
    assert not_analytical["method"] is None and not_analytical["evidence"] is None

    no_lab_method = method_evidence_for("us-usda-fdc", "A", False)
    assert no_lab_method["evidence"] is None


# ---------------------------------------------------------------- 4. TFDA 没有方法列

def test_tfda_has_no_method_field():
    joined = " ".join(TFDA_FIELDS)
    for word in ("方法", "method", "Method"):
        assert word not in joined
    assert METHOD_AVAILABILITY["tw-tfda"]["available"] is False


def test_tfda_has_sample_count_and_sd_but_not_method():
    """有樣本數与標準差，不等于有方法。"""
    assert "樣本數" in TFDA_FIELDS
    assert "標準差" in TFDA_FIELDS
    assert METHOD_AVAILABILITY["tw-tfda"]["assayMethod"] is None


def test_tfda_basis_columns_are_not_interchangeable():
    """「每單位含量」不是「每100克含量」，不能混用。"""
    assert "每100克含量" in TFDA_FIELDS
    assert "每單位含量" in TFDA_FIELDS
    assert "不能与「每100克含量」混用" in TFDA_FIELDS["每單位含量"]["note"]


def test_tfda_waste_rate_is_not_edible_portion():
    """廢棄率是废弃率，不是食部。"""
    assert "不是食部" in TFDA_FIELDS["廢棄率"]["note"]


def test_tfda_has_no_semantic_version():
    """TFDA 没有版本号，只能按文件 hash 定版本。"""
    assert "没有语义化版本号" in TFDA_DATASET["versionNote"]
    assert "文件 hash" in TFDA_DATASET["versionNote"]


def test_tfda_is_long_format():
    assert "长表" in TFDA_DATASET["structureNote"]
    assert "整合編號" in TFDA_FIELDS


# ---------------------------------------------------------------- 5. 方法未知 ≠ 方法不同

def test_cross_source_method_is_unknown_not_different():
    """国内方法未知 + USDA 有方法记录 → unknown，**不是** different。"""
    cn = method_evidence_for("cn-cfcd-nlc")
    usda = method_evidence_for("us-usda-fdc", "A", True)
    assert cn["method"] is None
    result = method_comparability(cn, usda)
    assert result["status"] == "unknown"
    assert "未知不等于不同" in result["reason"]


def test_tfda_vs_usda_is_also_unknown():
    tw = method_evidence_for("tw-tfda")
    usda = method_evidence_for("us-usda-fdc", "A", True)
    assert method_comparability(tw, usda)["status"] == "unknown"


def test_no_prebuilt_method_claims_in_dictionary():
    """字典里不能预设"USDA 的总纤维都标了某种 AOAC 方法"。"""
    import json
    blob = json.dumps({"tables": USDA_TABLES, "avail": METHOD_AVAILABILITY},
                      ensure_ascii=False)
    assert "991.43" not in blob
    assert "985.29" not in blob


# ---------------------------------------------------------------- 6. 清单与候选

def test_inventory_records_no_download():
    inv = inventory()
    assert inv["noDataDownloaded"] is True
    assert inv["sources"]["us-usda-fdc"]["fileHashStatus"] == "not_downloaded"
    assert inv["sources"]["tw-tfda"]["fileHashStatus"] == "not_downloaded"
    assert inv["sources"]["cn-cfcd-nlc"]["alreadyIngested"] is True


def test_candidate_concepts_only_use_registered_concepts():
    from services.food_mapping import CONCEPTS
    for dataset, table in FIELD_TO_CONCEPT_CANDIDATES.items():
        for name, concepts in table.items():
            for concept in concepts:
                assert concept in CONCEPTS, f"{dataset}/{name} 用了未登记概念 {concept}"


def test_carbohydrate_candidates_keep_two_options():
    """USDA 的 by difference 与 by summation 是两个概念，不能合并。"""
    usda = FIELD_TO_CONCEPT_CANDIDATES["us-usda-fdc"]
    assert usda["Carbohydrate, by difference"] == ["carbohydrate_by_difference"]
    assert usda["Carbohydrate, by summation"] == ["carbohydrate_available"]


def test_fiber_components_have_usda_sources():
    """USDA 确实分别提供可溶/不溶 —— 这正好是"合法共存"的真实场景。"""
    usda = FIELD_TO_CONCEPT_CANDIDATES["us-usda-fdc"]
    assert "Fiber, soluble" in usda
    assert "Fiber, insoluble" in usda
    assert usda["Fiber, total dietary"] == ["dietary_fiber_total"]


def test_vitamin_a_keeps_rae_and_iu_separately():
    usda = FIELD_TO_CONCEPT_CANDIDATES["us-usda-fdc"]
    assert usda["Vitamin A, RAE"] == ["vitamin_a_rae"]
    # IU 不是 RE/RAE，候选留空而不是硬塞
    assert usda["Vitamin A, IU"] == []
