# -*- coding: utf-8 -*-
"""B1 核查器补齐：跨页表定位与图表开闭区间（确定性、零模型调用）。

两个反例都来自 11-22 真实基线（run 73540e1182d541d182e04f5f6d232ee4）的人工退回：
- [7] 物理页 8 的 chunk 实际是"物理 7 页表3 + 物理 8 页续表"拼接，
  "四类均≥3g/100g"里糕点落在拼接口之后，单页 locator 钉不住整句；
- 图表把"300～500g（生重）甚至更多"画成 300–500 闭区间。
这两类在数值核对与整句对齐里都能通过，所以必须单独有码。
"""
import unittest

from services.article_claim_binding import (
    _chart_evidence_findings,
    _source_page_span_issue,
)

REF = "【#REF_LIST#】"

# 与基线同形态的 chunk：先物理 7 页表 3 前半段，再拼"续"表（物理 8 页）
CROSS_PAGE = (
    "表3营养素含量要求类别亚类膳食纤维/100g粮谷类制品即食谷物≥3g面包≥3g饼干≥3g"
    "3T/CNSS018—2023T/CNSS表3营养素含量要求续类别亚类膳食纤维/100g粮谷类制品糕点≥3g"
)
SINGLE_PAGE = "粮谷类制品中即食谷物、面包、饼干、糕点均为≥3g/100g。"


def record(content, page="8", title="预包装食品血糖生成指数标示规范（TCNSS+018-2023）",
           locator="local-pdf:预包装食品血糖生成指数标示规范（TCNSS+018-2023）.pdf#p8"):
    return {"title": title, "content": content, "page": page, "locator": locator,
            "source": "中国营养学会", "provenance_type": "official_primary"}


def chart_article(body, caption=""):
    return (f"```chart\n{body}\n```\n\n{caption}\n{REF}\n"
            "[1] 本地知识库. 成人肥胖食养指南（2024年版）. 第13页\n")


class PageSpanTests(unittest.TestCase):
    def test_cross_page_enumeration_is_flagged(self):
        sentence = "（四）看标签：即食谷物、面包、饼干、糕点等粮谷类制品，其膳食纤维含量达到≥3g/100g时符合相应标示要求[7]。"
        issue = _source_page_span_issue(sentence, record(CROSS_PAGE))
        self.assertIsNotNone(issue)
        self.assertEqual(issue["code"], "claim_source_page_span_not_unique")
        self.assertIn("糕点", issue["detail"]["items_after_break"])
        self.assertTrue(issue["detail"]["items_before_break"])

    def test_single_page_source_is_not_flagged(self):
        sentence = "即食谷物、面包、饼干、糕点等粮谷类制品，其膳食纤维含量达到≥3g/100g[7]。"
        self.assertIsNone(_source_page_span_issue(sentence, record(SINGLE_PAGE)))

    def test_two_item_enumeration_is_not_flagged(self):
        # 两项并列更可能是概括，不足以证明"跨页表把同一句的条目劈开"
        sentence = "谷薯类、蔬菜类是膳食纤维主要来源[7]。"
        self.assertIsNone(_source_page_span_issue(sentence, record(CROSS_PAGE)))

    def test_all_items_after_break_is_not_flagged(self):
        # 全部条目都在拼接口之后 → 单页仍然够用，不该报
        sentence = "糕点、冷冻米面制品、方便食品均可在表里核对[7]。"
        self.assertIsNone(_source_page_span_issue(sentence, record(CROSS_PAGE)))


class ChartEvidenceTests(unittest.TestCase):
    def test_open_upper_bound_closed_in_chart_is_flagged(self):
        content = ("（二）蔬菜和水果类的选择。减重人群应增加每日新鲜蔬菜摄入量，"
                   "要保证300～500g（生重）甚至更多，其中深色蔬菜的摄入量应占1/2以上。")
        article = chart_article(
            "type: range\ntitle: 成人肥胖人群每日谷薯类与蔬果摄入区间\nunit: g\n"
            "basis: 每日\nsource: 成人肥胖食养指南（2024年版）第13页\n新鲜蔬菜 | 300 | 500",
            "图中四行区间均出自成人肥胖人群的食养建议[1]。")
        findings = _chart_evidence_findings(article, [record(content, page="13",
                                                             title="成人肥胖食养指南（2024年版）")])
        codes = [item["code"] for item in findings]
        self.assertIn("chart_range_closes_open_bound", codes)

    def test_closed_range_source_is_not_flagged(self):
        content = "建议肥胖患者每日摄入全谷物和杂豆50～150g。"
        article = chart_article(
            "type: range\ntitle: 全谷物区间\nunit: g\nbasis: 每日\n"
            "source: 成人肥胖食养指南（2024年版）第13页\n全谷物和杂豆 | 50 | 150",
            "图中区间出自成人肥胖人群的食养建议[1]。")
        findings = _chart_evidence_findings(article, [record(content, page="13",
                                                             title="成人肥胖食养指南（2024年版）")])
        self.assertEqual(findings, [])

    def test_unresolvable_chart_source_is_flagged(self):
        article = chart_article(
            "type: range\ntitle: 无出处\nunit: g\nbasis: 每日\nsource: 某份没入包的材料\n"
            "某项 | 1 | 2", "")
        findings = _chart_evidence_findings(article, [record(SINGLE_PAGE)])
        self.assertEqual([item["code"] for item in findings], ["chart_source_unresolved"])

    def test_chart_value_missing_in_source_is_flagged(self):
        article = chart_article(
            "type: range\ntitle: 区间\nunit: g\nbasis: 每日\n"
            "source: 成人肥胖食养指南（2024年版）第13页\n新鲜蔬菜 | 300 | 900",
            "")
        findings = _chart_evidence_findings(article, [record(
            "减重人群要保证每日新鲜蔬菜摄入量300～500g（生重）甚至更多。",
            page="13", title="成人肥胖食养指南（2024年版）")])
        codes = [item["code"] for item in findings]
        self.assertIn("chart_value_not_in_source", codes)


if __name__ == "__main__":
    unittest.main()
