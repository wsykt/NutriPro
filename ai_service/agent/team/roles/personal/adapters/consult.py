# -*- coding: utf-8 -*-
"""健康服务顾问适配器（consult）。

复用落点（全部真实存在，本文件不含检索、过滤、渲染算法）：
- ``agent.data_tools.build_personal_data_context``  本人数据取数 + 事实块
- ``agent.data_tools.render_answer``                纯取数问句的确定性回答
- ``services.retrieval_service.retrieve_knowledge`` 知识检索（推荐解释用）
- ``services.knowledge_policy.filter_hits``         按用途/撤回状态过滤 + 审计报告

边界：
- 只读本人数据；越权判定在分派前由 ``AccessGate`` 完成，本文件不重判关系；
- 纯取数问句直接给确定性文本；其余问句**不在这里编答案**，返回
  ``answer_text=null`` 与 ``needs_model_answer=true``，交回既有问答链路
  （那里才有 token 账本与免责声明链路），避免适配器偷偷发起一次无记账的模型调用；
- 知识命中一律经 ``filter_hits`` 过滤，用途（usage）原样透传，不自行降级。

本适配器不发起模型调用、不写库。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, require_text, result_block, subject_id,
)

ROLE_ID = "consult"
NON_DIAGNOSTIC_NOTICE = "以上为健康信息解释，不构成诊断或处方；症状持续请就医。"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from agent.data_tools import build_personal_data_context, render_answer
    from services.knowledge_policy import filter_hits
    from services.retrieval_service import retrieve_knowledge

    question = require_text(inputs, "question", "question")
    uid = subject_id(inputs, ctx)
    usage = str(inputs.get("usage") or "assist_explanation")
    persona = str(inputs.get("target_crowd") or "")
    top_k = max(1, min(int(inputs.get("top_k") or 5), 8))

    personal = build_personal_data_context(uid, question)
    answer_text = render_answer(personal) if (personal or {}).get("pure_lookup") else None

    diagnostics: Dict[str, Any] = {"status": "not_reported"}
    hits = retrieve_knowledge(question, persona=persona, top_k=top_k,
                              usage=usage, diagnostics=diagnostics)
    kept, policy_report = filter_hits(hits, usage=usage)

    citations = [_citation(hit) for hit in kept]
    missing: List[Dict[str, Any]] = []
    if answer_text is None:
        missing.append({"kind": "answer_text", "key": "answer",
                        "reason": "requires_existing_model_path"})
    if personal is None:
        missing.append({"kind": "personal_data", "key": "all",
                        "reason": "question_not_about_personal_data"})
    if not kept:
        missing.append({"kind": "knowledge", "key": "citations",
                        "reason": str(diagnostics.get("status") or "no_hit")})

    output = {
        **result_block(
            status="complete" if answer_text else "partial",
            evidence_refs=citations,
            missing=missing,
            issues=[] if kept or diagnostics.get("status") == "empty_corpus"
            else ["知识检索未命中且状态非空库，不能当作'没有依据'来解释"],
            publication_allowed=False,
        ),
        "question": question,
        "answer_text": answer_text,
        "needs_model_answer": answer_text is None,
        "personal_data": _personal_summary(personal),
        "citations": citations,
        "policy_report": policy_report,
        "retrieval_diagnostics": diagnostics,
        "non_diagnostic_notice": NON_DIAGNOSTIC_NOTICE,
        "used_purpose": usage,
        "target_crowd": persona,
    }
    notes = ["consult 不发起模型调用：非取数问句留待既有问答链路生成正文"]
    if answer_text:
        notes.append("纯取数问句由 data_tools.render_answer 直出确定性文本")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _citation(hit: Dict[str, Any]) -> Dict[str, Any]:
    """把检索命中收敛成可审计引用；不改写来源等级与用途。"""
    meta = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
    ref = (meta.get("source_id") or meta.get("doc_id") or meta.get("chunk_id")
           or meta.get("card_id") or meta.get("id") or "")
    return {
        "ref": str(ref),
        "collection": str(hit.get("_collection") or ""),
        "title": meta.get("title") or meta.get("doc_title") or "",
        "source_tier": hit.get("source_tier") or meta.get("source_tier") or "",
        "locator": meta.get("locator") or "",
        "text": hit.get("content") or hit.get("text") or hit.get("snippet") or "",
    }


def _personal_summary(personal: Dict[str, Any] | None) -> Dict[str, Any] | None:
    if not personal:
        return None
    return {
        "kind": personal.get("kind"),
        "kinds": personal.get("kinds"),
        "window": personal.get("window"),
        "text": personal.get("text"),
        "pure_lookup": personal.get("pure_lookup"),
        "degraded": personal.get("degraded"),
        "failed": personal.get("failed") or [],
    }
