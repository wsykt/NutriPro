"""本地来源进入编号引用的链路测试（2026-11-15）。

覆盖四个断点：
1. 本地来源与联网素材共用 [n] 编号；
2. locator 从检索卡片带到参考文献条目、论断绑定；
3. 标题去重不再把同主题的不同数值事实压成一张卡；
4. OCR 连写数字（99119100）不被当成一个数值。
"""
import unittest

import pipeline_v32
from services.article_claim_binding import (
    _source_glued_runs,
    _source_numbers,
    _source_ocr_ambiguous_tokens,
    build_source_registry,
    parse_references,
    resolve_reference,
)

WEB = [{"pmid": "28642676", "title": "Protein and exercise", "content": "protein 1.4 g/kg"}]


def local_card(**overrides):
    card = {
        "document_id": "pdf__protein__9",
        "card_id": "食物蛋白质质量评价技术规范",
        "title": "食物蛋白质质量评价技术规范（TCNSS 035-2025）",
        "source_file": "食物蛋白质质量评价技术规范（TCNSS+035-2025）.pdf",
        "locator": "local-pdf:食物蛋白质质量评价技术规范（TCNSS+035-2025）.pdf#p9",
        "page": "9",
        "allowed_usages": ["public_citation", "numeric_basis"],
        "content": ("表A1 常见食物蛋白质质量评价 酪蛋白99119100 "
                    "蛋白质真消化率、氨基酸评分与 PDCAAS 的计算以氨基酸评分为基础，"
                    "经真消化率校正后得到 PDCAAS，用于评价食物蛋白质满足人体需要的能力。"
                    "当氨基酸评分高于 100 时按 100 计，因此 PDCAAS 的最大值为 1.00；"
                    "本条片段用于说明评分上限与计算方法，不代表具体食物的最终推荐量。"),
    }
    card.update(overrides)
    return card


class CitationSlotTest(unittest.TestCase):
    def test_local_source_joins_same_numbering(self):
        slots = pipeline_v32.build_citation_slots(WEB, [local_card()])
        self.assertEqual([slot["n"] for slot in slots], [1, 2])
        self.assertEqual([slot["kind"] for slot in slots], ["web", "local"])
        self.assertEqual(slots[1]["ref_id"], "LOCAL:pdf__protein__9")

    def test_local_source_without_locator_is_not_numbered(self):
        slots = pipeline_v32.build_citation_slots(WEB, [local_card(locator="", page="")])
        self.assertEqual(len(slots), 1)

    def test_local_source_without_public_citation_is_not_numbered(self):
        slots = pipeline_v32.build_citation_slots(
            WEB, [local_card(allowed_usages=["internal_reference"])])
        self.assertEqual(len(slots), 1)


class ReferenceRenderingTest(unittest.TestCase):
    def test_local_reference_carries_file_and_page(self):
        slots = pipeline_v32.build_citation_slots(WEB, [local_card()])
        article = "正文引用联网[1]，本地标准[2]。\n【#REF_LIST#】\n[1] 占位\n"
        rebuilt = pipeline_v32.standardize_references(article, WEB, slots=slots)
        self.assertIn("本地文件: 食物蛋白质质量评价技术规范", rebuilt)
        self.assertIn("第9页", rebuilt)
        self.assertIn("LOCATOR:local-pdf:", rebuilt)
        self.assertIn("[LOCAL:pdf__protein__9]", rebuilt)
        self.assertNotIn("[1] 占位", rebuilt)

    def test_uncited_slot_is_not_written(self):
        slots = pipeline_v32.build_citation_slots(WEB, [local_card()])
        article = "正文只引用联网[1]。\n【#REF_LIST#】\n"
        rebuilt = pipeline_v32.standardize_references(article, WEB, slots=slots)
        self.assertNotIn("LOCAL:", rebuilt)

    def test_audit_counts_local_citations(self):
        slots = pipeline_v32.build_citation_slots(WEB, [local_card()])
        article = ("正文[2]。\n【#REF_LIST#】\n"
                   "[2] 本地知识库. 标题. 本地文件: x.pdf 第9页 LOCATOR:local-pdf:x.pdf#p9 "
                   "[LOCAL:pdf__protein__9]\n")
        report = pipeline_v32.local_citation_audit(article, slots)
        self.assertEqual(report["local_reference_entries"], 1)
        self.assertEqual(report["local_references_cited"], 1)
        self.assertEqual(report["entries_with_page"], 1)


class DedupTest(unittest.TestCase):
    def test_same_definition_is_merged(self):
        text = "PDCAAS 是以氨基酸评分为基础、经真消化率校正的蛋白质质量评价指标。"
        cards = [{"title": "PDCAAS", "content": text, "similarity": 0.9},
                 {"title": "PDCAAS", "content": text + "  ", "similarity": 0.8}]
        self.assertEqual(len(pipeline_v32.dedupe_cards(cards)), 1)

    def test_different_values_are_kept(self):
        cards = [
            {"title": "常见食物蛋白质质量", "content": "酪蛋白 真消化率 99 氨基酸评分 119 PDCAAS 100"},
            {"title": "常见食物蛋白质质量", "content": "鸡蛋蛋白 真消化率 100 氨基酸评分 119 PDCAAS 100"},
            {"title": "常见食物蛋白质质量", "content": "牛肉 真消化率 98 氨基酸评分 94 PDCAAS 92"},
        ]
        self.assertEqual(len(pipeline_v32.dedupe_cards(cards)), 3)


class LocalBindingTest(unittest.TestCase):
    def test_local_reference_resolves_by_document_id(self):
        refs = parse_references(
            "【#REF_LIST#】\n[2] 本地知识库. 食物蛋白质质量评价技术规范. 本地文件: x.pdf 第9页 "
            "LOCATOR:local-pdf:x.pdf#p9 [LOCAL:pdf__protein__9]")["references"]
        self.assertEqual(refs["2"]["local_id"], "pdf__protein__9")
        self.assertEqual(refs["2"]["locator"], "local-pdf:x.pdf#p9")
        self.assertEqual(refs["2"]["page"], "9")
        registry = build_source_registry([local_card()])
        source, error = resolve_reference(refs["2"], registry)
        self.assertEqual(error, "")
        self.assertEqual(source["locator"], "local-pdf:食物蛋白质质量评价技术规范（TCNSS+035-2025）.pdf#p9")
        self.assertEqual(source["page"], "9")

    def test_unknown_local_id_is_not_silently_bound(self):
        refs = parse_references(
            "【#REF_LIST#】\n[2] 本地文件: 不存在.pdf 第9页 [LOCAL:pdf__missing__1]")["references"]
        registry = build_source_registry([local_card()])
        source, error = resolve_reference(refs["2"], registry)
        self.assertIsNone(source)
        self.assertEqual(error, "reference_source_not_in_evidence")


class OcrNumberTest(unittest.TestCase):
    def test_glued_run_is_flagged(self):
        self.assertEqual(_source_glued_runs("酪蛋白99119100"), ["99119100"])

    def test_glued_run_is_not_one_number(self):
        numbers = _source_numbers("酪蛋白99119100")
        self.assertNotIn("99119100", numbers)

    def test_lost_decimal_is_marked_not_used_as_integer(self):
        # OCR 把 0.5 写成 05：不能当成 5 参与核对
        self.assertIn("05", _source_ocr_ambiguous_tokens("小于05岁、05岁到小于3岁"))
        self.assertNotIn("5", _source_numbers("小于05岁、05岁到小于3岁"))

    def test_normal_numbers_still_work(self):
        numbers = _source_numbers("蛋白质 1.4–2.0 g/kg，1863名受试者，2025年")
        self.assertIn("1.4", numbers)
        self.assertIn("2", numbers)
        self.assertIn("1863", numbers)


if __name__ == "__main__":
    unittest.main()
