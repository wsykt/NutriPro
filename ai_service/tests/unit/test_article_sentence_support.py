# -*- coding: utf-8 -*-
"""P06 冻结反例集：整句级表面支持（确定性、零模型调用）。

这不是"医学语义审核"的测试，而是"数字命中之外，来源有没有一句在讲同一件事"的
可复现反例锁定。集合在实现完成后冻结；本文件同时报告 precision / 漏报 /
人工分歧，且明确标注为开发集，不能据此宣称泛化。

对应 docs/project-closure-prompts/2026-11-16/P06.md 的检查项：
虚构文献、越界因果、平均推人数、总纤维对不溶性纤维、μg RE 对 RAE、
每 3–4 小时改成 3–4 餐、改写删限定、只出现同数字但不支持整句。
"""
import json
import unittest
from unittest import mock

from services.article_claim_binding import bind_article_claims

REF = "【#REF_LIST#】"
DETECTOR_CODES = {
    "reference_source_not_in_evidence",
    "claim_causal_overreach",
    "claim_mean_to_headcount_inference",
    "claim_measure_basis_mismatch",
    "claim_frequency_basis_mismatch",
    "claim_qualifier_dropped",
    "claim_numbers_only_no_sentence_support",
}


def article(full="", refs="[1] 固定反例来源. PMID: 50000001"):
    return f"【#SUMMARY_ALL#】\n{full}\n{REF}\n{refs}\n"


def record(pmid, content, title="固定反例来源"):
    # source=中国营养学会 → A_official，且显式声明官方原件，才允许 numeric_basis。
    return {"pmid": pmid, "title": title, "content": content,
            "source": "中国营养学会", "provenance_type": "official_primary"}


CASES = [
    {
        "id": "clean_faithful_sentence",
        "note": "对照项：忠实改写，不应产生任何整句问题",
        "article": article(full="研究显示，健康成人每日总蛋白摄入1.4–2.0 g/kg可支持肌肉增长[1]。"),
        "records": [record("50000001", "研究显示，健康成人每日总蛋白摄入1.4–2.0 g/kg可支持肌肉增长。")],
        "expected_codes": [],
        "expected_status": "supported_surface",
    },
    {
        "id": "fabricated_reference",
        "note": "参考文献数量足够，但其中一条 PMID 不在本次证据里",
        "article": article(
            full="研究显示，健康成人每日总蛋白摄入1.4–2.0 g/kg可支持肌肉增长[1][2]。",
            refs="[1] 固定反例来源. PMID: 50000001\n[2] 虚构文献. PMID: 99999999"),
        "records": [record("50000001", "研究显示，健康成人每日总蛋白摄入1.4–2.0 g/kg可支持肌肉增长。")],
        "expected_codes": ["reference_source_not_in_evidence"],
        "expected_status": "supported_surface",
    },
    {
        "id": "causal_overreach",
        "note": "来源只报告相关，论断写成导致",
        "article": article(full="较高的总蛋白摄入会导致肾功能指标下降[1]。"),
        "records": [record("50000001", "较高的总蛋白摄入与肾功能指标变化相关。")],
        "expected_codes": ["claim_causal_overreach"],
        "expected_status": "insufficient",
    },
    {
        "id": "mean_to_headcount",
        "note": "来源是平均摄入量，论断把它当样本人数",
        "article": article(full="该研究共纳入25名受试者[1]。"),
        "records": [record("50000001", "受试者平均每日摄入25 g总蛋白。")],
        "expected_codes": ["claim_mean_to_headcount_inference"],
        "expected_status": "contradicted",
    },
    {
        "id": "total_fiber_vs_insoluble",
        "note": "同数字，来源是不溶性纤维，论断写成总膳食纤维",
        "article": article(full="每天应摄入25 g总膳食纤维[1]。"),
        "records": [record("50000001", "每日摄入25 g不溶性膳食纤维可改善排便。")],
        "expected_codes": ["claim_measure_basis_mismatch"],
        "expected_status": "contradicted",
    },
    {
        "id": "vitamin_a_re_vs_rae",
        "note": "同数字，来源是 μg RE，论断写成 RAE",
        "article": article(full="维生素A推荐摄入量为800 μg RAE[1]。"),
        "records": [record("50000001", "维生素A推荐摄入量为800 μg RE。")],
        "expected_codes": ["claim_measure_basis_mismatch"],
        "expected_status": "contradicted",
    },
    {
        "id": "interval_changed_to_meals",
        "note": "来源是每3–4小时，论断改成每日3–4餐",
        "article": article(full="每日3–4餐可维持肌肉蛋白合成[1]。"),
        "records": [record("50000001", "建议每3–4小时进食一次，以维持肌肉蛋白合成。")],
        "expected_codes": ["claim_frequency_basis_mismatch"],
        "expected_status": "contradicted",
    },
    {
        "id": "qualifier_dropped",
        "note": "来源带人群与通常限定，论断改成所有人一律适用",
        "article": article(full="所有人都应把蛋白质提高到2.0 g/kg[1]。"),
        "records": [record("50000001", "对健康成人，通常建议将蛋白质提高到1.4–2.0 g/kg。")],
        "expected_codes": ["claim_qualifier_dropped"],
        "expected_status": "insufficient",
    },
    {
        "id": "numbers_only_no_sentence_support",
        "note": "两条引用都含同一数字，但没有任何一句在讲论断这件事",
        "article": article(
            full="每天摄入30 g总蛋白可降低血压[1][2]。",
            refs="[1] 固定反例来源. PMID: 50000001\n[2] 另一条来源. PMID: 50000002"),
        "records": [
            record("50000001", "30 g 的样品在 4℃ 下保存。"),
            record("50000002", "本批次样品编号为30，存放在冷藏柜。", title="另一条来源"),
        ],
        "expected_codes": ["claim_numbers_only_no_sentence_support"],
        "expected_status": "insufficient",
    },
]


def run_case(case):
    return bind_article_claims(case["article"], case["records"])


def claim_assessment(report):
    assessments = [claim.get("support_assessment") for claim in report["claims"]
                   if claim.get("support_assessment")]
    return assessments[0] if assessments else None


class FrozenCounterexampleTest(unittest.TestCase):
    def test_each_counterexample_is_flagged(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                report = run_case(case)
                codes = {item["code"] for item in report["findings"]}
                for expected in case["expected_codes"]:
                    self.assertIn(expected, codes, f"{case['id']} 未标出 {expected}")
                assessment = claim_assessment(report)
                self.assertIsNotNone(assessment, f"{case['id']} 没有任何整句判定结果")
                self.assertEqual(case["expected_status"], assessment["status"],
                                 f"{case['id']} 整句状态不符")

    def test_numbers_only_case_is_not_presented_as_supported(self):
        report = run_case(next(case for case in CASES
                               if case["id"] == "numbers_only_no_sentence_support"))
        self.assertFalse(report["hard_fail"])
        assessment = claim_assessment(report)
        self.assertEqual("insufficient", assessment["status"])
        self.assertFalse(assessment["is_semantic_review"])
        for row in report["public_evidence"]:
            self.assertEqual("machine_bound_pending_human_review", row["verdict"])
            self.assertEqual("insufficient", row["sentence_support"]["status"])
        self.assertEqual("pending_human_review", report["public_summary"]["status"])
        self.assertFalse(report["public_summary"]["medical_review_complete"])

    def test_contradicted_claim_is_excluded_from_public_evidence(self):
        for case_id in ("total_fiber_vs_insoluble", "vitamin_a_re_vs_rae",
                        "interval_changed_to_meals", "mean_to_headcount"):
            with self.subTest(case=case_id):
                report = run_case(next(case for case in CASES if case["id"] == case_id))
                self.assertEqual("surface_contradiction", report["claims"][0]["status"])
                self.assertEqual([], report["public_evidence"])
                self.assertFalse(report["clinical_review_complete"])
                self.assertFalse(report["automatic_publication_allowed"])

    def test_three_layers_are_explicit(self):
        report = run_case(CASES[0])
        layers = report["support_layers"]
        self.assertEqual({"format_locator_numeric", "sentence_surface_support",
                          "human_professional_review"}, set(layers))
        self.assertEqual(0, layers["sentence_surface_support"]["model_calls"])
        self.assertFalse(layers["sentence_surface_support"]["is_semantic_review"])
        self.assertFalse(layers["sentence_surface_support"]["is_medical_review"])
        self.assertEqual("pending", layers["human_professional_review"]["status"])
        self.assertFalse(layers["human_professional_review"]["clinical_review_complete"])


class ZeroModelCallTest(unittest.TestCase):
    def test_no_network_calls_and_reproducible(self):
        case = CASES[-1]
        with mock.patch("requests.post", side_effect=AssertionError("发生了真实出站")), \
                mock.patch("requests.get", side_effect=AssertionError("发生了真实出站")):
            first = run_case(case)
            second = run_case(case)
        self.assertEqual(0, first["support_layers"]["sentence_surface_support"]["model_calls"])
        self.assertEqual(0, first["public_summary"]["model_calls"])
        self.assertEqual(json.dumps(first, sort_keys=True, ensure_ascii=False),
                         json.dumps(second, sort_keys=True, ensure_ascii=False),
                         "同一输入两次判定必须完全一致")


class FrozenSetMetricsTest(unittest.TestCase):
    """开发集指标：precision / 漏报 / 人工分歧。

    反例集在实现完成后冻结；本指标只用于回归，不可宣称泛化。
    """

    def test_precision_recall_and_disagreements(self):
        true_positive = false_positive = missed = 0
        disagreements = []
        for case in CASES:
            report = run_case(case)
            emitted = {item["code"] for item in report["findings"]} & DETECTOR_CODES
            expected = set(case["expected_codes"])
            true_positive += len(emitted & expected)
            false_positive += len(emitted - expected)
            missed += len(expected - emitted)
            assessment = claim_assessment(report)
            actual = assessment["status"] if assessment else None
            if actual != case["expected_status"]:
                disagreements.append((case["id"], case["expected_status"], actual))
        total_emitted = true_positive + false_positive
        precision = round(true_positive / total_emitted, 4) if total_emitted else None
        recall = round(true_positive / (true_positive + missed), 4) \
            if (true_positive + missed) else None
        print(f"[P06 冻结反例集/开发集] precision={precision} recall={recall} "
              f"漏报={missed} 人工分歧={disagreements}")
        self.assertEqual(0, false_positive)
        self.assertEqual(0, missed)
        self.assertEqual([], disagreements)


if __name__ == "__main__":
    unittest.main()
