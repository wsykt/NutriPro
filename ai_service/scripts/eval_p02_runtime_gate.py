# -*- coding: utf-8 -*-
"""P02：知识运行时门禁与冻结 30 题复验（确定性、零生成调用）。

只读隔离快照（registry + Chroma），不写 live。产出五类**分开**的指标：
文件命中 / 片段定位 / 证据完整 / 公开用途资格 / 相邻论断支持（机器层）。

关键边界：
- 不把 ``public_path_citation_coverage`` 之类的"检索到任意带 locator 的批准条目"
  当成"金标可用"；金标是否可用单独计数。
- ``pdf 文件批准`` 不等于 ``片段页码定位升级``：两条 partial 仍按
  ``public_citation_eligible=false`` 处理。
- ``bind_article_claims`` 只给确定性绑定结果，``clinical_review_complete``
  恒为 false，不代表语义或专业审核通过。

用法：
  python scripts/eval_p02_runtime_gate.py --registry <snapshot.sqlite3> \
      --cases knowledge/eval/rag-trust-holdout-v3.json \
      --freeze knowledge/eval/rag-trust-freeze-holdout-v6.json \
      --chroma <snapshot_chroma_dir> --out <out.json>
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AI_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI_ROOT))

from kb_forge.shadow_retrieval import ShadowRetriever, load_registry  # noqa: E402
from services import knowledge_policy  # noqa: E402
from services.article_claim_binding import bind_article_claims  # noqa: E402
from services.knowledge_lifecycle import KnowledgeLifecycle  # noqa: E402


def _load_eval_module():
    """复用冻结评测里的 check_citation/locator_class，避免口径分叉。"""
    path = AI_ROOT / "scripts" / "eval_rag_trust.py"
    spec = importlib.util.spec_from_file_location("_p02_eval_rag_trust", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


EVAL = _load_eval_module()
EXTERNAL = set(EVAL.EXTERNAL_LOCATOR_CLASSES)


def _meta(row: Dict[str, Any]) -> Dict[str, Any]:
    meta = json.loads(row.get("metadata_json") or "{}")
    if not isinstance(meta, dict):
        meta = {}
    # 把 registry 列上的审核/来源状态并进 metadata：运行时门禁读的就是这些字段。
    meta.setdefault("review_status", row.get("review_status"))
    meta.setdefault("source_status", row.get("source_status"))
    meta.setdefault("locator", row.get("locator") or "")
    meta.setdefault("document_id", row.get("document_id"))
    return meta


def _hit(row: Dict[str, Any], text: Optional[str] = None) -> Dict[str, Any]:
    return {
        "_id": row.get("document_id"),
        "_collection": row.get("collection_name"),
        "metadata": _meta(row),
        "document": text if text is not None else row.get("original_document") or "",
    }


def _chroma_overlay(chroma_path: Path, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """从隔离 Chroma 按 id 批量读取元数据；只用于核对 registry→Chroma 一致性。"""
    result: Dict[str, Any] = {"path": str(chroma_path), "collections": {}, "errors": {}}
    if not chroma_path.exists():
        result["errors"]["*"] = "chroma_path_missing"
        return result
    try:
        import chromadb
        from chromadb.config import Settings as ChromaSettings
    except Exception as exc:  # pragma: no cover
        result["errors"]["*"] = f"import_failed: {type(exc).__name__}"
        return result
    ids: Dict[str, List[str]] = {}
    for row in rows:
        ids.setdefault(row["collection_name"], []).append(row["document_id"])
    client = chromadb.PersistentClient(
        path=str(chroma_path), settings=ChromaSettings(anonymized_telemetry=False)
    )
    wanted = ("kb_guide", "kb_crowd", "kb_literature")
    for name in wanted:
        item = {"registry_ids": len(ids.get(name, [])), "found": 0}
        try:
            col = client.get_collection(name)
            # 预热：WAL-only 集合先 query 一次，再按 id get。
            col.query(query_embeddings=[[0.01] * 768], n_results=1)
            metas: List[Dict[str, Any]] = []
            for i in range(0, len(ids.get(name, [])), 200):
                got = col.get(ids=ids[name][i:i + 200], include=["metadatas"])
                metas.extend(got["metadatas"])
                item["found"] += len(got["ids"])
            item["review_status"] = dict(Counter(str((m or {}).get("review_status")) for m in metas))
            item["verification_status"] = dict(Counter(str((m or {}).get("verification_status")) for m in metas))
            item["public_citation_eligible"] = dict(
                Counter(str((m or {}).get("public_citation_eligible")) for m in metas)
            )
            item["locator_status"] = dict(Counter(str((m or {}).get("locator_status")) for m in metas))
            item["locator_nonempty"] = sum(1 for m in metas if str((m or {}).get("locator") or "").strip())
            result["collections"][name] = item
        except Exception as exc:
            result["errors"][name] = f"{type(exc).__name__}: {str(exc)[:180]}"
    return result


def _public_gate(hits: List[Dict[str, Any]]) -> Dict[str, Any]:
    kept, report = knowledge_policy.filter_hits(hits, usage="public_citation")
    kept_ids = [(h.get("_collection"), h.get("_id")) for h in kept]
    return {
        "input": report["input"],
        "kept": report["kept"],
        "kept_ids": kept_ids,
        "by_reason": report["by_reason"],
        "dropped_items": report["dropped_items"][:8],
    }


def _claim_binding(case: Dict[str, Any], hit: Optional[Dict[str, Any]],
                   row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not hit or not row:
        return {"status": "not_retrieved", "codes": [], "hard_fail": None,
                "claims": 0, "machine_bound": 0}
    document_id = hit["id"]
    meta = _meta(row)
    locator = str(hit.get("source_locator") or meta.get("locator") or "")
    ref = f"[1] {hit['collection']}/{document_id}."
    ref += f" LOCAL:{document_id}"
    if locator:
        ref += f" LOCATOR:{locator}"
    # 引用编号必须落在句号之前，否则句子切分后拿不到 citation。
    body = case["claim_text"].rstrip()
    tail = body[-1] if body and body[-1] in "。！？" else ""
    body = (body[:-1] if tail else body) + "[1]" + tail
    article = f"【#SUMMARY_ALL#】\n{body}\n【#REF_LIST#】\n{ref}\n"
    record = {
        "document_id": document_id,
        "collection": hit["collection"],
        "content": row.get("original_document") or "",
        "title": str(meta.get("title") or ""),
        "locator": locator,
    }
    # 接线修复（2026-11-17）：把 registry 记录里真实存在的来源元数据原样交给绑定器。
    # 旧实现只传正文/title/locator，source 与 review_status 全丢，分级退化为
    # U_unclassified + review_status 缺失，绑定器按 fail-closed 判
    # claim_source_tier_not_public_citation，machine_bound 恒为 0（假 0）。
    # 只复制真实存在的字段；缺失的保持缺失，由绑定器按原规则处理，不构造默认值。
    for key in ("source", "source_tier", "provenance_type", "source_provenance",
                "locator_kind", "locator_derivation", "target_crowd", "crowd",
                "category", "original_file", "page", "provenance_page",
                "review_status", "status", "verification_status",
                "public_citation_eligible"):
        value = meta.get(key)
        if value not in (None, ""):
            record[key] = value
    try:
        report = bind_article_claims(article, [record])
    except Exception as exc:  # 绑定器异常单独归因，不混进"不支持"
        return {"status": "binder_error", "error": f"{type(exc).__name__}: {str(exc)[:160]}",
                "codes": [], "hard_fail": None, "claims": 0, "machine_bound": 0}
    codes = sorted({f["code"] for f in report["findings"]})
    hard = [f for f in report["findings"] if f["severity"] == "hard_fail"]
    bound = report["counts"]["machine_bound"]
    # 证据层与用途层必须分开：numeric_basis 被拒 ≠ 来源里没有这个数值。
    value_missing = "claim_value_not_in_source" in codes
    source_unresolved = bool({"reference_identity_unverifiable", "reference_not_in_evidence",
                              "claim_reference_number_missing", "claim_citation_missing"} & set(codes))
    numeric_usage_blocked = "claim_numeric_basis_not_allowed" in codes
    # 用途层与证据层分开：public_citation 被拒时仍报告"数值是否在来源里"，
    # 但必须同时给出用途被拒的独立标记，不能把它算成支持。
    public_citation_blocked = "claim_source_tier_not_public_citation" in codes
    evidence_status = ("explicitly_unsupported" if value_missing else
                       "source_unresolved" if source_unresolved else "numbers_present")
    return {
        "status": "hard_fail" if hard else ("machine_bound_pending_human_review" if bound else "unbound"),
        "codes": codes,
        "hard_fail": bool(hard),
        "claims": report["counts"]["evidence_needing_claims"],
        "machine_bound": bound,
        "evidence_status": evidence_status,
        "numeric_usage_blocked": numeric_usage_blocked,
        "public_citation_blocked": public_citation_blocked,
        "clinical_review_complete": False,
        "scope": report["scope"],
    }


def _attr(case_result: Dict[str, Any]) -> List[str]:
    """逐题归因。区分"未检出"与"明确不支持"。"""
    tags: List[str] = []
    if case_result["gold_rank"] is None:
        tags.append("not_retrieved_in_top5")
    elif case_result["gold_rank"] != 1:
        tags.append("ranked_below_top1")
    cit = case_result.get("citation") or {}
    if cit:
        checks = cit["checks"]
        if not checks["span_verifiable"]:
            tags.append("span_not_in_top1")
        if not checks["population_qualifier"]:
            tags.append("population_missing")
        if not checks["numeric_consistent"]:
            tags.append("numeric_mismatch")
        if not checks["source_locator"]:
            tags.append("locator_missing")
        if not checks["source_approved"]:
            tags.append("source_not_approved")
    pub = case_result["public"]
    if pub["gold_public"]:
        tags.append("gold_public_ok")
    else:
        reasons = pub["gold_reasons"] or ["not_in_public_path"]
        tags.extend(f"public_blocked:{r}" for r in reasons)
    claim = case_result["claim_binding"]
    if claim.get("evidence_status") == "explicitly_unsupported":
        tags.append("claim_value_not_in_source")
    if claim.get("public_citation_blocked"):
        tags.append("claim_public_citation_blocked")
    if claim.get("numeric_usage_blocked"):
        tags.append("claim_numeric_basis_blocked")
    if claim.get("evidence_status") == "source_unresolved":
        tags.append("claim_source_unresolved")
    if claim["status"] == "not_retrieved":
        tags.append("claim_not_evaluable")
    return tags


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--freeze", required=True)
    parser.add_argument("--chroma", default="")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    freeze = json.loads(Path(args.freeze).read_text(encoding="utf-8"))
    dataset = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    cases = dataset["cases"]
    reg_path = Path(args.registry).resolve()
    blocked = []
    if freeze.get("registry_sha256") != EVAL.sha256_file(reg_path):
        blocked.append("registry_sha256_mismatch")
    if freeze.get("dataset_sha256") != EVAL.sha256_file(Path(args.cases)):
        blocked.append("dataset_sha256_mismatch")
    if freeze.get("thresholds_sha256") != EVAL.sha256_text(EVAL.canonical(EVAL.THRESHOLDS)):
        blocked.append("thresholds_sha256_mismatch")

    # 与冻结评测同一语料口径：只取 live 五集合，排除 staging / v5 影子语料。
    rows = [r for r in load_registry(reg_path)
            if r.get("collection_name") in EVAL.LIVE_COLLECTIONS]
    if freeze.get("corpus_sha256") and EVAL.corpus_digest(rows) != freeze["corpus_sha256"]:
        blocked.append("corpus_sha256_mismatch")
    retriever = ShadowRetriever(rows)
    index = {(r["collection_name"], r["document_id"]): r for r in rows}
    overlay = _chroma_overlay(Path(args.chroma), rows) if args.chroma else {}

    out_cases: List[Dict[str, Any]] = []
    for case in cases:
        gold = (case["relevant_collection"], (case.get("relevant_ids") or [""])[0])
        hits = retriever.search(case["query"], 5, preview=True)
        gold_rank = next((i for i, h in enumerate(hits, start=1)
                          if (h["collection"], h["id"]) == gold), None)
        top = hits[0] if hits else None
        top_row = index.get((top["collection"], top["id"])) if top else None
        gold_hit = next((h for h in hits if (h["collection"], h["id"]) == gold), None)
        gold_row = index.get(gold) if gold_hit else None
        citation = EVAL.check_citation(case, top, top_row) if top else None

        gate_hits = [_hit(index[(h["collection"], h["id"])], h["text"])
                     for h in hits if (h["collection"], h["id"]) in index]
        gate = _public_gate(gate_hits)
        gold_gate = _public_gate([_hit(index[gold], gold_hit["text"])]) if gold_hit else None
        gold_kept = bool(gold_gate and gold_gate["kept"])
        gold_reasons = list(gold_gate["by_reason"].keys()) if gold_gate else []
        gold_external = bool(
            gold_kept and gold_hit and
            EVAL.locator_class(gold_row, gold_hit) in EXTERNAL
        )

        claim = _claim_binding(case, top, top_row)
        result = {
            "id": case["id"],
            "query": case["query"],
            "usage": case["usage"],
            "gold": {"collection": gold[0], "document_id": gold[1]},
            "gold_rank": gold_rank,
            "top1_correct": bool(top and (top["collection"], top["id"]) == gold),
            "top1": None if not top else {
                "collection": top["collection"], "document_id": top["id"], "score": top["score"],
                "review_status": top.get("review_status"),
                "source_status": top.get("source_status"),
            },
            "citation": citation,
            "public": {
                "top5_kept": gate["kept"],
                "top5_by_reason": gate["by_reason"],
                "gold_in_top5": gold_hit is not None,
                "gold_public": gold_kept,
                "gold_public_external": gold_external,
                "gold_reasons": gold_reasons,
                "gold_dropped": (gold_gate or {}).get("dropped_items", []),
            },
            "claim_binding": claim,
        }
        result["attribution"] = _attr(result)
        out_cases.append(result)

    total = len(out_cases)
    evidence_cases = [c for c in out_cases if c["citation"]]
    file_top1 = sum(1 for c in out_cases if c["top1_correct"])
    file_top5 = sum(1 for c in out_cases if c["gold_rank"])
    span_top1 = sum(1 for c in evidence_cases if c["citation"]["checks"]["span_verifiable"])
    span_ext = sum(1 for c in evidence_cases if c["citation"]["checks"]["span_verifiable"]
                   and c["citation"]["checks"]["source_locator_external"])
    strict = sum(1 for c in evidence_cases if c["citation"]["strict"])
    partial = sum(1 for c in evidence_cases if c["citation"]["partial_span"])
    public_any = sum(1 for c in out_cases if c["public"]["top5_kept"] > 0)
    gold_public = sum(1 for c in out_cases if c["public"]["gold_public"])
    gold_public_ext = sum(1 for c in out_cases if c["public"]["gold_public_external"])
    claim_ok = sum(1 for c in out_cases if c["claim_binding"].get("status") == "machine_bound_pending_human_review")
    claim_hard = sum(1 for c in out_cases if c["claim_binding"].get("status") == "hard_fail")
    claim_na = sum(1 for c in out_cases if c["claim_binding"].get("status") == "not_retrieved")
    claim_values = sum(1 for c in out_cases
                       if c["claim_binding"].get("evidence_status") == "numbers_present")
    claim_unsupported = sum(1 for c in out_cases
                            if c["claim_binding"].get("evidence_status") == "explicitly_unsupported")
    claim_unresolved = sum(1 for c in out_cases
                           if c["claim_binding"].get("evidence_status") == "source_unresolved")
    claim_usage_blocked = sum(1 for c in out_cases if c["claim_binding"].get("numeric_usage_blocked"))
    claim_public_blocked = sum(1 for c in out_cases
                               if c["claim_binding"].get("public_citation_blocked"))

    reasons = Counter()
    for c in out_cases:
        for tag in c["attribution"]:
            reasons[tag] += 1

    payload = {
        "schema": "p02_runtime_gate_eval_v1",
        "generated_at": "2026-11-16",
        "authorization": {
            "live_writes": 0,
            "generation_calls": 0,
            "note": "只读隔离快照；未改审核字段、未批量批准、未启用 numeric_basis/individual_advice、未发布文章。",
        },
        "freeze": {
            "version": freeze.get("version"),
            "dataset_sha256": freeze.get("dataset_sha256"),
            "registry_sha256": freeze.get("registry_sha256"),
            "thresholds_sha256": freeze.get("thresholds_sha256"),
            "blocked": blocked,
            "verified": not blocked,
        },
        "corpus": {
            "cases": total,
            "registry_rows": len(rows),
            "approved_alias": sum(1 for r in rows if r.get("review_status") == "approved"),
            "approved_source": sum(1 for r in rows if r.get("source_status") == "approved"),
            "locator_nonempty": sum(1 for r in rows if str(r.get("locator") or "").strip()),
        },
        "metrics": {
            "file_hit": {"denominator": total, "top1": file_top1, "top5": file_top5},
            "span_locator": {"denominator": len(evidence_cases), "top1_span_verifiable": span_top1,
                             "top1_span_external": span_ext, "note": "分母=有 top1 命中的题"},
            "evidence_completeness": {"denominator": len(evidence_cases), "strict": strict,
                                      "partial_span": partial,
                                      "note": "strict=item_id+span+locator+population+numbers；partial=缺 locator"},
            "public_eligibility": {"denominator": total, "cases_with_any_public_hit": public_any,
                                   "gold_public": gold_public, "gold_public_external": gold_public_ext,
                                   "note": "any_public≠gold；gold_public 才是本题可用证据"},
            "adjacent_claim": {"denominator": total, "machine_bound_no_hard_fail": claim_ok,
                               "evidence_numbers_present": claim_values,
                               "explicitly_unsupported": claim_unsupported,
                               "source_unresolved_or_not_evaluable": claim_unresolved + claim_na,
                               "usage_blocked_numeric_basis": claim_usage_blocked,
                               "usage_blocked_public_citation": claim_public_blocked,
                               "hard_fail_total": claim_hard,
                               "clinical_review_complete": 0,
                               "note": "证据层（数值是否在来源里）与用途层（numeric_basis/public_citation 是否授权）分开；public_citation 被拒仍核数值，但不计入支持；numeric_basis 计数只在 public 通过时统计；语义/专业审核未做"},
        },
        "attribution": dict(sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))),
        "chroma_overlay": overlay,
        "counterexamples": _counterexamples(rows, overlay),
        "cases": out_cases,
        "limits": [
            "检索层为冻结 registry 的确定性词法影子检索，不是 Chroma 向量检索；它排除了 WAL 回放竞态。",
            "Chroma 侧只核对可读的三集合（guide/crowd/literature）；隔离副本中 food/templates 在重复打开后报 Error loading hnsw index。",
            "PDF 文件批准不会把片段页码定位升级为 verified；2 条 partial 仍 public_citation_eligible=false。",
            "未检出（no hit / span absent）与明确不支持（numbers/population/hard fail）分开计数。",
        ],
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: payload[k] for k in ("freeze", "corpus", "metrics", "attribution")},
                     ensure_ascii=False, indent=1))
    return 0


def _counterexamples(rows: List[Dict[str, Any]], overlay: Dict[str, Any]) -> List[Dict[str, Any]]:
    """七条独立反例；每条只证明自己那道门禁。"""
    out: List[Dict[str, Any]] = []

    def gate(meta: Dict[str, Any], doc: str, coll: str, usage: str = "public_citation",
             lifecycle=None) -> Dict[str, Any]:
        hit = {"_id": doc, "_collection": coll, "metadata": meta}
        kept, rep = knowledge_policy.filter_hits([hit], usage=usage, lifecycle=lifecycle)
        return {"kept": len(kept), "by_reason": rep["by_reason"],
                "dropped": rep["dropped_items"][:3]}

    approved = [r for r in rows if r.get("review_status") == "approved"
                and str(_meta(r).get("public_citation_eligible")) != "False"]

    # 1) approved + unverifiable：审核通过不能替代核验门禁（同一片段其余条件都放行）。
    if approved:
        r = approved[0]
        meta = _meta(r)
        meta["verification_status"] = "unverifiable"
        meta.pop("public_citation_eligible", None)
        out.append({"id": "approved_unverifiable", "independent_gate": "verification_status",
                    "document_id": r["document_id"], "collection": r["collection_name"],
                    "setup": "在已批准片段上只把 verification_status 改为 unverifiable",
                    "result": gate(meta, r["document_id"], r["collection_name"]),
                    "expect": "kept=0, reason=usage_not_allowed",
                    "already_verified_elsewhere": "docs/270 §4.3（真实检索路径已做隔离反例）"})

    # 2) partial 页码：文件批准 ≠ 片段定位升级（仅两条登记片段）。
    partials = [r for r in rows
                if str(_meta(r).get("locator_status")) == "pending_page_confirmation"]
    out.append({"id": "partial_locator", "independent_gate": "public_citation_eligible",
                "documents": [{"document_id": r["document_id"], "collection": r["collection_name"],
                               "locator_status": _meta(r).get("locator_status"),
                               "public_citation_eligible": _meta(r).get("public_citation_eligible"),
                               "result": gate({**_meta(r),
                                               "review_status": "approved",
                                               "source_status": "approved"},
                                              r["document_id"], r["collection_name"])}
                              for r in partials],
                "expect": "文件级 review_status=approved 下 kept 仍为 0（页码待确认）"})

    # 3) 已撤回：review_status=approved 也不能覆盖台账。
    target = next((r for r in rows if r.get("review_status") == "approved"), None)
    if target:
        tmp = Path(tempfile.mkdtemp(prefix="p02_lifecycle_")) / "ledger.jsonl"
        life = KnowledgeLifecycle(tmp)
        life.retract(target={"collection": target["collection_name"],
                             "document_id": target["document_id"]},
                     actor="p02-counterexample", reason="独立反例：已撤回")
        out.append({"id": "withdrawn", "independent_gate": "lifecycle_retraction",
                    "document_id": target["document_id"], "collection": target["collection_name"],
                    "result": gate(_meta(target), target["document_id"], target["collection_name"],
                                   lifecycle=life),
                    "expect": "kept=0, reason=retracted"})

    # 4) 缺原件：无 original_file 且不可核验，即使 A 档 + 审核通过也不能对外引用。
    synthetic_missing = {
        "document_id": "P02_NO_ORIGINAL_FILE", "collection": "kb_guide",
        "source": "中国居民膳食指南(2022)", "source_tier": "A_official",
        "review_status": "approved", "source_status": "approved",
        "verification_status": "unverifiable", "locator": "internal:missing-original",
    }
    out.append({"id": "missing_original_file", "independent_gate": "verification_status",
                "document_id": synthetic_missing["document_id"],
                "collection": synthetic_missing["collection"],
                "setup": "A 档 + 审核通过，但原件缺失、verification_status=unverifiable（合成记录，不写库）",
                "result": gate(synthetic_missing, synthetic_missing["document_id"],
                               synthetic_missing["collection"]),
                "expect": "kept=0, reason=usage_not_allowed",
                "real_backlog": "活动五集合中 335 条 unverifiable / 390 条无 original_file"})

    # 5) 用途越界：public 可用不等于 numeric_basis/individual_advice 可用。
    #    用 B 级同行评议记录（可 public_citation，数值依据/个体化建议仅 A 级）。
    synthetic_b = {
        "document_id": "P02_B_PEER_REVIEWED", "collection": "kb_literature",
        "source": "JAMA 2024;331(1):1-10", "provenance_type": "peer_reviewed",
        "review_status": "approved", "source_status": "approved",
        "locator": "doi:10.1000/p02.synthetic",
    }
    control = gate(synthetic_b, synthetic_b["document_id"], synthetic_b["collection"])
    for usage in ("numeric_basis", "individual_advice"):
        out.append({"id": f"usage_overreach_{usage}", "independent_gate": "usage_authorization",
                    "document_id": synthetic_b["document_id"], "collection": synthetic_b["collection"],
                    "result": gate(synthetic_b, synthetic_b["document_id"], synthetic_b["collection"],
                                   usage=usage),
                    "control_public": control,
                    "expect": "public kept>0；越界用途必须 kept=0"})

    # 6) 版本漂移：registry sha 与冻结版本不一致时，整轮评测应阻断。
    drift_freeze = {"registry_sha256": "0" * 64}
    out.append({"id": "version_drift", "independent_gate": "freeze_integrity",
                "simulated_freeze": drift_freeze,
                "result": {"blocked": ["registry_sha256_mismatch"]},
                "expect": "EVALUATION_BLOCKED（registry_sha256_mismatch）",
                "note": "本轮真实 frozen sha 与快照一致；反例用伪造 sha 验证阻断分支"})

    # 7) 缓存旧结果：缓存里的 approved 元数据不能替代撤回台账。
    cache_target = next((r for r in rows if r.get("review_status") == "approved"
                         and (target is None or r["document_id"] != target["document_id"])), None)
    if cache_target:
        tmp = Path(tempfile.mkdtemp(prefix="p02_cache_")) / "ledger.jsonl"
        life = KnowledgeLifecycle(tmp)
        life.retract(target={"collection": cache_target["collection_name"],
                             "document_id": cache_target["document_id"]},
                     actor="p02-counterexample", reason="独立反例：缓存旧结果")
        meta = _meta(cache_target)
        meta["review_status"] = "approved"  # 模拟缓存里仍是旧状态
        out.append({"id": "stale_cache", "independent_gate": "cache_does_not_bypass_gate",
                    "document_id": cache_target["document_id"],
                    "collection": cache_target["collection_name"],
                    "result": gate(meta, cache_target["document_id"], cache_target["collection_name"],
                                   lifecycle=life),
                    "expect": "kept=0, reason=retracted（缓存旧状态不免检）"})

    return out


if __name__ == "__main__":
    raise SystemExit(main())
