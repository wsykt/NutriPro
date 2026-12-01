"""Offline, version-separated ranking/binding comparison; no model or live writes.

Ranking receives query + candidate records only. Gold/claim/expected labels are
used after selection solely for evaluation. Original freeze and scoring stay intact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_p02_runtime_gate as base
from kb_forge.shadow_retrieval import ShadowRetriever, load_registry
from services.article_claim_binding import bind_article_claims
from services.evidence_selection import evidence_bundle


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def bind_selected(claim_text, hits, index, scope="v1"):
    records, refs = [], []
    for number, hit in enumerate(hits, 1):
        row = index[(hit["collection"], hit["id"])]
        record = dict(base._meta(row))
        record.update(document_id=hit["id"], collection=hit["collection"],
                      content=row["original_document"])
        records.append(record)
        refs.append(f"[{number}] {hit['collection']}/{hit['id']}. LOCAL:{hit['id']} LOCATOR:{row['locator']}")
    if not hits:
        return {"bound": 0, "claims": 0, "hard_fail": False,
                "status": "insufficient", "codes": [], "manual": 0,
                "clinical_review_complete": False}
    text = claim_text.rstrip()
    tail = text[-1] if text and text[-1] in "。！？" else ""
    citations = "".join(f"[{i}]" for i in range(1, len(hits) + 1))
    text = (text[:-1] if tail else text) + citations + tail
    article = "【#SUMMARY_ALL#】\n" + text + "\n【#REF_LIST#】\n" + "\n".join(refs)
    report = bind_article_claims(article, records, scope_version=scope)
    return {"bound": report["counts"]["machine_bound"],
            "claims": report["counts"]["evidence_needing_claims"],
            "hard_fail": report["hard_fail"], "status": "pending_human_review",
            "codes": sorted({f["code"] for f in report["findings"]}),
            "manual": report["counts"]["manual_review"],
            "clinical_review_complete": False}


def evaluate(cases, rows):
    retriever = ShadowRetriever(rows)
    index = {(r["collection_name"], r["document_id"]): r for r in rows}
    output = []
    for case in cases:
        # Labels are not passed into either retrieval or evidence selection.
        old = retriever.search(case["query"], 5, preview=True)
        new = retriever.search(case["query"], 5, preview=True, ranking="citation_v1", usage=case["usage"])
        bundle = evidence_bundle(case["query"], new)
        gold = (case["relevant_collection"], case["relevant_ids"][0])
        stages = {}
        for name, hits in (("baseline", old), ("ranking_only", new)):
            top = hits[0] if hits else None
            top_row = index[(top["collection"], top["id"])] if top else None
            stages[name] = {
                "rank": next((i for i, h in enumerate(hits, 1) if (h["collection"], h["id"]) == gold), None),
                "hits": [{k: h.get(k) for k in ("collection", "id", "score", "selection")} for h in hits],
                "citation": base.EVAL.check_citation(case, top, top_row) if top else None,
                "binding": base._claim_binding(case, top, top_row),
            }
        stages["bundle_v1"] = bind_selected(case["claim_text"], bundle["items"], index)
        stages["bundle_scope_v2"] = bind_selected(case["claim_text"], bundle["items"], index, "v2")
        output.append({"id": case["id"], "query": case["query"],
                       "expected_insufficient": bool(case.get("expected_insufficient")),
                       "stages": stages,
                       "bundle_ids": [(h["collection"], h["id"]) for h in bundle["items"]]})
    return output


def summary(cases):
    positives = [c for c in cases if not c["expected_insufficient"]]
    negatives = [c for c in cases if c["expected_insufficient"]]
    result = {"positive_count": len(positives), "negative_count": len(negatives), "stages": {}}
    for stage in ("baseline", "ranking_only"):
        improved, regressed = [], []
        for c in positives:
            before = c["stages"]["baseline"]["rank"] or 999
            after = c["stages"][stage]["rank"] or 999
            if after < before: improved.append(c["id"])
            if after > before: regressed.append(c["id"])
        bindings = [c["stages"][stage]["binding"] for c in positives]
        result["stages"][stage] = {
            "top1": sum(c["stages"][stage]["rank"] == 1 for c in positives),
            "top5": sum(c["stages"][stage]["rank"] is not None for c in positives),
            "strict": sum(bool((c["stages"][stage]["citation"] or {}).get("strict")) for c in positives),
            "bound_without_hard_fail": sum(bool(b.get("machine_bound")) and b.get("hard_fail") is False for b in bindings),
            "improved": improved, "regressed": regressed,
        }
    for stage in ("bundle_v1", "bundle_scope_v2"):
        bindings = [c["stages"][stage] for c in positives]
        result["stages"][stage] = {
            "bound_without_hard_fail": sum(bool(b["bound"]) and not b["hard_fail"] for b in bindings),
            "unbound_without_hard_fail": sum(not b["bound"] and not b["hard_fail"] for b in bindings),
            "hard_fail": sum(b["hard_fail"] for b in bindings),
            "manual_review_cases": sum(b["manual"] > 0 for b in bindings),
            "clinical_review_complete": 0,
        }
    result["negative_cases"] = [{"id": c["id"], **{
        stage: {"bound": c["stages"][stage]["bound"],
                "hard_fail": c["stages"][stage]["hard_fail"],
                "codes": c["stages"][stage]["codes"]}
        for stage in ("bundle_v1", "bundle_scope_v2")}} for c in negatives]
    # Fail trial activation if any negative mechanically binds without a hard failure.
    result["negative_false_bindings"] = {
        stage: [c["id"] for c in negatives if c["stages"][stage]["bound"] and not c["stages"][stage]["hard_fail"]]
        for stage in ("bundle_v1", "bundle_scope_v2")}
    return result


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--freeze", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    cases_path, freeze_path, registry = map(Path, (args.cases, args.freeze, args.registry))
    lock = json.loads(freeze_path.read_text(encoding="utf-8"))
    if lock["dataset_sha256"] != digest(cases_path) or lock["registry_sha256"] != digest(registry):
        raise SystemExit("EVALUATION_BLOCKED: dataset or registry hash mismatch")
    if lock["thresholds_sha256"] != base.EVAL.sha256_text(base.EVAL.canonical(base.EVAL.THRESHOLDS)):
        raise SystemExit("EVALUATION_BLOCKED: threshold hash mismatch")
    rows = [r for r in load_registry(registry) if r["collection_name"] in base.EVAL.LIVE_COLLECTIONS]
    if lock.get("corpus_sha256") != base.EVAL.corpus_digest(rows):
        raise SystemExit("EVALUATION_BLOCKED: corpus hash mismatch")
    cases = evaluate(json.loads(cases_path.read_text(encoding="utf-8"))["cases"], rows)
    result = {"schema": "evidence_selection_comparison_v1", "freeze": lock,
              "summary": summary(cases), "cases": cases,
              "scope": "offline registry lexical trial; exposed cases are diagnostic/regression, not an unseen holdout",
              "not_run": ["Chroma overlay", "real generation", "semantic and clinical review", "live activation"],
              "generation_calls": 0, "live_writes": 0}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
