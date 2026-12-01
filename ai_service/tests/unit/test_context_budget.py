# -*- coding: utf-8 -*-
"""上下文预算与装配单元测试。

守住三条契约：
1. **预算硬约束**：装配结果的正文长度不超过配置上限；
2. **截断可解释**：超限时截到句子边界，且"被截断/被丢弃"必须留痕，不静默处理；
3. **单一装配**：模型侧与校验侧使用同一函数，产出同一份文本
   （改造前是两份格式不同的拼接，导致事实校验核查的不是模型读到的内容）。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from context import (  # noqa: E402
    KnowledgeBlock,
    build_knowledge_context,
    truncate_at_sentence,
)


# ----------------------------------------------------------------------
# 句子级截断
# ----------------------------------------------------------------------

def test_truncate_no_change_when_within_limit():
    text = "孕期可以适量吃三文鱼，但必须彻底加热熟透。"
    out, truncated = truncate_at_sentence(text, 100)
    assert out == text
    assert truncated is False


def test_truncate_at_sentence_boundary():
    text = "第一句完整内容。第二句完整内容。第三句会被切掉一部分内容。"
    out, truncated = truncate_at_sentence(text, 20)
    assert truncated is True
    assert out == "第一句完整内容。第二句完整内容。"  # 截在句末，不出现半句
    assert not out.endswith("…")


def test_truncate_hard_cut_when_first_sentence_too_long():
    """首句本身超预算 → 硬截并补省略号，让"被截断"这件事可见。"""
    text = "这是一句非常长的话" * 20
    out, truncated = truncate_at_sentence(text, 40)
    assert truncated is True
    assert len(out) <= 41  # 40 字符 + 省略号
    assert out.endswith("…")


def test_truncate_zero_limit():
    out, truncated = truncate_at_sentence("任意文本", 0)
    assert out == ""
    assert truncated is True


# ----------------------------------------------------------------------
# 装配与预算
# ----------------------------------------------------------------------

def _hits(n: int, size: int = 100) -> list:
    return [
        {"content": f"卡片{i}：" + "营养事实" * (size // 4),
         "metadata": {"source": f"doc{i}.pdf"}, "score": 1.0 - i * 0.1}
        for i in range(n)
    ]


def test_budget_is_enforced():
    """无论命中多少条，正文长度都不得超过预算。"""
    assembly = build_knowledge_context(_hits(20), budget_chars=300)
    assert assembly.used_chars <= 300
    assert assembly.budget_chars == 300


def test_empty_input_yields_empty_text():
    assembly = build_knowledge_context([])
    assert assembly.is_empty
    assert assembly.text == ""
    assert assembly.blocks == []


def test_invalid_entries_dropped_and_recorded():
    assembly = build_knowledge_context([
        {"content": ""},                       # 空内容 → 丢弃
        {"content": "有效卡片内容。"},           # 有效
        "not-a-dict",                          # 非法类型 → 丢弃
    ])
    assert len(assembly.blocks) == 1
    assert assembly.dropped == 2


def test_duplicates_deduped():
    same = {"content": "重复的卡片内容。", "metadata": {"source": "a.pdf"}}
    assembly = build_knowledge_context([same, dict(same)])
    assert len(assembly.blocks) == 1
    assert assembly.deduped == 1


def test_authority_blocks_come_first():
    assembly = build_knowledge_context([
        {"content": "普通来源卡片内容。", "is_authority": False},
        {"content": "权威来源卡片内容。", "is_authority": True},
    ])
    assert assembly.blocks[0].is_authority is True
    assert assembly.text.index("权威来源") < assembly.text.index("普通来源")


def test_truncation_and_drop_are_recorded():
    """超预算时必须留痕：要么 truncated、要么 dropped，不得静默。"""
    assembly = build_knowledge_context(_hits(10, size=200), budget_chars=250)
    assert assembly.truncated + assembly.dropped > 0
    meta = assembly.to_dict()
    assert meta["ctx_budget_chars"] == 250
    assert meta["ctx_used_chars"] <= 250
    assert set(meta) >= {
        "ctx_budget_chars", "ctx_used_chars", "ctx_blocks",
        "ctx_dropped", "ctx_truncated", "ctx_deduped",
    }


def test_header_can_be_disabled():
    """校验侧用 header="" —— 与 prompt 侧共用装配逻辑但去掉头部标识。"""
    hits = _hits(2, size=40)
    with_header = build_knowledge_context(hits, budget_chars=500)
    without_header = build_knowledge_context(hits, budget_chars=500, header="")
    assert with_header.text.startswith("\n---知识库参考---\n")
    assert not without_header.text.startswith("\n---知识库参考---")
    # 正文部分一致：同一装配器，只是头部不同
    assert with_header.text.endswith(without_header.text.lstrip("\n"))


def test_accepts_dataclass_blocks():
    assembly = build_knowledge_context([
        KnowledgeBlock(content="来自 dataclass 的卡片。", is_authority=True, source="x"),
    ])
    assert "[权威]" in assembly.text
    assert assembly.blocks[0].source == "x"
