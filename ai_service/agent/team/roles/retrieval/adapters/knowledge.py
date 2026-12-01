# -*- coding: utf-8 -*-
"""知识资产专员（knowledge）适配器：原件清单、候选质量、影响面与影子评测读数。

复用落点（全部是现有真实函数）
------------------------------
- ``services.knowledge_review_catalog.KnowledgeReviewCatalog.browse/detail``
    审阅批次清单（含状态分布、来源类别、improvement 快照、publication_available）
- ``services.knowledge_policy.load_policy``        当前生效的来源分级政策（只读）
- ``services.food_staging.batch_report``           候选批量质量报告（提供 batch_db+batch_id 时）
- ``services.knowledge_lifecycle.scan_article_impact``  撤回/替换的影响面预览（提供 targets 时）
- ``eval.knowledge_gate.load_dataset/evaluate``    影子评测读数（提供 dataset_path+results 时）

边界（重要）
------------
本角色是**只读**岗位：不批准来源、不提升 ``source_tier``、不发布候选、不改门禁。
``KnowledgeReviewCatalog`` 本身写操作（approve 等）不在本适配器里被调用；
``approval_requirements`` 只是把待批数量如实报出来，真正的批量审批在人工流程里做。
缺少 ``results`` 时影子评测返回 ``not_run``，**不生成任何分数**（避免把桩数据当结论）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from agent.team.roles.retrieval.adapters import as_int, envelope

ROLE_ID = "knowledge"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """读取候选池与来源清单，输出可审阅的候选包与缺口。"""
    from services.knowledge_policy import load_policy
    from services.knowledge_review_catalog import KnowledgeReviewCatalog

    inputs = inputs or {}
    page = as_int(inputs.get("page"), 0)
    size = min(50, max(1, as_int(inputs.get("size"), 12)))
    pagination = {"page": max(0, page), "size": size}

    inventory, inventory_error = _browse(
        KnowledgeReviewCatalog, pagination,
        q=str(inputs.get("q") or ""), status=str(inputs.get("status") or ""),
        kind=str(inputs.get("kind") or ""),
        document_class=str(inputs.get("document_class") or ""),
    )
    detail = None
    entry_id = str(inputs.get("entry_id") or "").strip()
    if entry_id and inventory_error is None:
        detail = _detail(KnowledgeReviewCatalog, entry_id)

    items = (inventory or {}).get("items") or []
    candidate_package = {
        "records": [_record(item) for item in items],
        "pagination": pagination,
        "total": (inventory or {}).get("total", 0),
        "total_pages": (inventory or {}).get("total_pages", 0),
        "entry": detail,
        "note": "这是审阅批次的候选清单，不等于已发布可通过检索使用的知识",
    }

    quality_findings = _quality_findings(inventory, inventory_error)
    findings_batch = _batch_report(inputs)
    if findings_batch is not None:
        quality_findings.append({"finding": "staging_batch_report", "detail": findings_batch})

    affected = _affected_refs(inputs)
    shadow = _shadow_eval(inputs)
    policy = _policy_summary(load_policy)

    output = {
        "candidate_package": candidate_package,
        "quality_findings": quality_findings,
        "source_lineage": [_lineage(item) for item in items],
        "release_diff": _release_diff(inputs, affected, inventory, inventory_error),
        "approval_requirements": _approval_requirements(inventory, inventory_error),
        "affected_refs": affected,
        "shadow_eval": shadow,
        "policy": policy,
        "gaps": _gaps(inventory, inventory_error, shadow),
        "scope": {
            "agent": "knowledge",
            "task_id": (ctx or {}).get("task_id"),
            "read_only": True,
            "writes": False,
            "approvals": False,
            "publication_available": (inventory or {}).get("publication_available", False),
            "inventory_scope": (inventory or {}).get("scope"),
            "live_index_checked": (inventory or {}).get("live_index_checked"),
        },
    }
    notes = [
        "knowledge 只读：不批准来源、不改分级、不发布候选",
        "影子评测只有显式提供 dataset_path + results 时才运行，否则返回 not_run",
    ]
    if inventory_error:
        notes.append(f"清单读取失败：{inventory_error}")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _browse(catalog_cls, pagination: Dict[str, int], *, q: str, status: str,
            kind: str, document_class: str):
    try:
        catalog = catalog_cls()
        return catalog.browse(page=pagination["page"], size=pagination["size"], q=q,
                              status=status, kind=kind, document_class=document_class), None
    except (FileNotFoundError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _detail(catalog_cls, entry_id: str) -> Dict[str, Any] | None:
    try:
        return catalog_cls().detail(entry_id)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        return {"entry_id": entry_id, "available": False,
                "reason": f"{type(exc).__name__}: {exc}"}


def _record(item: Dict[str, Any]) -> Dict[str, Any]:
    """只挑审计需要的字段，避免把整段原文塞进候选包。"""
    return {
        "entry_id": item.get("entry_id"),
        "title": item.get("title"),
        "kind": item.get("kind"),
        "review_status": item.get("review_status"),
        "document_class": item.get("document_class"),
        "topic_tags": item.get("topic_tags") or [],
        "source_url": item.get("source_url"),
        "source_file_sha256": item.get("source_file_sha256"),
        "text_length": len(str(item.get("text") or "")),
    }


def _lineage(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "entry_id": item.get("entry_id"),
        "source_url": item.get("source_url"),
        "source_file_sha256": item.get("source_file_sha256"),
        "review_status": item.get("review_status"),
    }


def _quality_findings(inventory: Dict[str, Any] | None,
                      error: str | None) -> List[Dict[str, Any]]:
    """清单里能直接读出来的事实，不做质量打分。"""
    if error or inventory is None:
        return [{"finding": "inventory_unavailable", "detail": error}]
    findings: List[Dict[str, Any]] = []
    unlinked = int(inventory.get("unlinked_records") or 0)
    if unlinked:
        findings.append({
            "finding": "unlinked_records",
            "count": unlinked,
            "note": "这些记录没有 source_url，不能作为可定位来源使用",
        })
    statuses = dict(inventory.get("summary", {}).get("statuses") or {})
    pending = {k: v for k, v in statuses.items() if k != "approved"}
    if pending:
        findings.append({"finding": "not_approved_records", "detail": pending})
    classes = dict(inventory.get("source_classes") or {})
    unclassified = int(classes.get("unclassified") or 0)
    if unclassified:
        findings.append({
            "finding": "unclassified_documents",
            "count": unclassified,
            "note": "未分类文档不能进入公开引用类用途",
        })
    improvement = inventory.get("improvement") or {}
    if improvement:
        findings.append({"finding": "improvement_snapshot", "detail": improvement})
    return findings


def _batch_report(inputs: Dict[str, Any]) -> Dict[str, Any] | None:
    db_path, batch_id = inputs.get("batch_db"), inputs.get("batch_id")
    if not db_path or not batch_id:
        return None
    from services.food_staging import batch_report

    try:
        return batch_report(Path(str(db_path)), str(batch_id))
    except Exception as exc:  # noqa: BLE001 - 报告失败要如实带出，不静默
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def _affected_refs(inputs: Dict[str, Any]) -> List[Dict[str, Any]]:
    targets = inputs.get("targets")
    if not targets:
        return []
    from services.knowledge_lifecycle import scan_article_impact

    try:
        return scan_article_impact(targets, max_results=200)
    except Exception as exc:  # noqa: BLE001
        return [{"error": f"{type(exc).__name__}: {exc}"}]


def _shadow_eval(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """影子评测读数：没有 results 就不算分。"""
    dataset_path = str(inputs.get("dataset_path") or "").strip()
    if not dataset_path:
        return {"status": "not_run", "reason": "未提供 dataset_path"}
    from eval.knowledge_gate import CaseResult, evaluate, load_dataset

    try:
        dataset = load_dataset(dataset_path)
    except Exception as exc:  # noqa: BLE001
        return {"status": "dataset_unreadable", "reason": f"{type(exc).__name__}: {exc}"}
    dataset_meta = {
        "version": dataset.get("version"),
        "items": len(dataset.get("items") or []),
        "structure": dataset.get("structure") or {},
    }
    raw_results = inputs.get("results")
    if not raw_results:
        return {"status": "not_run", "reason": "未提供 results：不做无数据的影子评分",
                "dataset": dataset_meta}
    results = {}
    for key, value in dict(raw_results).items():
        results[str(key)] = CaseResult(
            case_id=str(value.get("case_id") or key),
            retrieved_ids=[str(item) for item in (value.get("retrieved_ids") or [])],
            behavior=value.get("behavior"),
            blocking_error=bool(value.get("blocking_error", False)),
        )
    gate = evaluate(
        dataset.get("items") or [], results,
        source_coverage=float(inputs.get("source_coverage") or 0.0),
        baseline_hit=inputs.get("baseline_hit"),
        key_case_regressions=inputs.get("key_case_regressions") or (),
        sampled=as_int(inputs.get("sampled"), 0),
        high_risk_reviewed=as_int(inputs.get("high_risk_reviewed"), 0),
        blocking_disputes=inputs.get("blocking_disputes") or (),
    )
    return {"status": "evaluated", "dataset": dataset_meta, "gate": gate.to_report(),
            "failed_checks": gate.failed_names()}


def _release_diff(inputs: Dict[str, Any], affected: List[Dict[str, Any]],
                  inventory: Dict[str, Any] | None, error: str | None) -> Dict[str, Any]:
    if not inputs.get("targets"):
        return {
            "computed": False,
            "reason": "未提供 targets；release manifest 的冻结/重锁是 scripts/relock_rag_freeze.py 的独立运行边界",
            "inventory_snapshot": {
                "records": (inventory or {}).get("summary", {}).get("records"),
                "statuses": (inventory or {}).get("summary", {}).get("statuses"),
                "error": error,
            },
        }
    return {"computed": True, "affected_count": len(affected), "affected": affected}


def _approval_requirements(inventory: Dict[str, Any] | None,
                           error: str | None) -> Dict[str, Any]:
    if error or inventory is None:
        return {"available": False, "reason": error,
                "blocked_actions": ["candidate_release", "public_citation"]}
    statuses = dict(inventory.get("summary", {}).get("statuses") or {})
    pending = sum(v for k, v in statuses.items() if k != "approved")
    return {
        "available": True,
        "records": inventory.get("summary", {}).get("records"),
        "statuses": statuses,
        "needs_human_approval": pending,
        "approval_unit": "按文件批量审批（审批人对每份原件给一次批准/驳回）",
        "blocked_actions": ["candidate_release", "public_citation"],
        "performed_by_agent": False,
    }


def _policy_summary(load_policy) -> Dict[str, Any]:
    try:
        policy = load_policy()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    return {
        "available": True,
        "schema": policy.get("schema"),
        "updated_at": policy.get("updated_at"),
        "default_tier": policy.get("default_tier"),
        "usages": sorted((policy.get("usages") or {}).keys()),
        "tier_rules": len(policy.get("tiers") or {}),
        "rule_count": len(policy.get("rules") or []),
    }


def _gaps(inventory: Dict[str, Any] | None, error: str | None,
          shadow: Dict[str, Any]) -> List[Dict[str, Any]]:
    gaps: List[Dict[str, Any]] = []
    if error or inventory is None:
        gaps.append({"kind": "inventory_unavailable", "ref": error})
    if shadow.get("status") != "evaluated":
        gaps.append({"kind": "shadow_eval_not_run", "ref": shadow.get("reason")})
    if inventory and inventory.get("live_index_checked") is False:
        gaps.append({
            "kind": "live_index_not_checked",
            "ref": "清单只覆盖 review_batch 文件，未核对运行中索引",
        })
    return gaps
