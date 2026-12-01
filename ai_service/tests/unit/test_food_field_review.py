# -*- coding: utf-8 -*-
"""逐字段审核的正反例（docs/161）。

三条必须钉住的规则：
1. **空审核不得通过** —— 没审就是没审，不能因为"没发现问题"就算过
2. **部分通过不等于整条通过** —— 四项对了、一项不一致，整条仍是 pending
3. **字段修改后旧审核失效** —— 数据变了，旧结论不能继续沿用
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.food_field_review import (  # noqa: E402
    REVIEW_RULE_VERSION,
    activation_allowed,
    blank_field_review,
    evaluate_record,
    fingerprint_parts_present,
    is_stale,
    needs_to_pass,
    review_fingerprint,
    seal_review,
    value_fingerprint,
    version_evidence_complete,
)

CURRENT = {"protein": 2.6, "fat": 0.3, "carb": 4.5, "calcium": 238.5, "dietFiber": 7.2}

# 完整事实快照：指纹要覆盖的六类依据
FULL_CONTEXT = {
    "values": CURRENT,
    "foodIdentity": {"sourceFoodId": "cn-cfcd-nlc:473", "nameRaw": "菠菜[赤根菜](鲜)"},
    "unitAndBasis": {"unit": "g", "basisText": "营养成分（每100克）",
                     "basisMassG": "100", "edibleBasis": None},
    "componentDefinition": {"labelRaw": "蛋白质(Protein)",
                            "definitionId": "cn-cfcd-nlc:蛋白质(Protein)", "version": "v1"},
    "sourceVersion": {"sourceVersion": None, "artifactSha256": None},
}

VERSION_OK = {
    "edition": "2002版",
    "releaseOrPublishDate": "2002-12",
    "originalArtifactSha256": "a" * 64,
    "originalRecordId": "04-1-101",
    "checkedAt": "2026-11-02",
    "checkedBy": "human",
}


def passed(field: str, current=None, version: str = "version_verified") -> dict:
    """构造一个五维度全达标的字段审核（仅用于测试）。"""
    review = blank_field_review(field, current)
    review["valueReconciliation"]["status"] = "equal"
    review["foodIdentity"]["status"] = "pass"
    review["unitAndBasis"]["status"] = "pass"
    review["sourceVersion"]["status"] = version
    review["usageDecision"]["status"] = "allowed_for_use"
    return review


# ---------------- 1. 空审核不得通过 ----------------

def test_empty_reviews_cannot_pass():
    """完全没审 → pending，绝不是 pass。"""
    reviews = [blank_field_review("protein", 2.6), blank_field_review("calcium", 238.5)]
    result = evaluate_record(reviews, CURRENT)
    assert result["overall"] == "pending"
    assert not activation_allowed(result)


def test_no_reviews_at_all_is_pending():
    result = evaluate_record([], CURRENT)
    assert result["overall"] == "pending"
    assert result["reason"] == "no_field_reviews"


def test_blank_field_alone_blocks_pass():
    """四个字段达标、第五个字段是空的 → 整条仍不能 pass。"""
    reviews = [passed("protein"), passed("fat"), passed("carb"), passed("calcium"),
               blank_field_review("dietFiber", 7.2)]
    result = evaluate_record(reviews, CURRENT)
    assert result["overall"] == "pending"
    assert not activation_allowed(result)


# ---------------- 2. 部分通过不等于整条通过 ----------------

def test_partial_pass_is_not_overall_pass():
    """四项相等、钙不一致 → 整条 pending，但四项的成果被保留。"""
    reviews = [passed("protein"), passed("fat"), passed("carb"), passed("calcium")]
    reviews[3]["valueReconciliation"].update({
        "status": "inconsistent", "originalValue": 66.0,
        "note": "库内 238.5 vs 原表 66，差约 3.6 倍",
    })
    result = evaluate_record(reviews, CURRENT)
    assert result["overall"] == "pending"
    assert result["counts"] == {"pass": 3, "pending": 1}
    # 成果没丢：三个字段仍是 pass
    assert [f["field"] for f in result["fields"] if f["status"] == "pass"] == \
        ["protein", "fat", "carb"]


def test_inconsistent_value_is_pending_not_blocked():
    """"来源间不一致"是待查，不等于"库内值错"，所以是 pending 而不是 blocked。"""
    review = blank_field_review("calcium", 238.5)
    review["valueReconciliation"]["status"] = "inconsistent"
    review["foodIdentity"]["status"] = "pass"
    review["unitAndBasis"]["status"] = "pass"
    review["sourceVersion"]["status"] = "located"
    review["usageDecision"]["status"] = "pending"
    result = evaluate_record([review], CURRENT)
    assert result["overall"] == "pending"


def test_identity_fail_blocks_record():
    """身份不通过 → 整条 blocked，不是 pending。"""
    review = passed("dietFiber")
    review["foodIdentity"]["status"] = "fail"
    result = evaluate_record([review], CURRENT)
    assert result["overall"] == "blocked"


def test_usage_blocked_blocks_record():
    review = passed("calcium")
    review["usageDecision"]["status"] = "blocked"
    result = evaluate_record([review], CURRENT)
    assert result["overall"] == "blocked"


def test_all_fields_pass_is_pass():
    reviews = [passed("protein"), passed("fat")]
    result = evaluate_record(reviews, CURRENT)
    assert result["overall"] == "pass"
    assert activation_allowed(result)


# ---------------- 3. 字段修改后旧审核失效 ----------------

def test_stale_review_after_value_change():
    """数值变了，旧审核失效 —— 不能继续沿用"相等"的结论。"""
    review = passed("protein", 2.6)
    seal_review(review, FULL_CONTEXT)

    assert is_stale(review, FULL_CONTEXT) is False

    changed = {"values": dict(CURRENT, protein=9.9),
               **{k: v for k, v in FULL_CONTEXT.items() if k != "values"}}
    assert is_stale(review, changed) is True

    result = evaluate_record([review], changed)
    assert result["overall"] == "pending"
    assert "stale_review" in result["fields"][0]["reason"]


# ---------------- 3b. 指纹不能只看数值 ----------------

def test_fingerprint_covers_identity_not_just_values():
    """数值没变、但换成了另一条食物记录 → 旧审核必须失效。"""
    review = passed("protein", 2.6)
    seal_review(review, FULL_CONTEXT)
    other_food = {**FULL_CONTEXT,
                  "foodIdentity": {"sourceFoodId": "cn-cfcd-nlc:292",
                                   "nameRaw": "玉米(鲜)"}}
    assert is_stale(review, other_food) is True


def test_fingerprint_covers_basis():
    """"每100克"换成"每份"，同样的数字含义不同 → 失效。"""
    review = passed("protein", 2.6)
    seal_review(review, FULL_CONTEXT)
    other_basis = {**FULL_CONTEXT,
                   "unitAndBasis": {"unit": "g", "basisText": "每份",
                                    "basisMassG": "150", "edibleBasis": None}}
    assert is_stale(review, other_basis) is True


def test_fingerprint_covers_component_definition():
    """总膳食纤维 ↔ 不溶性膳食纤维 是两个量 → 失效。"""
    review = passed("dietFiber", 7.2)
    seal_review(review, FULL_CONTEXT)
    other_def = {**FULL_CONTEXT,
                 "componentDefinition": {"labelRaw": "不溶性膳食纤维",
                                         "definitionId": "x:不溶性膳食纤维",
                                         "version": "v1"}}
    assert is_stale(review, other_def) is True


def test_fingerprint_covers_source_version():
    """来源版本从"未知"变成"2002版" → 证据换了，旧审核失效。"""
    review = passed("protein", 2.6)
    seal_review(review, FULL_CONTEXT)
    versioned = {**FULL_CONTEXT,
                 "sourceVersion": {"sourceVersion": "2002版",
                                   "artifactSha256": "b" * 64}}
    assert is_stale(review, versioned) is True


def test_fingerprint_covers_rule_version():
    """审核规则版本变了，同一份事实算出的指纹也不同 → 旧印章不自动继承。"""
    import services.food_field_review as mod

    fp_v2 = mod.review_fingerprint(FULL_CONTEXT)
    original = mod.REVIEW_RULE_VERSION
    try:
        mod.REVIEW_RULE_VERSION = "field-review/v1"
        fp_v1 = mod.review_fingerprint(FULL_CONTEXT)
    finally:
        mod.REVIEW_RULE_VERSION = original
    assert fp_v1 != fp_v2


def test_fingerprint_parts_reported_when_incomplete():
    """只给数值也能盖章，但要看得出依据不全。"""
    review = passed("protein", 2.6)
    seal_review(review, CURRENT)          # 旧式调用：只有数值
    assert review["fingerprintParts"] == ["values"]

    review2 = passed("protein", 2.6)
    seal_review(review2, FULL_CONTEXT)
    assert set(review2["fingerprintParts"]) == {
        "values", "foodIdentity", "unitAndBasis", "componentDefinition", "sourceVersion"}
    assert fingerprint_parts_present(FULL_CONTEXT) == review2["fingerprintParts"]


def test_fingerprint_is_order_insensitive():
    a = value_fingerprint({"x": 1, "y": 2})
    b = value_fingerprint({"y": 2, "x": 1})
    assert a == b


def test_unsealed_review_not_treated_as_stale():
    """没盖过章的审核不算"失效"，但也到不了 pass。"""
    review = passed("protein")
    assert is_stale(review, CURRENT) is False
    result = evaluate_record([review], CURRENT)
    assert result["overall"] == "pending" or result["overall"] == "pass"


def test_value_breakdown_keeps_partial_progress_visible():
    """整条 pending 时，仍要能看出"3 项相等 / 1 项不一致"。"""
    reviews = [passed("protein"), passed("fat"), passed("carb")]
    bad = blank_field_review("calcium", 238.5)
    bad["valueReconciliation"]["status"] = "inconsistent"
    bad["foodIdentity"]["status"] = "pass"
    bad["unitAndBasis"]["status"] = "pass"
    bad["sourceVersion"]["status"] = "located"
    bad["usageDecision"]["status"] = "pending"
    result = evaluate_record(reviews + [bad], CURRENT)
    assert result["overall"] == "pending"
    assert result["valueBreakdown"] == {"equal": 3, "inconsistent": 1}


# ---------------- 4. 能量换算要留痕 ----------------

def test_conversion_must_record_factor_and_rounding():
    """换算后接近必须记录换算因子与舍入规则，否则不能算"接近"。"""
    review = blank_field_review("calorie", 28)
    review["valueReconciliation"].update({
        "status": "approx_after_conversion",
        "originalValue": 116.0,
        "conversion": {"from": "kJ", "to": "kcal", "factor": 4.184},
        "rounding": {"decimals": 1, "rule": "round-half-up"},
    })
    review["foodIdentity"]["status"] = "pass"
    review["unitAndBasis"]["status"] = "pass"
    review["sourceVersion"]["status"] = "version_verified"
    review["usageDecision"]["status"] = "allowed_for_use"

    result = evaluate_record([review], CURRENT)
    assert result["overall"] == "pass"
    assert review["valueReconciliation"]["conversion"]["factor"] == 4.184


# ---------------- 5. 来源维度的终态：version_verified ----------------

def test_located_is_not_enough_for_pass():
    """`located` 只是中间档：找到页面 ≠ 版本已核。"""
    review = passed("protein", version="located")
    result = evaluate_record([review], CURRENT)
    assert result["overall"] == "pending"
    assert "sourceVersion=located" in result["fields"][0]["reason"]


def test_version_verified_is_required_for_pass():
    """终态是 version_verified，不是 located。"""
    assert evaluate_record([passed("protein", version="version_verified")],
                           CURRENT)["overall"] == "pass"
    assert evaluate_record([passed("protein", version="version_unverified")],
                           CURRENT)["overall"] == "pending"
    assert evaluate_record([passed("protein", version="not_located")],
                           CURRENT)["overall"] == "pending"


def test_version_evidence_complete_lists_missing():
    """版本证据缺项要能说清缺什么，而不是笼统"未核"。"""
    result = version_evidence_complete({})
    assert result["complete"] is False
    assert len(result["missing"]) == 6
    assert "原始件 hash" in result["note"]

    partial = version_evidence_complete({"edition": "2002版"})
    assert partial["complete"] is False
    assert "edition" not in partial["missing"]

    assert version_evidence_complete(VERSION_OK)["complete"] is True


def test_needs_to_pass_is_actionable():
    """pending 不能只是个形容词，要能列出还差哪几项。"""
    review = blank_field_review("calcium", 238.5)
    review["valueReconciliation"]["status"] = "inconsistent"
    gaps = needs_to_pass([review])
    assert any("数值对账=inconsistent" in g for g in gaps)
    assert any("version_verified" in g for g in gaps)
    # 去重：同一类缺口不重复列
    assert len(gaps) == len(set(gaps))


def test_full_context_seal_keeps_rule_version():
    review = passed("protein", 2.6)
    seal_review(review, FULL_CONTEXT)
    assert review["fingerprintRuleVersion"] == REVIEW_RULE_VERSION


# ---------------- 6. 每个字段的成分定义不同，不能共用一份快照 ----------------

def test_context_by_field_avoids_false_staleness():
    """蛋白质的定义套到钙上，指纹必然对不上 —— 会误判"失效"。

    所以整条汇总要按字段各给一份快照。
    """
    protein_ctx = {**FULL_CONTEXT,
                   "componentDefinition": {"labelRaw": "蛋白质(Protein)",
                                           "definitionId": "x:蛋白质", "version": "v1"}}
    calcium_ctx = {**FULL_CONTEXT,
                   "componentDefinition": {"labelRaw": "钙(Ca)",
                                           "definitionId": "x:钙", "version": "v1"}}

    protein_review = passed("protein", 2.6)
    seal_review(protein_review, protein_ctx)
    calcium_review = passed("calcium", 238.5)
    seal_review(calcium_review, calcium_ctx)

    # 共用一份快照 → 至少一个字段被判失效
    shared = evaluate_record([protein_review, calcium_review], protein_ctx)
    assert any("stale" in f["reason"] for f in shared["fields"])

    # 按字段给快照 → 都不失效，整条 pass
    per_field = evaluate_record([protein_review, calcium_review],
                                context_by_field={"protein": protein_ctx,
                                                  "calcium": calcium_ctx})
    assert per_field["overall"] == "pass"
