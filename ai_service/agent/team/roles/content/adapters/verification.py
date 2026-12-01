# -*- coding: utf-8 -*-
"""核查 Agent 适配器：论断绑定与硬失败统计。

唯一复用落点：``services.article_claim_binding.bind_article_claims``。
本文件只做参数映射与结果裁剪，不重写定位、引文匹配、三档一致性中的任何一步。

证据来源
--------
- 带 ``evidence_pack_ref`` / 内联 ``evidence_pack`` 时，核查以证据包内的记录为准，
  并把写作段声明的版本与包版本对齐；写入 ``evidence_identity`` 供链路比对 digest。
- 不带证据包时沿用旧输入 ``evidence_records``（兼容旧调用）。

能力边界：``bind_article_claims`` 是机械绑定——引用编号存在、来源存在、片段含相邻
数字/结论词、来源等级允许对外引用。它不是完整医学审核，也不是独立语义审核；
本适配器不会因为证据版本一致而升级任何专业批准状态。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List

from agent.team.roles.content.adapters import envelope
from agent.team.roles.content.adapters.fixed_evidence import (
    CAPABILITY_BOUNDARY, FixedEvidenceError, pack_records, record_digest, resolve_pack,
)

ROLE_ID = "verification"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from services.article_claim_binding import bind_article_claims

    article = inputs.get("article")
    if not isinstance(article, str) or not article.strip():
        raise ValueError("verification 需要非空 article")

    pack = _resolve_pack(inputs)
    if pack is not None:
        records = pack_records(pack)
        _assert_writer_records_match(inputs.get("evidence_records"), records)
        identity = _identity(pack, records)
    else:
        records = inputs.get("evidence_records")
        if not isinstance(records, list) or not records:
            raise ValueError("verification 需要 evidence_records（写作段实际使用的证据）")
        identity = None
    ledger = inputs.get("claim_ledger") or None

    binding = bind_article_claims(article, records, ledger)
    claims = binding.get("claims") or []
    findings = binding.get("findings") or []
    tier = binding.get("tier_consistency") or {}
    codes_by_claim: Dict[str, List[str]] = {}
    for item in findings:
        claim_id = str(item.get("claim_id") or "")
        if claim_id:
            codes_by_claim.setdefault(claim_id, []).append(str(item.get("code") or ""))

    output = {
        "article_sha256": binding.get("article_sha256"),
        "scope": binding.get("scope"),
        "counts": binding.get("counts") or {},
        "coverage": binding.get("coverage") or {},
        "hard_fail": bool(binding.get("hard_fail")),
        "requires_review": bool(binding.get("requires_review")),
        "automatic_publication_allowed": bool(binding.get("automatic_publication_allowed")),
        "clinical_review_complete": bool(binding.get("clinical_review_complete")),
        "reference_count": len(binding.get("references") or []),
        "claim_status": _status_histogram(claims),
        "claim_reviews": [_slim_claim(claim, codes_by_claim.get(
            str(claim.get("claim_id") or ""), [])) for claim in claims],
        # P06 三层审核：格式/定位/数值覆盖、整句表面支持、真人专业审核。
        # 整句层是确定性词面对齐（model_calls=0），不是语义蕴含或医学审核；
        # public_summary 始终是待人工审核，不把 deterministic 通过写成医学通过。
        "support_layers": binding.get("support_layers"),
        "public_summary": binding.get("public_summary"),
        "sentence_support_model_calls": 0,
        "findings_by_severity": _severity_histogram(findings),
        "finding_codes": sorted({str(item.get("code") or "") for item in findings}),
        "blockers": [_slim_finding(item) for item in findings
                     if str(item.get("severity") or "") in {"hard", "hard_fail", "blocker"}],
        "structure_issues": binding.get("structure_issues") or [],
        "tier_consistency": {
            "hard_errors": len(tier.get("hard") or []) if isinstance(tier, dict) else None,
            "raw": tier,
        },
        "public_evidence_count": len(binding.get("public_evidence") or []),
        "review_packet": {
            "counts": (binding.get("review_packet") or {}).get("counts"),
            "items": len((binding.get("review_packet") or {}).get("items") or []),
        },
        "research_cross_check": _cross_check(inputs.get("research"), claims, pack),
        "evidence_identity": identity,
        "evidence_version": pack["evidence_version"] if pack is not None else None,
        "capability_boundary": CAPABILITY_BOUNDARY,
    }
    return envelope(ROLE_ID, output, tokens=0, calls=0,
                    notes=["verification 为确定性绑定，无模型调用"])


def _resolve_pack(inputs: Dict[str, Any]):
    reference = inputs.get("evidence_pack_ref") or inputs.get("evidence_pack")
    if not reference:
        return None
    expected = inputs.get("expected_evidence_version")
    pack = resolve_pack(reference, expected_topic=inputs.get("topic") or None,
                        expected_group=inputs.get("group") or None,
                        expected_version=expected)
    writing = inputs.get("writing")
    if isinstance(writing, dict):
        declared = writing.get("evidence_version") \
            or (writing.get("fixed_evidence") or {}).get("evidence_version")
        if declared and declared != pack["evidence_version"]:
            raise FixedEvidenceError(
                "fixed_evidence_version_changed",
                f"写作段证据版本 {declared} 与核查证据包 {pack['evidence_version']} 不一致")
    return pack


def _assert_writer_records_match(writer_records: Any, pack_records_list: List[Dict[str, Any]]):
    """写作段送来的证据必须与证据包逐条一致；不同即证据漂移。"""
    if not isinstance(writer_records, list) or not writer_records:
        return
    writer_digests = sorted(record_digest(record) for record in writer_records)
    pack_digests = sorted(record_digest(record) for record in pack_records_list)
    if writer_digests != pack_digests:
        raise FixedEvidenceError(
            "fixed_evidence_records_mismatch",
            "写作段送检证据与固定证据包不一致（数量或内容不同）；拒绝在漂移证据上核查")


def _identity(pack: Dict[str, Any], records: List[Dict[str, Any]]) -> Dict[str, Any]:
    local_ids, web_ids = [], []
    for item in pack.get("items") or []:
        if item.get("kind") == "local":
            local_ids.append(item["evidence_id"])
        else:
            web_ids.append(item["evidence_id"])
    return {
        "mode": "fixed_evidence",
        "pack_id": pack["pack_id"],
        "evidence_version": pack["evidence_version"],
        "chart_digest": pack["chart_digest"],
        "evidence_ids": [item["evidence_id"] for item in pack.get("items") or []],
        "slot_ref_ids": [slot["ref_id"] for slot in pack.get("citation_slots") or []],
        "local_evidence_ids": local_ids,
        "web_evidence_ids": web_ids,
        "local_card_ids": [item["record"].get("card_id") for item in pack.get("items") or []
                           if item.get("kind") == "local"],
        "record_count": len(records),
        "records_sha256": record_digest(sorted(records, key=record_digest)),
        "source": "fixed_pack",
    }


def _status_histogram(claims: List[Dict[str, Any]]) -> Dict[str, int]:
    return dict(sorted(Counter(str(claim.get("status") or "unknown") for claim in claims).items()))


def _severity_histogram(findings: List[Dict[str, Any]]) -> Dict[str, int]:
    return dict(sorted(Counter(str(item.get("severity") or "unknown")
                               for item in findings).items()))


def _slim_claim(claim: Dict[str, Any], finding_codes: List[str]) -> Dict[str, Any]:
    bindings = claim.get("bindings") or []
    assessment = claim.get("support_assessment") or {}
    return {
        "claim_id": claim.get("claim_id"),
        "text": claim.get("text"),
        "status": claim.get("status"),
        "section": claim.get("section"),
        "paragraph_id": claim.get("paragraph_id"),
        "article_start": claim.get("article_start"),
        "article_end": claim.get("article_end"),
        "binding_count": len(bindings) if isinstance(bindings, list) else None,
        "locator": _claim_locator(claim),
        "bindings": [_slim_binding(item) for item in bindings
                     if isinstance(item, dict)],
        "finding_codes": sorted({str(item) for item in finding_codes if item}),
        "sentence_support": assessment.get("status"),
        "sentence_support_alignment": assessment.get("alignment"),
        "sentence_support_issues": sorted({str(item.get("code"))
                                           for item in assessment.get("issues") or []}),
        "support_dimensions": assessment.get("dimensions") or {},
    }


def _claim_locator(claim: Dict[str, Any]) -> Dict[str, Any]:
    support = claim.get("support") if isinstance(claim.get("support"), dict) else {}
    if support.get("locator") or support.get("source_file"):
        return {
            "available": True,
            "source_file": support.get("source_file") or "",
            "locator": support.get("locator") or "",
            "page": support.get("page") or "",
            "reference": support.get("reference"),
            "tier": support.get("tier"),
            "tier_label": support.get("tier_label"),
        }
    for item in claim.get("bindings") or []:
        if not isinstance(item, dict):
            continue
        if item.get("locator") or item.get("source_file"):
            return {
                "available": True,
                "source_file": item.get("source_file") or "",
                "locator": item.get("locator") or "",
                "page": item.get("page") or "",
                "reference": item.get("reference"),
                "tier": item.get("tier"),
                "tier_label": item.get("tier_label"),
            }
    return {"available": False, "note": "该论断没有可定位来源；不编造页码"}


def _slim_binding(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "reference": item.get("reference"),
        "status": item.get("status"),
        "pmid": item.get("pmid"),
        "doi": item.get("doi"),
        "tier": item.get("tier"),
        "tier_label": item.get("tier_label"),
        "public_citation_allowed": item.get("public_citation_allowed"),
        "numeric_basis_allowed": item.get("numeric_basis_allowed"),
        "source_file": item.get("source_file") or "",
        "locator": item.get("locator") or "",
        "page": item.get("page") or "",
        "matched_values": list(item.get("matched_values") or []),
        "fragment_sha256": item.get("fragment_sha256"),
    }


def _slim_finding(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "code": item.get("code"),
        "severity": item.get("severity"),
        "paragraph_id": item.get("paragraph_id"),
        "section": item.get("section"),
        "article_start": item.get("article_start"),
        "article_end": item.get("article_end"),
    }


def _cross_check(research: Any, claims: List[Dict[str, Any]], pack) -> Dict[str, Any]:
    """研究↔核查的版本/数量对照；判定仍以 ``bind_article_claims`` 的硬失败为准。"""
    if not isinstance(research, dict):
        return {"research_supplied": False}
    slots = research.get("citation_slots") or []
    if pack is not None:
        return {
            "mode": "fixed_evidence",
            "research_supplied": True,
            "pack_id": pack["pack_id"],
            "evidence_version": pack["evidence_version"],
            "evidence_version_match": research.get("evidence_version") in
            (None, pack["evidence_version"]),
            "research_citation_slots": len(slots),
            "pack_citation_slots": len(pack.get("citation_slots") or []),
            "article_claims": len(claims),
            "note": "研究与核查读取同一固定证据版本；本对照只做一致性观测",
        }
    return {
        "research_supplied": True,
        "research_citation_slots": len(slots),
        "article_claims": len(claims),
        "note": "研究产物未注入写作段，本对照仅用于暴露缺口",
    }
