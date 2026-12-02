# -*- coding: utf-8 -*-
"""膳食纤维单篇（普通成人）19 条论断的复核包与冻结门禁。

用途
----
把 docs/311 的逐句改稿清单、docs/327 的机器核查结果和 docs/309 的官网证据
状态合并成一份可逐条核对的复核包，供管理端展示和人工审核使用。

硬边界
------
1. **不代签**：``medical_review`` 与 ``publication_review`` 永远是配置里的
   具名记录；缺失时保持 ``pending``。本模块不提供任何"自动通过"参数。
2. **不冻结**：用途未批或签字未完成时 ``freeze_guard`` 固定拒绝；
   ``build_review_packet`` 的 ``ready_to_freeze`` 恒为 False。
3. **不改门禁**：所有规则发现只进 ``manual_review``，不改 ``hard_fail``、
   阈值、召回排序或发布闸门。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from guardrails.article_claim_review import MANUAL_REVIEW, review_article_text, review_claim

PROFILE_PATH = (Path(__file__).resolve().parents[1]
                / "config/article_claims/fiber-adult-baseline-v1.json")

SCHEMA = "article_claim_review_packet_v1"
KNOWN_DISPOSITIONS = {
    "rewrite", "keep", "delete_from_article", "delete_chart",
    "pending_evidence_or_delete", "keep_pending_table_note",
}
KNOWN_BUCKETS = {"unsupported", "insufficient", "supported_surface"}
KNOWN_EDITORIAL = {"rejected", "pending"}
KNOWN_SIGNOFF = {"pending", "approved", "rejected"}


def load_profile(path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path(path) if path else PROFILE_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _machine_finding(claim: Dict[str, Any], code: str) -> Dict[str, Any]:
    return {
        "code": code,
        "severity": MANUAL_REVIEW,
        "claim_id": claim.get("claim_id"),
        "claim_index": claim.get("index"),
        "section": claim.get("section"),
        "text": claim.get("original_text") or "",
        "reason": "既有机器核查结果（docs/327）；只作人工清单，不等于医学结论。",
        "detail": {},
        "source": "checker_2026-11-30",
        "clinical_review_complete": False,
        "automatic_publication_allowed": False,
    }


def validate_profile(profile: Dict[str, Any]) -> List[str]:
    """校验复核基线自身的一致性；返回错误列表，空列表表示通过。"""
    errors: List[str] = []
    if profile.get("schema") != "article_claim_review_profile_v1":
        errors.append("schema 不是 article_claim_review_profile_v1")
    claims = profile.get("claims") or []
    if not isinstance(claims, list):
        return ["claims 不是列表"]
    if len(claims) != 19:
        errors.append(f"论断数应为 19，实际 {len(claims)}")

    indices = [claim.get("index") for claim in claims]
    if indices != list(range(1, len(claims) + 1)):
        errors.append("论断顺序必须是 1..19 连续编号")
    ids = [claim.get("claim_id") for claim in claims]
    if len(set(ids)) != len(ids):
        errors.append("claim_id 重复")

    for claim in claims:
        prefix = f"第{claim.get('index')}条"
        if claim.get("editorial_status") not in KNOWN_EDITORIAL:
            errors.append(f"{prefix} editorial_status 非法")
        if claim.get("machine_bucket") not in KNOWN_BUCKETS:
            errors.append(f"{prefix} machine_bucket 非法")
        if claim.get("disposition") not in KNOWN_DISPOSITIONS:
            errors.append(f"{prefix} disposition 非法")
        if claim.get("editorial_status") == "rejected" and claim.get("disposition") == "rewrite" \
                and not str(claim.get("proposed_text") or "").strip():
            errors.append(f"{prefix} 退回且拟改写，但缺少拟改句")
        if claim.get("disposition") in ("delete_from_article", "delete_chart") \
                and claim.get("proposed_text"):
            errors.append(f"{prefix} 已决定删除，却仍有拟改句")
        source = claim.get("source") or {}
        if source.get("reference") and not source.get("physical_page"):
            errors.append(f"{prefix} 有引用但缺少物理页码")
        if not source.get("reference") and source.get("page_anchor_state") != "none":
            errors.append(f"{prefix} 无引用，却登记了页码状态")
        usage = claim.get("usage") or {}
        if usage.get("status") == "pending_review" and usage.get("allowed_usages"):
            errors.append(f"{prefix} 仍待审，却已有获批用途")
        for key in ("medical_review", "publication_review"):
            signoff = claim.get(key) or {}
            if signoff.get("status") not in KNOWN_SIGNOFF:
                errors.append(f"{prefix} {key}.status 非法")
            if signoff.get("status") == "approved" and not str(signoff.get("reviewer") or "").strip():
                errors.append(f"{prefix} {key} 标为已签，但没有具名签字人")

    actual = {
        "claims_total": len(claims),
        "editorial_rejected": sum(1 for c in claims if c.get("editorial_status") == "rejected"),
        "editorial_pending": sum(1 for c in claims if c.get("editorial_status") == "pending"),
        "machine_unsupported": sum(1 for c in claims if c.get("machine_bucket") == "unsupported"),
        "machine_insufficient": sum(1 for c in claims if c.get("machine_bucket") == "insufficient"),
        "machine_supported_surface": sum(1 for c in claims if c.get("machine_bucket") == "supported_surface"),
    }
    expected = profile.get("baseline_counts") or {}
    for key, value in actual.items():
        if expected.get(key) != value:
            errors.append(f"baseline_counts.{key} 应为 {value}，配置写 {expected.get(key)}")
    if expected.get("machine_bound") != len(claims) - expected.get("citation_missing", -1):
        errors.append("machine_bound 与 citation_missing 不自洽")

    candidates = profile.get("official_candidates") or []
    if not isinstance(candidates, list) or not candidates:
        errors.append("缺少官网候选")
    candidate_ids = [c.get("candidate_id") for c in candidates]
    if len(set(candidate_ids)) != len(candidate_ids):
        errors.append("官网候选 candidate_id 重复")
    for candidate in candidates:
        if candidate.get("public_citation_allowed") is True:
            errors.append(f"官网候选 {candidate.get('candidate_id')} 在待审基线下不能标记为可公开引用")
        if not candidate.get("source_url"):
            errors.append(f"官网候选 {candidate.get('candidate_id')} 缺少原始链接")
    if not any(str(c.get("candidate_id") or "").startswith("who-") for c in candidates):
        errors.append("WHO 候选未按实际 ID 单列")
    if not any(str(c.get("candidate_id") or "").startswith("nhc-") for c in candidates):
        errors.append("NHC 候选未按实际 ID 单列")
    return errors


def _claim_findings(claim: Dict[str, Any]) -> List[Dict[str, Any]]:
    findings = [_machine_finding(claim, code) for code in claim.get("machine_codes") or []]
    findings.extend(review_claim(claim))
    deduped: Dict[str, Dict[str, Any]] = {}
    for item in findings:
        deduped.setdefault(str(item.get("code") or ""), item)
    return [deduped[key] for key in sorted(deduped)]


def build_review_packet(profile: Optional[Dict[str, Any]] = None,
                        article_text: str = "") -> Dict[str, Any]:
    data = profile or load_profile()
    errors = validate_profile(data)
    if errors:
        raise ValueError("复核基线校验失败：" + "；".join(errors))

    claims = data.get("claims") or []
    rows = []
    for claim in claims:
        findings = _claim_findings(claim)
        rows.append({
            "index": claim.get("index"),
            "claim_id": claim.get("claim_id"),
            "section": claim.get("section"),
            "original_text": claim.get("original_text"),
            "editorial_status": claim.get("editorial_status"),
            "machine_bucket": claim.get("machine_bucket"),
            "disposition": claim.get("disposition"),
            "proposed_text": claim.get("proposed_text"),
            "source": claim.get("source") or {},
            "population": claim.get("population"),
            "usage": claim.get("usage") or {},
            "medical_review": claim.get("medical_review") or {},
            "publication_review": claim.get("publication_review") or {},
            "review_note": claim.get("review_note"),
            "findings": findings,
            "finding_codes": [item["code"] for item in findings],
        })

    text_findings = review_article_text(article_text) if str(article_text or "").strip() else []
    approved_usage = sum(
        1 for claim in claims
        if "public_citation" in ((claim.get("usage") or {}).get("allowed_usages") or []))
    medical_signed = sum(
        1 for claim in claims
        if (claim.get("medical_review") or {}).get("status") == "approved")
    publication_signed = sum(
        1 for claim in claims
        if (claim.get("publication_review") or {}).get("status") == "approved")
    unresolved = sum(
        1 for claim in claims
        if claim.get("editorial_status") == "rejected"
        and claim.get("disposition") not in ("rewrite", "delete_from_article", "delete_chart"))

    blockers: List[str] = []
    if approved_usage < len(claims):
        blockers.append("CLAIM_USAGE_NOT_APPROVED")
    if medical_signed < len(claims):
        blockers.append("MEDICAL_REVIEW_PENDING")
    if publication_signed < len(claims):
        blockers.append("PUBLICATION_REVIEW_PENDING")
    if unresolved:
        blockers.append("EDITORIAL_REJECTIONS_UNRESOLVED")
    if data.get("review_status") != "approved":
        blockers.append("PROFILE_NOT_APPROVED")

    priorities = [row for row in rows if row["index"] in set(data.get("priority_claim_indices") or [])]
    return {
        "schema": SCHEMA,
        "profile": data.get("profile"),
        "profile_version": data.get("version"),
        "article": data.get("article") or {},
        "baseline_counts": data.get("baseline_counts") or {},
        "summary": {
            "claims_total": len(rows),
            "editorial_rejected": sum(1 for r in rows if r["editorial_status"] == "rejected"),
            "editorial_pending": sum(1 for r in rows if r["editorial_status"] == "pending"),
            "machine_unsupported": sum(1 for r in rows if r["machine_bucket"] == "unsupported"),
            "machine_insufficient": sum(1 for r in rows if r["machine_bucket"] == "insufficient"),
            "machine_supported_surface": sum(1 for r in rows if r["machine_bucket"] == "supported_surface"),
            "claims_with_findings": sum(1 for r in rows if r["findings"]),
            "priority_claims": len(priorities),
            "priority_claims_with_findings": sum(1 for r in priorities if r["findings"]),
            "usage_approved": approved_usage,
            "medical_signed": medical_signed,
            "publication_signed": publication_signed,
            "editorial_rejections_unresolved": unresolved,
        },
        "claims": rows,
        "priority_claims": [{
            "index": row["index"],
            "claim_id": row["claim_id"],
            "finding_codes": row["finding_codes"],
        } for row in priorities],
        "text_findings": text_findings,
        "official_candidates": data.get("official_candidates") or [],
        "pending_evidence_actions": data.get("pending_evidence_actions") or [],
        "article_scope_revision": data.get("article_scope_revision") or {},
        "signoff": {
            "medical_review": data.get("signoff_policy", {}).get("medical_review", "pending"),
            "publication_review": data.get("signoff_policy", {}).get("publication_review", "pending"),
            "automatic_signing": False,
            "medical_signed_claims": medical_signed,
            "publication_signed_claims": publication_signed,
            "note": "医学审核与发布审批必须由具名人员分别留痕；程序不代签。",
        },
        "ready_to_freeze": False,
        "freeze_blockers": blockers,
        "capability_boundary": (
            "逐条复核是确定性结构检查，不是医学审核或可发布结论；"
            "签字与用途批准只能由具名人员在既有审批链中完成。"
        ),
    }


def freeze_guard(packet: Dict[str, Any]) -> Dict[str, Any]:
    """冻结新证据包前的只读门禁；当前基线固定拒绝。"""
    blockers = list(packet.get("freeze_blockers") or [])
    return {
        "allowed": False if blockers else bool(packet.get("ready_to_freeze")),
        "blockers": blockers or ["PROFILE_NOT_APPROVED"],
        "note": "未获用途批准且签字未完成前不得冻结新包或重生成候选。",
        "automatic_signing": False,
    }
