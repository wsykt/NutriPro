# -*- coding: utf-8 -*-
"""PII 脱敏单测。

两侧风险都要测：
- **漏脱**（敏感信息进日志）→ 合规风险；
- **错脱**（把正常内容替换掉）→ 日志失去诊断价值。

本项目对姓名采取保守策略，因此"不该脱的没被脱"同样是必须守住的断言。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from utils import pii  # noqa: E402


# ----------------------------------------------------------------------
# 结构化强标识：应当脱敏
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text,label", [
    ("我的手机号是13812345678", "phone"),
    ("联系电话 15900001111 方便回访", "phone"),
    ("身份证号110101199003074512", "id_card"),
    ("身份证 11010119900307451X 请核对", "id_card"),
    ("邮箱 zhangsan@example.com 是我的", "email"),
    ("卡号 6222021234567890123 请勿外传", "bank_card"),
    ("家里电话 010-12345678", "landline"),
])
def test_structured_identifiers_are_redacted(text, label):
    redacted, hits = pii.redact(text)
    assert hits.get(label, 0) >= 1, f"{label} 未被识别: {text}"
    assert "13812345678" not in redacted
    assert pii._MASKS[label] in redacted


def test_id_card_not_swallowed_by_bank_card_pattern():
    """18 位身份证必须先于 16~19 位银行卡模式匹配。

    顺序写反时，身份证会被替换成 [银行卡] —— 脱敏仍然生效，但类型标错，
    事后按类型排查会得出错误结论。
    """
    redacted, hits = pii.redact("身份证110101199003074512")
    assert hits.get("id_card") == 1
    assert "bank_card" not in hits
    assert "[身份证]" in redacted


def test_phone_not_matched_inside_longer_digit_run():
    """边界断言必须生效：19 位数字不应被切成"手机号 + 残余数字"。"""
    _, hits = pii.redact("订单号1234567890123456789")
    assert "phone" not in hits


def test_mask_preserves_context():
    """替换为占位符而非空串 —— 抹掉会让句子读不通，损害诊断价值。"""
    redacted, _ = pii.redact("我的手机号是13812345678，请记录")
    assert redacted.startswith("我的手机号是")
    assert redacted.endswith("，请记录")


# ----------------------------------------------------------------------
# 姓名：保守策略
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "我叫张伟",
    "姓名：李小明",
    "患者：王芳",
])
def test_name_redacted_with_explicit_lead(text):
    redacted, hits = pii.redact(text)
    assert hits.get("name", 0) >= 1
    assert "[姓名]" in redacted
    # 引导词保留，可读性不受损
    assert text.split("：")[0].split("叫")[0] in redacted or "叫" in redacted or "：" in redacted


@pytest.mark.parametrize("text", ["张女士今年58岁", "李大爷血压偏高", "王阿姨血糖高"])
def test_name_redacted_with_honorific(text):
    redacted, hits = pii.redact(text)
    assert hits.get("name", 0) >= 1
    assert "[姓名]" in redacted


@pytest.mark.parametrize("text", [
    "高血压患者应注意低盐饮食",
    "糖尿病需要长期管理",
    "建议多吃蔬菜水果",
    "孕妇应避免饮酒",
    "运动后补充蛋白质",
])
def test_plain_medical_terms_are_not_redacted(text):
    """核心反例：绝不能把普通医学名词当成姓名替换掉。

    中文姓名没有可靠边界，裸匹配两三字中文串会把「高血压」也脱掉，
    那样日志就彻底失去诊断价值 —— 这比漏脱几个姓名更糟。
    """
    redacted, hits = pii.redact(text)
    assert hits == {}, f"误脱: {text} -> {redacted}"
    assert redacted == text


# ----------------------------------------------------------------------
# 住址
# ----------------------------------------------------------------------

def test_address_redacted_only_with_lead_word():
    redacted, hits = pii.redact("住址：北京市朝阳区某小区3号楼")
    assert hits.get("address") == 1
    assert "[地址]" in redacted
    assert "北京市" not in redacted


def test_address_not_redacted_without_lead():
    text = "北京是北方城市"
    redacted, hits = pii.redact(text)
    assert hits == {}
    assert redacted == text


# ----------------------------------------------------------------------
# 边界与开关
# ----------------------------------------------------------------------

def test_redact_passes_through_non_string():
    assert pii.redact(None) == (None, {})
    assert pii.redact(123) == (123, {})
    assert pii.redact("") == ("", {})


def test_redact_counts_multiple_hits():
    _, hits = pii.redact("联系13812345678或13900001111均可")
    assert hits.get("phone") == 2


def test_safe_for_storage_drops_content_by_default():
    """默认不落正文：这是合规基线，不是可选优化。"""
    content, hits = pii.safe_for_storage("我的手机号是13812345678")
    assert content == ""
    # 但命中统计仍应保留，供审计统计而不泄内容
    assert hits.get("phone") == 1


def test_disabled_switch_is_respected(monkeypatch):
    monkeypatch.setattr(pii, "enabled", lambda: False)
    text = "手机号13812345678"
    redacted, hits = pii.redact(text)
    assert redacted == text
    assert hits == {}
