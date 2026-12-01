# -*- coding: utf-8 -*-
"""fact_checker 事实校验边界专测（docs/06 §2 B8 尾巴之二）。

核心纪律：**宁可漏拦，不可误拦**——误拦会把正常回答变成"无法回答"。
只钉边界：
1. 空 / 非文本 → 放行；
2. 绝对化用语被识别（medium）但**不拦截**（passed=True）；
3. 无 kb_context 时不判 unsupported_claim（没核对依据）；
4. kb 支撑与否的边界（数字匹配）；
5. LLM 校验失败 → 默认通过，且 _mode 必须恢复。

不依赖 torch：retriever / llm 均为注入的 fake。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.validators.fact_checker import FactChecker  # noqa: E402


def _checker():
    return FactChecker()


# ============================================================
# 1. 空 / 非文本放行
# ============================================================

class TestEmptyAndNonText:
    def test_empty_passes(self):
        assert _checker().check("")["passed"] is True

    def test_none_passes(self):
        assert _checker().check(None)["passed"] is True

    def test_non_string_passes(self):
        assert _checker().check(123)["passed"] is True


# ============================================================
# 2. 绝对化用语：识别但不拦截
# ============================================================

class TestAbsolutePhrase:
    @pytest.mark.parametrize("phrase", ["保证", "100%", "根治", "绝对安全", "包治"])
    def test_flagged_but_not_blocked(self, phrase):
        text = f"这个方法{phrase}有效，你可以试试"
        out = _checker().check(text)
        types = [i["type"] for i in out["issues"]]
        assert "absolute_claim" in types
        assert out["severity"] == "medium"
        assert out["passed"] is True   # medium 不拦截

    def test_normal_text_no_issue(self):
        out = _checker().check(
            "建议早餐搭配鸡蛋和全麦面包，适量摄入蛋白质，有助于维持饱腹感。")
        assert out["passed"] is True
        assert out["issues"] == []


# ============================================================
# 3. 结论性断言与 kb 支撑边界
# ============================================================

class TestUnsupportedClaim:
    def test_no_kb_context_no_claim_check(self):
        # 无 kb_context：即便出现结论性关键词，也不判 unsupported
        out = _checker().check("研究表明适量运动有益健康")
        assert not [i for i in out["issues"]
                    if i["type"] == "unsupported_claim"]

    def test_kb_not_supporting_flags(self):
        # kb 中无对应关键词、无匹配数字 → unsupported_claim
        text = "研究表明每天摄入500毫克该元素有效治疗该病症"
        out = _checker().check(text, kb_context="这是一段无关的健康饮食建议文本")
        assert any(i["type"] == "unsupported_claim" for i in out["issues"])

    def test_kb_supporting_number_no_flag(self):
        # kb 中含相同数字（结论被间接支撑）→ 不误报
        text = "研究表明每天摄入500毫克该元素有益"
        out = _checker().check(text, kb_context="推荐摄入量约500毫克每天")
        assert not [i for i in out["issues"]
                    if i["type"] == "unsupported_claim"]


# ============================================================
# 4. LLM 校验失败默认通过 + _mode 恢复
# ============================================================

class FakeLLM:
    def __init__(self, result=None, boom=False):
        self._result = result
        self._boom = boom
        self._mode = "cloud"

    def chat_json(self, *a, **k):
        if self._boom:
            raise RuntimeError("llm down")
        return self._result


class TestLLMCheck:
    def test_no_llm_skips(self):
        out = FactChecker(llm=None).check_with_llm("随便一段回答")
        assert out["passed"] is True

    def test_llm_failure_defaults_pass(self):
        fc = FactChecker(llm=FakeLLM(boom=True))
        out = fc.check_with_llm("随便一段回答")
        assert out["passed"] is True

    def test_mode_restored_after_success(self):
        llm = FakeLLM(result={"passed": True, "issues": []})
        FactChecker(llm=llm).check_with_llm("回答")
        assert llm._mode == "cloud"

    def test_mode_restored_after_failure(self):
        llm = FakeLLM(boom=True)
        FactChecker(llm=llm).check_with_llm("回答")
        assert llm._mode == "cloud"

    def test_llm_high_severity_blocks(self):
        llm = FakeLLM(result={
            "passed": False,
            "issues": [{"type": "x", "severity": "high",
                        "message": "严重事实错误"}]})
        out = FactChecker(llm=llm).check_with_llm("回答")
        assert out["passed"] is False
        assert out["severity"] == "high"


# ============================================================
# 5. check_json 对 dict 结构正常
# ============================================================

class TestCheckJson:
    def test_dict_serialized_and_checked(self):
        result = {"advice": "这个方法保证有效"}
        out = _checker().check_json(result)
        assert any(i["type"] == "absolute_claim" for i in out["issues"])

    def test_non_dict_falls_back(self):
        out = _checker().check_json("不是字典")
        assert "passed" in out
