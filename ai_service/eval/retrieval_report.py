"""Pure retrieval diagnostics; no model calls, activation decision or gold-label changes."""
from eval.knowledge_gate import dataset_hash, ref_key, usable_evidence


def build_report(items, results, top_k=5):
    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k_must_be_positive_integer")
    ids = [case.get("id") for case in items]
    if any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != len(ids):
        raise ValueError("invalid_or_duplicate_case_id")
    evidence = usable_evidence(items)
    if not evidence:
        raise ValueError("no_usable_evidence_cases")
    if set(results) - set(ids):
        raise ValueError("unknown_result_case_id")
    rows = []
    for case in evidence:
        retrieved = results.get(case["id"], [])
        if not isinstance(retrieved, list) or any(not isinstance(v,str) or not v for v in retrieved):
            raise ValueError("invalid_retrieved_ids")
        relevant = {ref_key(v) for v in case.get("relevant_ids", [])}
        selected = retrieved[:top_k]
        got = {ref_key(v) for v in selected}
        strict = bool(relevant & got)
        file_hit = bool({v.split("#")[0] for v in relevant} & {v.split("#")[0] for v in got})
        rows.append({"case_id":case["id"], "query":case.get("query"),
            "relevant_ids":case.get("relevant_ids", []),
            "retrieved":[{"id":v,"rank":i+1,"normalized_key":ref_key(v)} for i,v in enumerate(selected)],
            "strict_hit":strict,"file_hit":file_hit,
            "retrieval_status":"ok" if case["id"] in results else "missing_result"})
    strict=sum(row["strict_hit"] for row in rows)
    files=sum(row["file_hit"] for row in rows)
    total=len(evidence)
    report={"schema_version":"t7-retrieval-report-v2","dataset_hash":dataset_hash(items),
        "top_k":top_k,"total":total,"strict_hit":strict,"strict_hit_at_k":strict/total,
        "file_level_hit":files,"file_level_hit_at_k":files/total,
        "counts":{"total":len(items),"evidence_usable":total,
            "evidence_blocked":sum(c.get("type")=="evidence" and c.get("status")=="blocked" for c in items),
            "refuse":sum(c.get("type")=="refuse" for c in items)},
        "complete":all(row["retrieval_status"]=="ok" for row in rows),
        "activation_evaluated":False,"refuse_behavior":"not_run",
        "key_policy":"legacy_ref_key_v1_duplicate_anchor_equivalence_not_reaudited",
        "cases":rows}
    if top_k==5:
        report.update(strict_hit_at_5=strict/total,file_level_hit_at_5=files/total)
    return report
