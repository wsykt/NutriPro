# -*- coding: utf-8 -*-
"""单篇文章论断的确定性复核规则（只产人工清单，不做医学或发布结论）。

边界
----
- 本模块只回答"这句子在结构上是否还缺锚点/前提/范围限定"，不对临床真伪、
  语义蕴含或是否可发布下结论。
- 所有发现固定为 ``severity=manual_review``，不新增 ``hard_fail``、不改阈值、
  不改发布门禁。程序永远不签字。
- 规则分两类：
  1. 配置驱动：读取 ``config/article_claims`` 中已登记的复核基线，检查跨页锚点、
     图表开闭区间、图表标题与数据行、专项做法前提、摘要范围外结论；
  2. 文本驱动：对重新生成的正文做同样的窄口径扫描，供后续候选复核复用。

对应 docs/327 §2 的已知取舍、§4.1 的第 17 条残留缺口，以及 docs/333 的
EVD-07（专项做法缺前提）与 EVD-08（图表标题措辞不校验）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

MANUAL_REVIEW = "manual_review"
RULE_SOURCE = "review_rule_2026-12-02"

CODE_PAGE_SPAN = "claim_source_page_span_not_unique"
CODE_CHART_OPEN = "chart_range_closes_open_bound"
CODE_CHART_TITLE = "chart_title_row_mismatch"
CODE_SPECIALIST = "claim_specialist_condition_missing"
CODE_SCOPE = "claim_abstract_scope_overreach"

SCOPE_WORDS = ("未决", "统一目标", "统一膳食纤维目标", "长期结局", "长期干预结局", "长期健康结局")
COVERAGE_QUALIFIERS = (
    "证据包未覆盖", "本文未覆盖", "本次入包材料", "本稿", "本文覆盖范围",
    "不在本文覆盖范围", "不在本文覆盖范围内",
)
CONDITION_WORDS = ("血糖", "低血糖", "医嘱", "个体化", "监测", "医生", "营养师", "药师")

_SENTENCE = re.compile(r"[^。！？；;\n]+(?:[。！？；;]|$)")
_CHART_BLOCK = re.compile(r"```chart\s*\n(.*?)```", re.S)
_SECTION = re.compile(r"【#([A-Z_]+)#】\s*(.*?)(?=【#[A-Z_]+#】|```chart|$)", re.S)


def _finding(code: str, claim: Dict[str, Any], reason: str,
             detail: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "code": code,
        "severity": MANUAL_REVIEW,
        "claim_id": claim.get("claim_id"),
        "claim_index": claim.get("index"),
        "section": claim.get("section"),
        "text": claim.get("original_text") or claim.get("text") or "",
        "reason": reason,
        "detail": detail or {},
        "source": RULE_SOURCE,
        "clinical_review_complete": False,
        "automatic_publication_allowed": False,
    }


# ---------------------------------------------------------------- 配置驱动

def page_span_finding(claim: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """枚举项被跨页表拼接口分开，单页 locator 钉不住整句。"""
    span = (claim.get("checks") or {}).get("source_page_span")
    if not isinstance(span, dict):
        return None
    pages = span.get("pages") or []
    single = span.get("single_page_locator")
    before = span.get("items_before_break") or []
    after = span.get("items_after_break") or []
    if not single or len(pages) < 2 or not before or not after:
        return None
    return _finding(
        CODE_PAGE_SPAN, claim,
        "枚举项同时落在跨页表拼接口两侧，单一物理页 locator 不能支撑整句；需补另一页锚点或改写。",
        {"pages": pages, "single_page_locator": single,
         "items_before_break": before, "items_after_break": after},
    )


def chart_findings(claim: Dict[str, Any]) -> List[Dict[str, Any]]:
    """图表开放上界被画成闭区间；标题写了图里没有的对象。"""
    chart = (claim.get("checks") or {}).get("chart")
    if not isinstance(chart, dict):
        return []
    findings: List[Dict[str, Any]] = []
    open_source = str(chart.get("open_upper_bound_source") or "").strip()
    rendered = chart.get("rendered_upper_bound")
    if open_source and isinstance(rendered, (int, float)):
        findings.append(_finding(
            CODE_CHART_OPEN, claim,
            "来源是开放上界（甚至更多/以上/至少），图表却画成有限上限；需保留开放语义或删除图表。",
            {"source": open_source, "rendered_upper_bound": chart.get("rendered_upper_bound")},
        ))
    title = str(chart.get("title") or "")
    rows = [str(row) for row in (chart.get("rows") or [])]
    if title and rows:
        title_mentions_fruit = any(word in title for word in ("蔬果", "水果"))
        row_has_fruit = any("水果" in row for row in rows)
        if title_mentions_fruit and not row_has_fruit:
            findings.append(_finding(
                CODE_CHART_TITLE, claim,
                "图表标题写了“蔬果/水果”，数据行里没有水果行；标题与数据对象不一致。",
                {"title": title, "rows": rows},
            ))
    return findings


def specialist_condition_finding(claim: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """专项做法（如糖尿病加餐）是否保留了适用前提。"""
    practice = (claim.get("checks") or {}).get("specialist_practice")
    if not isinstance(practice, dict):
        return None
    if practice.get("condition_present") is True:
        return None
    required = str(practice.get("required_condition") or "").strip()
    if not required:
        return None
    return _finding(
        CODE_SPECIALIST, claim,
        "专项做法缺少适用前提：该句把人群专属建议写成通用做法，需补回前提或删除该做法。",
        {"practice": practice.get("practice"), "population": practice.get("population"),
         "required_condition": required, "condition_present": False},
    )


def scope_overreach_finding(claim: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把证据包缺口写成研究结论（“未决”“统一目标”等范围外结论）。"""
    scope = (claim.get("checks") or {}).get("scope_statement")
    if not isinstance(scope, dict):
        return None
    text = str(scope.get("text") or "")
    if not any(word in text for word in SCOPE_WORDS):
        return None
    if scope.get("evidence_coverage_limited") is True:
        return None
    return _finding(
        CODE_SCOPE, claim,
        "该句把本文证据覆盖不足写成“未决/统一目标”等外部结论；应限定为“本稿证据包未覆盖”。",
        {"text": text, "issue": scope.get("issue")},
    )


def review_claim(claim: Dict[str, Any]) -> List[Dict[str, Any]]:
    """对单条已登记论断执行全部配置驱动检查。"""
    findings: List[Dict[str, Any]] = []
    for item in (page_span_finding(claim), specialist_condition_finding(claim),
                 scope_overreach_finding(claim)):
        if item:
            findings.append(item)
    findings.extend(chart_findings(claim))
    return findings


# ---------------------------------------------------------------- 文本驱动

def _sentences(text: str) -> Iterable[str]:
    for match in _SENTENCE.finditer(str(text or "")):
        value = match.group(0).strip()
        if value:
            yield value


def chart_title_row_mismatch(article: str) -> List[Dict[str, Any]]:
    """扫描正文中的 chart 块：标题提到的对象必须在数据行里出现。"""
    findings: List[Dict[str, Any]] = []
    for number, block in enumerate(_CHART_BLOCK.findall(article or ""), start=1):
        title = ""
        rows: List[str] = []
        for raw in block.splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.lower().startswith("title:"):
                title = line.split(":", 1)[1].strip()
                continue
            if "|" in line:
                rows.append(line.split("|", 1)[0].strip())
        if not title or not rows:
            continue
        if any(word in title for word in ("蔬果", "水果")) and not any("水果" in row for row in rows):
            findings.append({
                "code": CODE_CHART_TITLE,
                "severity": MANUAL_REVIEW,
                "claim_id": None,
                "claim_index": None,
                "section": "CHART",
                "text": block.strip(),
                "reason": "图表标题写了“蔬果/水果”，数据行里没有水果行；标题与数据对象不一致。",
                "detail": {"chart_block": number, "title": title, "rows": rows},
                "source": RULE_SOURCE,
                "clinical_review_complete": False,
                "automatic_publication_allowed": False,
            })
    return findings


def specialist_condition_missing(article: str) -> List[Dict[str, Any]]:
    """窄口径：出现“加餐”且没有任何血糖/医嘱等前提词时提示人工复核。"""
    findings: List[Dict[str, Any]] = []
    for sentence in _sentences(article):
        if "加餐" not in sentence:
            continue
        if any(word in sentence for word in CONDITION_WORDS):
            continue
        findings.append({
            "code": CODE_SPECIALIST,
            "severity": MANUAL_REVIEW,
            "claim_id": None,
            "claim_index": None,
            "section": "TEXT",
            "text": sentence,
            "reason": "“加餐”属于专项做法，句中没有血糖波动/低血糖风险/医嘱等前提；需补前提或删除该做法。",
            "detail": {"practice": "加餐", "condition_words": list(CONDITION_WORDS)},
            "source": RULE_SOURCE,
            "clinical_review_complete": False,
            "automatic_publication_allowed": False,
        })
    return findings


def abstract_scope_overreach(article: str) -> List[Dict[str, Any]]:
    """摘要/结论里把证据缺口写成“未决/统一目标”，且没有本稿覆盖限定。"""
    findings: List[Dict[str, Any]] = []
    for section, body in _SECTION.findall(article or ""):
        if section not in ("SUMMARY_DEEP", "SUMMARY_ALL", "CONCLUDE_DEEP", "CONCLUDE_ALL"):
            continue
        for sentence in _sentences(body):
            if not any(word in sentence for word in SCOPE_WORDS):
                continue
            if any(qualifier in sentence for qualifier in COVERAGE_QUALIFIERS):
                continue
            findings.append({
                "code": CODE_SCOPE,
                "severity": MANUAL_REVIEW,
                "claim_id": None,
                "claim_index": None,
                "section": section,
                "text": sentence,
                "reason": "摘要/结论把本文证据覆盖不足写成“未决/统一目标”等外部结论；应限定为本稿证据包未覆盖。",
                "detail": {"section": section, "scope_words": [w for w in SCOPE_WORDS if w in sentence]},
                "source": RULE_SOURCE,
                "clinical_review_complete": False,
                "automatic_publication_allowed": False,
            })
    return findings


def review_article_text(article: str) -> List[Dict[str, Any]]:
    """对重新生成的正文执行文本驱动的窄口径检查。"""
    return (chart_title_row_mismatch(article)
            + specialist_condition_missing(article)
            + abstract_scope_overreach(article))
