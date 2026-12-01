# -*- coding: utf-8 -*-
"""生成后的确定性修文回路：先回填引用，再降级图表解读，最后才删句。

不调用模型。三步都要求可核、可重复：

1. **回填**：数字句没有引用、或引用片段覆盖不全时，先在该文已有引用里找
   “唯一一个能覆盖该句全部数字”的片段；命中就补角标并保留句子，
   记录引用号、片段 id、页码与命中的数字。找不到唯一片段（0 个或多个）不猜，
   交给后面的删除分支，并单独记录歧义。
2. **图表降级**：紧跟在图表后面的“可以看出/说明/表明…”类结论句，如果没有引用，
   改写成只罗列图中已有区间数字的中性句，并挂图表 `source:` 声明的引用；
   改写句若仍含论断词、或数字无法在引用片段中核到，退回删除。
3. **删除**：回填与降级之后仍未绑定的数字句、无引用建议句、泛化句整句删除。
   范围声明/局限说明保留，只在核查判“结论词不在片段里”时去掉角标。

删除、回填、降级都幂等：同一篇文章跑两遍，第二遍三项计数都必须是 0。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from services.article_claim_binding import (
    _CITE, _CONCLUSION_VERBS, _numbers, bind_article_claims, build_source_registry,
    parse_references, resolve_reference,
)
from services.article_paragraphs import paragraphs
from services.article_sentence_slots import build_sentence_slots

BACKFILL_STATUSES = {"number_no_citation", "number_unbound"}
DELETE_STATUSES = {
    "number_unbound": "数字不在本句所引片段中",
    "number_no_citation": "数字句没有引用",
    "generalization": "无依据泛化表述",
    "recommendation_uncited": "建议句没有引用",
}
# 边界句不是被片段直接支持的事实断言，角标要移除。
# 但只在核查已经判它“结论词不在片段里”时移除：能绑定的句子保留角标。
STRIP_CITATION_STATUSES = {"scope", "limitation"}
STRIP_FINDING_CODES = {"claim_conclusion_not_in_source"}
# 引用解析不了属于系统问题，保留原句并单独暴露，不用删除掩盖。
KEEP_STATUSES = {"scope", "limitation", "heading", "no_claim", "numeric_bound",
                 "citation_unresolved"}

# 图表下的结论性解读：出现这些词就是在下结论，不是在描述图。
_CHART_CONCLUSION = re.compile(
    r"可以看出|可见|说明|表明|意味着|证明|证实|反映出|显示|可见")
_CHART_FENCE = re.compile(r"^(`{3,}|~{3,})\s*chart\s*$", re.I)
_SOURCE_CITE = re.compile(r"\[([0-9,，\s]+)\]")


_VERBATIM_MIN_CHARS = 12


def apply_sentence_gate(article: str, records: List[Dict[str, Any]],
                        policy=None, *, dry_run: bool = False) -> Dict[str, Any]:
    """返回 (修文后文章, 报告)。dry_run=True 只报告不改。"""
    before = article or ""
    parsed_refs = _reference_rows(before)
    contents = _reference_contents(before, records, policy)
    first = build_sentence_slots(before, records, policy)

    backfill_edits, backfilled, backfill_ambiguous = _backfill_targets(
        first["slots"], parsed_refs, contents)
    downgrade_edits, downgraded = _chart_downgrade_targets(before, parsed_refs)

    stage1 = before
    if not dry_run and (backfill_edits or downgrade_edits):
        stage1 = _tidy(_apply_edits(before, backfill_edits + downgrade_edits))

    slots1 = build_sentence_slots(stage1, records, policy) if stage1 != before else first
    # 降级句刚挂上的角标还可能覆盖不全，再给一次回填机会；仍不行才删。
    second_edits, second_decisions, second_ambiguous = _backfill_targets(
        slots1["slots"], _reference_rows(stage1),
        _reference_contents(stage1, records, policy))
    stage2 = stage1
    if not dry_run and second_edits:
        stage2 = _tidy(_apply_edits(stage1, second_edits))
    backfilled = backfilled + second_decisions
    backfill_ambiguous = backfill_ambiguous + second_ambiguous

    slots2 = build_sentence_slots(stage2, records, policy) if stage2 != stage1 else slots1
    targets = [slot for slot in slots2["slots"]
               if slot["status"] in DELETE_STATUSES and not slot["is_summary"]]
    binding = bind_article_claims(stage2, records, None, policy)
    strip_targets = _strip_candidates(slots2["slots"], binding)

    decisions = [{
        "sentence_id": slot["sentence_id"],
        "section": slot["section"],
        "status": slot["status"],
        "reason": DELETE_STATUSES.get(slot["status"], ""),
        "text": slot["text"],
        "numbers": slot["numbers"],
        "missing_numbers": slot["missing_numbers"],
        "citations": slot["citations"],
        "candidate_slots": slot["candidate_slots"],
        "article_start": slot["article_start"],
        "article_end": slot["article_end"],
    } for slot in targets]
    stripped = [{
        "sentence_id": slot["sentence_id"],
        "section": slot["section"],
        "status": slot["status"],
        "text": slot["text"],
        "citations": slot["citations"],
    } for slot in strip_targets]

    after = stage2
    if not dry_run and (targets or strip_targets):
        edits = []
        deleted_ids = {slot["sentence_id"] for slot in targets}
        for slot in strip_targets:
            if slot["sentence_id"] in deleted_ids:
                continue
            for match in _CITE.finditer(slot["text"]):
                edits.append((slot["article_start"] + match.start(),
                              slot["article_start"] + match.end(), ""))
        for slot in targets:
            edits.append((slot["article_start"], slot["article_end"], ""))
        after = _tidy(_apply_edits(stage2, edits))

    report: Dict[str, Any] = {
        "applied": bool(backfill_edits or downgrade_edits or targets or strip_targets)
                   and not dry_run,
        "dry_run": dry_run,
        "before_sha256": _sha256(before),
        "after_sha256": _sha256(after),
        "backfilled": 0 if dry_run else len(backfilled),
        "backfill_decisions": backfilled,
        "backfill_ambiguous": backfill_ambiguous,
        "downgraded": 0 if dry_run else len(downgraded),
        "downgrade_decisions": downgraded,
        "removed": 0 if dry_run else len(targets),
        "candidates": len(targets),
        "decisions": decisions,
        "citations_stripped": 0 if dry_run else len(stripped),
        "citation_strippings": stripped,
        "summary_before": first["summary"],
        "kept": _kept_summary(slots2["slots"]),
        "aux_untouched": _aux_summary(first["slots"]),
        "model_called": False,
    }
    if not dry_run:
        # 幂等：对最终文章再跑一遍，三项计数必须都是 0。
        second = build_sentence_slots(after, records, policy)
        second_binding = bind_article_claims(after, records, None, policy)
        second_backfill, _, second_ambiguous = _backfill_targets(
            second["slots"], _reference_rows(after),
            _reference_contents(after, records, policy))
        second_downgrade, _ = _chart_downgrade_targets(after, _reference_rows(after))
        report["summary_after"] = second["summary"]
        report["second_pass_backfills"] = len(second_backfill)
        report["second_pass_downgrades"] = len(second_downgrade)
        report["second_pass_candidates"] = sum(
            1 for slot in second["slots"]
            if slot["status"] in DELETE_STATUSES and not slot["is_summary"])
        report["second_pass_citation_strippings"] = len(
            _strip_candidates(second["slots"], second_binding))
        report["idempotent"] = (report["second_pass_backfills"] == 0
                                and report["second_pass_downgrades"] == 0
                                and report["second_pass_candidates"] == 0
                                and report["second_pass_citation_strippings"] == 0)
    return after, report


def _reference_rows(article: str) -> Dict[int, Dict[str, Any]]:
    """引用号 → {local_id, page, title}。只解析文中已有的引用表。"""
    from services.article_claim_binding import parse_references
    refs = parse_references(article)["references"]
    rows: Dict[int, Dict[str, Any]] = {}
    for number, ref in refs.items():
        rows[int(number)] = {
            "local_id": ref.get("local_id") or "",
            "page": ref.get("page") or "",
            "title": ref.get("title") or "",
        }
    return rows


def _reference_contents(article: str, records: List[Dict[str, Any]],
                        policy=None) -> Dict[int, str]:
    """引用号 → 已解析片段正文。解析不了的不进表，回填时视为不可核。"""
    registry = build_source_registry(records or [], policy)
    contents: Dict[int, str] = {}
    for number, ref in parse_references(article)["references"].items():
        source, _ = resolve_reference(ref, registry)
        if source is not None:
            contents[int(number)] = str(source.get("content") or "")
    return contents


def _insert_citation(text: str, number: int) -> str:
    """角标插在句末标点之前；没有句末标点时追加。"""
    stripped = text.rstrip()
    if stripped and stripped[-1] in "。！？；;":
        return stripped[:-1] + f"[{number}]" + stripped[-1]
    return stripped + f"[{number}]"


def _backfill_targets(slots: List[Dict[str, Any]], refs: Dict[int, Dict[str, Any]],
                      contents: Dict[int, str]):
    edits, decisions, ambiguous = [], [], []
    cited_in_paragraph: Dict[str, set] = {}
    for slot in slots:
        cited_in_paragraph.setdefault(slot["paragraph_id"], set()).update(slot["citations"])
    for slot in slots:
        # 辅助块口径未定：不加角标、不豁免，整块保持原样并单独报数。
        if slot.get("is_summary"):
            continue
        if slot["status"] in BACKFILL_STATUSES and slot["numbers"]:
            candidates = [int(number) for number in slot["candidate_slots"]]
            selected, reason = _select_fragment(candidates, slot, contents, cited_in_paragraph)
            kind = "numeric"
        elif (slot["status"] == "no_claim" and not slot["citations"]
              and _CONCLUSION_VERBS.search(slot["text"])):
            # 不带数字但有结论词的句子：只认“片段逐字包含整句”这一种依据。
            candidates = _verbatim_fragments(slot["text"], contents)
            if len(candidates) == 1:
                selected, reason, kind = (candidates[0],
                                          "unique_fragment_contains_sentence_verbatim",
                                          "conclusion_verbatim")
            else:
                selected, reason, kind = (
                    None,
                    "multiple_fragments_contain_sentence_verbatim" if candidates else
                    "no_fragment_contains_sentence_verbatim",
                    "conclusion_verbatim")
        else:
            continue
        if selected is None:
            ambiguous.append({
                "sentence_id": slot["sentence_id"],
                "section": slot["section"],
                "text": slot["text"],
                "numbers": slot["numbers"],
                "candidate_slots": candidates,
                "kind": kind,
                "reason": reason,
            })
            continue
        ref = refs.get(selected) or {}
        new_text = _insert_citation(slot["text"], selected)
        edits.append((slot["article_start"], slot["article_end"], new_text))
        decisions.append({
            "sentence_id": slot["sentence_id"],
            "section": slot["section"],
            "status_before": slot["status"],
            "kind": kind,
            "text": slot["text"],
            "text_after": new_text,
            "reference": selected,
            "fragment_id": ref.get("local_id") or "",
            "page": ref.get("page") or "",
            "title": ref.get("title") or "",
            "matched_numbers": slot["numbers"],
            "candidate_slots": candidates,
            "reason": reason,
        })
    return edits, decisions, ambiguous


def _verbatim_key(text: str) -> str:
    """去掉标点与空白，只留汉字和字母数字，用于“整句是否被片段逐字包含”。"""
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text or "")


def _verbatim_fragments(text: str, contents: Dict[int, str]) -> List[int]:
    key = _verbatim_key(text)
    if len(key) < _VERBATIM_MIN_CHARS:
        return []
    return [number for number, content in contents.items()
            if key in _verbatim_key(content)]


def _select_fragment(candidates: List[int], slot: Dict[str, Any],
                     contents: Dict[int, str], cited_in_paragraph: Dict[str, set]):
    """在覆盖全句数字的片段里选一个，选不出就返回 None（交给删除分支）。

    优先级写死，便于复核：
    1. 只有一个候选；
    2. 候选里只有一个片段逐字出现"数字+单位"（防止别的片段数字凑巧相同）；
    3. 候选里只有一个在本段别处已被引用；
    4. 都不满足时取编号最小的候选，并在报告里列出全部候选。
    """
    if not candidates:
        return None, "no_fragment_covers_all_numbers"
    if len(candidates) == 1:
        return candidates[0], "unique_fragment_covers_all_numbers"
    pairs = _numbers(slot["text"])
    literal = [number for number in candidates
               if _literal_units_in_fragment(pairs, contents.get(number, ""))]
    if len(literal) == 1:
        return literal[0], "unique_fragment_with_literal_number_units"
    local = [number for number in candidates
             if number in cited_in_paragraph.get(slot["paragraph_id"], set())]
    if len(local) == 1:
        return local[0], "unique_fragment_cited_elsewhere_in_paragraph"
    return min(candidates), "multiple_fragments_pick_lowest"


_UNIT_ALIASES = {"g": ("g", "克"), "kg": ("kg", "千克"), "mg": ("mg", "毫克"),
                 "ml": ("ml", "毫升"), "kcal": ("kcal", "千卡")}


def _literal_units_in_fragment(pairs, content: str) -> bool:
    compact = re.sub(r"\s+", "", content or "")
    if not compact:
        return False
    for value, unit in pairs:
        if not unit:
            return False
        if not any(f"{value}{alias}" in compact
                   for alias in _UNIT_ALIASES.get(unit, (unit,))):
            return False
    return True


def _chart_downgrade_targets(article: str, refs: Dict[int, Dict[str, Any]]):
    """图表紧邻的结论句 → 只罗列图中数字的中性句。"""
    nodes, _ = paragraphs(article)
    edits, decisions = [], []
    last_chart: Optional[Dict[str, Any]] = None
    for node in nodes:
        if node["kind"] == "code":
            chart = _parse_chart(node["text"])
            last_chart = chart
            continue
        if node["kind"] != "prose" or node.get("is_summary"):
            last_chart = None
            continue
        if last_chart and last_chart.get("rows"):
            for sentence in _sentences(article, node):
                text = sentence["text"]
                if _CITE.search(text) or not _CHART_CONCLUSION.search(text):
                    continue
                if _numbers_of(text):
                    # 句子自己带数字，交给数字规则处理，不在这里改。
                    continue
                neutral, number, reason = _neutral_chart_sentence(last_chart, refs)
                if neutral is None:
                    decisions.append({
                        "sentence_id": f"{sentence['paragraph_id']}:{sentence['article_start']}",
                        "section": sentence["section"],
                        "old": text,
                        "new": "",
                        "action": "delete",
                        "reason": reason,
                    })
                    edits.append((sentence["article_start"], sentence["article_end"], ""))
                    continue
                decisions.append({
                    "sentence_id": f"{sentence['paragraph_id']}:{sentence['article_start']}",
                    "section": sentence["section"],
                    "old": text,
                    "new": neutral,
                    "action": "downgrade",
                    "reference": number,
                    "fragment_id": (refs.get(number) or {}).get("local_id", ""),
                    "page": (refs.get(number) or {}).get("page", ""),
                    "matched_numbers": _chart_numbers(last_chart),
                    "reason": "chart_conclusion_without_evidence_to_neutral_range_list",
                })
                edits.append((sentence["article_start"], sentence["article_end"], neutral))
        last_chart = None
    return edits, decisions


def _parse_chart(text: str) -> Optional[Dict[str, Any]]:
    lines = [line.strip() for line in (text or "").splitlines()]
    if not lines or not _CHART_FENCE.match(lines[0]):
        return None
    body = [line for line in lines[1:] if line and not _CHART_FENCE.match(line)]
    chart = {"rows": [], "unit": "", "basis": "", "sources": []}
    for line in body:
        if line.lower().startswith("unit:"):
            chart["unit"] = line.split(":", 1)[1].strip()
        elif line.lower().startswith("basis:"):
            chart["basis"] = line.split(":", 1)[1].strip()
        elif line.lower().startswith("source:"):
            value = line.split(":", 1)[1].strip()
            chart["sources"] = [int(x) for x in re.findall(r"\[(\d+)\]", value)]
        elif "|" in line:
            cells = [cell.strip() for cell in line.split("|")]
            if len(cells) >= 3 and cells[0]:
                chart["rows"].append(cells[:3])
    return chart


def _chart_numbers(chart: Dict[str, Any]) -> List[str]:
    unit = chart.get("unit") or ""
    values: List[str] = []
    for name, low, high in chart["rows"]:
        for value in (low, high):
            if value and f"{value}{unit}" not in values:
                values.append(f"{value}{unit}")
    return values


def _neutral_chart_sentence(chart: Dict[str, Any], refs: Dict[int, Dict[str, Any]]):
    """生成中性罗列句，并挂图表 `source:` 声明的引用。

    数字是否真的在该片段里，由下一轮 ``build_sentence_slots`` 复核；
    覆盖不全时这一句会进入删除分支，不会“换个说法继续下结论”。
    """
    unit = chart.get("unit") or ""
    parts = [f"{name} {low}～{high}{unit}" for name, low, high in chart["rows"]]
    basis = f"（{chart['basis']}）" if chart.get("basis") else ""
    neutral = "图中区间分别为：" + "、".join(parts) + basis + "。"
    if _CONCLUSION_VERBS.search(neutral) or _CITE.search(neutral):
        return None, None, "neutral_text_still_conclusive"
    if not _numbers_of(neutral):
        return None, None, "chart_has_no_numbers"
    sources = chart.get("sources") or []
    if len(sources) == 1:
        number = sources[0]
        if number not in refs:
            return None, None, "chart_source_not_in_reference_list"
        return _insert_citation(neutral, number), number, "chart_source_declared"
    if len(sources) > 1:
        return None, None, "multiple_chart_sources_ambiguous"
    return None, None, "chart_source_absent"


def _numbers_of(text: str):
    from services.article_claim_binding import _numbers
    return _numbers(text)


def _sentences(article: str, node: Dict[str, Any]):
    from services.article_claim_binding import _iter_sentences
    return list(_iter_sentences(article, node))


def _strip_candidates(slots: List[Dict[str, Any]], binding: Dict[str, Any]) -> List[Dict[str, Any]]:
    """边界句 + 带角标 + 核查判“结论词不在片段里” → 去角标。"""
    unsupported = {str(finding.get("text") or "").strip()
                   for finding in (binding.get("findings") or [])
                   if finding.get("code") in STRIP_FINDING_CODES}
    return [slot for slot in slots
            if slot["status"] in STRIP_CITATION_STATUSES
            and slot["citations"]
            and not slot["is_summary"]
            and slot["text"].strip() in unsupported]


def _apply_edits(article: str, edits: List[tuple]) -> str:
    result = article
    for start, end, replacement in sorted(edits, reverse=True):
        result = result[:start] + replacement + result[end:]
    return result


def _tidy(article: str) -> str:
    # 删句后可能留下空行、行首多余空格或连续的空白段落，只做排版收敛。
    article = re.sub(r"[ \t]+\n", "\n", article)
    article = re.sub(r"\n{3,}", "\n\n", article)
    article = re.sub(r"\n{2,}(?=【#)", "\n", article)
    article = re.sub(r"(【#[A-Z_]+#】)\n{2,}", r"\1\n", article)
    return article.strip() + "\n"


def _kept_summary(slots: List[Dict[str, Any]]) -> Dict[str, int]:
    kept: Dict[str, int] = {}
    for slot in slots:
        if slot["status"] in KEEP_STATUSES:
            kept[slot["status"]] = kept.get(slot["status"], 0) + 1
    return kept


def _aux_summary(slots: List[Dict[str, Any]]) -> Dict[str, Any]:
    """辅助块原样保留，单独报数：本版不改写、不加角标、也不豁免。"""
    aux = [slot for slot in slots if slot.get("is_summary")]
    by_status: Dict[str, int] = {}
    for slot in aux:
        by_status[slot["status"]] = by_status.get(slot["status"], 0) + 1
    return {"sentences": len(aux), "by_status": by_status}


def _sha256(text: str) -> str:
    from hashlib import sha256
    return sha256((text or "").encode("utf-8")).hexdigest()
