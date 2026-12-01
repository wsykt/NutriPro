# -*- coding: utf-8 -*-
"""单篇文章审核：逐论断视图、版本绑定与自动失效。

职责边界
--------
1. 只读现有 writing/verification 产物，不重新生成正文，也不调用模型；
   逐论断重新执行 ``bind_article_claims`` 是为了拿到本轮审核所需的定位与
   缺失码（确定性、0 模型调用），判定本身仍以该函数结果为准。
2. 批准绑定四类信息：正文 hash、证据版本、证据 digest（记录/图表）、
   来源快照。读取时用**当前**身份快照与批准绑定比对，任一不一致即失效。
3. 失效只给原因码和差异项，不替审核人重新批准；专业审核层没有真实具名
   记录时始终保持 ``pending``。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Mapping, Optional

from agent.team.roles.content.adapters.fixed_evidence import (
    FixedEvidenceError,
    record_digest,
    resolve_pack,
)
from agent.team.roles.content.chain import _records_for_binding

REVIEW_PACKET_SCHEMA = "article_review_packet_v1"
CAPABILITY_BOUNDARY = (
    "逐论断支持核查是确定性词面/数值对齐，不是语义蕴含或医学审核；"
    "采用决定由管理端具名账号记录，不替代专业审核人签字。"
)

# 失效原因码
CONTENT_CHANGED = "CONTENT_CHANGED"
EVIDENCE_VERSION_CHANGED = "EVIDENCE_VERSION_CHANGED"
EVIDENCE_DIGEST_CHANGED = "EVIDENCE_DIGEST_CHANGED"
SOURCE_REVOKED_OR_DOWNGRADED = "SOURCE_REVOKED_OR_DOWNGRADED"
EVIDENCE_VISIBILITY_UNAVAILABLE = "EVIDENCE_VISIBILITY_UNAVAILABLE"
EVIDENCE_PACK_UNAVAILABLE = "EVIDENCE_PACK_UNAVAILABLE"
CLAIM_SET_CHANGED = "CLAIM_SET_CHANGED"
CLAIM_FINGERPRINT_CHANGED = "CLAIM_FINGERPRINT_CHANGED"
APPROVAL_NOT_VERSION_BOUND = "APPROVAL_NOT_VERSION_BOUND"
CONTENT_IDENTITY_UNAVAILABLE = "CONTENT_IDENTITY_UNAVAILABLE"

SUPPORTED_DECISIONS = ("adopt", "reject")
ACTIVE = "active"
INVALIDATED = "invalidated"
SUPERSEDED = "superseded"
NONE = "none"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def digest(value: Any) -> str:
    return sha256_text(canonical_json(value))


def claim_fingerprint(claim: Mapping[str, Any]) -> str:
    return digest({
        "claim_id": claim.get("claim_id"),
        "text": claim.get("text"),
        "paragraph_id": claim.get("paragraph_id"),
        "article_start": claim.get("article_start"),
        "article_end": claim.get("article_end"),
    })


# ---------------------------------------------------------------- 读取步骤产物

def _latest_step(steps: Iterable[Mapping[str, Any]], step_id: str
                 ) -> Optional[Mapping[str, Any]]:
    rows = [row for row in steps if str(row.get("step_id") or "") == step_id]
    if not rows:
        return None
    return max(rows, key=lambda row: int(row.get("revision") or 0))


def _loads(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _plan_refs(run: Mapping[str, Any]) -> List[str]:
    plan = _loads(run.get("plan_json")) or {}
    if not isinstance(plan, dict):
        return []
    return sorted({str(item) for item in (plan.get("evidence_refs") or [])
                   if str(item).strip()})


def _verification_pack(verification_row: Optional[Mapping[str, Any]],
                       verification_output: Mapping[str, Any]) -> Dict[str, Any]:
    """按核查步骤保存的证据包引用重新解析当前证据。

    返回 ``{available, pack_id, evidence_version, chart_digest,
    records_sha256, records_count, error_code, error_message}``。
    旧路径没有证据包时 ``available=False`` 且不带错误码。
    """

    payload = _loads(verification_row.get("payload_json") if verification_row else None)
    inputs: Dict[str, Any] = {}
    if isinstance(payload, dict):
        inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else payload
    reference = (inputs or {}).get("evidence_pack_ref") \
        or (inputs or {}).get("evidence_pack")
    if not reference:
        return {"available": False}

    expected = (verification_output or {}).get("evidence_version") \
        or (inputs or {}).get("expected_evidence_version")
    try:
        pack = resolve_pack(reference, expected_version=expected or None)
    except FixedEvidenceError as exc:
        return {
            "available": False,
            "error_code": EVIDENCE_PACK_UNAVAILABLE,
            "error_detail": getattr(exc, "code", "") or str(exc),
            "error_message": str(exc),
        }

    records = []
    for item in pack.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("record"), dict):
            records.append(item["record"])
    return {
        "available": True,
        "pack_id": pack.get("pack_id"),
        "evidence_version": pack.get("evidence_version"),
        "chart_digest": pack.get("chart_digest"),
        "records_count": len(records),
        "records_sha256": record_digest(sorted(records, key=record_digest)),
    }


def content_identity(run: Mapping[str, Any], steps: Iterable[Mapping[str, Any]]
                     ) -> Dict[str, Any]:
    """当前正文/证据的身份快照；所有批准都以它为准。"""

    step_rows = list(steps)
    writing_row = _latest_step(step_rows, "writing")
    verification_row = _latest_step(step_rows, "verification")
    writing = _loads(writing_row.get("output_json") if writing_row else None) or {}
    verification = _loads(verification_row.get("output_json")
                          if verification_row else None) or {}

    article = writing.get("article") if isinstance(writing.get("article"), str) else ""
    if not article.strip():
        return {
            "available": False,
            "error_code": "WRITING_OUTPUT_MISSING",
            "error_message": "没有可审核的正文产物",
            "claims": [],
            "source_refs": _plan_refs(run),
        }

    records = _records_for_binding(writing) if isinstance(writing, dict) else []
    ledger = writing.get("claim_ledger") if isinstance(writing, dict) else None

    binding: Optional[Dict[str, Any]] = None
    binding_error = ""
    if records:
        try:
            from services.article_claim_binding import bind_article_claims
            binding = bind_article_claims(article, records, ledger)
        except Exception as exc:  # 绑定失败要如实暴露，不吞成“无问题”
            binding_error = str(exc)

    verification_identity = verification.get("evidence_identity")
    if not isinstance(verification_identity, dict):
        verification_identity = {}
    pack = _verification_pack(verification_row, verification)
    writing_alignment = writing.get("evidence_alignment")
    if not isinstance(writing_alignment, dict):
        writing_alignment = {}

    records_sha256 = str(verification_identity.get("records_sha256") or "")
    if not records_sha256 and records:
        records_sha256 = record_digest(sorted(records, key=record_digest))
    chart_digest = str(verification_identity.get("chart_digest")
                       or writing_alignment.get("chart_digest") or "")
    evidence_version = str(verification.get("evidence_version")
                           or writing.get("evidence_version")
                           or pack.get("evidence_version") or "")
    pack_id = str(verification_identity.get("pack_id")
                  or writing_alignment.get("pack_id")
                  or pack.get("pack_id") or "")

    claims = []
    if binding is not None:
        claims = list(binding.get("claims") or [])
    else:
        claims = list(verification.get("claim_reviews") or [])
    fingerprints = {}
    for claim in claims:
        claim_id = str(claim.get("claim_id") or "")
        if claim_id:
            fingerprints[claim_id] = claim_fingerprint(claim)

    source_refs = _plan_refs(run)
    claim_source_refs = set()
    for claim in claims:
        for item in claim.get("bindings") or []:
            if not isinstance(item, dict):
                continue
            for key in ("source_file", "locator", "pmid", "doi"):
                value = str(item.get(key) or "").strip()
                if value:
                    claim_source_refs.add(f"{key}:{value}")

    evidence_digest = digest({
        "evidence_version": evidence_version,
        "pack_id": pack_id,
        "records_sha256": records_sha256,
        "chart_digest": chart_digest,
    })
    identity = {
        "available": True,
        "article": article,
        "article_sha256": sha256_text(article),
        "article_chars": len(article),
        "content_version": f"r{int(writing_row.get('revision') or 0)}:"
                           f"{writing_row.get('task_id') or ''}",
        "verification_article_sha256": str(
            verification.get("article_sha256") or ""),
        "content_drift": bool(
            verification.get("article_sha256")
            and verification.get("article_sha256") != sha256_text(article)),
        "evidence_version": evidence_version,
        "evidence_pack_id": pack_id,
        "records_sha256": records_sha256,
        "records_count": len(records),
        "chart_digest": chart_digest,
        "evidence_digest": evidence_digest,
        "source_refs": source_refs,
        "source_status_digest": digest({"source_refs": source_refs}),
        "claim_source_refs": sorted(claim_source_refs),
        "claim_fingerprints": fingerprints,
        "claims": claims,
        "binding": binding,
        "binding_error": binding_error,
        "pack": pack,
    }
    return identity


# ---------------------------------------------------------------- 逐论断视图

def _slim_binding(item: Mapping[str, Any]) -> Dict[str, Any]:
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


def _claim_locator(claim: Mapping[str, Any]) -> Dict[str, Any]:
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


def _findings_by_claim(identity: Mapping[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    binding = identity.get("binding")
    if not isinstance(binding, dict):
        return {}
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in binding.get("findings") or []:
        if not isinstance(item, dict):
            continue
        claim_id = str(item.get("claim_id") or "")
        if not claim_id:
            continue
        grouped.setdefault(claim_id, []).append({
            "code": item.get("code"),
            "severity": item.get("severity"),
            "reference": item.get("reference"),
            "reason": item.get("reason"),
            "paragraph_id": item.get("paragraph_id"),
            "article_start": item.get("article_start"),
            "article_end": item.get("article_end"),
        })
    return grouped


def _decision_for(claim: Mapping[str, Any], identity: Mapping[str, Any],
                  active_rows: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    claim_id = str(claim.get("claim_id") or "")
    row = active_rows.get(claim_id)
    if row is None:
        return {"status": "pending", "decision": None, "valid": False}
    current_fp = claim_fingerprint(claim)
    reasons = []
    if str(row.get("claim_fingerprint") or "") != current_fp:
        reasons.append(CLAIM_FINGERPRINT_CHANGED)
    if str(row.get("content_sha256") or "") != str(identity.get("article_sha256") or ""):
        reasons.append(CONTENT_CHANGED)
    if str(row.get("evidence_version") or "") != str(identity.get("evidence_version") or ""):
        reasons.append(EVIDENCE_VERSION_CHANGED)
    if reasons:
        return {
            "status": "stale",
            "decision": row.get("decision"),
            "valid": False,
            "reasons": reasons,
            "review_id": row.get("review_id"),
            "actor_id": row.get("actor_id"),
            "reason": row.get("reason"),
            "created_at": row.get("created_at"),
            "content_sha256": row.get("content_sha256"),
            "content_version": row.get("content_version"),
            "evidence_version": row.get("evidence_version"),
        }
    return {
        "status": "active",
        "decision": row.get("decision"),
        "valid": True,
        "reasons": [],
        "review_id": row.get("review_id"),
        "actor_id": row.get("actor_id"),
        "reason": row.get("reason"),
        "created_at": row.get("created_at"),
        "content_sha256": row.get("content_sha256"),
        "content_version": row.get("content_version"),
        "evidence_version": row.get("evidence_version"),
    }


def build_claim_packet(identity: Mapping[str, Any],
                       active_claim_reviews: Iterable[Mapping[str, Any]]
                       ) -> Dict[str, Any]:
    """把当前论断与有效的采用/驳回记录合成管理端审核视图。"""

    rows = {str(row.get("claim_id") or ""): row
            for row in active_claim_reviews if row}
    claims = identity.get("claims") or []
    findings = _findings_by_claim(identity)
    items = []
    counts = {"total": 0, "adopted": 0, "rejected": 0, "pending": 0, "stale": 0}
    for claim in claims:
        claim_id = str(claim.get("claim_id") or "")
        assessment = claim.get("support_assessment")
        if not isinstance(assessment, dict):
            assessment = {}
        decision = _decision_for(claim, identity, rows)
        codes = findings.get(claim_id, [])
        item = {
            "claim_id": claim_id,
            "text": claim.get("text") or "",
            "section": claim.get("section"),
            "paragraph_id": claim.get("paragraph_id"),
            "article_start": claim.get("article_start"),
            "article_end": claim.get("article_end"),
            "status": claim.get("status"),
            "sentence_support": {
                "status": assessment.get("status") or claim.get("sentence_support"),
                "alignment": assessment.get("alignment")
                             or claim.get("sentence_support_alignment"),
                "issues": sorted({str(item.get("code"))
                                  for item in assessment.get("issues") or []}),
                "is_semantic_review": False,
                "model_calls": 0,
            },
            "locator": _claim_locator(claim),
            "bindings": [_slim_binding(item) for item in claim.get("bindings") or []
                         if isinstance(item, dict)],
            "finding_codes": sorted({str(item.get("code")) for item in codes}),
            "hard_finding_codes": sorted({str(item.get("code")) for item in codes
                                          if str(item.get("severity")) == "hard_fail"}),
            "findings": codes,
            "decision": decision,
            "claim_fingerprint": claim_fingerprint(claim),
        }
        items.append(item)
        counts["total"] += 1
        if decision["status"] == "active" and decision.get("decision") == "adopt":
            counts["adopted"] += 1
        elif decision["status"] == "active" and decision.get("decision") == "reject":
            counts["rejected"] += 1
        elif decision["status"] == "stale":
            counts["stale"] += 1
        else:
            counts["pending"] += 1

    return {
        "schema": REVIEW_PACKET_SCHEMA,
        "identity": _public_identity(identity),
        "claims": items,
        "counts": counts,
        "all_claims_adopted": bool(
            counts["total"] > 0
            and counts["adopted"] == counts["total"]),
        "capability_boundary": CAPABILITY_BOUNDARY,
    }


def _public_identity(identity: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "available": bool(identity.get("available")),
        "article_sha256": identity.get("article_sha256"),
        "article_chars": identity.get("article_chars"),
        "content_version": identity.get("content_version"),
        "evidence_version": identity.get("evidence_version"),
        "evidence_pack_id": identity.get("evidence_pack_id"),
        "records_sha256": identity.get("records_sha256"),
        "records_count": identity.get("records_count"),
        "chart_digest": identity.get("chart_digest"),
        "evidence_digest": identity.get("evidence_digest"),
        "source_refs": list(identity.get("source_refs") or []),
        "source_status_digest": identity.get("source_status_digest"),
        "content_drift": bool(identity.get("content_drift")),
        "pack": identity.get("pack") or {"available": False},
        "error_code": identity.get("error_code"),
        "error_message": identity.get("error_message"),
        "binding_error": identity.get("binding_error") or "",
    }


# ---------------------------------------------------------------- 批准有效性

def _review_reasons(review: Mapping[str, Any]) -> List[str]:
    raw = str(review.get("invalidated_reason") or "")
    return [item for item in raw.split(",") if item]


def evaluate_approval(review: Optional[Mapping[str, Any]],
                      identity: Mapping[str, Any],
                      current_visible_refs: Optional[Iterable[str]],
                      visibility_error: str = "") -> Dict[str, Any]:
    """读取时判定旧批准是否仍然有效；不做任何写操作。"""

    if not review:
        return {"status": NONE, "reasons": [], "review": None}
    status = str(review.get("status") or "active")
    if status == SUPERSEDED:
        return {"status": SUPERSEDED, "reasons": [SUPERSEDED], "review": dict(review)}
    if status == INVALIDATED:
        reasons = _review_reasons(review) or [INVALIDATED]
        return {"status": INVALIDATED, "reasons": reasons, "review": dict(review)}

    reasons: List[str] = []
    if not identity.get("available"):
        reasons.append(CONTENT_IDENTITY_UNAVAILABLE)
    if identity.get("content_drift"):
        reasons.append(CONTENT_CHANGED)

    bound_content = str(review.get("content_sha256") or "")
    if not bound_content:
        reasons.append(APPROVAL_NOT_VERSION_BOUND)
    else:
        if bound_content != str(identity.get("article_sha256") or ""):
            reasons.append(CONTENT_CHANGED)
        if str(review.get("evidence_version") or "") != \
                str(identity.get("evidence_version") or ""):
            reasons.append(EVIDENCE_VERSION_CHANGED)
        if str(review.get("evidence_digest") or "") != \
                str(identity.get("evidence_digest") or ""):
            reasons.append(EVIDENCE_DIGEST_CHANGED)

    if visibility_error:
        reasons.append(EVIDENCE_VISIBILITY_UNAVAILABLE)
    elif current_visible_refs is not None:
        snapshot = _loads(review.get("claim_snapshot_json")) or {}
        approved_refs = set(snapshot.get("source_refs") or []) \
            if isinstance(snapshot, dict) else set()
        missing = sorted(approved_refs - set(str(item) for item in current_visible_refs))
        if missing:
            reasons.append(SOURCE_REVOKED_OR_DOWNGRADED)

    snapshot = _loads(review.get("claim_snapshot_json")) or {}
    approved_claims = snapshot.get("claims") if isinstance(snapshot, dict) else None
    if isinstance(approved_claims, dict):
        current_claims = identity.get("claim_fingerprints") or {}
        if set(approved_claims) != set(current_claims) or any(
                str(approved_claims[key]) != str(current_claims.get(key))
                for key in approved_claims):
            reasons.append(CLAIM_SET_CHANGED)

    reasons = sorted(set(reasons))
    return {
        "status": INVALIDATED if reasons else ACTIVE,
        "reasons": reasons,
        "review": dict(review),
    }


def publication_gate(*, program_allowed: bool, artifact_valid: bool,
                     hard_blockers: int, approval: Mapping[str, Any],
                     claim_packet: Mapping[str, Any],
                     professional_reviews: Iterable[Mapping[str, Any]] = (),
                     identity: Optional[Mapping[str, Any]] = None
                     ) -> Dict[str, Any]:
    """程序门禁 + 人工门禁；本轮没有专业审核记录时停在 pending。"""

    approval_status = str(approval.get("status") or NONE)
    approval_review = approval.get("review") if isinstance(
        approval.get("review"), dict) else {}
    approval_decision = str(approval_review.get("decision")
                            or approval.get("decision") or "")
    human_adoption_valid = bool(
        approval_status == ACTIVE and approval_decision == "approve")
    counts = claim_packet.get("counts") or {}
    all_claims_adopted = bool(claim_packet.get("all_claims_adopted"))

    professional_complete = False
    professional_reviewer = None
    for review in professional_reviews:
        if str(review.get("status") or "") != ACTIVE:
            continue
        reviewer = str(review.get("professional_reviewer") or "").strip()
        if not reviewer:
            continue
        if identity is not None:
            if str(review.get("content_sha256") or "") != \
                    str(identity.get("article_sha256") or ""):
                continue
            if str(review.get("evidence_digest") or "") != \
                    str(identity.get("evidence_digest") or ""):
                continue
        professional_complete = True
        professional_reviewer = reviewer
        break

    program_gate = bool(program_allowed and artifact_valid and int(hard_blockers) == 0)
    ready = bool(program_gate and human_adoption_valid
                 and all_claims_adopted and professional_complete)

    reasons: List[str] = []
    if not program_gate:
        reasons.append("PROGRAM_GATE_BLOCKED")
    if approval_status == INVALIDATED:
        reasons.extend(approval.get("reasons") or [])
    if approval_status == ACTIVE and approval_decision and approval_decision != "approve":
        reasons.append("COORDINATOR_REJECTED")
    if not human_adoption_valid and "COORDINATOR_REJECTED" not in reasons:
        reasons.append("NO_VALID_COORDINATOR_ADOPTION")
    if not all_claims_adopted:
        reasons.append("CLAIMS_NOT_ALL_ADOPTED")
    if not professional_complete:
        reasons.append("PROFESSIONAL_REVIEW_PENDING")

    if approval_status == INVALIDATED:
        status = "approval_invalidated"
    elif approval_status == ACTIVE and approval_decision in ("reject", "needs_changes"):
        status = "coordinator_rejected"
    elif not program_gate:
        # 程序门禁是硬阻断：协调方采用或专业审核都不能把它变成可发布
        status = "program_blocked"
    elif not human_adoption_valid:
        status = "pending_coordinator_adoption"
    elif not all_claims_adopted:
        status = "pending_claim_review"
    elif not professional_complete:
        status = "pending_professional_review"
    else:
        status = "ready"

    return {
        "program_allowed": bool(program_allowed),
        "artifact_valid": bool(artifact_valid),
        "hard_blockers": int(hard_blockers),
        "program_gate": program_gate,
        "human_adoption_valid": human_adoption_valid,
        "all_claims_adopted": all_claims_adopted,
        "claim_counts": dict(counts),
        "professional_review_complete": professional_complete,
        "professional_reviewer": professional_reviewer,
        "professional_review_status": "approved" if professional_complete else "pending",
        "ready_for_publish": ready,
        "published": False,
        "publication_status": status,
        "reasons": sorted(set(reasons)),
    }


def claim_snapshot(identity: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "claims": dict(identity.get("claim_fingerprints") or {}),
        "source_refs": list(identity.get("source_refs") or []),
    }
