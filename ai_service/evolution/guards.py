# -*- coding: utf-8 -*-
"""提案质量守卫（门禁之外的确定性防线）。

背景（2026-10-17 实测）
----------------------
用本地 qwen2.5-7b 跑了一次真实提案，模型把差评样例里的**具体问题**
（"高血压患者能否食用鸡蛋？""糖尿病患者如何选择水果？"）直接写进了系统模板。
占位符校验通过、测试全绿、门禁抓不到 —— 这是**语义过拟合**，只能靠
"不用弱模型"来解决（见 loop._default_llm_call 的 fail-closed）。

本模块只保留两条**确定性**守卫，作为纵深防御：

1. ``check_no_verbatim_copy``：提案里出现与样例连续重合 ≥16 字的长片段 → 拒。
   抓"照抄样例"这一最粗暴的过拟合（16 字在中文里已远超巧合长度）。
2. ``check_length_delta``：改动幅度超过基线的 60% → 拒。
   提示词优化应当是"针对性强化"，不是"整篇重写"；大幅重写的回归风险不可控。
"""

from typing import Dict, List, Sequence

MIN_COPY_LEN = 16
MAX_DELTA_RATIO = 0.6


def _longest_common_substring(a: str, b: str) -> int:
    """最长公共子串长度（滚动数组 DP，两个短文本足够快）。"""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def check_no_verbatim_copy(text: str, examples: Sequence[Dict[str, str]]) -> List[str]:
    """提案不得照抄样例（连续 ≥16 字重合即视为照抄）。"""
    problems: List[str] = []
    for i, ex in enumerate(examples, 1):
        for field in ("question", "answer"):
            src = (ex.get(field) or "").strip()
            if len(src) < MIN_COPY_LEN:
                continue
            n = _longest_common_substring(text, src)
            if n >= MIN_COPY_LEN:
                problems.append(
                    f"疑似照抄样例{i}的{field}（连续重合 {n} 字）—— 模板不应包含个案内容")
    return problems


def check_length_delta(text: str, baseline: str) -> List[str]:
    """改动幅度不得超过基线的 60%（防止整篇重写）。"""
    base_len = max(len(baseline or ""), 1)
    delta = abs(len(text or "") - base_len) / base_len
    if delta > MAX_DELTA_RATIO:
        return [f"改动幅度过大（{delta:.0%} > {MAX_DELTA_RATIO:.0%}）—— "
                f"提示词优化应是针对性强化，不是整篇重写"]
    return []


def check_proposal_quality(text: str, baseline: str,
                           examples: Sequence[Dict[str, str]] = ()) -> List[str]:
    """质量守卫总入口；返回问题列表（空 = 通过）。"""
    return (check_no_verbatim_copy(text, examples)
            + check_length_delta(text, baseline))
