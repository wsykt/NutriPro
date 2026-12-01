# -*- coding: utf-8 -*-
"""写作 Agent 适配器：母稿生成。

唯一复用落点：``pipeline_v32.run_pipeline``（现有母稿生成的完整入口）。
本文件不重写规划、扩写、修复、编号、引用自检中的任何一步。

固定证据模式
------------
输入带 ``evidence_pack_ref``（研究段持久化的引用）或内联 ``evidence_pack`` 时，
适配器先校验版本，再把证据包传给 ``run_pipeline(evidence_pack=...)``。
写作段不再自行检索，修订（``correction_feedback``）也复用同一版本；
研究段声明的证据版本与包不一致时直接报 ``fixed_evidence_version_changed``。
不带证据包时行为与旧路径一致。
"""

from __future__ import annotations

from typing import Any, Dict

from agent.team.roles.content.adapters import envelope
from agent.team.roles.content.adapters.fixed_evidence import (
    CAPABILITY_BOUNDARY, FixedEvidenceError, resolve_pack,
)

ROLE_ID = "writing"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """转参数 → 校验/注入固定证据 → 调 ``run_pipeline`` → 转输出结构。

    外部模型：由 ``run_pipeline`` 负责；测试只桩模型函数与外部检索，
    其余闸门、校验、绑定全部真跑。
    """
    import pipeline_v32 as pipeline

    topic = str(inputs.get("topic") or "").strip()
    group = str(inputs.get("group") or "").strip()
    if not topic or not group:
        raise ValueError("writing 需要 topic 与 group")
    persona = str(inputs.get("persona") or group)

    # 写作段门禁：固定证据包换 persona、题目指向他人人群，都在这里停住。
    # run_pipeline 内部还会再查一次 —— 两道都留，因为适配器可以被单独调用。
    from services.article_audience_scope import check_before_writing
    check_before_writing(group, topic, persona=persona, stage="content_writing")

    pack = _resolve_evidence(inputs, topic, group)
    pipeline_kwargs: Dict[str, Any] = {}
    if pack is not None:
        pipeline_kwargs["evidence_pack"] = pack

    result = pipeline.run_pipeline(
        group,
        persona,
        topic,
        list(inputs.get("keywords") or []),
        correction_feedback=str(inputs.get("correction_feedback") or ""),
        food_dataset=inputs.get("food_dataset") or None,
        planning=bool(inputs.get("planning", True)),
        **pipeline_kwargs,
    )

    tracker = result.get("tracker") or {}
    evidence = result.get("evidence") or {}
    binding = result.get("claim_binding") or {}
    validation = result.get("validation") or {}
    slots = result.get("citation_slots") or []
    fixed = result.get("fixed_evidence") or {"applied": False}
    if pack is not None:
        if not fixed.get("applied"):
            raise FixedEvidenceError(
                "fixed_evidence_not_applied", "已提供证据包，但写作结果未标记固定证据模式")
        if fixed.get("evidence_version") != pack["evidence_version"]:
            raise FixedEvidenceError(
                "fixed_evidence_version_changed", "写作结果使用的证据版本与输入证据包不一致")

    output = {
        "topic": topic,
        "group": group,
        "persona": persona,
        "article": result.get("article") or "",
        "checkpoint_id": result.get("checkpoint_id"),
        "generation_strategy": result.get("generation_strategy"),
        "validation_summary": {
            "pass": bool(validation.get("pass")),
            "errors": list(validation.get("errors") or []),
            "warnings": list(validation.get("warnings") or []),
            "claim_binding_summary": validation.get("claim_binding_summary"),
        },
        "citation_slots": slots,
        "evidence_records": {
            "kb_cards": evidence.get("kb_cards") or [],
            "web_materials": evidence.get("web_materials") or [],
        },
        "evidence_counts": {
            "kb_cards": len(evidence.get("kb_cards") or []),
            "web_materials": len(evidence.get("web_materials") or []),
            "citation_slots": len(slots),
        },
        "claim_ledger": result.get("claim_ledger") or {},
        "sentence_gate": result.get("sentence_gate") or {},
        "claim_binding_summary": {
            "counts": binding.get("counts"),
            "coverage": binding.get("coverage"),
            "hard_fail": binding.get("hard_fail"),
            "requires_review": binding.get("requires_review"),
        },
        "evidence_alignment": _align_with_research(
            inputs.get("research"), slots, pack, fixed),
        "fixed_evidence": fixed,
        "evidence_version": pack["evidence_version"] if pack is not None else None,
        "evidence_status": _evidence_status(pack, fixed),
        "evidence_gaps": list((pack or {}).get("gaps") or []),
        "capability_boundary": CAPABILITY_BOUNDARY,
    }
    return envelope(ROLE_ID, output,
                    tokens=int(tracker.get("total") or 0),
                    calls=int(tracker.get("local_calls") or 0)
                    + int(tracker.get("cloud_calls") or 0))


def _resolve_evidence(inputs: Dict[str, Any], topic: str, group: str):
    reference = inputs.get("evidence_pack_ref") or inputs.get("evidence_pack")
    if not reference:
        return None
    pack = resolve_pack(reference, expected_topic=topic, expected_group=group)
    declared = None
    research = inputs.get("research")
    if isinstance(research, dict):
        declared = research.get("evidence_version")
    declared = declared or inputs.get("expected_evidence_version")
    if declared and declared != pack["evidence_version"]:
        # 修订或续写不允许静默换证据。
        raise FixedEvidenceError(
            "fixed_evidence_version_changed",
            f"请求的证据版本 {declared} 与证据包 {pack['evidence_version']} 不一致；"
            "修订必须复用同一固定版本")
    return pack


def _evidence_status(pack, fixed) -> str:
    if pack is None:
        return "legacy_retrieval"
    if fixed.get("status") in {"partial", "insufficient"}:
        return "needs_more"
    return "complete"


def _align_with_research(research: Any, writer_slots: list,
                         pack: Any, fixed: Dict[str, Any]) -> Dict[str, Any]:
    """研究↔写作的证据版本对照；不参与写作决策，也不修改任一方的证据。"""
    research_slots = (research or {}).get("citation_slots") \
        if isinstance(research, dict) else []
    research_slots = research_slots or []
    if pack is not None:
        research_version = (research or {}).get("evidence_version") \
            if isinstance(research, dict) else None
        return {
            "mode": "fixed_evidence",
            "research_supplied": bool(isinstance(research, dict)),
            "pack_id": pack["pack_id"],
            "evidence_version": pack["evidence_version"],
            "chart_digest": pack["chart_digest"],
            "research_citation_slots": len(research_slots),
            "writer_citation_slots": len(writer_slots),
            "slot_count_match": len(research_slots) == len(writer_slots),
            "evidence_version_match": research_version in (None, pack["evidence_version"]),
            "evidence_ids": fixed.get("evidence_ids") or [],
            "note": "研究与写作共用同一固定证据包；写作段未重新检索",
        }
    return {
        "mode": "legacy_retrieval",
        "research_supplied": bool(isinstance(research, dict)),
        "research_citation_slots": len(research_slots),
        "writer_citation_slots": len(writer_slots),
        "slot_count_match": len(research_slots) == len(writer_slots),
        "note": "旧路径：写作段调用 run_pipeline 时自行检索，研究与写作证据不共享",
    }
