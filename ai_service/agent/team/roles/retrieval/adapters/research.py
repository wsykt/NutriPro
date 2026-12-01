# -*- coding: utf-8 -*-
"""证据研究员（research）适配器：可追溯证据卡 + 冲突 + 缺口。

与内容生产组的 ``roles/content/adapters/research.py`` 的分工
-----------------------------------------------------------
内容组那份服务 W3 文章链：本地 KB → 联网文献 → 证据包 → 引用槽位 → 论断台账。
本文件服务 docs/264 §16.8 的「证据研究员」岗位：**按用途**取现有允许证据、
逐卡标注来源等级与可用用途、给出冲突与缺口，不改文章结论、不写引用槽位。
两者共用同一批真实模块，但入口、输入输出与产物不同；注册表只能按工作流二选一
（见 README「遗留问题」）。

复用落点（全部是现有真实函数）
------------------------------
- ``services.retrieval_service.retrieve_knowledge``       用途允许的知识检索
- ``services.knowledge_policy.filter_hits``               用途/状态/撤回门禁
- ``services.knowledge_policy.resolve_record``            单卡分级（由 evidence_card 调用）
- ``services.article_claim_binding.build_source_registry`` 来源登记表（只做结构搬运）
- ``services.dispute_detect.DisputeDetector.detect``      同题冲突识别（``use_llm=False`` 走本地规则）
- ``pipeline_v32.search_literature_online``               白名单文献检索（唯一联网边界）
- ``pipeline_v32.verify_pmids_in_article``                PMID 双重校验（第二层走 Europe-PMC）

外部边界
--------
联网只发生在 ``allow_literature=True`` 分支，且只调用上面两个白名单函数；
其余路径全部本地确定性执行，``usage.tokens`` 恒为 0。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.retrieval.adapters import (
    as_int, card_gaps, dropped_sources, envelope, evidence_card,
    merge_gate_reports, require_text,
)

ROLE_ID = "research"
DEFAULT_USAGE = "internal_reference"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """把问题/人群/用途转成检索参数，返回证据卡、冲突与缺口。"""
    from services import retrieval_contract as rc
    from services.article_claim_binding import build_source_registry
    from services.dispute_detect import DisputeDetector
    from services.knowledge_policy import USAGES, filter_hits
    from services.retrieval_service import retrieve_knowledge

    question = require_text(inputs, "question")
    usage = str(inputs.get("usage") or DEFAULT_USAGE)
    if usage not in USAGES:
        raise ValueError(f"未知用途：{usage}（允许：{sorted(USAGES)}）")
    population = str(inputs.get("population") or inputs.get("group") or "").strip()
    top_k = max(1, as_int(inputs.get("top_k"), 8))
    doc_level = str(inputs.get("doc_level") or "").strip()

    diagnostics: Dict[str, Any] = {}
    hits = retrieve_knowledge(
        question, persona=population, top_k=top_k, doc_level=doc_level,
        usage=usage, diagnostics=diagnostics,
    )
    kept, gate_report = filter_hits(hits, usage=usage)
    governance = merge_gate_reports(diagnostics.get("router_governance"), gate_report)
    cards = [evidence_card(hit, index=i, usage=usage) for i, hit in enumerate(kept)]

    conflicts = _detect_conflicts(DisputeDetector, cards, question)
    literature = _literature_read(inputs, question, candidates=cards)
    source_registry = {}
    records = inputs.get("records")
    if isinstance(records, list) and records:
        source_registry = build_source_registry(records)

    status = str(diagnostics.get("status") or "")
    if not status:
        status = rc.decide_status(raw_hits=len(hits or []), kept_hits=len(cards))
    degraded = bool(diagnostics.get("degraded", rc.is_degraded(status)))

    gaps = card_gaps(cards)
    if literature.get("enabled") and not literature.get("rows"):
        gaps.append({"kind": "literature_returned_nothing",
                     "ref": ",".join(literature.get("keywords") or [])})
    if degraded:
        gaps.append({"kind": "retrieval_degraded", "ref": status})

    output = {
        "question": question,
        "population": population,
        "usage": usage,
        "evidence_cards": cards,
        "claim_candidates": _claim_candidates(cards),
        "conflicts": conflicts,
        "gaps": gaps,
        "excluded_sources": dropped_sources(governance),
        "source_registry": source_registry,
        "literature": literature,
        "independence": {
            "status": "unknown",
            "note": "同一来源家族的多个片段不构成多份独立佐证，独立性未经核验时不合并计数",
        },
        "retrieval_report": {
            "route": diagnostics.get("route"),
            "collections": diagnostics.get("collections") or {},
            "collection_errors": diagnostics.get("collection_errors") or [],
            "gate": {k: governance.get(k) for k in
                     ("usage", "input", "kept", "dropped", "by_reason", "by_tier")},
            "raw_hits": diagnostics.get("raw_hits", len(hits or [])),
            "kept_hits": len(cards),
            "status": status,
            "degraded": degraded,
        },
        "counts": {
            "evidence_cards": len(cards),
            "cards_with_locator": sum(
                1 for card in cards if "locator_missing" not in card["unverified"]),
            "conflicts": len(conflicts.get("disputes") or []),
            "gaps": len(gaps),
            "literature_rows": len(literature.get("rows") or []),
        },
        "writes": False,
        "approvals": False,
    }
    notes = [
        "research 只做检索、证据卡字段搬运与冲突/缺口汇总，无模型调用",
        "来源批准与用途扩大不在本角色权限内（只输出待审材料）",
    ]
    if literature.get("enabled"):
        notes.append("本次调用了白名单文献检索（联网边界：pipeline_v32.search_literature_online）")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _detect_conflicts(detector_cls, cards: List[Dict[str, Any]],
                      question: str) -> Dict[str, Any]:
    """同题冲突识别：把证据卡映射成 detector 认的 {title, content} 形状。"""
    payload = [
        {"title": card.get("source_ref") or card.get("collection") or "",
         "content": card.get("excerpt") or "",
         "card_id": card.get("card_id")}
        for card in cards
    ]
    try:
        return detector_cls().detect(payload, topic=question, use_llm=False)
    except Exception as exc:  # noqa: BLE001 - 冲突识别失败要如实上报，不当作"无冲突"
        return {"disputes": [], "pairs_evaluated": 0, "method": "error",
                "error": f"{type(exc).__name__}: {exc}"}


def _claim_candidates(cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把卡上声明的 ``supports`` 摊平成待核论断（不新增、不改写）。"""
    claims: List[Dict[str, Any]] = []
    for card in cards:
        for claim in card.get("supports") or []:
            claims.append({
                "claim": claim,
                "card_id": card.get("card_id"),
                "tier": card.get("tier"),
                "approved_usages": card.get("approved_usages"),
                "locator": card.get("locator"),
            })
    return claims


def _literature_read(inputs: Dict[str, Any], question: str,
                     candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    """可选的联网文献检索；未显式允许时一律不联网。"""
    if not bool(inputs.get("allow_literature")):
        return {"enabled": False, "rows": [], "sources": [], "keywords": [],
                "note": "未显式允许联网检索，本次只使用本地知识库"}
    import pipeline_v32 as pipeline

    keywords = [str(item) for item in (inputs.get("keywords") or [question]) if str(item).strip()]
    max_results = max(1, as_int(inputs.get("max_results_per_keyword"), 3))
    exclude_ids = {str(card.get("record_id") or "") for card in candidates}
    rows: List[Dict[str, Any]] = []
    sources: List[str] = []
    reports: List[Dict[str, Any]] = []
    for keyword in keywords:
        diag: Dict[str, Any] = {}
        found, used_source = pipeline.search_literature_online(
            keyword, max_results=max_results, exclude_ids=exclude_ids, diagnostics=diag)
        reports.append({"keyword": keyword, "used_source": used_source,
                        "returned": len(found or []), "diagnostics": diag})
        rows.extend(found or [])
        if used_source and used_source not in sources:
            sources.append(used_source)

    article = str(inputs.get("article") or "")
    pmid_report: Dict[str, Any] = {"checked": False}
    if article:
        verified = {str(row.get("pmid")) for row in rows if row.get("pmid")}
        _cleaned, pmid_report = pipeline.verify_pmids_in_article(article, verified)
        pmid_report = {"checked": True, **pmid_report}
    return {"enabled": True, "rows": rows, "sources": sources, "keywords": keywords,
            "reports": reports, "pmid_check": pmid_report}
