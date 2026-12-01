"""逐条论断绑定与三档一致性的机械可判性测试。

这些用例只验证"机器能不能稳定地说出：这条引用对不上、这个数字来源里没有、
这一档和核心论断冲突"，不验证临床结论本身。
"""
import json
import unittest

from services.article_claim_binding import bind_article_claims
from services.article_claims import PROFILE, build_claim_ledger

REF = "【#REF_LIST#】"


def article(short="", deep="", full="", refs="[1] Foo. PMID: 28642676"):
    return (
        f"【#SUMMARY_FAST#】\n{short}\n"
        f"【#SUMMARY_DEEP#】\n{deep}\n"
        f"【#SUMMARY_ALL#】\n{full}\n"
        f"{REF}\n{refs}\n"
    )


def protein_records():
    config = json.loads(PROFILE.read_text(encoding="utf-8"))
    return [
        {"pmid": claim["source_pmid"], "title": "Fixture",
         "content": " ".join(claim["source_fragments"]),
         "provenance_type": "peer_reviewed"}
        for claim in config["claims"]
    ]


def official_records():
    """同一批来源，但显式挂上官方来源声明。

    ``numeric_basis`` 只允许 A_official；B 级 PMID 文献可用于 public_citation，
    但不能作为数值依据。涉及数值正向绑定的用例必须用这份 fixture。
    ``provenance_type`` 只能下调等级，不能把 B 抬成 A，所以这里同时保留
    政策规则里的官方来源标记（中国营养学会）并显式声明官方原件。
    """
    return [dict(record, source="中国营养学会", provenance_type="official_primary")
            for record in protein_records()]


def protein_ledger(records=None):
    return build_claim_ledger(records or protein_records(), "增肌蛋白质摄入", "健身人群")


def codes(report, severity=None):
    return {item["code"] for item in report["findings"]
            if severity is None or item["severity"] == severity}


class ReferenceExistenceTest(unittest.TestCase):
    def test_pmid_not_in_evidence_is_hard_fail(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天[1]。",
                    refs="[1] Foo. PMID: 999999"),
            [{"pmid": "28642676", "title": "Fixture", "content": "1.4-2.0 g protein/kg/day"}],
        )
        self.assertIn("reference_source_not_in_evidence", codes(report, "hard_fail"))
        self.assertTrue(report["hard_fail"])
        self.assertFalse(report["clinical_review_complete"])

    def test_reference_without_identity_is_hard_fail(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天[1]。",
                    refs="[1] 某篇没有编号也没有 doi 的网文"),
            [{"pmid": "28642676", "title": "Fixture", "content": "1.4-2.0 g/kg"}],
        )
        self.assertIn("reference_identity_unverifiable", codes(report, "hard_fail"))

    def test_citation_number_without_reference_is_hard_fail(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天[9]。"),
            protein_records(),
        )
        self.assertIn("claim_reference_number_missing", codes(report, "hard_fail"))

    def test_low_tier_source_cannot_be_public_citation(self):
        record = {
            "title": "科学营养餐桌行动报告2024",
            "content": "报告给出行动建议，不构成个体摄入处方。",
            "source_type": "行业报告",
        }
        report = bind_article_claims(
            article(full="报告建议把奶类安排到每一餐[1]。",
                    refs="[1] 科学营养餐桌行动报告2024"),
            [record],
        )
        self.assertIn("reference_tier_not_public_citation", codes(report, "hard_fail"))
        self.assertFalse(report["references"][0]["public_citation_allowed"])

    def test_peer_reviewed_source_is_public_citation(self):
        # 这条只验证 B 级来源可用于对外引用；数值依据另受 numeric_basis 门禁约束，
        # 所以这里用不含数值的结论句，避免把两条政策混在一个断言里。
        report = bind_article_claims(
            article(full="研究显示，阻力训练者的蛋白需求更高[1]。"),
            protein_records(),
        )
        self.assertFalse(report["hard_fail"])
        self.assertTrue(report["references"][0]["public_citation_allowed"])
        self.assertFalse(report["references"][0].get("numeric_basis_allowed"))


class ClaimFragmentTest(unittest.TestCase):
    def test_number_missing_from_source_is_hard_fail(self):
        report = bind_article_claims(
            article(full="每天总蛋白应达到2.6–3.2 g/kg[1]。"),
            protein_records(),
        )
        self.assertIn("claim_value_not_in_source", codes(report, "hard_fail"))
        finding = next(item for item in report["findings"] if item["code"] == "claim_value_not_in_source")
        self.assertEqual(["2.6", "3.2"], finding["missing_values"])

    def test_same_language_conclusion_absent_from_source_is_hard_fail(self):
        title = "中文营养资料综述汇编与证据整理"
        record = {"doi": "10.1000/xyz", "collection": "kb_guide", "title": title,
                  "provenance_type": "peer_reviewed",
                  "content": "本文只讨论采购流程与预算编制。"}
        report = bind_article_claims(
            article(full="研究显示，膳食纤维摄入增加会降低心血管风险[1]。",
                    refs=f"[1] {title}. DOI: 10.1000/xyz"),
            [record],
        )
        self.assertIn("claim_conclusion_not_in_source", codes(report, "hard_fail"))

    def test_cross_language_conclusion_is_manual_not_pass(self):
        report = bind_article_claims(
            article(full="训练有素的人群从更高蛋白摄入中获益更明显[1]。"),
            protein_records(),
        )
        self.assertNotIn("claim_conclusion_not_in_source", codes(report, "hard_fail"))
        self.assertIn("claim_conclusion_cross_language_unchecked", codes(report, "manual_review"))
        self.assertTrue(report["requires_review"])
        self.assertEqual([], report["public_evidence"])

    def test_multi_citation_distributes_numbers_instead_of_failing(self):
        report = bind_article_claims(
            article(full="立场声明给出1.4–2.0 g/kg的范围[1]，系统综述给出1.62 g/kg的折点[2]。",
                    refs="[1] Foo. PMID: 28642676\n[2] Bar. PMID: 28698222"),
            official_records() + [
                {"pmid": "28698222", "title": "Morton", "source": "中国营养学会",
                 "content": "1.62 g/kg/day breakpoint"},
            ],
        )
        self.assertFalse(report["hard_fail"])

    def test_missing_citation_is_review_item_not_silent_pass(self):
        report = bind_article_claims(article(full="每天总蛋白应达到1.4–2.0 g/kg。"), protein_records())
        self.assertIn("claim_citation_missing", codes(report, "manual_review"))
        self.assertEqual(1, report["coverage"]["uncited"])
        self.assertTrue(report["requires_review"])

    def test_public_evidence_carries_source_and_tier(self):
        # B 级来源可以进入 public_evidence；数值依据另受 numeric_basis 门禁，
        # 因此这里用同语言的结论句，专门验证来源与等级透传。
        title = "阻力训练蛋白需求研究"
        report = bind_article_claims(
            article(full="研究显示，阻力训练者需要更高的蛋白摄入[1]。", refs=f"[1] {title}. PMID: 28642676"),
            [{"pmid": "28642676", "title": title,
              "provenance_type": "peer_reviewed",
              "content": "研究显示，阻力训练者需要更高的蛋白摄入。"}],
        )
        self.assertEqual(1, len(report["public_evidence"]))
        row = report["public_evidence"][0]
        self.assertEqual("1", row["source"]["reference"])
        self.assertEqual("B_peer_reviewed", row["source"]["tier"])
        self.assertTrue(row["source"]["fragment"])
        self.assertEqual("machine_bound_pending_human_review", row["verdict"])
        self.assertFalse(row["clinical_review_complete"])


class FragmentSelectionTest(unittest.TestCase):
    """公开证据片段必须是语义相关的那一段，不能只凭数字子串命中。"""

    def test_pre_sleep_casein_binds_to_its_own_cluster(self):
        # R05 实测来源的片段顺序：700-3000 mg 出现在 20-40 g 之前，
        # "30" 作为子串会先命中 "3000"，旧实现因此把睡前句挂到急性剂量句上。
        source = (
            "Acute protein doses should strive to contain 700-3000 mg of leucine. "
            "An absolute dose of 20-40 g per meal is commonly used. "
            "Timing and distribution of protein intake across the day, as well as protein "
            "quality, leucine content and the total number of daily eating occasions, have "
            "been reviewed in this position stand. "
            "Pre-sleep casein protein intake (30-40 g) provides increases in overnight "
            "MPS and metabolic rate without influencing lipolysis."
        )
        report = bind_article_claims(
            article(full="睡前摄入30–40 g酪蛋白可提高夜间肌肉蛋白合成与代谢率[1]。"),
            [{"pmid": "28642676", "title": "Fixture", "source": "中国营养学会",
              "provenance_type": "official_primary",
              "content": source}],
        )
        self.assertFalse(report["hard_fail"])
        fragment = report["public_evidence"][0]["source"]["fragment"]
        lowered = fragment.casefold()
        self.assertIn("pre-sleep", lowered)
        self.assertIn("30-40 g", lowered)
        self.assertNotIn("20-40 g", fragment)
        self.assertNotIn("700-3000", fragment)

    def test_two_numeric_clusters_are_both_shown(self):
        source = (
            "An overall daily protein intake in the range of 1.4-2.0 g protein/kg body "
            "weight/day is sufficient for most exercising individuals. "
            "This position stand reviewed the available literature on protein and exercise, "
            "including resistance training adaptation, recovery, and the role of timing, "
            "distribution and quality of protein sources across the day. "
            "During energy restriction, intakes of 2.3-3.1 g/kg/day may be required to "
            "retain lean body mass."
        )
        report = bind_article_claims(
            article(full="日常总量1.4–2.0 g/kg/天，减脂期可能需要2.3–3.1 g/kg/天[1]。"),
            [{"pmid": "28642676", "title": "Fixture", "source": "中国营养学会",
              "provenance_type": "official_primary",
              "content": source}],
        )
        self.assertFalse(report["hard_fail"])
        fragment = report["public_evidence"][0]["source"]["fragment"]
        self.assertIn("1.4-2.0", fragment)
        self.assertIn("2.3-3.1", fragment)
        # 两簇不相邻时必须显式标出拼接，不能伪装成一段连续原文。
        self.assertIn("…", fragment)


class NumericAndCitationFormatTest(unittest.TestCase):
    """数值/角标格式的确定性抽取（docs/execution-prompts T08 必测项）。"""

    def test_negative_value_is_not_merged_with_positive(self):
        report = bind_article_claims(
            article(full="干预组每日净能量平衡为500 kcal[1]。"),
            [{"pmid": "28642676", "title": "Fixture",
              "provenance_type": "official_primary",
              "content": "net energy balance was -500 kcal in the intervention arm"}],
        )
        self.assertIn("claim_value_not_in_source", codes(report, "hard_fail"))
        finding = next(i for i in report["findings"] if i["code"] == "claim_value_not_in_source")
        self.assertEqual(["500"], finding["missing_values"])

    def test_negative_value_matches_signed_source(self):
        report = bind_article_claims(
            article(full="干预组每日净能量平衡为-500 kcal[1]。"),
            [{"pmid": "28642676", "title": "Fixture", "source": "中国营养学会",
              "provenance_type": "official_primary",
              "content": "net energy balance was -500 kcal in the intervention arm"}],
        )
        self.assertFalse(report["hard_fail"])

    def test_scientific_notation_is_compared_by_value(self):
        report = bind_article_claims(
            article(full="每日钠摄入量为1.5e3 mg[1]。"),
            [{"pmid": "28642676", "title": "Fixture", "source": "中国营养学会",
              "provenance_type": "official_primary",
              "content": "sodium intake 1500 mg per day"}],
        )
        self.assertFalse(report["hard_fail"])

    def test_fullwidth_citation_bracket_is_recognized(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天【1】。"),
            official_records(),
        )
        self.assertNotIn("claim_citation_missing", codes(report, "manual_review"))
        self.assertEqual(1, report["coverage"]["bound"])


class TierConsistencyTest(unittest.TestCase):
    def test_value_outside_ledger_is_manual_review_not_contradiction(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天[1]。",
                    short="热量限制期每天总蛋白要达到3.0–3.5 g/kg[1]。"),
            official_records(), protein_ledger(official_records()),
        )
        self.assertIn("tier_value_outside_ledger", codes(report, "manual_review"))
        self.assertNotIn("tier_value_conflict_between_tiers", codes(report, "hard_fail"))

    def test_same_phrase_different_values_across_tiers_is_hard_fail(self):
        report = bind_article_claims(
            article(short="总蛋白参考范围2.0–2.5 g/kg/天[1]。",
                    full="总蛋白参考范围1.4–2.0 g/kg/天[1]。"),
            official_records(), protein_ledger(official_records()),
        )
        self.assertIn("tier_value_conflict_between_tiers", codes(report, "hard_fail"))

    def test_direction_conflict_between_tiers_is_hard_fail(self):
        report = bind_article_claims(
            article(short="在1.4–2.0 g/kg范围内没有额外增益[1]。",
                    full="在1.4–2.0 g/kg范围内仍继续增加[1]。"),
            official_records(), protein_ledger(official_records()),
        )
        self.assertIn("tier_direction_conflict", codes(report, "hard_fail"))

    def test_same_values_across_tiers_are_traceable(self):
        report = bind_article_claims(
            article(short="总蛋白参考范围1.4–2.0 g/kg/天[1]。",
                    deep="总蛋白参考范围1.4–2.0 g/kg/天[1]。",
                    full="总蛋白参考范围1.4–2.0 g/kg/天[1]。"),
            official_records(), protein_ledger(official_records()),
        )
        self.assertFalse(report["hard_fail"])
        self.assertTrue(report["tier_consistency"]["configured"])
        provenance = report["tier_consistency"]["provenance"]
        self.assertTrue(provenance["short"] and provenance["medium"] and provenance["long"])
        for rows in provenance.values():
            for row in rows:
                self.assertEqual("protein-total-daily-range", row["claim_id"])
                self.assertEqual("28642676", row["source_pmid"])

    def test_summary_number_without_citation_is_review_item(self):
        report = bind_article_claims(
            article(short="总蛋白参考范围1.4–2.0 g/kg/天。",
                    full="总蛋白参考范围1.4–2.0 g/kg/天[1]。"),
            official_records(), protein_ledger(official_records()),
        )
        self.assertIn("tier_summary_not_traceable", codes(report, "manual_review"))

    def test_value_noun_alone_is_not_a_retained_qualifier(self):
        """短版只留"参考范围"这个词、去掉人群与前提时，不能被当成已保留限定。"""
        report = bind_article_claims(
            article(short="总蛋白参考范围1.4–2.0 g/kg/天[1]。",
                    full="对健康成人，总蛋白参考范围1.4–2.0 g/kg/天，肾病者需另评估[1]。"),
            official_records(), protein_ledger(official_records()),
        )
        self.assertIn("tier_limit_not_retained", codes(report, "manual_review"))


class ReviewPacketTest(unittest.TestCase):
    def test_review_packet_never_claims_approval(self):
        report = bind_article_claims(article(full="每天总蛋白应达到1.4–2.0 g/kg。"), protein_records())
        packet = report["review_packet"]
        self.assertTrue(packet["ai_precheck_is_not_approval"])
        self.assertTrue(packet["items"])
        item_ids = [item["item_id"] for item in packet["items"]]
        self.assertEqual(len(item_ids), len(set(item_ids)), "逐条审核的 item_id 必须唯一")
        for item in packet["items"]:
            self.assertEqual("pending", item["ai_precheck"])
            self.assertEqual("pending", item["human_decision"])
        self.assertFalse(report["automatic_publication_allowed"])


class NumericBasisGateTest(unittest.TestCase):
    """数值论断除"数值在原文"外，还必须由允许 numeric_basis 的来源支撑。"""

    def test_numeric_basis_disallowed_fails_even_when_value_verbatim(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天[1]。"),
            protein_records(),  # PMID 文献：B_peer_reviewed，允许 public_citation，但不允许 numeric_basis
        )
        self.assertTrue(report["hard_fail"])
        self.assertIn("claim_numeric_basis_not_allowed", codes(report, "hard_fail"))
        # 数值确实逐字命中，不能再用"数值不在原文"重复定罪
        self.assertNotIn("claim_value_not_in_source", codes(report, "hard_fail"))
        self.assertEqual([], report["public_evidence"])
        binding = report["claims"][0]["bindings"][0]
        self.assertEqual("numeric_basis_blocked", binding["status"])
        self.assertFalse(binding["numeric_basis_allowed"])
        self.assertEqual(["1.4", "2"], binding["matched_values"])

    def test_numeric_basis_allowed_passes(self):
        report = bind_article_claims(
            article(full="总蛋白范围1.4–2.0 g/kg/天[1]。"),
            official_records(),  # 显式 A_official：允许 numeric_basis
        )
        self.assertFalse(report["hard_fail"])
        self.assertNotIn("claim_numeric_basis_not_allowed", codes(report, "hard_fail"))
        self.assertEqual(1, len(report["public_evidence"]))
        binding = report["claims"][0]["bindings"][0]
        self.assertEqual("checked", binding["status"])
        self.assertTrue(binding["numeric_basis_allowed"])
        self.assertEqual("machine_bound_pending_human_review", report["claims"][0]["status"])


if __name__ == "__main__":
    unittest.main()
