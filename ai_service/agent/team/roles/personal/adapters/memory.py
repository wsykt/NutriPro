# -*- coding: utf-8 -*-
"""事实与记忆管家适配器（memory）。

复用落点（全部真实存在，本文件不含抽取规则、检索打分、冲突判定逻辑）：
- ``memory.store.MemoryStore.list``            列记忆（含状态、有效期过滤）
- ``memory.store.MemoryStore.active_for``      热层有效记忆
- ``memory.store.MemoryStore.stats``           记忆规模统计
- ``memory.retrieval.select_blocks``           按问句选主题块
- ``memory.extractor.extract``                 文本 → 记忆候选
- ``memory.extractor.detect_revocations``      文本里的撤回表述
- ``guardrails.hard_constraints.load_hard_constraints`` 现行硬约束（只读）

只读边界：本适配器**不调用** ``add / update / retire / expire / delete /
apply_revocations / extract_and_store``。记忆写入仍走既有链路（用户确认后的
独立入口），这里只产出待审候选，标 ``applied=false``。

本适配器不发起模型调用。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, result_block, subject_id,
)

ROLE_ID = "memory"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from guardrails.hard_constraints import load_hard_constraints
    from memory.extractor import detect_revocations, extract
    from memory.retrieval import select_blocks
    from memory.store import MemoryStore

    uid = subject_id(inputs, ctx)
    kind = str(inputs.get("kind") or "").strip() or None
    limit = max(1, min(int(inputs.get("limit") or 20), 100))
    question = str(inputs.get("question") or "").strip()
    text = str(inputs.get("text") or "").strip()

    store = MemoryStore()
    items = store.list(uid, kind=kind, limit=limit)
    active = store.active_for(uid, limit=min(limit, 6))
    stats = store.stats(uid)
    blocks = select_blocks(question, store.blocks_for(uid), top_k=2) if question else []

    try:
        constraints: Any = load_hard_constraints(uid, None, strict=False)
    except Exception as exc:  # noqa: BLE001 - 读不到约束要如实标注，不能假设没有
        constraints = {"unavailable": True, "error": str(exc)}

    proposals: List[Dict[str, Any]] = []
    revocations: List[str] = []
    negated = False
    if text:
        proposals = [
            {**item, "status": "proposal", "applied": False,
             "requires_user_confirm": True}
            for item in extract(text)
        ]
        revocations, negated = detect_revocations(text)

    output = {
        **result_block(
            status="complete",
            evidence_refs=[{"ref": f"memory:{row.get('id')}", "kind": "memory",
                            "text": str(row.get("content") or "")} for row in items],
            issues=[],
            proposed_actions=[{
                "action": "memory_candidate",
                "kind": "memory_change_proposal",
                "items": proposals,
                "revocations": revocations,
                "requires_user_confirm": True,
                "applied": False,
            }] if proposals or revocations else [],
            publication_allowed=False,
        ),
        "question": question,
        "memories": [
            {"id": row.get("id"), "kind": row.get("kind"),
             "content": row.get("content"), "status": row.get("status"),
             "expires_at": row.get("expires_at")}
            for row in items
        ],
        "active_memories": [row.get("id") for row in active],
        "memory_blocks": [
            {"block_id": block.get("block_id"), "topic": block.get("topic"),
             "summary": block.get("summary")}
            for block in blocks
        ],
        "stats": stats,
        "hard_constraints": constraints,
        "candidates": [
            {**item, "status": "proposal", "applied": False,
             "requires_user_confirm": True}
            for item in proposals
        ],
        "revocations": revocations,
        "negated": bool(negated),
        "write_performed": False,
        "used_purpose": str(inputs.get("usage") or "memory_management"),
    }
    notes = ["memory 只读：未调用 add/update/retire/expire/delete/apply_revocations"]
    if revocations:
        notes.append("检出撤回表述，已列为待确认动作，未落库")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)
