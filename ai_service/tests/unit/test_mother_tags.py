# -*- coding: utf-8 -*-
"""母稿标签笔误修复的防回归测试（2026-11-13）。

背景（本测试存在的理由）
------------------------
连续候选任务实测里，有一条任务正文完整、结论齐全，但模型把
`【#CONCLUDE_ALL#】` 写成了 `【CONCLUDE_ALL#】`，stage3 判"缺标签"。
这类错误可以无歧义判定，于是加了一步**只改标记字符**的修复。

修复边界必须钉死：它不能变成"缺标签就补"的兜底，否则结构缺失会被
静默粉饰。下面每条用例都对应一种"不该修"的情形。
"""
import pipeline_v32 as pipeline


def _article():
    return "\n".join(f"{tag}\n正文段落。" for tag in pipeline.MOTHER_TAGS)


class TestRepairTagTypos:
    def test_missing_hash_is_repaired(self):
        malformed = _article().replace("【#CONCLUDE_ALL#】", "【CONCLUDE_ALL#】")
        repaired, repairs = pipeline.repair_tag_typos(malformed)
        assert "【#CONCLUDE_ALL#】" in repaired
        assert repaired.count("【#CONCLUDE_ALL#】") == 1
        assert repairs == ["【CONCLUDE_ALL#】 → 【#CONCLUDE_ALL#】"]

    def test_correct_article_is_untouched(self):
        article = _article()
        repaired, repairs = pipeline.repair_tag_typos(article)
        assert repaired == article
        assert repairs == []

    def test_does_not_create_a_duplicate_tag(self):
        """正文已有正确标签时，另一处残缺不能再补——否则会造出两个同名标签"""
        article = _article() + "\n【CONCLUDE_ALL#】\n残留片段。"
        repaired, repairs = pipeline.repair_tag_typos(article)
        assert repaired.count("【#CONCLUDE_ALL#】") == 1
        assert repairs == []

    def test_ambiguous_multiple_typos_are_left_alone(self):
        article = _article().replace(
            "【#CONCLUDE_ALL#】", "【CONCLUDE_ALL#】\n片段甲。\n【CONCLUDE_ALL#】"
        )
        repaired, repairs = pipeline.repair_tag_typos(article)
        assert "【#CONCLUDE_ALL#】" not in repaired
        assert repairs == []

    def test_unknown_brackets_in_prose_are_untouched(self):
        article = _article() + "\n正文里的【注意#】不是母稿标签。"
        repaired, repairs = pipeline.repair_tag_typos(article)
        assert "【注意#】" in repaired
        assert repairs == []

    def test_stage3_still_fails_when_tag_is_truly_absent(self):
        """修复不是补内容：整段标签删掉，stage3 必须继续判失败"""
        article = _article().replace("【#CONCLUDE_ALL#】", "")
        repaired, repairs = pipeline.repair_tag_typos(article)
        assert repairs == []
        result = pipeline.stage3_validate(repaired, use_ollama=False, ollama_model="", tracker={})
        assert result["pass"] is False
        assert "【#CONCLUDE_ALL#】" in result["missing"]

    def test_stage3_passes_after_repairing_a_typo_only(self):
        malformed = _article().replace("【#CONCLUDE_ALL#】", "【CONCLUDE_ALL#】")
        before = pipeline.stage3_validate(malformed, use_ollama=False, ollama_model="", tracker={})
        assert before["pass"] is False
        repaired, _ = pipeline.repair_tag_typos(malformed)
        after = pipeline.stage3_validate(repaired, use_ollama=False, ollama_model="", tracker={})
        assert after["pass"] is True
