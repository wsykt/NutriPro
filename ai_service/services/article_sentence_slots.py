# -*- coding: utf-8 -*-
"""逐句证据槽：把正文拆成句子，为每句列出引用片段与数值清单。

这是"先有句子、再看依据"的确定性表示，不调用模型，不改核查口径：

* 引用解析、数值抽取、来源数字集合全部复用 ``article_claim_binding``
  的现有函数（``parse_references`` / ``_numbers`` / ``_source_numbers``），
  保证与核查段同一把尺子；
* 只判断"这句话里的数字能不能在被它引用的片段里找到"，
  不判断语义蕴含，也不新增阈值。

输出既供写作阶段自查，也供 ``article_sentence_gate`` 做确定性修文。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from services.article_claim_binding import (
    _CITE, _numbers, _source_numbers, build_source_registry,
    parse_references, resolve_reference,
)
from services.article_claim_binding import _iter_sentences
from services.article_paragraphs import paragraphs

# "适用范围/编辑说明"是范围声明，不是事实论断；保留但单独标记。
_SCOPE_MARKERS = re.compile(
    r"适用范围|范围说明|编辑说明|本文覆盖|不在本文覆盖|本文数据仅|数据边界")
# 局限/边界表述：是"材料能回答到哪里"的说明，不等于无依据断言。
# 这类句子没有引用时保留并单独计数，不用删除掩盖材料本身的缺口。
_LIMITATION = re.compile(
    r"尚需|尚不能|尚未|缺少|缺失|不足|局限|不能直接|不能等同|不可外推|"
    r"不代表|并不意味着|个体化|因人而异|有待|需更多|"
    r"结合自身|按自身|根据自身|专业评估|专业指导")
# 祈使建议只认"句首/分句首"的情态词：句中作名词的"食物量建议/量化建议"
# 不是建议句，不能按无依据建议删除（那样会误删范围说明）。
_DIRECTIVE = re.compile(
    r"(?:^|[，。；：、\s*])(?:建议|推荐|宜|应当|应|可以|优先|避免|最好|尽量|不妨)")
# 无依据泛化：这类句子不靠"改写措辞"放行，直接进删除分支。
_GENERALIZATION = re.compile(
    r"很多人|多数人|大多数人|大家普遍|普遍都|少得可怜|缺了一大半|几乎没人")
# 小节标题不是论断：删标题会破坏章节结构，且标题本来就不该带引用。
_HEADING = re.compile(r"^\s*(?:[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|#{1,6}\s)")


def _is_heading(text: str) -> bool:
    value = (text or "").strip()
    if _HEADING.match(value):
        return True
    if value.startswith("**") and value.endswith("**") and value.count("**") == 2:
        return True
    return value.endswith(("：", ":")) and len(value) <= 40


def _cited_numbers(text: str) -> List[int]:
    return sorted({int(value) for value in _CITE.findall(text)})


def build_sentence_slots(article: str, records: List[Dict[str, Any]],
                         policy=None) -> Dict[str, Any]:
    """返回逐句证据槽与汇总。article 可以是母稿（带标签）或已渲染正文。"""
    parsed = parse_references(article)
    refs = parsed["references"]
    registry = build_source_registry(records, policy)

    resolved: Dict[int, Dict[str, Any]] = {}
    ref_rows: List[Dict[str, Any]] = []
    for number in sorted(refs, key=int):
        ref = refs[number]
        source, reason = resolve_reference(ref, registry)
        content = str((source or {}).get("content") or "")
        row = {
            "reference": int(number),
            "local_id": ref.get("local_id") or "",
            "page": ref.get("page") or "",
            "title": ref.get("title") or "",
            "resolved": bool(source),
            "reason": reason,
            "public_citation_allowed": bool(source and source.get("public_citation_allowed")),
        }
        ref_rows.append(row)
        if source is not None:
            resolved[int(number)] = {"row": row, "source": source,
                                     "numbers": _source_numbers(source)}

    nodes, _ = paragraphs(article)
    slots: List[Dict[str, Any]] = []
    for node in nodes:
        if node.get("kind") != "prose":
            continue
        for sentence in _iter_sentences(article, node):
            text = sentence["text"]
            numbers = _numbers(text)
            citations = _cited_numbers(text)
            cited_numbers: set = set()
            unresolved: List[int] = []
            for number in citations:
                entry = resolved.get(number)
                if entry is None:
                    unresolved.append(number)
                    continue
                cited_numbers |= entry["numbers"]

            missing = []
            for value, unit in numbers:
                if value not in cited_numbers:
                    missing.append({"value": value, "unit": unit})
            # 哪些片段能覆盖这句的全部数字（用于报告"换个引用就能绑上"）
            candidates = []
            if numbers:
                for number, entry in resolved.items():
                    if all(value in entry["numbers"] for value, _ in numbers):
                        candidates.append(number)

            status = _status(text, numbers, citations, missing, unresolved)
            slots.append({
                "sentence_id": f"{sentence['paragraph_id']}:{sentence['article_start']}",
                "paragraph_id": sentence["paragraph_id"],
                "section": sentence["section"],
                "view_membership": sentence["view_membership"],
                "is_summary": sentence["is_summary"],
                "article_start": sentence["article_start"],
                "article_end": sentence["article_end"],
                "text": text,
                "numbers": [f"{value}{unit}" for value, unit in numbers],
                "missing_numbers": [f"{item['value']}{item['unit']}" for item in missing],
                "citations": citations,
                "unresolved_citations": unresolved,
                "candidate_slots": candidates,
                "status": status,
            })

    return {
        "article_sha256": _sha256(article),
        "refs": ref_rows,
        "slots": slots,
        "summary": _summary(slots),
    }


def _status(text: str, numbers, citations, missing, unresolved) -> str:
    # 泛化表述无论有没有数字都不可保留：数字能绑上也掩盖不了"很多人"没有样本。
    if _GENERALIZATION.search(text):
        return "generalization"
    # 数字优先：句内每个数字必须能在本句所引片段里找到，这条不能被边界措辞绕过。
    if numbers:
        if not citations:
            return "number_no_citation"
        if unresolved:
            return "citation_unresolved"
        if missing:
            return "number_unbound"
        return "numeric_bound"
    if _is_heading(text):
        return "heading"
    if _SCOPE_MARKERS.search(text):
        return "scope"
    if _LIMITATION.search(text):
        return "limitation"
    if _DIRECTIVE.search(text) and not citations:
        return "recommendation_uncited"
    return "no_claim"


def _summary(slots: List[Dict[str, Any]]) -> Dict[str, Any]:
    numeric = [slot for slot in slots if slot["numbers"]]
    unbound = [slot for slot in slots
               if slot["status"] in ("number_unbound", "number_no_citation",
                                     "citation_unresolved")]
    return {
        "sentences": len(slots),
        "numeric_sentences": len(numeric),
        "numeric_bound": sum(1 for slot in slots if slot["status"] == "numeric_bound"),
        "number_unbound": sum(1 for slot in slots if slot["status"] == "number_unbound"),
        "number_no_citation": sum(1 for slot in slots
                                  if slot["status"] == "number_no_citation"),
        "citation_unresolved": sum(1 for slot in slots
                                   if slot["status"] == "citation_unresolved"),
        "recommendation_uncited": sum(1 for slot in slots
                                      if slot["status"] == "recommendation_uncited"),
        "generalization": sum(1 for slot in slots if slot["status"] == "generalization"),
        "scope": sum(1 for slot in slots if slot["status"] == "scope"),
        "heading": sum(1 for slot in slots if slot["status"] == "heading"),
        "limitation_without_citation": sum(1 for slot in slots
                                           if slot["status"] == "limitation"),
        "unsupported_numbers": sum(len(slot["missing_numbers"]) for slot in numeric),
        "unsupported_sentences": len(unbound),
    }


def prompt_rules() -> str:
    """写作阶段的逐句证据槽约束（追加到 Stage2 提示词）。"""
    return (
        "18. 逐句证据槽：每句先定依据再落笔。"
        "(a) 句内每个数字（含范围两端）必须能在该句所引片段的原文中逐字找到；"
        "范围必须写全两端（如 50～150g），不得只写一半、不得写换算或四舍五入后的数值。"
        "(b) 带建议/推荐语气的句子必须带引用。"
        "(c) 材料边界只用两种句式：\"本文覆盖…\"、\"不在本文覆盖…\"（必要时加\"本文数据仅…\"）。"
        "边界句不挂引用角标（角标只给被片段直接支持的事实断言）；"
        "不得用\"需要说明\"\"现有材料没有给出\"\"证据不足\"\"尚需更多研究\"\"指南指出\""
        "这类带论断词的句子表达缺口——把同样的意思写成\"不在本文覆盖的范围：…\"。"
        "(d) 没有依据时，把数字连同建议一起删掉，改成无数字描述或删除整句，"
        "不得用\"很多人\"\"缺了一大半\"这类泛化说法替代。"
        "19. 图表解读：图表下方只描述图中已有的数字与区间，"
        "不写\"说明/表明/可以看出\"这类因果或结论性解读；"
        "要下结论就把结论单独成句并挂对应片段引用。"
    )


def _sha256(text: str) -> str:
    from hashlib import sha256
    return sha256((text or "").encode("utf-8")).hexdigest()
