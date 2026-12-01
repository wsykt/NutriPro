# -*- coding: utf-8 -*-
"""Chunk 级检索器（T7）。

这组用例钉住三件事：

1. **tokenize 的口径** —— bigram 处理中文、ASCII 词整体保留。
   这决定了检索能不能召回，改了它等于改了整个检索行为。

2. **排序** —— 相关文档必须排在无关文档前面。

3. **不调参** —— 参数是业界默认值，这里断言它们没被偷偷改过。
   如果哪天有人为了让分数好看去调 k1/b，测试会拦住。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kb_forge.chunk_retriever import (  # noqa: E402
    B,
    K1,
    ChunkRetriever,
    tokenize,
)


class TestTokenize:
    def test_chinese_bigram(self):
        assert tokenize("优质蛋白") == ["优质", "质蛋", "蛋白"]

    def test_ascii_word_kept_whole(self):
        """PDCAAS / GI / CKD 这些缩写拆碎就没意义了。"""
        toks = tokenize("PDCAAS 标准")
        assert "pdcaas" in toks
        assert "标准" in toks

    def test_mixed(self):
        toks = tokenize("GI 分级")
        assert "gi" in toks
        assert "分级" in toks

    def test_single_char_kept(self):
        assert "钠" in tokenize("钠")

    def test_punctuation_dropped(self):
        toks = tokenize("钠，钾；磷。")
        assert "，" not in toks
        assert "钠" in toks or "钾" in toks

    def test_empty(self):
        assert tokenize("") == []
        assert tokenize("   ") == []

    def test_numbers_not_ascii_word(self):
        """纯数字不当作关键词 —— 到处都是。"""
        toks = tokenize("100 克")
        assert "100" not in toks
        assert "克" in toks


class TestParams:
    def test_bm25_params_unchanged(self):
        """**基线参数不能偷偷改**。

        11.1% 是在这组参数下测出来的。改了它，之前的分数就没法比了。
        """
        assert K1 == 1.5
        assert B == 0.75


class TestSearch:
    @pytest.fixture()
    def retriever(self):
        return ChunkRetriever([
            {"id": "a.md#优质蛋白", "path": "a.md", "anchor": "优质蛋白",
             "text": "优质蛋白：氨基酸模式接近人体，易吸收。PDCAAS≥0.90。"},
            {"id": "a.md#膳食纤维", "path": "a.md", "anchor": "膳食纤维",
             "text": "膳食纤维：每日推荐 25~30g，有助于肠道健康。"},
            {"id": "b.md#钠", "path": "b.md", "anchor": "钠",
             "text": "钠：1g 食盐约含 400mg 钠。每日不超过 5g 盐。"},
        ])

    def test_finds_relevant(self, retriever):
        hits = retriever.search("优质蛋白的判定标准", 3)
        assert hits, "应该检索到结果"
        assert hits[0].id == "a.md#优质蛋白"

    def test_ranks_correct_doc_first(self, retriever):
        hits = retriever.search("每日食盐不超过多少", 3)
        assert hits[0].id == "b.md#钠"

    def test_top_k_respected(self, retriever):
        assert len(retriever.search("膳食纤维", 1)) == 1
        assert len(retriever.search("膳食纤维", 2)) <= 2

    def test_no_match_returns_empty(self, retriever):
        """查不到就返回空 —— 不要拿低分结果凑数。"""
        assert retriever.search("完全不相关的量子力学话题", 5) == []

    def test_empty_query(self, retriever):
        assert retriever.search("", 5) == []

    def test_empty_corpus(self):
        r = ChunkRetriever([])
        assert r.search("任意查询", 5) == []
        assert r.stats()["chunks"] == 0

    def test_scores_descending(self, retriever):
        hits = retriever.search("蛋白质 膳食纤维 钠", 3)
        scores = [h.score for h in hits]
        assert scores == sorted(scores, reverse=True)

    def test_anchor_is_indexed(self, retriever):
        """定位串本身是最精炼的描述，必须进索引。"""
        hits = retriever.search("优质蛋白", 3)
        assert hits[0].anchor == "优质蛋白"

    def test_stats_shape(self, retriever):
        s = retriever.stats()
        assert s["chunks"] == 3
        assert "avg_tokens" in s and "vocab" in s
        assert s["bm25"] == {"k1": K1, "b": B}


class TestDictAndObjectInput:
    def test_accepts_dataclass_like_objects(self):
        class C:
            id = "x.md#甲"
            path = "x.md"
            anchor = "甲"
            text = "甲的内容"

        r = ChunkRetriever([C()])
        hits = r.search("甲", 1)
        assert hits[0].id == "x.md#甲"


class TestDedupModes:
    """去重口径：切细之后必须按 anchor 合并，否则同一节灌满 top-k。

    实测（迁移包 v5，上限 400）：同一份切分下
        id 去重    → Hit@5 chunk 17.6%
        part 去重  → Hit@5 chunk 18.5%
    差的那 1 题就是被同节其他段落挤掉的。
    """

    @pytest.fixture()
    def retriever(self):
        # 同一节被切成 3 段（`#partN`），外加另一节
        base = "优质蛋白 氨基酸模式接近人体 PDCAAS 判定标准 说明文字"
        return ChunkRetriever([
            {"id": "a.md#优质蛋白", "path": "a.md", "anchor": "优质蛋白",
             "text": base},
            {"id": "a.md#优质蛋白#part2", "path": "a.md", "anchor": "优质蛋白",
             "text": base},
            {"id": "a.md#优质蛋白#part3", "path": "a.md", "anchor": "优质蛋白",
             "text": base},
            {"id": "b.md#膳食纤维", "path": "b.md", "anchor": "膳食纤维",
             "text": "膳食纤维 每日推荐 25~30g"},
        ])

    def test_id_dedup_lets_one_section_fill_topk(self, retriever):
        """按 id 去重时，同一节的三段会占满前 3 位。"""
        hits = retriever.search("优质蛋白 判定标准", 3, dedup="id")
        assert len(hits) == 3
        assert all(h.id.startswith("a.md#优质蛋白") for h in hits)

    def test_part_dedup_collapses_parts(self, retriever):
        """按 part 去重时，同一节只留最高分那条，腾出位置给别的文档。"""
        hits = retriever.search("优质蛋白 判定标准", 3, dedup="part")
        assert [h.id for h in hits].count("a.md#优质蛋白") == 1
        assert all("#part" not in h.id for h in hits)

    def test_part_dedup_keeps_same_name_anchors_distinct(self):
        """同名 anchor（`#2`）是不同内容，不能被 part 去重合并掉。"""
        r = ChunkRetriever([
            {"id": "a.md#结论", "path": "a.md", "anchor": "结论",
             "text": "结论一：食盐摄入与血压相关"},
            {"id": "a.md#结论#2", "path": "a.md", "anchor": "结论",
             "text": "结论二：膳食纤维与肠道菌群相关"},
        ])
        hits = r.search("结论 食盐 血压 膳食纤维 肠道菌群", 2, dedup="part")
        assert len(hits) == 2, f"两个同名不同内容的节都该保留，实际 {[h.id for h in hits]}"

    def test_anchor_dedup_merges_same_name(self):
        """`anchor` 口径更激进：同名 anchor 也合并（默认不用）。"""
        r = ChunkRetriever([
            {"id": "a.md#结论", "path": "a.md", "anchor": "结论",
             "text": "结论一：食盐摄入与血压相关"},
            {"id": "a.md#结论#2", "path": "a.md", "anchor": "结论",
             "text": "结论二：膳食纤维与肠道菌群相关"},
        ])
        hits = r.search("结论 食盐 血压 膳食纤维 肠道菌群", 2, dedup="anchor")
        assert len(hits) == 1

    def test_default_is_part(self, retriever):
        """默认必须是 part —— 切细是常态，默认口径要配得上。"""
        hits = retriever.search("优质蛋白 判定标准", 3)
        assert all("#part" not in h.id for h in hits)


class TestRefKeyStripsPartSuffix:
    """`ref_key` 要把 `#partN` 去掉，否则题库对齐会失效。

    切开只是为了让向量看得见全文，比对时仍是同一个定位串。
    """

    def test_part_suffix_stripped(self):
        from eval.knowledge_gate import ref_key

        assert ref_key("a.md#营养标准#part2") == ref_key("a.md#营养标准")
        assert ref_key("a.md#营养标准#part12") == "a.md#营养标准"

    def test_dup_suffix_still_stripped(self):
        from eval.knowledge_gate import ref_key

        assert ref_key("a.md#结论#2") == "a.md#结论"

    def test_anchor_text_with_tilde_untouched(self):
        """`250~400` 这类内容里的波浪号不能被当成段号删掉。"""
        from eval.knowledge_gate import ref_key

        assert ref_key("a.md#谷薯类 250~400") == "a.md#谷薯类 250~400"
