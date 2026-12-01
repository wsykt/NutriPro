# -*- coding: utf-8 -*-
"""人群错配的确定性拦截（docs/320 B1 第一组可复现问题）。

11-22 真实单篇基线（run_id 73540e1182d541d182e04f5f6d232ee4）的 10 条退回里，
有 4 条是同一件事：文章声明普通成人，行动清单/摘要/结论却直接搬运成人肥胖或
成人糖尿病人群的口径，句子里没有人群，段落里也没有边界。词面与数字全都对得上，
旧版整句支持因此给出 `supported_surface`——"忠实引用"掩盖了"人群被删掉"。

本文件锁定新码 `claim_population_scope_not_retained` 的四个边界：
命中的必须命中、声明人群一致的不许误杀、来源不限定人群的不许误杀、
没有 meta 人群（单句调用）保持旧行为。零模型调用，同一输入两次结果一致。
"""
import json
import unittest
from unittest import mock

from services.article_claim_binding import assess_sentence_support, bind_article_claims

REF = "【#REF_LIST#】"
CODE = "claim_population_scope_not_retained"

# 成人肥胖食养指南（2024 年版）物理页 8（印刷页 6）原文摘录：中间省略处不改变引文范围。
OBESITY_P8 = (
    "三大宏量营养素的供能比分别为脂肪20%～30%，蛋白质15%～20%，碳水化合物50%～60%。"
    "一日三餐合理分配饮食，推荐早中晚三餐供能比为3:4:3。鼓励主食以全谷物为主，"
    "至少占谷物的一半，适当增加粗粮并减少精白米面摄入；保障足量的新鲜蔬果摄入，"
    "蔬菜水果品种多样化，但要减少高糖水果及高淀粉含量蔬菜的摄入。"
)

OBESITY_RECORD = {
    "card_id": "pdf_obesity_p8",
    "document_id": "pdf_obesity_p8",
    "title": "成人肥胖食养指南（2024年版）",
    "source_file": "成人肥胖食养指南（2024年版）.pdf",
    "content": OBESITY_P8,
    "source": "中国营养学会",
    "provenance_type": "official_primary",
}

STANDARD_RECORD = {
    "card_id": "pdf_canteen_p8",
    "document_id": "pdf_canteen_p8",
    "title": "健康食堂建设管理规范（TCNSS+012-2021）",
    "source_file": "健康食堂建设管理规范（TCNSS+012-2021）.pdf",
    "content": "表2 能量及营养素为基础的营养配餐目标。膳食纤维/g 25。"
               "4 以膳食食物量为基础的营养配餐目标，谷薯类/g 250~400，蔬菜类/g 300~500。",
    "source": "中国营养学会",
    "provenance_type": "official_primary",
}

REF_LINE = (
    "[1] 本地知识库. 成人肥胖食养指南（2024年版）. 本地文件: 成人肥胖食养指南（2024年版）.pdf. "
    "第8页 LOCATOR:local-pdf:成人肥胖食养指南（2024年版）.pdf#p8 [LOCAL:pdf_obesity_p8]"
)

# 基线原句（逐字取自 11-22 稿），都是"忠实引用但删掉人群"的形态。
BASELINE_SENTENCES = [
    ("SUMMARY_DEEP",
     "在控制总能量的前提下，主食粗细搭配、全谷物占谷物一半以上，蔬果品种多样化并减少高糖水果与高淀粉蔬菜，"
     "规律进餐、合理加餐，是提高膳食纤维摄入的可操作方向[1]。"),
    ("COMMON",
     "（一）主食：鼓励主食以全谷物为主，至少占谷物的一半，适当增加粗粮并减少精白米面摄入[1]；"),
    ("COMMON",
     "（二）蔬果：保障足量的新鲜蔬果摄入，品种多样化，但减少高糖水果及高淀粉含量蔬菜的摄入[1]；"),
    ("CONCLUDE_DEEP",
     "提高膳食纤维不必另起炉灶：主食粗细搭配、全谷物至少占谷物一半，蔬果品种多样化并减少高糖水果与高淀粉蔬菜，"
     "规律进餐、合理加餐，同时把全谷物替换计入总能量[1]。"),
]


def article(paragraphs, audience="普通成年人", ref_line=REF_LINE, section="COMMON"):
    meta = "【#META#】\n标题：想多吃一点膳食纤维，日常三餐可以怎么调整？\n"
    meta += f"人群标签：{audience}\n" if audience else ""
    body = "\n\n".join(paragraphs)
    return f"{meta}【#{section}#】\n{body}\n{REF}\n{ref_line}\n"


def scope_findings(report):
    return [item for item in report["findings"] if item["code"] == CODE]


class PopulationScopeBaselineTest(unittest.TestCase):
    """基线 4 条：词面一致也必须判 insufficient，并落新码。"""

    def test_verbatim_quote_without_population_is_not_supported(self):
        for section, sentence in BASELINE_SENTENCES:
            with self.subTest(section=section):
                document = article([sentence], section=section)
                report = bind_article_claims(
                    document, [dict(OBESITY_RECORD)],
                    ledger=None, policy=None)
                findings = scope_findings(report)
                self.assertEqual(1, len(findings), findings)
                self.assertEqual("manual_review", findings[0]["severity"])
                claim = report["claims"][0]
                self.assertEqual("insufficient", claim["support_assessment"]["status"])
                self.assertEqual("unsupported",
                                 claim["support_assessment"]["dimensions"]["population"]["status"])
                self.assertEqual(section, claim["section"])

    def test_scope_finding_does_not_become_hard_fail(self):
        document = article([sentence for _, sentence in BASELINE_SENTENCES])
        report = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
        self.assertEqual(4, len(scope_findings(report)))
        self.assertEqual(0, report["counts"]["hard_errors"])
        self.assertFalse(report["hard_fail"])
        self.assertFalse(report["clinical_review_complete"])
        self.assertFalse(report["automatic_publication_allowed"])
        self.assertEqual(4, report["counts"]["machine_bound"])

    def test_review_packet_carries_the_question(self):
        report = bind_article_claims(article([BASELINE_SENTENCES[1][1]]),
                                     [dict(OBESITY_RECORD)], ledger=None, policy=None)
        questions = [item["question"] for item in report["review_packet"]["items"]
                     if item["code"] == CODE]
        self.assertEqual(1, len(questions))
        self.assertIn("普通成人", questions[0])


class PopulationScopeNegativeTest(unittest.TestCase):
    """不许误杀的四种形态。"""

    def test_sentence_naming_the_population_is_allowed(self):
        document = article(["成人肥胖人群建议每日谷薯类总摄入量在150～300g[1]。"])
        report = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
        self.assertEqual([], scope_findings(report))

    def test_paragraph_retaining_the_scope_is_allowed(self):
        document = article([
            "以下克数来自特定人群的食养建议，不是普通成年人的通用目标。\n"
            "（一）主食：鼓励主食以全谷物为主，至少占谷物的一半，适当增加粗粮并减少精白米面摄入[1]；"])
        report = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
        self.assertEqual([], scope_findings(report))

    def test_specialty_article_may_use_its_own_guideline(self):
        document = article(["（一）主食：鼓励主食以全谷物为主，至少占谷物的一半，适当增加粗粮并减少精白米面摄入[1]；"],
                           audience="成人肥胖")
        report = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
        self.assertEqual([], scope_findings(report))
        self.assertEqual("supported_surface",
                         report["claims"][0]["support_assessment"]["status"])

    def test_source_without_population_scope_is_allowed(self):
        line = ("[1] 本地知识库. 健康食堂建设管理规范（TCNSS+012-2021）. "
                "本地文件: 健康食堂建设管理规范（TCNSS+012-2021）.pdf. 第8页 "
                "LOCATOR:local-pdf:健康食堂建设管理规范（TCNSS+012-2021）.pdf#p8 [LOCAL:pdf_canteen_p8]")
        document = article(["谷薯类配餐目标为250～400g，蔬菜类为300～500g[1]。"], ref_line=line)
        report = bind_article_claims(document, [dict(STANDARD_RECORD)], ledger=None, policy=None)
        self.assertEqual([], scope_findings(report))

    def test_missing_meta_keeps_previous_behaviour(self):
        document = article(["（一）主食：鼓励主食以全谷物为主，至少占谷物的一半，适当增加粗粮并减少精白米面摄入[1]；"],
                           audience="")
        report = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
        self.assertEqual([], scope_findings(report))

    def test_single_sentence_call_defaults_to_no_scope_check(self):
        source = {"title": OBESITY_RECORD["title"], "content": OBESITY_P8}
        before = assess_sentence_support(BASELINE_SENTENCES[1][1], source, [])
        self.assertEqual("supported_surface", before["status"])
        after = assess_sentence_support(BASELINE_SENTENCES[1][1], source, [],
                                        paragraph_text="", audience_family="general")
        self.assertEqual("insufficient", after["status"])
        self.assertIn(CODE, {item["code"] for item in after["issues"]})


class PopulationScopeDeterminismTest(unittest.TestCase):
    def test_zero_model_calls_and_same_output_twice(self):
        document = article([sentence for _, sentence in BASELINE_SENTENCES])
        with mock.patch("requests.post", side_effect=AssertionError("发生了真实出站")), \
                mock.patch("requests.get", side_effect=AssertionError("发生了真实出站")):
            first = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
            second = bind_article_claims(document, [dict(OBESITY_RECORD)], ledger=None, policy=None)
        self.assertEqual(0, first["public_summary"]["model_calls"])
        self.assertEqual(json.dumps(first, sort_keys=True, ensure_ascii=False),
                         json.dumps(second, sort_keys=True, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
