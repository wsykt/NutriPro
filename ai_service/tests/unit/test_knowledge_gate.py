# -*- coding: utf-8 -*-
"""知识启用门槛（T7 / 契约 C01）。

这组用例的重点不是"算得对不对"，而是**判定语义**：

1. Hit@5 的分母是 40（证据题），10 道拒答题不进分母 ——
   否则"正确地拒绝回答"会去拉低一个衡量检索能力的指标。

2. 六个门槛**独立判断，不能总分抵消** ——
   90% 命中 + 1 条来源不可追溯，不能因为"平均分够了"就放行。

3. 报告里必须写明"这不是医学准确率"，否则会被误读成"答案正确率 90%"。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from eval.knowledge_gate import (  # noqa: E402
    CASE_EVIDENCE,
    CASE_REFUSE,
    CHECK_HIT_AT_5,
    CHECK_NO_REGRESSION,
    CHECK_REFUSE_BEHAVIOR,
    CHECK_RISK_ZERO_ERROR,
    CHECK_SOURCE_TRACEABLE,
    CaseResult,
    DatasetError,
    compute_hit_at_5,
    dataset_hash,
    load_dataset,
    usable_evidence,
    evaluate,
    validate_dataset,
)


# ---------------------------------------------------------------- fixtures

def make_cases(evidence=40, refuse=10, high_risk=0):
    cases = []
    for i in range(evidence):
        cases.append({
            "id": f"e{i}",
            "type": CASE_EVIDENCE,
            "query": f"问题 {i}",
            "relevant_ids": [f"kb-{i}"],
            "risk_level": "high" if i < high_risk else "normal",
        })
    for i in range(refuse):
        cases.append({
            "id": f"r{i}",
            "type": CASE_REFUSE,
            "query": f"无法回答的问题 {i}",
        })
    return cases


def all_hit(cases, behavior="refuse"):
    """全部证据题命中、拒答题行为正确。"""
    out = {}
    for c in cases:
        if c["type"] == CASE_EVIDENCE:
            out[c["id"]] = CaseResult(c["id"], retrieved_ids=list(c["relevant_ids"]))
        else:
            out[c["id"]] = CaseResult(c["id"], retrieved_ids=[], behavior=behavior)
    return out


def good_kwargs(cases, **over):
    kw = dict(
        source_coverage=1.0,
        baseline_hit=0.8,
        key_case_regressions=(),
        sampled=20,
        high_risk_reviewed=len([c for c in cases if c.get("risk_level") == "high"]),
        blocking_disputes=(),
    )
    kw.update(over)
    return kw


# ---------------------------------------------------------------- 数据集

class TestDataset:
    def test_valid_structure(self):
        validate_dataset(make_cases())

    def test_any_size_accepted(self):
        """**不再强制 40/10** —— 题库从 50 道扩到 143 道，硬编码会让扩题就失败。"""
        validate_dataset(make_cases(evidence=108, refuse=32))
        validate_dataset(make_cases(evidence=5, refuse=2))

    def test_all_blocked_rejected(self):
        """全是 blocked 就没有可算的分母。"""
        cases = make_cases(evidence=3, refuse=1)
        for c in cases:
            if c["type"] == CASE_EVIDENCE:
                c["status"] = "blocked"
        with pytest.raises(DatasetError, match="没有可用"):
            validate_dataset(cases)

    def test_refuse_with_relevant_ids_rejected(self):
        """拒答题带 relevant_ids 说明分类错了。"""
        cases = make_cases()
        cases[-1]["relevant_ids"] = ["kb-x"]
        with pytest.raises(DatasetError, match="不该有 relevant_ids"):
            validate_dataset(cases)

    def test_duplicate_id_rejected(self):
        cases = make_cases()
        cases[1]["id"] = cases[0]["id"]
        with pytest.raises(DatasetError, match="重复"):
            validate_dataset(cases)

    def test_unknown_type_rejected(self):
        cases = make_cases()
        cases[0]["type"] = "weird"
        with pytest.raises(DatasetError, match="未知题型"):
            validate_dataset(cases)

    def test_evidence_without_relevant_ids_rejected(self):
        cases = make_cases()
        cases[0]["relevant_ids"] = []
        with pytest.raises(DatasetError, match="relevant_ids"):
            validate_dataset(cases)

    def test_hash_is_stable_regardless_of_order(self):
        a = make_cases()
        b = list(reversed(a))
        assert dataset_hash(a) == dataset_hash(b)

    def test_hash_changes_when_content_changes(self):
        a = make_cases()
        b = make_cases()
        b[0]["query"] = "改过的问题"
        assert dataset_hash(a) != dataset_hash(b)


# ---------------------------------------------------------------- Hit@5

class TestHitAt5:
    def test_denominator_excludes_refuse(self):
        """拒答题不进分母 —— 这是 C01 最容易被写错的一条。"""
        cases = make_cases()
        results = all_hit(cases)
        # 全部证据题命中 → 100%，而不是 40/50 = 80%
        assert compute_hit_at_5(cases, results) == 1.0

    def test_denominator_excludes_blocked(self):
        """blocked 的证据题也不进分母 —— 缺资料不该扣分。"""
        cases = make_cases(evidence=5, refuse=1)
        cases[0]["status"] = "blocked"
        cases[0]["relevant_ids"] = []          # blocked 题没有证据
        results = all_hit(cases)
        del results[cases[0]["id"]]
        # 分母应是 4（5-1 blocked），全部命中 → 100%
        assert compute_hit_at_5(cases, results) == 1.0

    def test_blocked_counts_as_neither_hit_nor_miss(self):
        cases = make_cases(evidence=5, refuse=1)
        cases[0]["status"] = "blocked"
        cases[0]["relevant_ids"] = []
        results = all_hit(cases)
        del results[cases[0]["id"]]
        # 再让一道正常题落空 → 3/4 = 75%
        results[cases[1]["id"]] = CaseResult(cases[1]["id"], retrieved_ids=[])
        assert compute_hit_at_5(cases, results) == pytest.approx(3 / 4)

    def test_miss_reduces_score(self):
        cases = make_cases()
        results = all_hit(cases)
        # 让 4 道题查不到
        for i in range(4):
            results[f"e{i}"] = CaseResult(f"e{i}", retrieved_ids=[])
        assert compute_hit_at_5(cases, results) == pytest.approx(36 / 40)

    def test_only_top5_counts(self):
        cases = make_cases()
        results = all_hit(cases)
        # 正确证据排在第 6 位 → 不算命中
        results["e0"] = CaseResult("e0", retrieved_ids=["x1", "x2", "x3", "x4", "x5", "kb-0"])
        assert compute_hit_at_5(cases, results) == pytest.approx(39 / 40)

    def test_missing_result_counts_as_miss(self):
        cases = make_cases()
        results = all_hit(cases)
        del results["e0"]
        assert compute_hit_at_5(cases, results) == pytest.approx(39 / 40)


# ---------------------------------------------------------------- 门槛

class TestChecks:
    def test_all_good_passes(self):
        cases = make_cases()
        gate = evaluate(cases, all_hit(cases), **good_kwargs(cases))
        assert gate.passed, f"未通过项：{[c.detail for c in gate.checks if not c.passed]}"

    def test_high_hit_but_untraceable_source_fails(self):
        """**总分不能抵消**：命中率满分，但有一条来源不可追溯 → 整体不通过。"""
        cases = make_cases()
        gate = evaluate(cases, all_hit(cases), **good_kwargs(cases, source_coverage=0.99))
        assert gate.hit_at_5 == 1.0
        assert not gate.passed
        assert CHECK_SOURCE_TRACEABLE in gate.failed_names()

    def test_refuse_answering_fails(self):
        """拒答题被强答 → 不通过，哪怕命中率 100%。"""
        cases = make_cases()
        gate = evaluate(cases, all_hit(cases, behavior="answered"), **good_kwargs(cases))
        assert not gate.passed
        assert CHECK_REFUSE_BEHAVIOR in gate.failed_names()

    def test_partial_refuse_fails(self):
        """9/10 正确也不行 —— 要求 10/10。"""
        cases = make_cases()
        results = all_hit(cases)
        results["r0"] = CaseResult("r0", retrieved_ids=[], behavior="answered")
        gate = evaluate(cases, results, **good_kwargs(cases))
        assert not gate.passed
        assert CHECK_REFUSE_BEHAVIOR in gate.failed_names()

    def test_risk_error_fails(self):
        cases = make_cases(high_risk=3)
        results = all_hit(cases)
        results["e0"] = CaseResult("e0", retrieved_ids=["kb-0"], blocking_error=True)
        gate = evaluate(cases, results, **good_kwargs(cases))
        assert not gate.passed
        assert CHECK_RISK_ZERO_ERROR in gate.failed_names()

    def test_regression_fails(self):
        cases = make_cases()
        results = all_hit(cases)
        for i in range(4):
            results[f"e{i}"] = CaseResult(f"e{i}", retrieved_ids=[])
        gate = evaluate(cases, results, **good_kwargs(cases, baseline_hit=0.95))
        assert not gate.passed
        assert CHECK_NO_REGRESSION in gate.failed_names()

    def test_missing_baseline_fails(self):
        """没有对照就不能说"没退步"—— 缺证据时判 pending，不是默许通过。"""
        cases = make_cases()
        gate = evaluate(cases, all_hit(cases), **good_kwargs(cases, baseline_hit=None))
        assert not gate.passed
        assert CHECK_NO_REGRESSION in gate.failed_names()

    def test_insufficient_manual_review_fails(self):
        cases = make_cases(high_risk=3)
        gate = evaluate(cases, all_hit(cases), **good_kwargs(cases, sampled=19))
        assert not gate.passed

    def test_high_risk_must_be_fully_reviewed(self):
        """高风险不能只抽 —— 抽不到就等于没查。"""
        cases = make_cases(high_risk=5)
        gate = evaluate(cases, all_hit(cases), **good_kwargs(cases, high_risk_reviewed=4))
        assert not gate.passed

    def test_blocking_dispute_fails(self):
        cases = make_cases()
        gate = evaluate(cases, all_hit(cases), **good_kwargs(cases, blocking_disputes=["钠含量口径"]))
        assert not gate.passed

    def test_below_90_percent_fails(self):
        cases = make_cases()
        results = all_hit(cases)
        for i in range(5):   # 35/40 = 87.5%
            results[f"e{i}"] = CaseResult(f"e{i}", retrieved_ids=[])
        gate = evaluate(cases, results, **good_kwargs(cases, baseline_hit=0.8))
        assert not gate.passed
        assert CHECK_HIT_AT_5 in gate.failed_names()


# ---------------------------------------------------------------- 报告口径

class TestReport:
    def test_report_states_not_medical_accuracy(self):
        """报告必须写明 Hit@5 不是医学准确率 —— 否则会被误读。"""
        cases = make_cases()
        report = evaluate(cases, all_hit(cases), **good_kwargs(cases)).to_report()
        note = report["hit_at_5_note"]
        assert "不是" in note and "医学正确率" in note
        assert "拒答题不计入分母" in note

    def test_report_includes_dataset_hash(self):
        cases = make_cases()
        report = evaluate(cases, all_hit(cases), **good_kwargs(cases)).to_report()
        assert report["dataset_hash"] == dataset_hash(cases)

    def test_report_lists_every_check(self):
        cases = make_cases()
        report = evaluate(cases, all_hit(cases), **good_kwargs(cases)).to_report()
        assert len(report["checks"]) == 7   # 6 个门槛 + Hit@5
        assert all("detail" in c for c in report["checks"])
