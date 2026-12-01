# -*- coding: utf-8 -*-
"""健康服务顾问（consult）适配器：用途允许的知识检索 + 有出处的解释材料。

复用落点（全部是现有真实函数，本文件不含检索/过滤/排序/评级算法）
--------------------------------------------------------------
- ``services.retrieval_service.retrieve_knowledge``   多库混合检索（含 KnowledgeRouter 路由）
- ``services.knowledge_policy.filter_hits``           用途 + 撤回 + 审核状态门禁（出口统一过闸）
- ``services.knowledge_policy.resolve_record``        单条来源分级与允许用途（由 evidence_card 调用）
- ``services.retrieval_contract.decide_status/status_message/is_degraded``
                                                      区分"没有相关知识"与"检索失败"

契约差异（不改 contracts.py，只在这里说明）
--------------------------------------------
docs/264 §16.2 要求 result 含 ``answer``。本适配器不发起模型调用（``usage.tokens=0``），
所以 ``answer`` 只能是**逐条原文摘录 + 出处**的拼接（``answer_mode="grounded_extract"``），
不写任何模型生成的判断句；自然语言解释应由后续模型步骤基于 ``evidence_refs`` 生成。
``subject_snapshot_read`` 由 Java 侧提供（docs/265 I03：共享内部 token 下无法做
工具级 actor 授权），本适配器只接收服务端注入的 ``snapshot`` 并如实标注来源，
不自行读取档案、不修改档案。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.retrieval.adapters import (
    as_int, card_gaps, dropped_sources, envelope, evidence_card,
    merge_gate_reports, require_text,
)

ROLE_ID = "consult"
DEFAULT_USAGE = "assist_explanation"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """把用户问题与用途转成检索参数，返回有出处的解释包。"""
    from services import retrieval_contract as rc
    from services.knowledge_policy import USAGES, filter_hits
    from services.retrieval_service import retrieve_knowledge

    ctx = ctx or {}
    question = require_text(inputs, "question")
    usage = str(inputs.get("usage") or DEFAULT_USAGE)
    if usage not in USAGES:
        raise ValueError(f"未知用途：{usage}（允许：{sorted(USAGES)}）")
    population = str(inputs.get("population") or inputs.get("persona") or "").strip()
    top_k = max(1, as_int(inputs.get("top_k"), 5))
    doc_level = str(inputs.get("doc_level") or "").strip()
    snapshot = inputs.get("snapshot")

    diagnostics: Dict[str, Any] = {}
    hits = retrieve_knowledge(
        question, persona=population, top_k=top_k, doc_level=doc_level,
        usage=usage, diagnostics=diagnostics,
    )
    kept, gate_report = filter_hits(hits, usage=usage)
    # 路由层出口已经过滤过一次，被拦条目记在 diagnostics 里；两处合并才是全量
    governance = merge_gate_reports(diagnostics.get("router_governance"), gate_report)
    cards = [evidence_card(hit, index=i, usage=usage) for i, hit in enumerate(kept)]

    status = str(diagnostics.get("status") or "")
    if not status:
        status = rc.decide_status(raw_hits=len(hits or []), kept_hits=len(cards))
    degraded = bool(diagnostics.get("degraded", rc.is_degraded(status)))

    answer = _compose_answer(cards)
    limitations = _limitations(cards, governance, status, degraded, snapshot, diagnostics)
    clarifications = _clarification_questions(cards, population, snapshot, status)

    output = {
        "answer": answer,
        "answer_mode": "grounded_extract",
        "answer_generated_by_model": False,
        "scope": {
            "usage": usage,
            "agent": "consult",
            "subject_id": ctx.get("subject_id"),
            "task_id": ctx.get("task_id"),
            "knowledge_only": True,
            "write_actions": False,
            "snapshot_source": "server_injected" if isinstance(snapshot, dict) else "absent",
        },
        "applicable_population": _applicable_population(cards, population),
        "limitations": limitations,
        "execution_notice": {
            "status": status,
            "message": rc.status_message(status),
            "degraded": degraded,
        },
        "clarification_questions": clarifications,
        "evidence_refs": [_evidence_ref(card) for card in cards],
        "evidence_cards": cards,
        "retrieval_report": {
            "route": diagnostics.get("route"),
            "collections": diagnostics.get("collections") or {},
            "collection_errors": diagnostics.get("collection_errors") or [],
            "gate": {k: governance.get(k) for k in
                     ("usage", "input", "kept", "dropped", "by_reason", "by_tier")},
            "raw_hits": diagnostics.get("raw_hits", len(hits or [])),
            "kept_hits": len(cards),
        },
        "excluded_sources": dropped_sources(governance),
        "gaps": card_gaps(cards),
        "safety": {
            "diagnosis": False,
            "medication_change": False,
            "individual_plan_write": False,
            "non_diagnostic_notice": True,
        },
        "handoff_request": inputs.get("handoff_request"),
    }
    notes = [
        "consult 只做用途允许的知识检索与出处搬运，无模型调用、无档案写入",
        "answer 为原文摘录拼接（grounded_extract），自然语言解释由后续模型步骤生成",
    ]
    if degraded:
        notes.append(f"检索降级：{rc.status_message(status)}")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _compose_answer(cards: List[Dict[str, Any]]) -> str:
    """只拼接原文摘录与出处，不生成任何推断句。"""
    if not cards:
        return ""
    lines = ["以下为当前可用的知识原文摘录（按检索顺序）："]
    for index, card in enumerate(cards, start=1):
        source = card.get("source_ref") or "来源未标注"
        locator = card.get("locator") or "定位缺失"
        lines.append(
            f"{index}. {card.get('excerpt') or ''}"
            f"（来源：{source}；定位：{locator}；来源等级：{card.get('tier') or '未知'}）"
        )
    return "\n".join(lines)


def _limitations(cards: List[Dict[str, Any]], gate_report: Dict[str, Any],
                 status: str, degraded: bool, snapshot: Any,
                 diagnostics: Dict[str, Any]) -> List[str]:
    """如实列出这次回答的能力边界，不用空泛免责声明替代。"""
    items: List[str] = []
    if not cards:
        items.append("本次没有通过用途与状态门禁的知识条目，无法给出有出处的解释")
    if degraded:
        items.append(f"检索链路降级（{status}）：结果可能不完整")
    dropped = int(gate_report.get("dropped") or 0)
    if dropped:
        items.append(f"有 {dropped} 条命中因用途/状态/撤回门禁被拦截，未作为依据")
    truncated = sum(1 for card in cards if card.get("excerpt_truncated"))
    if truncated:
        items.append(f"{truncated} 条摘录超过 {2000} 字被截断，引用前需回看原文")
    missing_locator = sum(1 for card in cards if "locator_missing" in (card.get("unverified") or []))
    if missing_locator:
        items.append(f"{missing_locator} 条知识缺少定位信息，不能作为可核对引用")
    if not isinstance(snapshot, dict):
        items.append("未收到服务端快照：涉及个人记录的问题无法回答，只能给一般知识")
    errors = diagnostics.get("collection_errors") or []
    if errors:
        items.append(f"{len(errors)} 个知识集合检索失败：{[e.get('collection') for e in errors]}")
    return items


def _clarification_questions(cards: List[Dict[str, Any]], population: str,
                             snapshot: Any, status: str) -> List[str]:
    """只问影响结论的缺口，且问题是规则生成的（不是模型输出）。"""
    questions: List[str] = []
    if not cards and status not in ("unavailable", "failed"):
        questions.append("能否补充更具体的关键词（食物名称、人群或场景）？")
    if not population:
        questions.append("这个问题针对哪个人群（如孕妇、老年人、糖尿病）？")
    if not isinstance(snapshot, dict):
        questions.append("如果是问自己的记录情况，需要先在应用内授权读取该记录。")
    return questions[:2]


def _applicable_population(cards: List[Dict[str, Any]], population: str) -> Dict[str, Any]:
    crowds = sorted({card["applies_to"] for card in cards if card.get("applies_to")})
    return {
        "requested": population or "",
        "from_knowledge": crowds,
        "unrestricted": not population and not crowds,
    }


def _evidence_ref(card: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "card_id": card.get("card_id"),
        "source_ref": card.get("source_ref"),
        "locator": card.get("locator"),
        "tier": card.get("tier"),
        "approved_usages": card.get("approved_usages"),
    }
