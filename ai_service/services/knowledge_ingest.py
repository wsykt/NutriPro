# -*- coding: utf-8 -*-
"""知识入库字段模板与校验器（四类材料）。

本模块只做两件事：

1. 把期刊论文、官方网页、数据表、仅有摘要/预印本/转载的条目落成统一
   可校验结构；
2. 逐条判出缺哪一项、哪一种用途被什么条件挡住，并把文献关系
   （同一论文多入口、综述与原始研究、预印本/勘误/撤稿）作为可执行检查。

不写正式 registry / Chroma，不改评分函数、冻结集与阈值；字段命名沿用
``knowledge/schema-v2.json`` 与 ``config/knowledge_source_policy.json``。

入口：

- ``validate_record(record, sources=...)``：单条证据；
- ``validate_batch(batch)``：一个候选批次（含来源关系与重复计入检查）；
- ``python -m services.knowledge_ingest <batch.json>``：命令行校验。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.knowledge_policy import USAGES, is_usage_allowed  # noqa: E402

MATERIAL_TYPES = (
    "journal_paper",
    "official_webpage",
    "dataset",
    "abstract_only",
    "preprint",
    "news_repost",
)

JOURNAL_DESIGNS = (
    "systematic_review",
    "meta_analysis",
    "rct",
    "cohort",
    "case_control",
    "cross_sectional",
    "other",
)

OBSERVATIONAL_DESIGNS = {"cohort", "case_control", "cross_sectional"}

USAGE_TRIPLE = ("public_citation", "numeric_basis", "individual_advice")

LOCATOR_ANCHOR_KINDS = (
    "section_paragraph",
    "table_row",
    "page",
    "snapshot",
    "url_anchor",
    "pdf_page",
    "bibliographic_pmid",
)

VERSION_RELATIONS = (
    "preprint_of",
    "published_version_of",
    "erratum_of",
    "retraction_of",
)

LIMITED_ACCESS_TYPES = {"abstract_only", "preprint", "news_repost"}
ABSTRACT_ACCESS_LEVELS = {"abstract", "abstract_only", "abstract only"}
INACTIVE_PUBLICATION_STATUSES = {"retracted", "withdrawn"}

CAUSAL_MARKERS = (
    "导致", "引起", "造成", "使得", "促使", "降低", "增加", "改善", "减少",
    "causes", "leads to", "reduces", "increases", "improves",
)

CERTAINTY_VALUES = {"high", "moderate", "low", "very_low", "not_reported"}

_TYPE_ALIASES = {
    "journal": "journal_paper",
    "paper": "journal_paper",
    "journal_article": "journal_paper",
    "systematic_review": "journal_paper",
    "meta_analysis": "journal_paper",
    "rct": "journal_paper",
    "cohort": "journal_paper",
    "webpage": "official_webpage",
    "web": "official_webpage",
    "official_guide": "official_webpage",
    "guideline_web": "official_webpage",
    "csv": "dataset",
    "excel": "dataset",
    "xlsx": "dataset",
    "database": "dataset",
    "data_table": "dataset",
    "abstract": "abstract_only",
    "abstract_only": "abstract_only",
    "preprint": "preprint",
    "news": "news_repost",
    "repost": "news_repost",
    "news_repost": "news_repost",
}

_DESIGN_ALIASES = {
    "sr": "systematic_review",
    "systematic review": "systematic_review",
    "系统综述": "systematic_review",
    "系统评价": "systematic_review",
    "meta": "meta_analysis",
    "meta-analysis": "meta_analysis",
    "meta分析": "meta_analysis",
    "荟萃分析": "meta_analysis",
    "随机对照": "rct",
    "随机试验": "rct",
    "队列": "cohort",
    "队列研究": "cohort",
    "前瞻性队列": "cohort",
    "cross-sectional": "cross_sectional",
    "横断面": "cross_sectional",
    "case-control": "case_control",
    "病例对照": "case_control",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", "", _text(text)).casefold()


def normalize_material_type(record: Mapping[str, Any], source: Optional[Mapping[str, Any]] = None) -> str:
    raw = _text(record.get("source_type") or record.get("material_type")).lower()
    if raw in MATERIAL_TYPES:
        return raw
    mapped = _TYPE_ALIASES.get(raw, "")
    if mapped:
        return mapped
    if source:
        inherited = _text(source.get("source_type") or source.get("material_type")).lower()
        if inherited in MATERIAL_TYPES:
            return inherited
        if inherited in _TYPE_ALIASES:
            return _TYPE_ALIASES[inherited]
    if _text(record.get("study_design")):
        return "journal_paper"
    return ""


def normalize_study_design(record: Mapping[str, Any]) -> str:
    raw = _text(record.get("study_design")).lower()
    if raw in JOURNAL_DESIGNS:
        return raw
    if raw in _DESIGN_ALIASES:
        return _DESIGN_ALIASES[raw]
    stype = _text(record.get("source_type")).lower()
    return _DESIGN_ALIASES.get(stype, "other" if stype else "")


def _list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if _text(v)]
    return [str(value)] if _text(value) else []


def _issue(code: str, field: str, message: str, severity: str = "error") -> Dict[str, Any]:
    return {"code": code, "field": field, "severity": severity, "message": message}


def _population_text(record: Mapping[str, Any]) -> str:
    population = record.get("population")
    if isinstance(population, Mapping):
        for key in ("description", "target_crowd", "applies_to", "population_tags"):
            value = population.get(key)
            if isinstance(value, (list, tuple)):
                if any(_text(v) for v in value):
                    return " / ".join(str(v) for v in value if _text(v))
            elif _text(value):
                return _text(value)
    for key in ("target_crowd", "applies_to", "population_description"):
        if _text(record.get(key)):
            return _text(record.get(key))
    tags = _list(record.get("population_tags"))
    return " / ".join(tags)


def _supported_claim(record: Mapping[str, Any]) -> str:
    for key in ("supported_claim", "supports_claim", "claim_text", "supported_sentence"):
        if _text(record.get(key)):
            return _text(record.get(key))
    return ""


def _content_hash(record: Mapping[str, Any]) -> str:
    text = _text(record.get("text"))
    return _sha256(_norm_text(text)) if text else ""


def _source_identifiers(source: Mapping[str, Any]) -> Dict[str, str]:
    return {
        "doi": _text(source.get("doi")).lower().removeprefix("https://doi.org/").strip(),
        "pmid": _text(source.get("pmid")).removeprefix("PMID:").strip(),
        "pmcid": _text(source.get("pmcid")).upper().strip(),
        "url": _text(source.get("canonical_url") or source.get("source_url")),
    }


def _source_identifier_present(source: Mapping[str, Any], material_type: str) -> Tuple[bool, List[str]]:
    ids = _source_identifiers(source)
    if material_type == "journal_paper":
        present = [key for key in ("doi", "pmid", "pmcid") if ids[key]]
        return bool(present), present
    if material_type == "official_webpage":
        return bool(ids["url"]), ["canonical_url"] if ids["url"] else []
    if material_type == "dataset":
        present = [key for key in ("url",) if ids[key]]
        if _text(source.get("source_file_sha256")):
            present.append("source_file_sha256")
        return bool(present), present
    present = [key for key in ("doi", "pmid", "pmcid", "url") if ids[key]]
    return bool(present), present


def _locator_issues(record: Mapping[str, Any], material_type: str) -> List[Dict[str, Any]]:
    locator = record.get("locator")
    if not isinstance(locator, Mapping) or not locator:
        return [_issue("locator_missing", "locator", "缺少可定位锚点（章节/段落/表名行号/页码/快照指纹）")]
    kind = _text(locator.get("kind") or locator.get("type")).lower()
    if not kind:
        return [_issue("locator_kind_missing", "locator.kind", "定位锚点缺少 kind")]
    if kind not in LOCATOR_ANCHOR_KINDS:
        return [_issue("locator_kind_unknown", "locator.kind", f"未知定位方式：{kind}")]

    issues: List[Dict[str, Any]] = []
    if kind in ("section_paragraph", "url_anchor"):
        if not _text(locator.get("section")):
            issues.append(_issue("locator_section_missing", "locator.section", "缺少章节名"))
        if not (_text(locator.get("paragraph")) or _text(locator.get("anchor")) or _text(locator.get("anchor_text"))):
            issues.append(_issue("locator_paragraph_missing", "locator.paragraph", "缺少段落号或段落锚点文本"))
        if kind == "url_anchor" and not _text(locator.get("url")):
            issues.append(_issue("locator_url_missing", "locator.url", "缺少网页 URL"))
    elif kind == "table_row":
        if not _text(locator.get("table")):
            issues.append(_issue("locator_table_missing", "locator.table", "缺少表名/图号"))
        if not (_text(locator.get("row")) or _text(locator.get("row_range"))):
            issues.append(_issue("locator_row_missing", "locator.row", "缺少行号或行范围"))
    elif kind in ("page", "pdf_page"):
        if not _text(locator.get("page")):
            issues.append(_issue("locator_page_missing", "locator.page", "缺少页码"))
    elif kind == "snapshot":
        snap = _text(locator.get("snapshot_sha256"))
        if not re.fullmatch(r"[a-f0-9]{64}", snap.lower()):
            issues.append(_issue("locator_snapshot_missing", "locator.snapshot_sha256", "缺少 64 位快照指纹"))
        if not _text(locator.get("section")):
            issues.append(_issue("locator_section_missing", "locator.section", "快照定位仍需要章节名"))
    elif kind == "bibliographic_pmid":
        if not _text(locator.get("pmid")):
            issues.append(_issue("locator_pmid_missing", "locator.pmid", "缺少 PMID"))
        issues.append(_issue(
            "locator_not_sentence_level", "locator.kind",
            "仅题录 PMID 只能定位到论文，不能定位到支持句；需补章节/表格/段落锚点",
        ))
    return issues


def _numeric_basis_issues(record: Mapping[str, Any], material_type: str) -> List[Dict[str, Any]]:
    basis = record.get("numeric_basis")
    if not isinstance(basis, Mapping):
        return [_issue("numeric_basis_missing", "numeric_basis", "申请数值计算用途但缺少 numeric_basis")]
    context = _text(basis.get("context")).lower()
    issues: List[Dict[str, Any]] = []

    if not context:
        return [_issue("numeric_context_missing", "numeric_basis.context", "缺少数值口径 context")]

    if context == "food_composition":
        required = ("state", "edible_portion", "basis", "unit", "denominator", "table", "row")
        for key in required:
            if not _text(basis.get(key)):
                issues.append(_issue(f"numeric_{key}_missing", f"numeric_basis.{key}", f"食物数据缺少 {key}"))
        state = _text(basis.get("state")).lower()
        if _text(basis.get("state")) and state in ("not_stated", "unknown", "未注明", "未知"):
            issues.append(_issue("numeric_state_not_verified", "numeric_basis.state", "生熟状态未核实，不能进入营养计算"))
        edible = _text(basis.get("edible_portion")).lower()
        if _text(basis.get("edible_portion")) and edible in ("not_stated", "unknown", "未注明", "未知"):
            issues.append(_issue("numeric_edible_portion_not_verified", "numeric_basis.edible_portion", "可食部未核实，不能进入营养计算"))
        basis_value = _text(basis.get("basis")).lower()
        if _text(basis.get("basis")) and basis_value not in ("per_100g", "per_serving", "per_100ml"):
            issues.append(_issue("numeric_basis_scope_unknown", "numeric_basis.basis", f"未知口径：{basis_value}"))
    elif context == "study_effect":
        for key in ("measure", "unit", "denominator"):
            if not _text(basis.get(key)):
                issues.append(_issue(f"numeric_{key}_missing", f"numeric_basis.{key}", f"研究效应缺少 {key}"))
        if not (_text(basis.get("value")) or _text(basis.get("qualitative"))):
            issues.append(_issue("numeric_value_missing", "numeric_basis.value", "研究效应缺少数值或定性结论"))
        for key in ("ci_low", "ci_high"):
            if _text(basis.get(key)) and not _text(basis.get("unit")):
                issues.append(_issue("numeric_ci_unit_missing", f"numeric_basis.{key}", "效应区间缺少单位"))
    elif context == "dietary_recommendation":
        for key in ("value", "unit", "denominator", "applies_to"):
            if not _text(basis.get(key)):
                issues.append(_issue(f"numeric_{key}_missing", f"numeric_basis.{key}", f"膳食推荐量缺少 {key}"))
    else:
        issues.append(_issue("numeric_context_unknown", "numeric_basis.context", f"未知数值口径：{context}"))
    return issues


def _usage_decisions(record: Mapping[str, Any], metadata: Mapping[str, Any]) -> Dict[str, Any]:
    proposed = set(_list(record.get("allowed_usages") or record.get("proposed_usage")))
    decisions: Dict[str, Any] = {}
    for usage in USAGE_TRIPLE:
        allowed, decision = is_usage_allowed(metadata, usage)
        blockers: List[str] = []
        if usage not in proposed:
            blockers.append("not_proposed")
        if not allowed:
            blockers.append(f"policy:{decision.get('basis') or decision.get('rule')}")
        decisions[usage] = {
            "proposed": usage in proposed,
            "policy_allowed": allowed,
            "eligible": usage in proposed and allowed,
            "blockers": blockers,
            "policy_tier": decision.get("tier"),
            "policy_reason": decision.get("reason"),
        }
    return decisions


def _block_usage(decisions: Dict[str, Any], reason: str) -> None:
    for decision in decisions.values():
        decision["blockers"].append(reason)
        decision["eligible"] = False


def validate_record(
    record: Mapping[str, Any],
    *,
    sources: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """校验单条证据，返回具体缺项与三态用途判定。"""
    issues: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    derived_from = _list(record.get("derived_from"))
    source_id = _text(record.get("source_id") or next(iter(derived_from), ""))
    source = (sources or {}).get(source_id) if source_id else None
    material_type = normalize_material_type(record, source)
    if not material_type:
        issues.append(_issue("material_type_missing", "source_type", "缺少或无法识别 source_type"))

    if not source_id:
        issues.append(_issue("source_id_missing", "source_id", "缺少来源记录 ID，无法回到原出处"))
    if sources is not None and source_id and source is None:
        issues.append(_issue("source_not_found", "source_id", f"批次内找不到来源记录：{source_id}"))
    if source is not None and material_type:
        has_identifier, _ = _source_identifier_present(source, material_type)
        if not has_identifier:
            issues.append(_issue(
                "source_identifier_missing", "source_id",
                f"来源 {source_id} 缺少适用的 DOI/PMID/PMCID、原始链接或文件指纹",
            ))

    if not _text(record.get("title")) and not (source and _text(source.get("title"))):
        issues.append(_issue("title_missing", "title", "缺少标题"))

    text = _text(record.get("text"))
    if not text:
        issues.append(_issue("text_missing", "text", "缺少原文片段 text"))
    elif len(re.sub(r"\s+", "", text)) < 20:
        issues.append(_issue("text_too_short", "text", "原文片段过短，无法支撑一句话"))
    content_hash = _content_hash(record)
    declared_hash = _text(record.get("content_hash")).lower()
    if declared_hash and content_hash and declared_hash != content_hash:
        issues.append(_issue(
            "content_hash_mismatch", "content_hash", "登记的指纹与规范化原文不一致",
        ))

    claim = _supported_claim(record)
    if not claim:
        issues.append(_issue("supported_claim_missing", "supported_claim", "缺少“支持的句子/结论”"))

    population = _population_text(record)
    if not population:
        issues.append(_issue("population_missing", "population_tags", "缺少适用人群（population_tags/target_crowd/applies_to）"))

    usages = _list(record.get("allowed_usages") or record.get("proposed_usage"))
    if not usages:
        issues.append(_issue("allowed_usages_missing", "allowed_usages", "缺少允许用途"))
    unknown_usages = [u for u in usages if u not in USAGES]
    if unknown_usages:
        issues.append(_issue("allowed_usages_unknown", "allowed_usages", f"未知用途：{unknown_usages}"))

    if not _text(record.get("provenance_type")):
        issues.append(_issue("provenance_type_missing", "provenance_type", "缺少来源性质声明"))
    if not _text(record.get("verification_status")):
        warnings.append(_issue("verification_status_missing", "verification_status", "未填写核验状态", "warning"))

    if material_type in ("journal_paper", "abstract_only", "preprint"):
        if not _text(record.get("source_version")) and not (source and _text(source.get("source_version"))):
            warnings.append(_issue("source_version_missing", "source_version", "缺少来源版本", "warning"))
        if not (record.get("retrieved_at") or (source and source.get("retrieved_at"))):
            warnings.append(_issue("retrieved_at_missing", "retrieved_at", "缺少检索日期", "warning"))

    if material_type == "journal_paper":
        design = normalize_study_design(record)
        if not design:
            issues.append(_issue("study_design_missing", "study_design", "期刊论文缺少 study_design"))
        elif design in ("systematic_review", "meta_analysis"):
            if not _text(record.get("evidence_certainty")):
                issues.append(_issue("evidence_certainty_missing", "evidence_certainty", "综述/Meta 分析缺少证据确定性"))
            elif _text(record.get("evidence_certainty")).lower() not in CERTAINTY_VALUES:
                issues.append(_issue("evidence_certainty_unknown", "evidence_certainty", "证据确定性取值无法识别"))
            elif _text(record.get("evidence_certainty")).lower() == "not_reported":
                warnings.append(_issue("evidence_certainty_not_reported", "evidence_certainty", "综述/Meta 分析未报告证据确定性", "warning"))
            if not _list(record.get("included_studies")):
                warnings.append(_issue("included_studies_missing", "included_studies", "综述未登记纳入研究，无法判断是否与原始研究重复计入", "warning"))
        elif design in OBSERVATIONAL_DESIGNS:
            relation = _text(record.get("relation_type")).lower()
            if relation != "association":
                issues.append(_issue("cohort_relation_type_missing", "relation_type", "观察性研究必须登记 relation_type=association"))
            if record.get("causal_claim") is True:
                issues.append(_issue("cohort_causal_overclaim", "causal_claim", "观察性研究不能写成因果"))
            if any(marker in claim.lower() for marker in CAUSAL_MARKERS):
                issues.append(_issue("cohort_causal_language", "supported_claim", "观察性研究的支持句出现因果措辞，需改为关联表述"))
        elif design == "rct":
            if not _text(record.get("intervention_or_exposure")):
                issues.append(_issue("intervention_missing", "intervention_or_exposure", "随机试验缺少干预"))
            if not _text(record.get("comparator")):
                issues.append(_issue("comparator_missing", "comparator", "随机试验缺少对照"))
        if not _text(record.get("follow_up")) and design in ("rct", "cohort"):
            warnings.append(_issue("follow_up_missing", "follow_up", "缺少随访时间", "warning"))

    if material_type == "official_webpage":
        for key, code in (
            ("publisher", "publisher_missing"),
            ("published_at", "published_at_missing"),
            ("retrieved_at", "retrieved_at_missing"),
        ):
            if not _text(record.get(key)):
                issues.append(_issue(code, key, f"官方网页缺少 {key}"))
        locator = record.get("locator") if isinstance(record.get("locator"), Mapping) else {}
        if not _text(locator.get("snapshot_sha256")):
            issues.append(_issue("snapshot_missing", "locator.snapshot_sha256", "官方网页缺少发布页快照指纹"))

    if material_type == "dataset":
        for key, code in (
            ("dataset_version", "dataset_version_missing"),
            ("license_status", "license_missing"),
        ):
            if not _text(record.get(key)):
                issues.append(_issue(code, key, f"数据表缺少 {key}"))
        locator = record.get("locator") if isinstance(record.get("locator"), Mapping) else {}
        if not _text(locator.get("table") or record.get("table_name")):
            issues.append(_issue("table_missing", "locator.table", "数据表缺少表名/工作表名"))
        if not (_text(locator.get("row")) or _text(locator.get("row_range"))):
            issues.append(_issue("row_missing", "locator.row", "数据表缺少行号/行范围"))
        if not _text(record.get("unit") or (record.get("numeric_basis") or {}).get("unit")):
            issues.append(_issue("unit_missing", "unit", "数据表缺少单位"))
        if not _text(record.get("denominator") or (record.get("numeric_basis") or {}).get("denominator")):
            issues.append(_issue("denominator_missing", "denominator", "数据表缺少分母"))

    if material_type in LIMITED_ACCESS_TYPES:
        if not _text(record.get("access_level")):
            issues.append(_issue("access_level_missing", "access_level", "仅有摘要/预印本/转载必须登记 access_level"))
        if material_type == "news_repost" and not _text(record.get("original_source_url")):
            issues.append(_issue("original_source_missing", "original_source_url", "转载必须登记原始出处"))
        if material_type == "preprint" and not _text(record.get("publication_status")):
            issues.append(_issue("publication_status_missing", "publication_status", "预印本必须登记 publication_status"))

    issues.extend(_locator_issues(record, material_type))

    if "numeric_basis" in usages:
        issues.extend(_numeric_basis_issues(record, material_type))
    elif isinstance(record.get("numeric_basis"), Mapping):
        basis = record["numeric_basis"]
        if _text(basis.get("context")) == "food_composition":
            for key in ("state", "edible_portion", "basis"):
                if not _text(basis.get(key)):
                    warnings.append(_issue(f"numeric_{key}_missing", f"numeric_basis.{key}", f"食物数据缺少 {key}（未申请数值用途）", "warning"))

    metadata = dict(record)
    if source:
        metadata.update({
            "provenance_type": record.get("provenance_type") or source.get("provenance_type"),
            "source_tier": record.get("source_tier") or source.get("source_tier"),
            "verification_status": record.get("verification_status") or source.get("verification_status"),
            "public_citation_eligible": record.get("public_citation_eligible", source.get("public_citation_eligible")),
            "review_status": record.get("review_status") or source.get("review_status"),
            "status": record.get("status") or source.get("status"),
        })
    # 用现有策略规则解析等级：材料类型对应现有集合，避免另造一套分级。
    default_collection = {
        "journal_paper": "kb_literature",
        "abstract_only": "kb_literature",
        "preprint": "kb_literature",
        "official_webpage": "kb_guide",
        "dataset": "kb_food",
    }.get(material_type, "")
    metadata["collection"] = _text(record.get("collection") or (source or {}).get("collection") or default_collection)
    metadata["source"] = _text(
        record.get("source")
        or (source or {}).get("source")
        or (source or {}).get("title")
        or record.get("title")
    )
    decisions = _usage_decisions(record, metadata)

    if "individual_advice" in usages and not (_text(record.get("scope_inclusion")) or _text(record.get("scope_exclusion"))):
        decisions["individual_advice"]["blockers"].append("scope_inclusion_or_exclusion_missing")
        decisions["individual_advice"]["eligible"] = False

    source = source or {}
    source_type = normalize_material_type(source)
    access_levels = {_text(item.get("access_level")).lower() for item in (record, source)}
    limited_access_labels = ({material_type, source_type} & LIMITED_ACCESS_TYPES) | (
        access_levels & ABSTRACT_ACCESS_LEVELS
    )
    for access_label in sorted(limited_access_labels):
        _block_usage(decisions, f"access_level={access_label}")

    publication_status = _text(record.get("publication_status")).lower()
    source_status = _text(source.get("publication_status")).lower()
    inactive_statuses = {publication_status, source_status} & INACTIVE_PUBLICATION_STATUSES
    for status in sorted(inactive_statuses):
        _block_usage(decisions, f"publication_status={status}")
    if inactive_statuses:
        issues.append(_issue(
            "publication_inactive", "publication_status",
            f"来源或证据已撤稿或撤回：{', '.join(sorted(inactive_statuses))}",
        ))

    # 对来源的撤稿关系覆盖记录自报状态，关闭全部对外用途。
    retracted_by = _retraction_targets(sources).get(source_id, []) if sources else []
    if retracted_by:
        _block_usage(decisions, "retraction_of_relation")
        reported_statuses = {status for status in (source_status, publication_status) if status}
        conflict = not inactive_statuses or bool(reported_statuses - INACTIVE_PUBLICATION_STATUSES)
        if conflict:
            issues.append(_issue(
                "retraction_status_conflict", "publication_status",
                f"来源 {source_id} 被 {','.join(retracted_by)} 以 retraction_of 指向，"
                f"但状态登记为 {', '.join(sorted(reported_statuses)) or '未填写'}；"
                "已拦截三类用途，状态字段需人工校正",
            ))

    if record.get("review_status") != "approved":
        _block_usage(decisions, "review_status_not_approved")

    has_error = any(item["severity"] == "error" for item in issues)
    if has_error:
        _block_usage(decisions, "record_validation_failed")
        ingest_status = "blocked"
    elif limited_access_labels:
        ingest_status = "abstract_only"
    elif record.get("review_status") == "approved" and record.get("public_citation_eligible") is True:
        ingest_status = "ready_for_review"
    else:
        ingest_status = "pending_review"

    return {
        "record_id": _text(record.get("id") or record.get("document_id") or record.get("record_id")),
        "source_id": source_id,
        "material_type": material_type,
        "study_design": normalize_study_design(record) if material_type == "journal_paper" else None,
        "ingest_status": ingest_status,
        "ok": not has_error,
        "issues": issues,
        "warnings": warnings,
        "usage_decisions": decisions,
        "content_hash": content_hash,
    }


def _normalize_sources(batch: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    sources: Dict[str, Dict[str, Any]] = {}
    for raw in batch.get("sources") or []:
        if not isinstance(raw, Mapping):
            continue
        sid = _text(raw.get("source_id") or raw.get("document_id") or raw.get("id"))
        if sid:
            sources[sid] = dict(raw)
    for raw in batch.get("records") or []:
        if not isinstance(raw, Mapping):
            continue
        sid = _text(raw.get("source_id"))
        if not sid or sid in sources:
            continue
        sources[sid] = {
            "source_id": sid,
            "source_type": raw.get("source_type"),
            "title": raw.get("title"),
            "doi": raw.get("doi"),
            "pmid": raw.get("pmid"),
            "pmcid": raw.get("pmcid"),
            "canonical_url": raw.get("canonical_url") or raw.get("source_url"),
            "source_file_sha256": raw.get("source_file_sha256"),
            "source_version": raw.get("source_version"),
            "publication_status": raw.get("publication_status"),
            "included_studies": raw.get("included_studies") or [],
            "entry_points": raw.get("entry_points") or [],
            "version_relations": raw.get("version_relations") or [],
            "provenance_type": raw.get("provenance_type"),
            "review_status": raw.get("review_status"),
            "verification_status": raw.get("verification_status"),
            "public_citation_eligible": raw.get("public_citation_eligible"),
        }
    return sources


def _retraction_targets(sources: Mapping[str, Mapping[str, Any]]) -> Dict[str, List[str]]:
    """返回“被 retraction_of 指向”的 source_id → 发出关系的来源列表。

    关系优先于状态：只要批次内存在 ``retraction_of`` 指向某来源，
    该来源下的记录就按已撤稿处理，即使 ``publication_status`` 仍写着
    ``published``。状态与关系不一致时由 ``validate_record`` 报
    ``retraction_status_conflict``，不静默取其中一侧。
    """
    targets: Dict[str, List[str]] = {}
    for sid, src in sources.items():
        for rel in src.get("version_relations") or []:
            if not isinstance(rel, Mapping):
                continue
            if _text(rel.get("relation")).lower() != "retraction_of":
                continue
            target = _text(rel.get("target_source_id") or rel.get("target"))
            if target:
                targets.setdefault(target, []).append(sid)
    return targets


def _relation_issues(sources: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []

    by_doi: Dict[str, List[str]] = {}
    by_pmid: Dict[str, List[str]] = {}
    for sid, source in sources.items():
        ids = _source_identifiers(source)
        if ids["doi"]:
            by_doi.setdefault(ids["doi"], []).append(sid)
        if ids["pmid"]:
            by_pmid.setdefault(ids["pmid"], []).append(sid)
    for doi, owners in by_doi.items():
        if len(set(owners)) > 1:
            issues.append(_issue(
                "same_paper_split_into_multiple_sources", "sources",
                f"同一 DOI 被拆成多条来源记录：{sorted(set(owners))}；题录/期刊页/全文应归同一条来源",
            ))
    for pmid, owners in by_pmid.items():
        if len(set(owners)) > 1:
            issues.append(_issue(
                "same_paper_split_into_multiple_sources", "sources",
                f"同一 PMID 被拆成多条来源记录：{sorted(set(owners))}；题录/期刊页/全文应归同一条来源",
            ))

    for sid, source in sources.items():
        for rel in source.get("version_relations") or []:
            if not isinstance(rel, Mapping):
                issues.append(_issue("version_relation_invalid", f"sources.{sid}.version_relations", "版本关系不是对象"))
                continue
            kind = _text(rel.get("relation")).lower()
            target = _text(rel.get("target_source_id"))
            if kind not in VERSION_RELATIONS:
                issues.append(_issue("version_relation_unknown", f"sources.{sid}.version_relations", f"未知版本关系：{kind}"))
            if not target:
                issues.append(_issue("version_relation_target_missing", f"sources.{sid}.version_relations", "版本关系缺少 target_source_id"))
            elif target == sid:
                issues.append(_issue("version_relation_self", f"sources.{sid}.version_relations", "版本关系不能指向自身"))
            elif target not in sources:
                issues.append(_issue("version_relation_target_not_found", f"sources.{sid}.version_relations", f"版本关系目标不存在：{target}"))

        seen_targets: set = set()
        for rel in source.get("version_relations") or []:
            if isinstance(rel, Mapping):
                pair = (_text(rel.get("relation")), _text(rel.get("target_source_id")))
                if pair in seen_targets:
                    issues.append(_issue("version_relation_duplicate", f"sources.{sid}.version_relations", f"重复版本关系：{pair}"))
                seen_targets.add(pair)

        entry_sigs: Dict[Tuple[str, str], List[str]] = {}
        for entry in source.get("entry_points") or []:
            if not isinstance(entry, Mapping):
                continue
            kind = _text(entry.get("kind")).lower()
            ident = _text(entry.get("id") or entry.get("url")).lower()
            if kind and ident:
                entry_sigs.setdefault((kind, ident), []).append(_text(entry.get("url")))
        for (kind, ident), urls in entry_sigs.items():
            if len(urls) > 1 and len(set(urls)) > 1:
                issues.append(_issue(
                    "entry_point_ambiguous", f"sources.{sid}.entry_points",
                    f"同一入口 {kind}:{ident} 对应多个 URL，需确认哪一个是原件",
                ))
    return issues


def _duplicate_content_issues(records: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    groups: Dict[str, List[Mapping[str, Any]]] = {}
    for record in records:
        key = _content_hash(record)
        if key:
            groups.setdefault(key, []).append(record)
    for key, group in groups.items():
        source_ids = {_text(r.get("source_id")) for r in group}
        record_ids = {_text(r.get("id") or r.get("document_id")) for r in group}
        claims = {_norm_text(_supported_claim(r)) for r in group}
        if len(source_ids) > 1 or (len(record_ids) > 1 and len(claims) == 1):
            issues.append(_issue(
                "duplicate_content_counted_as_independent", "records",
                f"同一原文片段被登记为多条独立证据：records={sorted(record_ids)} sources={sorted(source_ids)}",
            ))
    return issues


def _review_primary_overlap_issues(
    records: Sequence[Mapping[str, Any]],
    sources: Mapping[str, Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    review_included: Dict[str, set] = {}
    for sid, source in sources.items():
        included = {_text(x) for x in (source.get("included_studies") or []) if _text(x)}
        if included:
            review_included[sid] = included

    for review_sid, included in review_included.items():
        review_records = [r for r in records if _text(r.get("source_id")) == review_sid]
        primary_records = [r for r in records if _text(r.get("source_id")) in included]
        for review in review_records:
            review_claim = _norm_text(_supported_claim(review))
            review_group = _text(review.get("claim_group"))
            for primary in primary_records:
                same_claim = bool(review_claim) and _norm_text(_supported_claim(primary)) == review_claim
                same_group = bool(review_group) and _text(primary.get("claim_group")) == review_group
                if same_claim or same_group:
                    issues.append(_issue(
                        "review_and_included_study_counted_twice", "records",
                        f"综述 {review_sid} 与它纳入的原始研究 {_text(primary.get('source_id'))} "
                        f"围绕同一结论被当成两条独立证据（claims={review_group or review_claim[:20]}）",
                    ))
    return issues


def validate_batch(batch: Mapping[str, Any]) -> Dict[str, Any]:
    """校验一个候选批次，返回逐条结果、关系检查与真实计数。"""
    sources = _normalize_sources(batch)
    records = [r for r in (batch.get("records") or []) if isinstance(r, Mapping)]

    record_reports = [validate_record(r, sources=sources) for r in records]
    relation_issues = _relation_issues(sources)
    duplicate_issues = _duplicate_content_issues(records)
    overlap_issues = _review_primary_overlap_issues(records, sources)

    blocking = sum(1 for report in record_reports if not report["ok"])
    by_status: Dict[str, int] = {}
    for report in record_reports:
        by_status[report["ingest_status"]] = by_status.get(report["ingest_status"], 0) + 1

    issue_codes: Dict[str, int] = {}
    for report in record_reports:
        for item in report["issues"]:
            issue_codes[item["code"]] = issue_codes.get(item["code"], 0) + 1
    for item in relation_issues + duplicate_issues + overlap_issues:
        issue_codes[item["code"]] = issue_codes.get(item["code"], 0) + 1

    return {
        "batch": batch.get("batch"),
        "scope": batch.get("scope"),
        "counts": {
            "sources": len(sources),
            "records": len(records),
            "records_blocked": blocking,
            "records_ok": len(records) - blocking,
            "by_ingest_status": by_status,
            "issue_codes": issue_codes,
        },
        "ok": blocking == 0 and not (relation_issues or duplicate_issues or overlap_issues),
        "records": record_reports,
        "relation_issues": relation_issues,
        "duplicate_issues": duplicate_issues,
        "review_primary_overlap_issues": overlap_issues,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="校验知识入库候选批次")
    parser.add_argument("batch", type=Path, help="候选批次 JSON")
    parser.add_argument("--out", type=Path, default=None, help="校验报告输出路径")
    args = parser.parse_args(argv)

    batch = json.loads(args.batch.read_text(encoding="utf-8"))
    report = validate_batch(batch)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    print(payload)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
