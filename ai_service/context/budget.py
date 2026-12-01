# -*- coding: utf-8 -*-
"""知识库上下文的统一装配与预算控制。

职责单一：把检索命中（hits）组装成一段**有预算上限、可解释、可留痕**的
上下文文本，供「注入 prompt」与「事实校验」共用。

为什么共用一份很重要
--------------------
改造前有两个装配器产出格式不同的上下文：

::

    # 注入 prompt（无上限）
    context = "\\n---知识库参考---\\n"
    for r in kb_results:
        context += f"- {r['content']}{tag}\\n"

    # 供校验组件（硬截断 800 字符，格式还不同）
    kb_context = "\\n".join(h.get("content","") for h in hits)[:800]

结果是"事实校验"核查的文本并不是模型真正读到的文本 —— 治理闭环里
最不该出现的就是这种东西。现在两者调用同一个 ``build_knowledge_context()``。

截断策略
--------
超预算时**截到句子边界**而不是字符位置：

- 在预算范围内找最后一个句末标点（。！？；!?;\\n），从它之后切断；
- 若句末标点出现过早（不足预算的一半），说明这一整句本身就超预算，
  此时按字符硬截并补省略号 —— 至少让"被截断"这件事可见。

块级预算分配用贪心：按优先级（权威来源优先，其次保持检索序）逐块满足，
预算耗尽后的块被记为 ``dropped`` 并从结果中移除；某块装不下时截断该块
并记为 ``truncated``。**丢弃与截断都会留痕**，不做静默处理。
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 句末标点：中文标点 + 英文标点 + 换行
_SENTENCE_END_RE = re.compile(r"[。！？；!?;\n]")

# 默认预算（字符）。取 ~1200 是因为：健康问答的知识库卡片平均 150-250 字，
# 3-5 条命中刚好落在这一区间内，超出部分对答案的边际贡献已明显下降。
DEFAULT_KB_BUDGET_CHARS = 1200

# 建议的最少可读长度：低于此长度的截断结果对模型几乎无信息量，不如整块丢弃
_MIN_USEFUL_CHARS = 40

# 上下文头部（与改造前保持一致的标识，避免影响 prompt 语义）
DEFAULT_HEADER = "\n---知识库参考---\n"


def truncate_at_sentence(text: str, limit: int) -> Tuple[str, bool]:
    """把文本截断到不超过 ``limit`` 字符，优先截在句子边界。

    Args:
        text: 原文
        limit: 字符上限（<=0 时返回空串）

    Returns:
        ``(截断后的文本, 是否发生了截断)``
    """
    if limit <= 0:
        return "", bool(text)
    if text is None:
        return "", False
    if len(text) <= limit:
        return text, False

    window = text[:limit]
    matches = list(_SENTENCE_END_RE.finditer(window))
    if matches:
        cut = matches[-1].end()
        # 句末标点出现得过早 → 这一句本身就超预算，硬截更诚实
        if cut >= limit // 2:
            return window[:cut].rstrip(), True

    # 硬截：为省略号预留一位，保证返回值严格不超过 limit
    return window[:max(0, limit - 1)].rstrip() + "…", True


@dataclass
class KnowledgeBlock:
    """一个知识库上下文块。"""

    content: str
    source: str = ""
    is_authority: bool = False
    score: float = 0.0


@dataclass
class ContextAssembly:
    """上下文装配结果（文本 + 可审计的用量元信息）。"""

    text: str = ""
    blocks: List[KnowledgeBlock] = field(default_factory=list)
    budget_chars: int = 0
    used_chars: int = 0
    dropped: int = 0
    truncated: int = 0
    deduped: int = 0

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()

    def to_dict(self) -> Dict[str, Any]:
        """写入 trace / 审计的元信息（``text`` 本身不入库，避免膨胀）。"""
        return {
            "ctx_budget_chars": self.budget_chars,
            "ctx_used_chars": self.used_chars,
            "ctx_blocks": len(self.blocks),
            "ctx_dropped": self.dropped,
            "ctx_truncated": self.truncated,
            "ctx_deduped": self.deduped,
        }


def _normalize_for_dedupe(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _to_block(raw: Any) -> Optional[KnowledgeBlock]:
    """把检索命中（dict）归一化为 KnowledgeBlock；无效条目返回 None。"""
    if isinstance(raw, KnowledgeBlock):
        block = raw
    elif isinstance(raw, dict):
        content = raw.get("content") or raw.get("text") or ""
        metadata = raw.get("metadata") or {}
        block = KnowledgeBlock(
            content=str(content),
            source=str(metadata.get("source") or raw.get("source") or ""),
            is_authority=bool(raw.get("is_authority")),
            score=float(raw.get("score") or raw.get("similarity") or 0.0),
        )
    else:
        return None
    if not block.content.strip():
        return None
    return block


def build_knowledge_context(
    results: Sequence[Any],
    *,
    budget_chars: int = DEFAULT_KB_BUDGET_CHARS,
    header: str = DEFAULT_HEADER,
) -> ContextAssembly:
    """把检索命中装配为受预算约束的知识库上下文。

    优先级：权威来源优先，其余保持传入顺序（即检索得分序）。

    Args:
        results: 检索命中列表（dict 或 KnowledgeBlock）
        budget_chars: 上下文正文的字符预算（不含 header）
        header: 上下文头部标识；传空串表示不加头部

    Returns:
        ContextAssembly；``text`` 为可注入 prompt 的最终文本，
        空结果时 ``text`` 为空串（调用方据此跳过注入）。
    """
    assembly = ContextAssembly(budget_chars=budget_chars)

    blocks: List[KnowledgeBlock] = []
    seen: set = set()
    for raw in results or []:
        block = _to_block(raw)
        if block is None:
            assembly.dropped += 1
            continue
        key = _normalize_for_dedupe(block.content)
        if key in seen:
            assembly.deduped += 1
            continue
        seen.add(key)
        blocks.append(block)

    # 权威来源优先，其余保持检索序（稳定排序）
    blocks.sort(key=lambda b: 0 if b.is_authority else 1)

    # 贪心分配预算。
    # 注意：每个块会被装饰成 "- {piece}{tag}\n"，这些**装饰字符同样占预算**，
    # 必须从可用额度里先扣掉，否则预算会按块数泄漏（每条泄漏 3 字符以上）。
    remaining = budget_chars
    parts: List[str] = []
    for block in blocks:
        tag = " [权威]" if block.is_authority else ""
        overhead = len("- ") + len(tag) + len("\n")
        if remaining - overhead < _MIN_USEFUL_CHARS:
            break
        piece, truncated = truncate_at_sentence(block.content.strip(), remaining - overhead)
        if not piece.strip():
            assembly.dropped += 1
            continue
        if truncated:
            assembly.truncated += 1
        parts.append(f"- {piece}{tag}\n")
        remaining -= len(piece) + overhead
        assembly.blocks.append(block)

    assembly.dropped += len(blocks) - len(assembly.blocks)

    if not parts:
        return assembly

    body = "".join(parts)
    assembly.text = f"{header}{body}" if header else body
    assembly.used_chars = len(body)
    return assembly
