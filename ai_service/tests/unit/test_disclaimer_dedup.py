"""免责声明去重（Stage 7 后处理）的回归测试。

这块曾被一个字符类写错，导致**所有回答的结尾都被截成半截**：
`[免责声明|温馨提示|Disclaimer]` 是字符类，只匹配「一个字」，
于是 `【温馨提示：本内容…不构成医疗建议…】` 从「提」开始匹配，
把「示：…」整段删掉，用户看到的是「【温馨提」。

修复的关键是把它改成非捕获分组 `(?:...)`。这里把「该删的」和
「不该动的」都钉住，避免以后又被改回字符类。
"""
from __future__ import annotations

import pytest

from agent.orchestrator import AgentOrchestrator


@pytest.fixture()
def post():
    """只取后处理方法，不构造整个 Orchestrator（它要加载模型）。"""
    return AgentOrchestrator._stage_post_process


class TestDisclaimerDedup:
    def test_standard_bracketed_disclaimer_is_removed_whole(self, post):
        text = "西瓜热量约 30 kcal。\n\n【温馨提示：本内容仅供膳食科普参考，不构成医疗建议，慢性病请遵从执业医师指导。】"
        out = post(None, text, provider="ollama")
        # 正文保留，声明整条消失 —— 不能留下「【温馨提」这种半截
        assert "30 kcal" in out
        assert "温馨提" not in out
        assert "【" not in out

    def test_bold_disclaimer_is_removed(self, post):
        out = post(None, "结论。\n\n**免责声明：本内容不构成医疗建议。**", provider="ollama")
        assert "免责声" not in out
        assert out.startswith("结论")

    def test_plain_disclaimer_without_brackets(self, post):
        out = post(None, "结论。\n\n温馨提示：多喝水有好处，仅供参考。", provider="ollama")
        assert "温馨提示" not in out

    def test_short_form_is_not_mangled(self, post):
        """曾经的 bug：`提示：以下内容仅供参考` 被删成 `提`。"""
        text = "血压高要注意。\n\n提示：以下内容仅供参考，具体请咨询医生。"
        out = post(None, text, provider="ollama")
        # 这条不是标准声明格式（没有「免责声明/温馨提示」完整词），应原样保留
        assert "提示：以下内容仅供参考" in out
        assert out.rstrip().endswith("医生。")

    def test_mention_without_disclaimer_language_is_kept(self, post):
        text = "正文里提到温馨提示这个词，但没有免责语。"
        assert post(None, text, provider="ollama") == text

    def test_three_newlines_collapsed(self, post):
        out = post(None, "甲\n\n\n\n乙", provider="ollama")
        assert "\n\n\n" not in out

    def test_standard_disclaimer_appended_for_cloud(self, post):
        out = post(None, "结论。", provider="deepseek")
        assert "不构成医疗建议" in out

    def test_no_duplicate_disclaimer_for_cloud(self, post):
        """模型自己写了标准声明 → 删掉 → 只补一次，不能出现两遍。"""
        text = "结论。\n\n温馨提示：本内容仅供膳食科普参考，不构成医疗建议，慢性病请遵从执业医师指导。"
        out = post(None, text, provider="deepseek")
        assert out.count("不构成医疗建议") == 1
