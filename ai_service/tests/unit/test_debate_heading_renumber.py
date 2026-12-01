# -*- coding: utf-8 -*-
"""争议区一级编号重编号（docs/193 §5.2 的 task-03 缺陷）

现象：重跑样本在共识区与学术争议区都用了「一、二、三」，stage3 报
「全篇一级编号重复」判失败。归因是两处：
1. 提示词第 13 条只约束了深度拓展板块，没提争议板块；
2. 后处理没有重编号这一步。

修在确定性后处理层（每次生成都会执行），提示词同时补齐。
这些用例钉住：
- 只改争议区的一级编号，共识区与正文列表不动；
- 已有（一）（二）时从最大编号续写，不造重号；
- 幂等；
- 重编号后 stage3 真的能通过（而不是靠改闸门）。
"""

from __future__ import annotations

import pytest

from pipeline_v32 import renumber_debate_headings, stage3_validate


COMMON = "【#COMMON_BEGIN#】\n一、为什么重要\n正文\n二、每天多少\n正文\n【#COMMON_END#】"


def wrap_debate(body: str) -> str:
    return f"【#DEBATE_ZONE_BEGIN#】\n学术争议\n\n{body}\n【#DEBATE_ZONE_END#】"


class TestRenumberDebateHeadings:
    def test_duplicate_h1_in_debate_is_renumbered(self):
        article = COMMON + "\n" + wrap_debate("一、剂量未统一\n正文\n二、个体差异\n正文")
        changed, report = renumber_debate_headings(article)
        assert report["renumbered"] == 2
        assert "（一）剂量未统一" in changed
        assert "（二）个体差异" in changed
        assert "一、剂量未统一" not in changed

    def test_common_section_h1_is_untouched(self):
        article = COMMON + "\n" + wrap_debate("一、剂量未统一")
        changed, _ = renumber_debate_headings(article)
        assert "一、为什么重要" in changed
        assert "二、每天多少" in changed

    def test_no_h1_in_debate_is_noop(self):
        article = COMMON + "\n" + wrap_debate("（一）已有二级编号\n正文")
        changed, report = renumber_debate_headings(article)
        assert changed == article
        assert report["renumbered"] == 0

    def test_continues_after_existing_second_level_numbering(self):
        """争议区已有（一）时，新编号从（二）开始，不与自己撞号"""
        article = wrap_debate("（一）已有\n正文\n一、新条目\n正文")
        changed, report = renumber_debate_headings(article)
        assert report["renumbered"] == 1
        assert "（二）新条目" in changed

    def test_article_without_debate_zone_is_noop(self):
        article = COMMON
        assert renumber_debate_headings(article)[0] == article

    def test_renumber_is_idempotent(self):
        article = COMMON + "\n" + wrap_debate("一、甲\n二、乙")
        first, _ = renumber_debate_headings(article)
        second, report = renumber_debate_headings(first)
        assert first == second
        assert report["renumbered"] == 0

    def test_stage3_passes_after_renumbering(self):
        article = "\n".join([
            "【#META#】", "标题：x", "【#ALL_INTRO#】", "引言",
            "【#SUMMARY_FAST#】", "摘要一", "【#SUMMARY_DEEP#】", "摘要二",
            "【#SUMMARY_ALL#】", "摘要三",
            "【#COMMON_BEGIN#】", "一、甲", "正文", "二、乙", "正文", "【#COMMON_END#】",
            "【#DEEP_PLUS_BEGIN#】", "（一）补充", "正文", "【#DEEP_PLUS_END#】",
            "【#DEBATE_ZONE_BEGIN#】", "学术争议", "一、争议甲", "正文", "二、争议乙", "正文",
            "【#DEBATE_ZONE_END#】",
            "【#CONCLUDE_FAST#】", "结论一", "【#CONCLUDE_DEEP#】", "结论二",
            "【#CONCLUDE_ALL#】", "结论三", "【#REF_LIST#】", "[1] 指南",
        ])
        before = stage3_validate(article, use_ollama=False, ollama_model="", tracker={})
        assert before["pass"] is False
        assert any("一级编号重复" in e for e in before["structure_errors"])

        fixed, _ = renumber_debate_headings(article)
        after = stage3_validate(fixed, use_ollama=False, ollama_model="", tracker={})
        assert after["pass"] is True
        assert after["structure_errors"] == []


class TestChineseNumeral:
    @pytest.mark.parametrize("value,expected", [(1, "一"), (9, "九"), (10, "十"),
                                                (11, "十一"), (12, "十二"), (21, "二十一")])
    def test_number_to_chinese(self, value, expected):
        from pipeline_v32 import _cn_number

        assert _cn_number(value) == expected

    @pytest.mark.parametrize("text,expected", [("一", 1), ("十", 10), ("十二", 12), ("二十一", 21)])
    def test_chinese_to_number(self, text, expected):
        from pipeline_v32 import _cn_to_int

        assert _cn_to_int(text) == expected
