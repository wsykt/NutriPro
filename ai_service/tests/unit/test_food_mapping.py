# -*- coding: utf-8 -*-
"""S1.1 成分语义映射的正反例（docs/163）。

六条验收：
1. 31 个标签逐项有处理结果，无静默丢弃
2. 未确定项保持未确定，不凑成"31/31 精确"
3. 总纤维与分项不能互换或自动补值
4. 同名不同定义、同概念不同单位分别处理
5. 映射版本变化 → 相关审核与派生缓存失效，原始观察不变
6. 映射完成仍不改 pending 与 activation_allowed
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.food_mapping as fm  # noqa: E402
from services.food_field_review import (  # noqa: E402
    blank_field_review,
    is_stale,
    seal_review,
)
from services.food_mapping import (  # noqa: E402
    CONCEPTS,
    MAPPINGS,
    MAPPING_VERSION,
    aggregation_guard,
    apply_mappings,
    component_definition_for_review,
    composition_probe,
    derived_value_not_supported,
    diff_mappings,
    evidence_for,
    fiber_guard,
    mapping_fingerprint,
    mapping_report,
    method_comparability,
    summary,
    undetermined,
    unmapped_baseline,
    validate,
)
from services.food_staging import init_schema  # noqa: E402

import sqlite3  # noqa: E402

LABELS = [m["labelRaw"] for m in MAPPINGS]


def by_label(label: str) -> dict:
    return next(m for m in MAPPINGS if m["labelRaw"] == label)


def make_staging_db(tmp_path, observations=()):
    """建一个最小 staging 库：一条食物 + 给定观察。"""
    db = tmp_path / "staging.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    conn.execute(
        """INSERT INTO source_dataset (dataset_id, name, independence_status, created_at)
           VALUES ('cn-cfcd-nlc','测试平台','unknown','2026-11-02T00:00:00+00:00')""")
    conn.execute(
        """INSERT INTO source_food
           (source_food_id, dataset_id, source_record_id, content_version, batch_id,
            source_url, food_name_raw, review_status, activation_allowed, created_at)
           VALUES ('f1','cn-cfcd-nlc','473','cv-test','b1','u','菠菜',
                   'pending',0,'2026-11-02T00:00:00+00:00')""")
    for index, (label, amount, value, unit, status) in enumerate(observations, start=1):
        definition_id = f"cn-cfcd-nlc:{label}"
        conn.execute(
            """INSERT INTO nutrient_definition
               (definition_id, dataset_id, label_raw, is_nutrient_content,
                definition_version, created_at)
               VALUES (?,?,?,?,?,?)""",
            (definition_id, "cn-cfcd-nlc", label, 1, "v1",
             "2026-11-02T00:00:00+00:00"))
        conn.execute(
            """INSERT INTO nutrient_observation
               (observation_id, batch_id, source_food_id, definition_id,
                content_version, amount_raw, value_text, unit, value_status,
                source_locator, review_status, activation_allowed, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"o{index}", "b1", "f1", definition_id, "cv-test", amount, value,
             unit, status, f"L{20 + index}", "pending", 0,
             "2026-11-02T00:00:00+00:00"))
    conn.commit()
    conn.close()
    return db


def snapshot_observations(db) -> list:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        """SELECT observation_id, amount_raw, value_text, unit, value_status,
                  source_locator, review_status, activation_allowed
           FROM nutrient_observation ORDER BY observation_id""")]
    conn.close()
    return rows


# ---------------------------------------------------------------- 1. 无静默丢弃

def test_all_31_labels_have_a_result():
    """31 个标签逐项有结论，一个不落。"""
    assert len(MAPPINGS) == 31
    assert len(set(LABELS)) == 31
    assert validate(MAPPINGS) == []


def test_every_label_is_accounted_for_against_source():
    """与来源标签清单对账：多一个少一个都要报。"""
    assert validate(MAPPINGS, expected_labels=LABELS) == []

    # 来源里多出一个标签，却没有映射 → 漏映射
    extra = LABELS + ["不存在的标签"]
    problems = validate(MAPPINGS, expected_labels=extra)
    assert any(p["code"] == "E_LABEL_UNMAPPED" for p in problems)

    # 来源里少一个标签，映射里却有 → 映射了不存在的东西
    fewer = LABELS[:-1]
    problems = validate(MAPPINGS, expected_labels=fewer)
    assert any(p["code"] == "E_LABEL_UNKNOWN" for p in problems)


def test_no_mapping_is_left_as_undefined():
    """不允许出现"没处理"的标签 —— 未确定也要写明为什么。"""
    assert all(m["itemType"] != "undefined" for m in MAPPINGS)
    assert all(m["relation"] in ("exact", "broader", "narrower", "undetermined")
               for m in MAPPINGS)


# ---------------------------------------------------------------- 2. 未确定保持未确定

def test_undetermined_are_not_forced_to_exact():
    """不凑 31/31 精确：四项明确停在未确定。"""
    stats = summary()
    assert stats["undetermined"] == 4
    assert stats["exact"] == 27

    labels = {u["labelRaw"] for u in undetermined()}
    assert labels == {"碳水化合物(CHO)", "维生素A(Vitamin)", "α-TE", "合计(Total)"}


def test_undetermined_has_reason_and_candidates():
    """未确定项必须写清歧义在哪、候选是什么、需要什么证据。"""
    for item in undetermined():
        assert item["ambiguityReason"]
        assert item["candidateConcepts"]
        assert item["whatWouldResolve"]


def test_undetermined_cannot_carry_a_single_concept():
    """标为未确定却给唯一概念 → 校验拒绝（二者矛盾）。"""
    bad = dict(by_label("α-TE"))
    bad["canonicalConcept"] = "vitamin_e_alpha_te"
    problems = validate([bad], expected_labels=["α-TE"])
    assert any(p["code"] == "E_UNDETERMINED_WITH_CONCEPT" for p in problems)


def test_undetermined_without_reason_is_rejected():
    bad = dict(by_label("维生素A(Vitamin)"))
    bad["ambiguityReason"] = None
    problems = validate([bad], expected_labels=["维生素A(Vitamin)"])
    assert any(p["code"] == "E_UNDETERMINED_WITHOUT_REASON" for p in problems)


def test_exact_without_concept_is_rejected():
    bad = dict(by_label("钙(Ca)"))
    bad["canonicalConcept"] = None
    problems = validate([bad], expected_labels=["钙(Ca)"])
    assert any(p["code"] == "E_EXACT_WITHOUT_CONCEPT" for p in problems)


# ---------------------------------------------------------------- 3. 纤维三项

def test_three_fiber_concepts_exist_separately():
    """总 / 可溶 / 不溶 是三个概念，不是一个概念的别名。"""
    for concept in ("dietary_fiber_total", "dietary_fiber_soluble",
                    "dietary_fiber_insoluble"):
        assert concept in CONCEPTS
    assert CONCEPTS["dietary_fiber_total"]["label"] != \
        CONCEPTS["dietary_fiber_insoluble"]["label"]


def test_total_fiber_maps_only_to_total():
    """来源的「总膳食纤维」只能映射到总纤维，不能落到分项上。"""
    mapping = by_label("总膳食纤维(Dietary fiber)")
    assert mapping["canonicalConcept"] == "dietary_fiber_total"
    assert mapping["relation"] == "exact"


def test_components_have_no_source_label():
    """可溶/不溶没有来源标签 —— 概念可以建，观察值不能补。"""
    assert CONCEPTS["dietary_fiber_soluble"]["hasSourceLabel"] is False
    assert CONCEPTS["dietary_fiber_insoluble"]["hasSourceLabel"] is False


def test_fabricated_fiber_component_is_caught():
    """来源没有分项标签，却出现了分项观察 → 无来源支撑的生成。"""
    ok = [{"sourceFoodId": "f1", "labelRaw": "总膳食纤维(Dietary fiber)", "value": "5.0"}]
    result = fiber_guard(ok)
    assert result["ok"] is True

    bad = ok + [{"sourceFoodId": "f1", "labelRaw": "不溶性膳食纤维", "value": "3.0"}]
    result = fiber_guard(bad)
    assert result["ok"] is False
    assert result["unsourced"][0]["code"] == "E_FIBER_COMPONENT_UNSOURCED"
    assert result["unsourced"][0]["concept"] == "dietary_fiber_insoluble"


# 有些来源本来就分别提供总量和分项 —— 共存不是编造
THREE_FIBER_MAPPINGS = [
    {"labelRaw": "Total dietary fiber", "canonicalConcept": "dietary_fiber_total"},
    {"labelRaw": "Soluble fiber", "canonicalConcept": "dietary_fiber_soluble"},
    {"labelRaw": "Insoluble fiber", "canonicalConcept": "dietary_fiber_insoluble"},
]


def test_real_coexistence_of_fiber_total_and_components_is_allowed():
    """真实来源同时给总量与分项 → 允许，分别保存，不合并、不报错。"""
    observations = [
        {"sourceFoodId": "f1", "labelRaw": "Total dietary fiber", "value": "5.0"},
        {"sourceFoodId": "f1", "labelRaw": "Soluble fiber", "value": "2.0"},
        {"sourceFoodId": "f1", "labelRaw": "Insoluble fiber", "value": "3.0"},
    ]
    result = fiber_guard(observations, THREE_FIBER_MAPPINGS)
    assert result["ok"] is True
    assert result["unsourced"] == []
    assert len(result["coexistence"]) == 1
    assert result["coexistence"][0]["concepts"] == [
        "dietary_fiber_insoluble", "dietary_fiber_soluble", "dietary_fiber_total"]
    # 2 + 3 == 5，没有待核差异
    assert result["pendingDifferences"] == []


def test_fiber_total_mismatch_is_pending_not_an_error():
    """总量与分项之和不一致 → 记待核差异，不自动修正，也不判错。"""
    observations = [
        {"sourceFoodId": "f1", "labelRaw": "Total dietary fiber", "value": "5.0"},
        {"sourceFoodId": "f1", "labelRaw": "Soluble fiber", "value": "1.0"},
        {"sourceFoodId": "f1", "labelRaw": "Insoluble fiber", "value": "1.0"},
    ]
    result = fiber_guard(observations, THREE_FIBER_MAPPINGS)
    assert result["ok"] is True, "不一致不是错误，只是待核"
    assert len(result["pendingDifferences"]) == 1
    diff = result["pendingDifferences"][0]
    assert diff["code"] == "E_FIBER_TOTAL_MISMATCH_PENDING"
    assert diff["difference"] == 3.0
    assert "不自动修正" in diff["detail"]


def test_missing_fiber_components_are_not_zero_filled():
    """只给总量时，分项不能补 0，也不能凭空出现。"""
    observations = [
        {"sourceFoodId": "f1", "labelRaw": "Total dietary fiber", "value": "5.0"},
    ]
    result = fiber_guard(observations, THREE_FIBER_MAPPINGS)
    assert result["ok"] is True
    assert result["coexistence"] == []
    # 守卫不生成任何东西：输入 1 条，就只处理 1 条
    assert result["pendingDifferences"] == []


def test_derived_values_are_explicitly_unsupported():
    """需要计算时另存派生结果（记录输入/公式/条件）；当前阶段显式不支持。"""
    result = derived_value_not_supported("total - components")
    assert result["status"] == "unsupported_in_this_stage"
    assert result["code"] == "E_DERIVED_NOT_SUPPORTED_YET"


def test_total_and_children_cannot_be_summed():
    """合计与分项一起求和 → 算两遍，守卫拒绝。"""
    problems = aggregation_guard(
        ["fatty_acid_total", "fatty_acid_sfa", "fatty_acid_mufa"])
    assert problems and problems[0]["code"] == "E_DOUBLE_COUNTING"

    assert aggregation_guard(["fatty_acid_sfa", "fatty_acid_mufa"]) == []


# ---------------------------------------------------------------- 4. 同名不同定义 / 同概念不同单位

def test_same_unit_different_concept_is_not_summed():
    """胡萝卜素与维生素A都是 μg，但是两个量，不能相加。"""
    carotene = by_label("胡萝卜素(Carotene)")
    vitamin_a = by_label("维生素A(Vitamin)")
    assert carotene["unitExpected"] == vitamin_a["unitExpected"] == "μg"
    assert carotene["canonicalConcept"] != vitamin_a["canonicalConcept"]
    assert carotene["canonicalConcept"] == "carotene_total"
    assert vitamin_a["relation"] == "undetermined"


def test_same_concept_family_different_unit_systems():
    """维生素A 用当量体系，矿物质用质量体系 —— 单位体系不同不可混算。"""
    assert by_label("维生素A(Vitamin)")["unitSystem"] == "equivalent"
    assert by_label("α-TE")["unitSystem"] == "equivalent"
    assert by_label("钙(Ca)")["unitSystem"] == "mass"
    assert by_label("钙(Ca)")["unitSystem"] != by_label("α-TE")["unitSystem"]


def test_energy_is_unit_conversion_not_method_equivalence():
    """kJ→kcal 是单位换算，不代表能量计算方法等价。"""
    energy = by_label("能量(Energy)")
    assert energy["unitSystem"] == "energy"
    assert energy["unitExpected"] == "kJ"
    assert "不代表能量计算方法等价" in energy["notes"]


def test_edible_portion_is_attribute_not_nutrient():
    """食部是属性，不能当营养含量参与合计或画图。"""
    edible = by_label("食部(Edible)")
    assert edible["itemType"] == "food_attribute"
    assert edible["unitSystem"] == "percent"
    assert CONCEPTS[edible["canonicalConcept"]]["family"] == "attribute"


def test_group_total_is_not_a_nutrient_content():
    """合计是汇总项，即使概念清楚也不能当独立营养素。"""
    total = by_label("合计(Total)")
    assert total["itemType"] == "group_total"
    assert total["relation"] == "undetermined"


# ---------------------------------------------------------------- 4b. 方法未知 ≠ 方法不同

def test_method_unknown_is_not_different():
    """一边有方法证据、一边没有 → unknown，**不是** different。"""
    known = {"method": "AOAC 991.43", "evidence": "https://example.test/method"}
    assert method_comparability(known, None)["status"] == "unknown"
    assert method_comparability(None, known)["status"] == "unknown"
    assert method_comparability(None, None)["status"] == "unknown"


def test_method_different_requires_evidence_on_both_sides():
    """两边都有证据且确实不一致，才判 different。"""
    a = {"method": "AOAC 991.43", "evidence": "doc-a"}
    b = {"method": "AOAC 985.29", "evidence": "doc-b"}
    result = method_comparability(a, b)
    assert result["status"] == "different"
    # 只说"可能影响结果"，不断言数值必然不同
    assert "不能断言数值必然不同" in result["reason"]


def test_method_same_requires_evidence():
    """同名方法但缺证据 → 仍是 unknown。"""
    a = {"method": "AOAC 991.43", "evidence": "doc-a"}
    b = {"method": "AOAC 991.43", "evidence": ""}
    assert method_comparability(a, b)["status"] == "unknown"
    assert method_comparability(a, {"method": "AOAC 991.43",
                                    "evidence": "doc-b"})["status"] == "same"


def test_no_hardcoded_method_claims():
    """不得预先写死"USDA 的总纤维都标了某种 AOAC 方法"。"""
    fiber = by_label("总膳食纤维(Dietary fiber)")
    assert fiber["methodBasis"] is None
    assert fiber["methodEvidence"] is None


# ---------------------------------------------------------------- 4c. 上下文证据

def test_evidence_records_group_title_as_valid_context():
    """分组标题本身就是有效证据，不能只认孤立标签。"""
    result = evidence_for("合计(Total)")
    types = {e["type"] for e in result["obtained"]}
    assert "group_title" in types
    assert any(e["text"] == "脂肪酸" for e in result["obtained"])
    # 但仅凭分组标题不够，表头与脚注仍待补
    assert {e["type"] for e in result["stillNeeded"]} == {"table_header", "footnote"}


def test_evidence_lists_alternatives_not_only_full_label():
    """α-TE 不能只等"完整标签"，还要列字典与官方定义等渠道。"""
    types = {e["type"] for e in evidence_for("α-TE")["stillNeeded"]}
    assert "component_dictionary" in types
    assert "official_definition" in types
    assert len(types) >= 3


def test_vitamin_a_keeps_re_and_rae_separate():
    """未核前 RE 与 RAE 分别保留，不互换。"""
    a = by_label("维生素A(Vitamin)")
    assert a["relation"] == "undetermined"
    assert set(a["candidateConcepts"]) == {"vitamin_a_re", "vitamin_a_rae"}
    assert CONCEPTS["vitamin_a_re"]["canonicalUnit"] != \
        CONCEPTS["vitamin_a_rae"]["canonicalUnit"]


# ---------------------------------------------------------------- 4d. 成分加总只能发现异常

def test_composition_probe_cannot_prove_by_difference():
    """CHO ≈ 残差只能说"与差减法相容"，不能证明。"""
    observations = [
        {"sourceFoodId": "f1", "labelRaw": "水分(Water)", "value": "71.3"},
        {"sourceFoodId": "f1", "labelRaw": "蛋白质(Protein)", "value": "4.0"},
        {"sourceFoodId": "f1", "labelRaw": "脂肪(Fat)", "value": "1.2"},
        {"sourceFoodId": "f1", "labelRaw": "灰分(Ash)", "value": "0.7"},
        {"sourceFoodId": "f1", "labelRaw": "碳水化合物(CHO)", "value": "22.8"},
    ]
    result = composition_probe(observations)
    assert result["results"][0]["verdict"] == "consistent_with_by_difference"
    assert "不能单独证明" in result["cannotProve"]
    # 概念仍然是未确定 —— 对照结果不改变映射
    assert by_label("碳水化合物(CHO)")["relation"] == "undetermined"


def test_composition_probe_reports_insufficient_instead_of_zero():
    """缺项时算不了，不是 0。"""
    observations = [
        {"sourceFoodId": "f1", "labelRaw": "水分(Water)", "value": "71.3"},
        {"sourceFoodId": "f1", "labelRaw": "碳水化合物(CHO)", "value": "22.8"},
    ]
    result = composition_probe(observations)
    assert result["results"][0]["verdict"] == "insufficient_data"
    assert result["summary"]["insufficient"] == 1


# ---------------------------------------------------------------- 5. 版本变化 → 失效

def test_mapping_version_change_invalidates_review_fingerprint(monkeypatch):
    """映射版本一变，成分定义快照就变 → 旧审核失效。"""
    context_v1 = {
        "values": {"protein": 2.6},
        "componentDefinition": component_definition_for_review("蛋白质(Protein)"),
    }
    review = blank_field_review("蛋白质", 2.6)
    seal_review(review, context_v1)
    assert is_stale(review, context_v1) is False

    monkeypatch.setattr(fm, "MAPPING_VERSION", "map/v2")
    context_v2 = {
        "values": {"protein": 2.6},
        "componentDefinition": component_definition_for_review("蛋白质(Protein)"),
    }
    assert is_stale(review, context_v2) is True


def test_mapping_change_invalidates_cache_but_not_observations(tmp_path, monkeypatch):
    """版本变化：派生缓存作废，原始观察一条不动。"""
    db = make_staging_db(tmp_path, observations=[
        ("蛋白质(Protein)", "2.6g", "2.6", "g", "reported"),
        ("总膳食纤维(Dietary fiber)", "", None, "g", "blank"),
    ])
    before = snapshot_observations(db)

    first = apply_mappings(db, "cn-cfcd-nlc")
    assert first["status"] == "ok"

    # 先造一条有效缓存
    conn = sqlite3.connect(str(db))
    conn.execute(
        """INSERT INTO derived_cache (cache_key, mapping_version, payload, valid, built_at)
           VALUES ('demo', ?, '{}', 1, '2026-11-02T00:00:00+00:00')""", (MAPPING_VERSION,))
    conn.commit()
    conn.close()

    monkeypatch.setattr(fm, "MAPPING_VERSION", "map/v2")
    second = apply_mappings(db, "cn-cfcd-nlc")
    assert second["status"] == "ok"
    assert second["invalidatedCacheRows"] == 1

    after = snapshot_observations(db)
    assert after == before, "映射不该改动任何观察行"

    conn = sqlite3.connect(str(db))
    valid = conn.execute("SELECT COUNT(*) FROM derived_cache WHERE valid=1").fetchone()[0]
    versions = [r[0] for r in conn.execute(
        "SELECT DISTINCT mapping_version FROM nutrient_mapping ORDER BY mapping_version")]
    conn.close()
    assert valid == 0
    assert set(versions) == {"map/v1", "map/v2"}


def test_reapplying_same_version_is_idempotent(tmp_path):
    db = make_staging_db(tmp_path)
    apply_mappings(db, "cn-cfcd-nlc")
    apply_mappings(db, "cn-cfcd-nlc")

    conn = sqlite3.connect(str(db))
    n = conn.execute("SELECT COUNT(*) FROM nutrient_mapping").fetchone()[0]
    actions = [r[0] for r in conn.execute(
        "SELECT action FROM mapping_version_log ORDER BY id")]
    conn.close()
    assert n == 31
    assert actions == ["applied", "reapplied"]


# ---------------------------------------------------------------- 6. 不改待审状态

def test_mapping_does_not_change_pending_or_activation(tmp_path):
    """映射完成后，观察仍是 pending、仍不可启用。"""
    db = make_staging_db(tmp_path, observations=[
        ("蛋白质(Protein)", "2.6g", "2.6", "g", "reported"),
        ("维生素A(Vitamin)", "0.0μg", "0.0", "μg", "zero"),
        ("碘(I)", "", None, "μg", "blank"),
    ])
    before = snapshot_observations(db)
    result = apply_mappings(db, "cn-cfcd-nlc")
    after = snapshot_observations(db)

    assert result["observationsNotPending"] == 0
    assert [r["review_status"] for r in after] == ["pending"] * 3
    assert [r["activation_allowed"] for r in after] == [0, 0, 0]
    assert after == before


def test_mapping_never_fills_missing_values(tmp_path):
    """缺失不会因为概念映射完成就补成 0。"""
    db = make_staging_db(tmp_path, observations=[
        ("总膳食纤维(Dietary fiber)", "", None, "g", "blank"),
    ])
    apply_mappings(db, "cn-cfcd-nlc")
    conn = sqlite3.connect(str(db))
    row = conn.execute(
        "SELECT value_text, value_status FROM nutrient_observation").fetchone()
    conn.close()
    assert row[0] is None and row[1] == "blank"


def test_report_states_undetermined_count(tmp_path):
    db = make_staging_db(tmp_path)
    apply_mappings(db, "cn-cfcd-nlc")
    report = mapping_report(db, "cn-cfcd-nlc")
    assert report["mappedLabels"] == 31
    assert report["undeterminedCount"] == 4
    assert report["byRelation"] == {"exact": 27, "undetermined": 4}


# ---------------------------------------------------------------- 版本差异

def test_diff_against_unmapped_baseline():
    diff = diff_mappings(unmapped_baseline(LABELS), MAPPINGS)
    assert diff["changedCount"] == 31
    assert diff["beforeCount"] == diff["afterCount"] == 31


def test_diff_reports_only_changed_fields():
    before = [dict(by_label("α-TE"), relation="exact",
                   canonicalConcept="vitamin_e_alpha_te")]
    after = [by_label("α-TE")]
    diff = diff_mappings(before, after)
    change = diff["changes"][0]
    assert change["labelRaw"] == "α-TE"
    assert "relation" in change["fields"]
    assert change["fields"]["relation"] == {"from": "exact", "to": "undetermined"}


def test_fingerprint_changes_when_relation_changes():
    base = by_label("钙(Ca)")
    changed = dict(base, relation="broader")
    assert mapping_fingerprint("cn-cfcd-nlc", base) != \
        mapping_fingerprint("cn-cfcd-nlc", changed)


def test_label_code_is_stable_not_positional():
    """标签编码按内容生成，不按序号 —— 重排不会错位。"""
    from services.food_mapping import label_code
    assert label_code("cn-cfcd-nlc", "钙(Ca)") == label_code("cn-cfcd-nlc", "钙(Ca)")
    assert label_code("cn-cfcd-nlc", "钙(Ca)") != label_code("cn-cfcd-nlc", "铁(Fe)")
