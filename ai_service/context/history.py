# -*- coding: utf-8 -*-
"""对话历史裁剪：**一处决定留多少**，并按问答成对裁剪。

修掉的两个问题
--------------
**① 两处上限不一致。** 改造前是"取 6 条，再手工切最后 4 条"
（``get_context(max_messages=6)`` 之后 ``context_messages[-4:]``）——
到底留几条取决于两个数字谁先生效，读代码的人得出两种结论。
现在只有一个入口 ``trim_history``。

**② 按条数切会把问答切成单边。** 只按条数截断时，很容易出现
"留下了一个 assistant 回答，但它对应的用户提问被切掉了" ——
模型看到一段没有问题的答案，只能瞎接。所以裁剪**以问答为单位**，
宁可少留一轮，也不留半轮。

预算优先按**字符**而不是条数
----------------------------
条数相同、长度可以差一个数量级（"好"vs 五百字回答）。
字符预算才是真正决定"占了多少上下文"的量，条数只作为兜底上限。
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

# 默认值：4 轮对话 ≈ 8 条消息，与改造前实际生效的 4 条上限意图一致，
# 但明确成"轮"而不是"条"。
DEFAULT_MAX_MESSAGES = 4
# 历史部分的字符预算。超了就继续往前丢整轮。
DEFAULT_MAX_CHARS = 1600
# 单条消息的字符上限（防止一条超长回答吃光整个预算）
DEFAULT_MAX_CHARS_PER_MESSAGE = 600


@dataclass
class HistoryAssembly:
    """历史装配结果。"""

    messages: List[Dict[str, str]] = field(default_factory=list)
    available: int = 0          # 数据库里取到几条
    kept: int = 0
    dropped_messages: int = 0
    dropped_turns: int = 0
    truncated: int = 0          # 被单条上限截断的条数
    budget_chars: int = 0
    used_chars: int = 0

    @property
    def is_empty(self) -> bool:
        return not self.messages

    def to_dict(self) -> Dict[str, Any]:
        """写入 trace 的元信息（正文不入库）。"""
        return {
            "ctx_history_available": self.available,
            "ctx_history_kept": self.kept,
            "ctx_history_dropped": self.dropped_messages,
            "ctx_history_dropped_turns": self.dropped_turns,
            "ctx_history_truncated": self.truncated,
            "ctx_history_chars": self.used_chars,
        }


def _content_len(msg: Dict[str, Any]) -> int:
    return len(str(msg.get("content") or ""))


def _normalize(msg: Dict[str, Any]) -> Dict[str, str]:
    role = str(msg.get("role") or "user").strip().lower()
    if role not in ("user", "assistant", "system"):
        role = "user"
    return {"role": role, "content": str(msg.get("content") or "")}


def _group_turns(messages: Sequence[Dict[str, str]]) -> List[List[Dict[str, str]]]:
    """按"问答成对"分组：以 user 消息为起点，带上其后紧跟的 assistant 回复。

    开头连续出现的 assistant 消息（没有配对提问）单独成组 ——
    它们**不该**被当成完整的一轮，裁剪时会优先丢弃。
    """
    turns: List[List[Dict[str, str]]] = []
    current: List[Dict[str, str]] = []
    for msg in messages:
        if msg["role"] == "user":
            if current:
                turns.append(current)
            current = [msg]
        else:
            if not current:
                # 悬空的 assistant：自成一组，且会被优先丢弃
                turns.append([msg])
            else:
                current.append(msg)
    if current:
        turns.append(current)
    return turns


def trim_history(messages: Optional[Sequence[Dict[str, Any]]],
                 *,
                 max_turns: int = DEFAULT_MAX_MESSAGES,
                 max_chars: int = DEFAULT_MAX_CHARS,
                 max_chars_per_message: int = DEFAULT_MAX_CHARS_PER_MESSAGE,
                 ) -> HistoryAssembly:
    """裁剪对话历史。**从最近往最早保留整轮**，直到触到任一预算。

    Args:
        messages: 原始历史（顺序为时间正序）。
        max_turns: 最多保留几轮问答。
        max_chars: 历史整体的字符预算。
        max_chars_per_message: 单条消息的字符上限（超长回答会被截断）。
    """
    asm = HistoryAssembly(budget_chars=max_chars)
    raw = [m for m in (messages or []) if isinstance(m, dict)]
    asm.available = len(raw)
    if not raw:
        return asm

    normalized = [_normalize(m) for m in raw]
    # 单条超长截断：一条五百字回答不该吃光整个历史预算
    for msg in normalized:
        if len(msg["content"]) > max_chars_per_message:
            msg["content"] = msg["content"][:max_chars_per_message] + "…"
            asm.truncated += 1

    turns = _group_turns(normalized)
    kept_turns: List[List[Dict[str, str]]] = []
    used = 0
    for turn in reversed(turns):
        if len(kept_turns) >= max(1, max_turns):
            asm.dropped_turns = len(turns) - len(kept_turns)
            break
        turn_chars = sum(_content_len(m) for m in turn)
        if kept_turns and used + turn_chars > max_chars:
            asm.dropped_turns = len(turns) - len(kept_turns)
            break
        kept_turns.append(turn)
        used += turn_chars

    asm.messages = [m for turn in reversed(kept_turns) for m in turn]
    asm.kept = len(asm.messages)
    asm.dropped_messages = asm.available - asm.kept
    asm.used_chars = sum(_content_len(m) for m in asm.messages)
    return asm
