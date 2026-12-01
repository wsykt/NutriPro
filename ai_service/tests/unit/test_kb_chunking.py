# -*- coding: utf-8 -*-
"""知识库切分与对齐（T7）。

这组用例钉住三个判断：

1. **伪标题识别** —— PDF 转 md 会把正文行误标成 `##`，
   按这些"标题"切会切出一堆碎片（页眉、日期、邮箱、半句话）。

2. **有页码锚点时只用 page 切** —— 这类文件标题不可信。

3. **关键词只取中文** —— `米饭(熟) 130.0 kcal` 里 `kcal` 更长但没有区分度。

这些都不是"代码风格"问题，而是直接决定 chunk 边界对不对。
切错了，题库的 `relevant_ids` 就对不上，Hit@5 无论检索多好都是 0。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.build_kb_chunks import (  # noqa: E402
    anchor_keywords,
    is_table_title,
    looks_like_heading,
    normalize_anchor,
    split_markdown,
)


class TestHeadingDetection:
    """PDF 转 md 的伪标题识别。实测样本来自真实的指南转换结果。"""

    def test_real_heading(self):
        assert looks_like_heading("准则三 多吃蔬果、奶类、全谷、大豆") is True
        assert looks_like_heading("4.5 技术要求") is True

    def test_page_header_residue(self):
        """`## ··603` 是页眉残留，不是标题。"""
        assert looks_like_heading("··603") is False

    def test_date_is_not_heading(self):
        assert looks_like_heading("2024年5月") is False

    def test_email_is_not_heading(self):
        assert looks_like_heading("Email：xmchen301@126.com") is False

    def test_half_sentence_is_not_heading(self):
        """`国CKD患者营养不良的患病率为22.5%~58.5%；血` —— 半句话。"""
        assert looks_like_heading("国CKD患者营养不良的患病率为22.5%~58.5%；血") is False

    def test_too_long_is_not_heading(self):
        assert looks_like_heading("这" * 50) is False

    def test_trailing_punctuation_is_not_heading(self):
        assert looks_like_heading("因此建议限制钠摄入。") is False
        assert looks_like_heading("包括以下几类；") is False

    def test_empty(self):
        assert looks_like_heading("") is False
        assert looks_like_heading("   ") is False


class TestSplit:
    def test_heading_split(self):
        md = """---
title: x
---

# 总标题

## 准则三

内容三。

## 准则四

内容四。
"""
        chunks = split_markdown("a.md", md)
        anchors = [c.anchor for c in chunks]
        assert "准则三" in anchors
        assert "准则四" in anchors

    def test_bullet_terms_split(self):
        """术语表的定位串是术语名，不是标题。"""
        md = """# 术语表

- **优质蛋白**：氨基酸模式接近人体。

- **反式脂肪酸**：不饱和脂肪酸的异构体。
"""
        chunks = split_markdown("t.md", md)
        anchors = [c.anchor for c in chunks]
        assert "优质蛋白" in anchors
        assert "反式脂肪酸" in anchors

    def test_page_anchor_disables_heading_split(self):
        """有页码锚点 = PDF 转的 md，标题不可信，只用 page 切。"""
        md = """<!-- page 1 -->
## 这是正文被误标成标题
正文内容。

<!-- page 2 -->
## 另一段伪标题
更多正文。
"""
        chunks = split_markdown("p.md", md)
        kinds = {c.kind for c in chunks}
        assert kinds == {"page"}, f"只应产生 page chunk，实际 {kinds}"
        assert {c.anchor for c in chunks} == {"page=1", "page=2"}

    def test_chunk_id_matches_relevant_id_format(self):
        """chunk id 必须和题库的 `路径#定位串` 同构。"""
        md = "# 标题\n\n## 准则三\n内容\n"
        chunks = split_markdown("01_基础标准/x.md", md)
        for c in chunks:
            assert c.id == f"01_基础标准/x.md#{c.anchor}"

    def test_front_matter_stripped(self):
        md = "---\ntitle: x\nentries: 45\n---\n\n## 真标题\n内容\n"
        chunks = split_markdown("a.md", md)
        for c in chunks:
            assert "entries: 45" not in c.text


class TestAnchorKeywords:
    def test_prefers_chinese(self):
        """`kcal` 比 `米饭` 长，但没有区分度 —— 必须选中文。"""
        kws = anchor_keywords("米饭(熟) 130.0 kcal")
        assert any("米饭" in k for k in kws)
        assert "kcal" not in kws

    def test_long_phrase_gets_shorter_probe(self):
        """`血液透析蛋白质推荐` 整句搜不到，要能退到 `血液透析`。"""
        kws = anchor_keywords("血液透析蛋白质推荐")
        assert "血液透析蛋白质推荐" in kws
        assert any(k == "血液透析" for k in kws), f"缺少短探针：{kws}"

    def test_pure_ascii_returns_empty(self):
        assert anchor_keywords("PDCAAS") == []
        assert anchor_keywords("page=12") == []


class TestNormalizeAnchor:
    def test_strips_markdown_marks(self):
        assert normalize_anchor("**优质蛋白**") == "优质蛋白"

    def test_strips_brackets(self):
        assert normalize_anchor("反式脂肪酸（TFA）") == "反式脂肪酸TFA"

    def test_collapses_spaces(self):
        assert normalize_anchor("准则  三") == "准则 三"


class TestTableTitle:
    """表格标题不是 markdown 标题，是普通文本行。

    语料里长这样：

        表1 GI的分类要求

        | GI分类 | 要求 |
        | --- | --- |

    不识别它，这一行和整张表会被并进上一节 ——
    题库的 `#表1 GI的分类要求` 就永远定位不到。
    """

    def test_table_title_detected(self):
        assert is_table_title("表1 GI的分类要求", "| GI分类 | 要求 |") is True

    def test_table_title_with_blank_between(self):
        # 实际语料里标题和表格之间常有空行，调用方会传"下一非空行"
        assert is_table_title("表1 GI的分类要求", "| GI分类 | 要求 |") is True

    def test_not_table_title_without_table(self):
        assert is_table_title("这是一句普通正文", "另一句正文") is False

    def test_table_row_is_not_title(self):
        assert is_table_title("| GI分类 | 要求 |", "| --- | --- |") is False

    def test_too_long_is_not_title(self):
        assert is_table_title("很" * 60, "| a | b |") is False

    def test_empty(self):
        assert is_table_title("", "| a | b |") is False

    def test_table_title_becomes_chunk_boundary(self):
        md = """## 上一节

上一节内容。

表1 GI的分类要求

| GI分类 | 要求 |
| --- | --- |
| 低GI | 0<GI≤55 |
"""
        chunks = split_markdown("a.md", md)
        anchors = [c.anchor for c in chunks]
        assert "表1 GI的分类要求" in anchors, f"表格标题应成为独立 chunk：{anchors}"
        table_chunk = next(c for c in chunks if c.anchor == "表1 GI的分类要求")
        assert "低GI" in table_chunk.text, "表格内容应跟着表标题走"


# ---------------------------------------------------------------- 长度上限

class TestChunkLengthCap:
    """chunk 长度上限：所有类型都要受限，不只是 page。

    实测问题（迁移包 v5）：`## 营养标准` 下面挂了 17.7 万字，切成一条 chunk。
    BGE 上限 512 token，那条向量只看得见前约 500 字 ——
    整库 60.4% 的字符对向量检索不可见，等于没入库。
    """

    LONG = "\n\n".join(f"第{i}段内容。" * 20 for i in range(60))

    def test_heading_section_is_split(self):
        """长 heading 小节要按段落切开。"""
        md = f"## 营养标准\n\n{self.LONG}\n"
        chunks = split_markdown("a.md", md, max_chunk_chars=400)
        assert len(chunks) > 1, f"没切开，只有 {len(chunks)} 条"
        assert all(len(c.text) <= 400 for c in chunks), \
            f"最长 {max(len(c.text) for c in chunks)} 超过上限"

    def test_all_parts_share_anchor(self):
        """切开后 anchor 不变 —— 题库用定位串匹配，不能因为切开就丢。"""
        md = f"## 营养标准\n\n{self.LONG}\n"
        chunks = split_markdown("a.md", md, max_chunk_chars=400)
        assert {c.anchor for c in chunks} == {"营养标准"}

    def test_part_suffix_on_later_parts_only(self):
        """第一段保留原 id，后续加 `#part2`、`#part3`。"""
        md = f"## 营养标准\n\n{self.LONG}\n"
        chunks = split_markdown("a.md", md, max_chunk_chars=400)
        ids = [c.id for c in chunks]
        assert ids[0] == "a.md#营养标准"
        assert ids[1] == "a.md#营养标准#part2"
        assert ids[2] == "a.md#营养标准#part3"

    def test_bullet_capped_too(self):
        """列表项也可能很长，同样受限。"""
        long_term = "很长的术语说明" * 100
        md = f"- **长术语**：{long_term}\n"
        chunks = split_markdown("a.md", md, max_chunk_chars=400)
        assert all(len(c.text) <= 400 for c in chunks), \
            f"最长 {max(len(c.text) for c in chunks)}"

    def test_strict_never_exceeds(self):
        """严格模式下不能有 2 倍溢出。

        历史实现用 `max_chars * 2` 作阈值，设 400 会产出 799 字的 chunk，
        照样被 512 token 截断 —— 那个"上限"是假的。
        """
        md = f"## 节\n\n{self.LONG}\n"
        for cap in (200, 300, 400):
            chunks = split_markdown("a.md", md, max_chunk_chars=cap)
            worst = max(len(c.text) for c in chunks)
            assert worst <= cap, f"cap={cap} 实际最长 {worst}"

    def test_none_disables_cap(self):
        md = f"## 营养标准\n\n{self.LONG}\n"
        chunks = split_markdown("a.md", md, max_chunk_chars=None)
        assert len(chunks) == 1
        assert len(chunks[0].text) > 400

    def test_cap_kinds_page_only_reproduces_legacy(self):
        """`cap_kinds={'page'}` 只切 page，heading 不受限 —— 复现历史基线用。"""
        md = f"## 营养标准\n\n{self.LONG}\n"
        chunks = split_markdown("a.md", md, max_chunk_chars=400,
                                cap_kinds={"page"}, strict=False)
        assert len(chunks) == 1
        assert len(chunks[0].text) > 400

    def test_part_suffix_differs_from_dup_suffix(self, tmp_path):
        """`#partN` 和 `#2` 语义不同，不能混用。

        `#2` = 同文件里两个同名标题（不同内容）→ 检索时分开
        `#partN` = 同一节被切开 → 检索时合并

        注意 `#2` 的去重发生在 `build()` 里，`split_markdown` 只负责切。
        """
        from scripts.build_kb_chunks import build

        (tmp_path / "a.md").write_text(
            "## 结论\n\n短内容一。\n\n## 结论\n\n短内容二。\n", encoding="utf-8")
        ids = [c.id for c in build(str(tmp_path), None, max_chunk_chars=400)]
        assert "a.md#结论" in ids
        assert "a.md#结论#2" in ids, f"同名标题应加 #2，实际 {ids}"


class TestRealCorpusCap:
    """在真实迁移包上验证上限生效。目录不存在时跳过。"""

    MD_DIR = os.path.join(
        os.path.expanduser("~"), "Desktop", "知识库迁移包-20261027", "md")

    @pytest.fixture(scope="class")
    def chunks(self):
        if not os.path.isdir(self.MD_DIR):
            pytest.skip("迁移包 md 目录不存在")
        from scripts.build_kb_chunks import build

        return build(self.MD_DIR, None)

    def test_no_chunk_over_cap(self, chunks):
        worst = max(len(c.text) for c in chunks)
        assert worst <= 400, f"最长 chunk {worst} 字，超过 400 上限"

    def test_no_chunk_over_bert_limit(self, chunks):
        """没有任何 chunk 超过 BGE 的 512 token 上限。"""
        over = [c for c in chunks if len(c.text) > 512]
        assert not over, f"{len(over)} 条超过 512，例如 {over[0].id}"

    def test_chunk_count_reasonable(self, chunks):
        """切细后条数应显著增加，但不能失控（会拖慢编码）。"""
        assert 6000 <= len(chunks) <= 12000, f"实际 {len(chunks)} 条"
