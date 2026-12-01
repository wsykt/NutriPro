# -*- coding: utf-8 -*-
"""研究 Agent 适配器：检索 + 证据收集。

复用落点（全部是现有真实函数，本文件不含过滤/去重/排序/编号算法）：
- ``pipeline_v32.retrieve_from_kb``           本地知识检索
- ``pipeline_v32.gate3_kb_preprocess``        本地卡片预处理
- ``services.article_materials.filter_for_article`` 主题相关性过滤
- ``pipeline_v32.resolve_pubmed_keywords``    检索词解析
- ``pipeline_v32.search_literature_online``   白名单文献检索（唯一的外部 HTTP 边界）
- ``pipeline_v32.gate2_topic_filter``         文献主题过滤
- ``pipeline_v32.supplement_core_evidence``   核心证据补全
- ``services.article_materials.build_evidence_pack`` 证据包压缩
- ``pipeline_v32.build_citation_slots``       引用槽位
- ``pipeline_v32.build_claim_ledger``         论断台账
- ``agent.team.roles.content.adapters.fixed_evidence`` 冻结固定证据包

调用顺序与 ``pipeline_v32.run_pipeline`` 的研究段一致，但没有任何一行是
对那段代码的抄写：每一步都是函数调用，参数与返回值直接透传。

研究结束后把证据包与摘要按 ``pack_id`` 持久化，写作与核查只接收引用，
不再各自检索（docs/267 P2-01）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from agent.team.roles.content.adapters import envelope
from agent.team.roles.content.adapters.fixed_evidence import (
    CAPABILITY_BOUNDARY, build_pack, pack_reference, pack_root, persist_pack,
    resolve_pack, restore_slots, unpack_records, verify_chart_digest,
)

ROLE_ID = "research"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """把 topic/group 转成检索参数，调用现有研究段函数，返回证据包。

    外部模型调用：本适配器不发起模型调用（``usage.tokens == 0``）。
    外部网络：仅 ``search_literature_online`` 与 ``supplement_core_evidence``
    会访问文献接口；测试里对这两个函数做替身，边界就是 HTTP，其余全部真跑。
    """
    import pipeline_v32 as pipeline
    from services.article_materials import build_evidence_pack, filter_for_article

    topic = str(inputs.get("topic") or "").strip()
    group = str(inputs.get("group") or "").strip()
    if not topic or not group:
        raise ValueError("research 需要 topic 与 group")
    persona = str(inputs.get("persona") or group)
    top_n = int(inputs.get("top_n") or 14)
    max_results = int(inputs.get("max_results_per_keyword") or 3)

    # 研究段先过人群门禁：给冲突主题检索本身就是浪费，而且会把不适用证据
    # 带进下游写作。冲突直接抛 ArticleAudienceError（本适配器不调模型）。
    from services.article_audience_scope import check_before_writing
    check_before_writing(group, topic, persona=persona, stage="content_research")

    retrieval_report: Dict[str, Any] = {"local": {"status": "ok"}, "web": []}

    # 0) 固定证据包模式：研究段不再检索，只读已冻结的版本化证据包。
    #    这是修订版验证/隔离演练的接线入口；正式计划不会带这个输入。
    fixed_reference = inputs.get("fixed_evidence_pack_ref")
    if fixed_reference:
        pack = resolve_pack(fixed_reference, expected_topic=topic,
                            expected_group=group)
        # 包文件本身不写绝对路径；把本次引用路径透传给下游，避免二次解析失败。
        if isinstance(fixed_reference, (str, Path)):
            pack["pack_path"] = str(fixed_reference)
        elif isinstance(fixed_reference, dict) and fixed_reference.get("pack_path"):
            pack["pack_path"] = str(fixed_reference["pack_path"])
        cards, web_materials = unpack_records(pack)
        citation_slots = restore_slots(pack, cards, web_materials)
        claim_ledger = pipeline.build_claim_ledger(
            cards + web_materials, topic, persona)
        # 研究段重建的图表包必须与冻结时一致，否则视为配置/数值漂移。
        verify_chart_digest(pack, claim_ledger)
        gaps = list(pack.get("gaps") or [])
        excluded_sources = list(pack.get("excluded_sources") or [])
        output = {
            "topic": topic,
            "group": group,
            "persona": persona,
            "keywords": [],
            "used_default_keywords": False,
            "evidence_cards": cards,
            "web_materials": web_materials,
            "citation_slots": citation_slots,
            "claim_ledger": claim_ledger,
            "retrieval_report": {
                "mode": "fixed_pack",
                "local": {"status": "skipped"},
                "web": [],
                "pack_id": pack.get("pack_id"),
                "evidence_version": pack.get("evidence_version"),
            },
            "gate3_report": {"status": "skipped"},
            "topic_filter_report": {"status": "skipped"},
            "gate2_report": {"dropped": 0},
            "supplement_report": {"status": "skipped"},
            "evidence_pack_report": {"status": "fixed", "items": len(cards) + len(web_materials)},
            "literature_sources": [],
            "excluded_sources": excluded_sources,
            "gaps": gaps,
            "counts": {
                "kb_cards": len(cards),
                "web_materials": len(web_materials),
                "citation_slots": len(citation_slots),
                "claim_ledger_claims": len(claim_ledger.get("claims") or []),
                "evidence_items": pack["summary"]["evidence_items"],
            },
            "evidence_pack_ref": pack_reference(pack),
            "evidence_version": pack["evidence_version"],
            "evidence_pack_status": pack["status"],
            "evidence_summary": pack["summary"],
            "capability_boundary": CAPABILITY_BOUNDARY,
        }
        return envelope(ROLE_ID, output, tokens=0, calls=0, notes=[
            "research 使用固定证据包：未检索、未调用模型，只校验版本并重建引用槽"])

    # 1) 本地知识检索与预处理
    cards = pipeline.retrieve_from_kb(topic, group, top_n=top_n,
                                      diagnostics=retrieval_report["local"])
    if persona != group:
        cards = [card for card in cards if pipeline.web_excerpt_applies_to(card, persona)]
    cards, gate3_report = pipeline.gate3_kb_preprocess(cards, group)
    cards, topic_report = filter_for_article(cards, topic, group)

    # 2) 文献检索词与联网检索（只做循环，不做检索算法）
    keywords, used_default_keywords = pipeline.resolve_pubmed_keywords(
        group, list(inputs.get("keywords") or []))
    exclude_ids = {str(card.get("card_id") or "") for card in cards}
    web_materials: List[Dict[str, Any]] = []
    literature_sources: List[Dict[str, Any]] = []
    for keyword in keywords:
        diagnostics: Dict[str, Any] = {"status": "not_reported"}
        rows, used_source = pipeline.search_literature_online(
            keyword, max_results=max_results, exclude_ids=exclude_ids,
            diagnostics=diagnostics)
        retrieval_report["web"].append(
            {"keyword": keyword, "used_source": used_source,
             "returned": len(rows), "diagnostics": diagnostics})
        if used_source and used_source not in literature_sources:
            literature_sources.append(used_source)
        web_materials.extend(rows)
        pipeline.time.sleep(1)   # 与流水线相同的检索节流

    # 3) 主题过滤与核心证据补全（补全条件与流水线一致）
    web_materials, gate2_dropped = pipeline.gate2_topic_filter(
        web_materials, group, topic=topic)
    supplement_report = {"status": "skipped"}
    if bool(inputs.get("planning", True)) and (cards or web_materials):
        web_materials, supplement_report = pipeline.supplement_core_evidence(
            web_materials, topic, persona)
    invalid = [row for row in web_materials if pipeline.literature_content_issue(row)]
    web_materials = [row for row in web_materials if not pipeline.literature_content_issue(row)]

    # 4) 证据包、引用槽位、论断台账
    abstract_pack = build_evidence_pack(web_materials)
    web_materials = abstract_pack["records"]
    citation_slots = pipeline.build_citation_slots(web_materials, cards)
    claim_ledger = pipeline.build_claim_ledger(cards + web_materials, topic, persona)

    gaps = _collect_gaps(cards, web_materials)
    excluded_sources = [
        {"id": row.get("id") or row.get("pmid") or row.get("url"),
         "reason": "content_unusable"}
        for row in invalid
    ]
    pack = build_pack(
        cards=cards, web_materials=web_materials, citation_slots=citation_slots,
        claim_ledger=claim_ledger, topic=topic, group=group, persona=persona,
        gaps=gaps, excluded_sources=excluded_sources,
        pipeline_version=getattr(pipeline, "PIPELINE_VERSION", "pipeline_v32"),
    )
    pack_path = persist_pack(pack, pack_root(inputs.get("pack_dir") or pipeline.OUTPUT_DIR))
    pack["pack_path"] = str(pack_path)

    output = {
        "topic": topic,
        "group": group,
        "persona": persona,
        "keywords": keywords,
        "used_default_keywords": bool(used_default_keywords),
        "evidence_cards": cards,
        "web_materials": web_materials,
        "citation_slots": citation_slots,
        "claim_ledger": claim_ledger,
        "retrieval_report": retrieval_report,
        "gate3_report": gate3_report,
        "topic_filter_report": topic_report,
        "gate2_report": {"dropped": len(gate2_dropped)},
        "supplement_report": supplement_report,
        "evidence_pack_report": abstract_pack["report"],
        "literature_sources": literature_sources,
        "excluded_sources": excluded_sources,
        "gaps": gaps,
        "counts": {
            "kb_cards": len(cards),
            "web_materials": len(web_materials),
            "citation_slots": len(citation_slots),
            "claim_ledger_claims": len(claim_ledger.get("claims") or []),
            "evidence_items": pack["summary"]["evidence_items"],
        },
        # 固定证据包：写作与核查只认这个引用，不再各自检索。
        "evidence_pack_ref": pack_reference(pack),
        "evidence_version": pack["evidence_version"],
        "evidence_pack_status": pack["status"],
        "evidence_summary": pack["summary"],
        "capability_boundary": CAPABILITY_BOUNDARY,
    }
    return envelope(ROLE_ID, output, tokens=0, calls=0,
                    notes=["research 只做检索与证据组装，无模型调用"])


def _collect_gaps(cards: List[Dict[str, Any]],
                  web_materials: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把"核不到定位"的证据单列出来，供核查段与人工审阅使用。

    这里只做字段存在性判断，不重新实现来源定位算法。
    """
    gaps: List[Dict[str, Any]] = []
    for card in cards:
        if not str(card.get("locator") or "").strip():
            gaps.append({"kind": "local_card_missing_locator",
                         "ref": str(card.get("card_id") or card.get("id") or "")})
    for row in web_materials:
        if not str(row.get("pmid") or row.get("doi") or "").strip():
            gaps.append({"kind": "literature_missing_identifier",
                         "ref": str(row.get("id") or row.get("url") or "")})
    return gaps
