# -*- coding: utf-8 -*-
"""失败信号采集（全自动优化的输入侧）。

数据来源（全部只读，不写任何业务库）：
- ``feedback/store.badcases()`` —— 用户 👎 反馈（含原因与 trace 归因）；
- ``flywheel/store.bad_samples()`` —— 飞轮样本库里的差样本。

设计纪律
--------
1. **脱敏前置**：送进 LLM 的文本先过 ``redact``（手机号/身份证/邮箱打码）。
   优化提示词不需要真实身份信息，多送一个字就多一个泄漏面。
2. **按 func_type 聚合**：优化对象是"某个功能的提示词"，不是"某一条回答"。
   单条 badcase 不足以支撑改动（噪声），聚合到功能维度才有统计意义。
3. **样例有上限**：每个功能最多带 ``MAX_EXAMPLES`` 条样例，避免 prompt 过长
   且降低"模型盯着一条个案改全量模板"的过拟合风险。
"""

import re
import logging

logger = logging.getLogger(__name__)
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

MAX_EXAMPLES = 4
MAX_TEXT_LEN = 240          # 单条样例截断长度

_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_ID_RE = re.compile(r"\b\d{17}[\dXx]\b")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def redact(text: str) -> str:
    """把明显的个人标识打码（优化 prompt 不需要真实身份信息）。"""
    if not text:
        return ""
    s = _PHONE_RE.sub("1**********", str(text))
    s = _ID_RE.sub("******************", s)
    s = _EMAIL_RE.sub("***@***", s)
    return s[:MAX_TEXT_LEN]


@dataclass
class Signal:
    """按功能聚合的失败信号。"""

    func_type: str
    bad_count: int = 0
    reasons: Counter = field(default_factory=Counter)
    examples: List[Dict[str, str]] = field(default_factory=list)

    def add(self, question: str, answer: str, reason: str = "") -> None:
        self.bad_count += 1
        if reason:
            self.reasons[reason] += 1
        if len(self.examples) < MAX_EXAMPLES:
            self.examples.append({
                "question": redact(question),
                "answer": redact(answer),
                "reason": redact(reason),
            })

    def to_brief(self) -> str:
        """给 LLM 的问题简报（人类可读，控制长度）。"""
        lines = [f"功能：{self.func_type}",
                 f"差评数：{self.bad_count}"]
        if self.reasons:
            top = "，".join(f"{k}×{v}" for k, v in self.reasons.most_common(5))
            lines.append(f"主要原因：{top}")
        for i, ex in enumerate(self.examples, 1):
            lines.append(f"样例{i}｜问：{ex['question']}")
            lines.append(f"      答：{ex['answer']}")
            if ex["reason"]:
                lines.append(f"      差评原因：{ex['reason']}")
        return "\n".join(lines)


def aggregate(records: Iterable[Dict[str, Any]]) -> Dict[str, Signal]:
    """把原始记录聚合成 ``{func_type: Signal}``。

    记录的 ``func_type`` 字段可能叫 ``capability`` / ``func_type`` / ``type``
    （三个存储的历史命名不同），按优先级取第一个非空值。
    """
    signals: Dict[str, Signal] = {}
    for r in records:
        func = str(r.get("func_type") or r.get("capability") or r.get("type") or "qa").strip()
        if not func:
            func = "qa"
        sig = signals.setdefault(func, Signal(func_type=func))
        sig.add(
            question=str(r.get("question") or r.get("q") or ""),
            answer=str(r.get("answer") or r.get("a") or ""),
            reason=str(r.get("reason") or r.get("rating_reason") or ""),
        )
    return signals


def collect_from_stores(limit: int = 200) -> Dict[str, Signal]:
    """从反馈库与飞轮库读差样本（只读；任何一侧失败都不影响另一侧）。"""
    records: List[Dict[str, Any]] = []
    try:
        from feedback.store import feedback_store
        records.extend(feedback_store.badcases(limit=limit) or [])
    except Exception as exc:
        logger.warning("feedback signal collection failed: %s", type(exc).__name__)
    try:
        from flywheel.store import sample_store
        records.extend(sample_store.bad_samples(limit=limit) or [])
    except Exception as exc:
        logger.warning("flywheel signal collection failed: %s", type(exc).__name__)
    return aggregate(records)
