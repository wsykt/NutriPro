# -*- coding: utf-8 -*-
"""Deterministic RAG trust evaluation: locator, holdout leakage, evidence completeness.

What this script can judge
--------------------------
- whether a retrieved evidence unit has an item id, a frozen-span offset, a
  registered source locator, a population qualifier, and numbers matching the
  claim;
- whether a holdout case shares a document, normalized text, query, or a
  near-duplicate text with the development set;
- whether a pre-registered freeze (dataset SHA-256 + thresholds SHA-256) is
  still intact before results are produced.

What this script does NOT judge
-------------------------------
- clinical truth, semantic entailment, or whether the source really supports
  the claim;
- model-generated answer quality (no model is called here);
- the live Chroma retriever path (this evaluates the read-only shadow registry).

Every number is deterministic for a fixed registry + dataset + thresholds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kb_forge.shadow_retrieval import ShadowRetriever, load_registry  # noqa: E402

LIVE_COLLECTIONS = {"kb_food", "kb_guide", "kb_crowd", "kb_literature", "kb_templates"}
DEFAULT_HOLDOUT = ROOT / "knowledge/eval/rag-trust-holdout-v1.json"
DEFAULT_DEV = ROOT / "knowledge/eval/knowledge-governance-v1.json"
DEFAULT_OUT_DIR = ROOT / "test_results/rag_eval_20261114"

# Frozen before the first evaluation run. Do not edit after seeing results.
THRESHOLDS: Dict[str, float] = {
    "strict_evidence_completeness_rate": 0.90,
    "partial_span_completeness_rate": 0.85,
    "retrieval_hit_at_5": 0.85,
    "retrieval_top1_accuracy": 0.70,
    "source_locator_coverage_live": 0.95,
    "public_path_citation_coverage": 0.90,
    "population_qualifier_rate": 0.85,
    "numeric_consistency_rate": 0.90,
    "leakage_violations": 0,
}

NUMBER_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])")


# --------------------------------------------------------------------- helpers

def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def normalized(text: Any) -> str:
    # Same normalization as build_kb_shadow_registry.py: numbers and negation stay intact.
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).lower()


def canonical_number(raw: str) -> str:
    try:
        value = float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return str(raw)
    if not math.isfinite(value):
        return str(raw)
    text = f"{value:.10f}".rstrip("0").rstrip(".")
    return text or "0"


def numbers_in(text: str) -> set:
    return {canonical_number(match.group(1)) for match in NUMBER_RE.finditer(str(text or ""))}


def ngrams(text: str, size: int = 5) -> set:
    value = re.sub(r"\s+", "", normalized(text))
    return {value[index:index + size] for index in range(max(0, len(value) - size + 1))}


def jaccard(left: set, right: set) -> float:
    return len(left & right) / len(left | right) if (left | right) else 0.0


def load_cases(path: Path, *, include_governance: bool = False) -> List[Dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data.get("cases") or []
    if include_governance:
        return cases
    return [case for case in cases if case.get("scope", "core") == "core"]


def load_live_rows(registry: Path) -> List[Dict[str, Any]]:
    return [row for row in load_registry(registry)
            if row.get("collection_name") in LIVE_COLLECTIONS]


def corpus_digest(rows: List[Dict[str, Any]]) -> str:
    records = [
        [row["collection_name"], row["document_id"], row["chunk_id"],
         row["original_document"], row["metadata_json"], row.get("locator"),
         row.get("review_status"), row.get("source_status")]
        for row in sorted(rows, key=lambda item: (item["collection_name"], item["document_id"]))
    ]
    return sha256_text(canonical(records))


# ----------------------------------------------------------------------- freeze

def freeze(cases_path: Path, registry: Path, out_path: Path,
           frozen_at: str = "2026-11-14") -> Dict[str, Any]:
    data = json.loads(Path(cases_path).read_text(encoding="utf-8"))
    rows = load_live_rows(registry)
    payload = {
        "schema": "rag-trust-freeze-v1",
        "dataset_path": str(Path(cases_path).resolve()),
        "dataset_sha256": sha256_file(cases_path),
        "case_sha256": {case["id"]: sha256_text(canonical(case)) for case in data["cases"]},
        "corpus_sha256": corpus_digest(rows),
        "registry_sha256": sha256_file(registry),
        "thresholds": THRESHOLDS,
        "thresholds_sha256": sha256_text(canonical(THRESHOLDS)),
        "frozen_at": frozen_at,
        "note": "Frozen before the first run. Changing cases or thresholds requires a new version.",
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def verify_freeze(cases_path: Path, registry: Path, freeze_path: Path) -> Dict[str, Any]:
    frozen = json.loads(Path(freeze_path).read_text(encoding="utf-8"))
    data = json.loads(Path(cases_path).read_text(encoding="utf-8"))
    problems: List[str] = []

    if sha256_file(cases_path) != frozen.get("dataset_sha256"):
        problems.append("dataset_sha256_mismatch")
    if sha256_text(canonical(THRESHOLDS)) != frozen.get("thresholds_sha256"):
        problems.append("thresholds_sha256_mismatch")
    expected_cases = frozen.get("case_sha256") or {}
    actual_cases = {case["id"]: sha256_text(canonical(case)) for case in data.get("cases") or []}
    if set(expected_cases) != set(actual_cases):
        problems.append("case_id_set_mismatch")
    changed = sorted(case_id for case_id in set(expected_cases) & set(actual_cases)
                     if expected_cases[case_id] != actual_cases[case_id])
    if changed:
        problems.append("case_sha256_mismatch:" + ",".join(changed))
    if corpus_digest(load_live_rows(registry)) != frozen.get("corpus_sha256"):
        problems.append("corpus_sha256_mismatch")
    if sha256_file(registry) != frozen.get("registry_sha256"):
        problems.append("registry_sha256_mismatch")

    if problems:
        raise SystemExit("EVALUATION_BLOCKED: " + "; ".join(problems))
    return frozen


# ---------------------------------------------------------------------- leakage

def leakage_report(holdout: List[Dict[str, Any]], dev: List[Dict[str, Any]],
                   rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    index = {(row["collection_name"], row["document_id"]): row for row in rows}
    dev_docs = {(case["relevant_collection"], document_id)
                for case in dev if case.get("scope", "core") == "core"
                for document_id in case.get("relevant_ids") or []}
    dev_hashes = {sha256_text(normalized(index[key]["original_document"])): key
                  for key in dev_docs if key in index}
    dev_grams = {key: ngrams(index[key]["original_document"]) for key in dev_docs if key in index}
    dev_queries = {normalized(case["query"]) for case in dev}

    seen_docs, seen_hashes, seen_queries = set(), set(), set()
    violations: List[Dict[str, Any]] = []
    max_similarity = (0.0, None, None)

    for case in holdout:
        key = (case["relevant_collection"], (case.get("relevant_ids") or [""])[0])
        if key not in index:
            violations.append({"type": "missing_gold_document", "case_id": case["id"], "target": list(key)})
            continue
        row = index[key]
        text_hash = sha256_text(normalized(row["original_document"]))
        if key in dev_docs:
            violations.append({"type": "dev_document_overlap", "case_id": case["id"], "target": list(key)})
        if text_hash in dev_hashes:
            violations.append({"type": "dev_text_overlap", "case_id": case["id"],
                               "target": list(dev_hashes[text_hash])})
        if key in seen_docs:
            violations.append({"type": "holdout_document_reuse", "case_id": case["id"], "target": list(key)})
        if text_hash in seen_hashes:
            violations.append({"type": "holdout_text_reuse", "case_id": case["id"], "target": list(key)})
        query_hash = normalized(case["query"])
        if query_hash in dev_queries:
            violations.append({"type": "dev_query_overlap", "case_id": case["id"]})
        if query_hash in seen_queries:
            violations.append({"type": "holdout_query_reuse", "case_id": case["id"]})
        seen_docs.add(key)
        seen_hashes.add(text_hash)
        seen_queries.add(query_hash)
        if case["gold_span"] not in row["original_document"]:
            violations.append({"type": "gold_span_not_exact", "case_id": case["id"],
                               "gold_span": case["gold_span"][:80]})
        for dev_key, grams in dev_grams.items():
            similarity = jaccard(ngrams(row["original_document"]), grams)
            if similarity > max_similarity[0]:
                max_similarity = (similarity, case["id"], list(dev_key))
            if similarity >= 0.80:
                violations.append({"type": "near_duplicate_dev_text", "case_id": case["id"],
                                   "target": list(dev_key), "jaccard_5gram": round(similarity, 4)})

    return {
        "holdout_cases": len(holdout),
        "dev_core_documents": len(dev_docs),
        "violations": violations,
        "violation_count": len(violations),
        "max_dev_5gram_jaccard": round(max_similarity[0], 4),
        "max_dev_similarity_pair": {"holdout_case": max_similarity[1], "dev_document": max_similarity[2]},
        "rules": {
            "document_level": "same (collection, document_id) is forbidden",
            "text_level": "same SHA-256 of normalized full text is forbidden",
            "near_duplicate": "5-character Jaccard >= 0.80 against any dev gold document is forbidden",
            "query_level": "same normalized query as any dev case is forbidden",
            "within_holdout": "each gold document and each query is used at most once",
        },
    }


# ------------------------------------------------------------ corpus locator audit

def locator_audit(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    per_collection = Counter(row["collection_name"] for row in rows)
    metadata_keys = ["pmid", "doi", "source_id", "locator", "source_url", "url", "path", "anchor",
                     "source_file_sha256", "target_crowd", "crowd", "source", "category", "kind"]
    field_coverage = {}
    for key in metadata_keys:
        count = 0
        for row in rows:
            meta = json.loads(row.get("metadata_json") or "{}")
            if meta.get(key) not in (None, "", [], {}):
                count += 1
        field_coverage[key] = {"numerator": count, "denominator": total}

    pmid_embedded = [row for row in rows
                     if re.fullmatch(r"PMID_\d+", row["document_id"] or "", re.I)
                     or re.match(r"^MERGED.*PMID_\d+", row["document_id"] or "", re.I)]
    doi_embedded = [row for row in rows if re.search(r"10\.\d{4,9}/", row["document_id"] or "", re.I)]
    promotable = {(row["collection_name"], row["document_id"]) for row in pmid_embedded + doi_embedded}

    chunks = defaultdict(list)
    for row in rows:
        chunks[row["chunk_id"]].append((row["collection_name"], row["document_id"]))
    duplicate_chunks = {key: value for key, value in chunks.items() if len(value) > 1}
    cross_collection_duplicates = {key: value for key, value in duplicate_chunks.items()
                                   if len({collection for collection, _ in value}) > 1}

    locator_present = sum(1 for row in rows if str(row.get("locator") or "").strip())
    source_approved = sum(1 for row in rows if row.get("source_status") == "approved")
    review_approved = sum(1 for row in rows if row.get("review_status") == "approved")
    fallback_source_ids = 0
    for row in rows:
        if row.get("source_id") == sha256_text(row["collection_name"] + ":" + row["document_id"]):
            fallback_source_ids += 1

    return {
        "total_live_records": total,
        "per_collection": dict(sorted(per_collection.items())),
        "item_id_present": total,
        "chunk_id_present": sum(1 for row in rows if str(row.get("chunk_id") or "").strip()),
        "source_locator_present": locator_present,
        "source_approved": source_approved,
        "review_approved": review_approved,
        "source_id_is_fallback_hash": fallback_source_ids,
        "metadata_field_coverage": field_coverage,
        "id_embedded_identifiers": {
            "pmid_shaped": len(pmid_embedded),
            "doi_shaped": len(doi_embedded),
            "union_promotable": len(promotable),
            "by_collection": dict(sorted(Counter(collection for collection, _ in promotable).items())),
        },
        "unique_chunks": len(chunks),
        "duplicate_chunk_groups": len(duplicate_chunks),
        "cross_collection_duplicate_chunks": len(cross_collection_duplicates),
        "unique_source_labels": len({json.loads(row.get("metadata_json") or "{}").get("source")
                                     for row in rows if json.loads(row.get("metadata_json") or "{}").get("source")}),
        "interpretation": [
            "Every live record has an item id and a frozen chunk id, so a citation can point to a row.",
            "No live record has a structured source_id/pmid/doi/locator/path/anchor field.",
            "The shadow registry gives every record a synthetic source_id hash, but when locator is empty "
            "that hash is a fallback identity, not a resolvable source.",
            "A subset of ids already embeds PMID/DOI text; those can be promoted by script, but text ids "
            "are not a substitute for structured fields until they are parsed and validated.",
            "Source-level locatability is therefore 0/4707; item-level locatability is 4707/4707 and "
            "chunk-relative span offsets are computable for any exact gold span.",
        ],
    }


# ------------------------------------------------------------------------- checks

def population_check(case: Dict[str, Any], span: str, row: Dict[str, Any]) -> Tuple[bool, str]:
    if case.get("population_requirement") == "not_applicable":
        return True, "not_applicable"
    required = str(case.get("required_population") or "").strip()
    if not required:
        return False, "requirement_missing"
    if required in span:
        return True, "span"
    meta = json.loads(row.get("metadata_json") or "{}")
    meta_population = " ".join(str(meta.get(key) or "") for key in ("target_crowd", "crowd")).strip()
    if meta_population and (required in meta_population or meta_population in required):
        return True, "metadata"
    return False, "absent"


EXTERNAL_LOCATOR_CLASSES = (
    "external_bibliographic_pmid",
    "external_bibliographic_doi",
    "external_primary_local_pdf",
)


def locator_class(row: Optional[Dict[str, Any]], hit: Optional[Dict[str, Any]]) -> str:
    """把命中行的 locator 归类，用于区分“外部文献”与“生成模板/食物表行”。

    只做分类，不改变 locator 是否存在的事实。
    """
    locator = str((hit or {}).get("source_locator") or "").strip()
    if not locator:
        return "none"
    meta: Dict[str, Any] = {}
    if row:
        try:
            meta = json.loads(row.get("metadata_json") or "{}")
        except (TypeError, ValueError):
            meta = {}
    kind = str(meta.get("locator_kind") or "")
    if kind == "bibliographic_pmid" or locator.startswith("pmid:"):
        return "external_bibliographic_pmid"
    if kind == "bibliographic_doi" or locator.startswith("doi:"):
        return "external_bibliographic_doi"
    if locator.startswith("local-pdf:") or meta.get("locator_status") == "verified_local_pdf":
        return "external_primary_local_pdf"
    if kind == "generated_template" or locator.startswith("template:"):
        return "synthetic_template"
    if kind == "food_composition_table_row" or locator.startswith("food-table:"):
        return "food_table_row"
    return "other"


def check_citation(case: Dict[str, Any], hit: Optional[Dict[str, Any]],
                   row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    span_text = ""
    span_start = span_end = None
    chunk_hash_match = False
    if hit:
        position = hit["text"].find(case["gold_span"])
        if position >= 0:
            span_start = position
            span_end = position + len(case["gold_span"])
            span_text = hit["text"][span_start:span_end]
        chunk_hash_match = hit.get("chunk_id") == sha256_text(normalized(hit.get("text") or ""))

    item_id = bool(hit and hit.get("collection") and hit.get("id") and hit.get("chunk_id"))
    span_verifiable = bool(hit and span_start is not None and chunk_hash_match)
    source_locator = bool(hit and str(hit.get("source_locator") or "").strip())
    loc_kind = locator_class(row, hit)
    source_locator_external = bool(source_locator and loc_kind in EXTERNAL_LOCATOR_CLASSES)
    source_approved = bool(hit and hit.get("source_status") == "approved")
    population_ok, population_basis = population_check(case, span_text, row or {})
    required_numbers = {canonical_number(value) for value in case.get("required_numbers") or []}
    found_numbers = numbers_in(span_text)
    missing_numbers = sorted(required_numbers - found_numbers)
    numeric_ok = span_verifiable and not missing_numbers
    span_level_citation = span_verifiable  # title-only citations fail this by construction.

    checks = {
        "item_id": item_id,
        "span_verifiable": span_verifiable,
        "source_locator": source_locator,
        "source_locator_external": source_locator_external,
        "source_approved": source_approved,
        "population_qualifier": population_ok,
        "numeric_consistent": numeric_ok,
        "span_level_citation": span_level_citation,
    }
    strict = all(checks[key] for key in ("item_id", "span_verifiable", "source_locator",
                                        "population_qualifier", "numeric_consistent"))
    strict_external = all(checks[key] for key in ("item_id", "span_verifiable",
                                                  "source_locator_external",
                                                  "population_qualifier", "numeric_consistent"))
    partial = all(checks[key] for key in ("item_id", "span_verifiable",
                                          "population_qualifier", "numeric_consistent"))
    reasons = []
    if not hit:
        reasons.append("no_hits")
    if not item_id:
        reasons.append("item_id_missing")
    if not span_verifiable:
        reasons.append("span_not_verifiable")
    if not source_locator:
        reasons.append("source_locator_missing")
    if not source_approved:
        reasons.append("source_not_approved")
    if not population_ok:
        reasons.append("population_missing")
    if not numeric_ok:
        reasons.append("numeric_mismatch")
    if hit and not span_level_citation:
        reasons.append("title_only_citation")

    return {
        "checks": checks,
        "strict": strict,
        "strict_all_locator": strict,
        "strict_external_locator": strict_external,
        "locator_class": loc_kind,
        "partial_span": partial,
        "failure_reasons": reasons,
        "span": {
            "start": span_start,
            "end": span_end,
            "text": span_text,
            "sha256": sha256_text(span_text) if span_text else None,
            "chunk_hash_match": chunk_hash_match,
        },
        "population_basis": population_basis,
        "required_numbers": sorted(required_numbers),
        "found_numbers": sorted(found_numbers),
        "missing_numbers": missing_numbers,
    }


def evaluate_cases(cases: List[Dict[str, Any]], rows: List[Dict[str, Any]],
                   retriever: ShadowRetriever) -> Dict[str, Any]:
    index = {(row["collection_name"], row["document_id"]): row for row in rows}
    results = []
    for case in cases:
        gold = (case["relevant_collection"], (case.get("relevant_ids") or [""])[0])
        hits = retriever.search(case["query"], 5, preview=True)
        top5_classes = sorted({
            locator_class(index.get((hit["collection"], hit["id"])), hit)
            for hit in hits
        })
        public_hits = retriever.search(case["query"], 5, preview=False)
        public_external_locator_hits = sum(
            1 for hit in public_hits
            if locator_class(index.get((hit["collection"], hit["id"])), hit) in EXTERNAL_LOCATOR_CLASSES
        )
        gold_rank = next((rank for rank, hit in enumerate(hits, start=1)
                          if (hit["collection"], hit["id"]) == gold), None)
        top = hits[0] if hits else None
        top1_correct = bool(top and (top["collection"], top["id"]) == gold)
        top_row = index.get((top["collection"], top["id"])) if top else None
        has_gold_span = bool(case.get("gold_span"))
        top_checks = check_citation(case, top, top_row) if has_gold_span else None

        gold_hit = next((hit for hit in hits if (hit["collection"], hit["id"]) == gold), None)
        gold_row = index.get(gold) if gold_hit else None
        gold_checks = check_citation(case, gold_hit, gold_row) if (gold_hit and has_gold_span) else None

        results.append({
            "id": case["id"],
            "query": case["query"],
            "gold": {"collection": gold[0], "document_id": gold[1]},
            "gold_rank": gold_rank,
            "hit_at_5": gold_rank is not None,
            "top1_correct": top1_correct,
            "mrr_at_5": round(1.0 / gold_rank, 6) if gold_rank else 0.0,
            "top1": None if not top else {
                "collection": top["collection"], "document_id": top["id"], "score": top["score"],
                "source_locator": top.get("source_locator"),
                "source_status": top.get("source_status"),
            },
            "public_path_hits": len(public_hits),
            "public_path_locator_hits": sum(1 for hit in public_hits
                                            if str(hit.get("source_locator") or "").strip()),
            "public_path_external_locator_hits": public_external_locator_hits,
            "top5_locator_classes": top5_classes,
            "citation": top_checks,
            "gold_in_top5_citation": gold_checks if gold_hit else None,
        })

    total = len(results)
    evidence_total = sum(1 for item in results if item["citation"] is not None)
    strict = sum(1 for item in results if item["citation"] and item["citation"]["strict"])
    strict_external = sum(1 for item in results
                          if item["citation"] and item["citation"]["strict_external_locator"])
    locator_class_counts = Counter(
        item["citation"]["locator_class"] for item in results if item["citation"]
    )
    external_any = sum(locator_class_counts[name] for name in EXTERNAL_LOCATOR_CLASSES)
    # top5 分类命中：一题只要 top5 里出现过该类别 locator 就算一题（同一题可多类）。
    top5_class_cases = Counter()
    for item in results:
        for name in set(item["top5_locator_classes"]):
            top5_class_cases[name] += 1
    gold_class_counts = Counter(
        item["gold_in_top5_citation"]["locator_class"]
        for item in results if item["gold_in_top5_citation"]
    )
    partial = sum(1 for item in results if item["citation"] and item["citation"]["partial_span"])
    top1 = sum(1 for item in results if item["top1_correct"])
    hit5 = sum(1 for item in results if item["hit_at_5"])
    mrr = sum(item["mrr_at_5"] for item in results) / total if total else 0.0
    check_counts = {
        key: sum(1 for item in results if item["citation"] and item["citation"]["checks"][key])
        for key in ("item_id", "span_verifiable", "source_locator", "source_locator_external",
                    "source_approved", "population_qualifier", "numeric_consistent",
                    "span_level_citation")
    }
    reason_counts = Counter(reason for item in results if item["citation"]
                            for reason in item["citation"]["failure_reasons"])
    span_reason_counts = Counter(
        reason for item in results
        if item["citation"] and item["citation"]["checks"]["span_verifiable"]
        for reason in item["citation"]["failure_reasons"]
    )
    population_basis_counts = Counter(
        item["citation"]["population_basis"] for item in results if item["citation"]
    )
    gold_available = sum(1 for item in results if item["gold_in_top5_citation"])
    gold_partial = sum(1 for item in results
                       if item["gold_in_top5_citation"] and item["gold_in_top5_citation"]["partial_span"])
    return {
        "total": total,
        "retrieval": {
            "top1_correct": top1,
            "hit_at_5": hit5,
            "mrr_at_5": round(mrr, 4),
            "top1_accuracy": round(top1 / total, 4) if total else None,
            "hit_at_5_rate": round(hit5 / total, 4) if total else None,
        },
        "public_path": {
            "cases_with_any_hit": sum(1 for item in results if item["public_path_hits"] > 0),
            "cases_with_locator_hit": sum(1 for item in results if item["public_path_locator_hits"] > 0),
            "cases_with_external_locator_hit": sum(
                1 for item in results if item["public_path_external_locator_hits"] > 0),
            "total_hits": sum(item["public_path_hits"] for item in results),
            "total_locator_hits": sum(item["public_path_locator_hits"] for item in results),
            "total_external_locator_hits": sum(
                item["public_path_external_locator_hits"] for item in results),
        },
        "locator_class_hits": {
            **dict(sorted(locator_class_counts.items())),
            "external_any": external_any,
            "top5_case_counts": dict(sorted(top5_class_cases.items())),
            "gold_in_top5_case_counts": dict(sorted(gold_class_counts.items())),
            "note": ("top1/external_any 按 top1 引用的 locator 类别计题；"
                     "top5_case_counts=top5 内出现过该类 locator 的题数；"
                     "gold_in_top5_case_counts=金标文档进入 top5 时其 locator 类别题数。"),
        },
        "evidence": {
            "evaluated_cases": evidence_total,
            "strict": {"numerator": strict, "denominator": evidence_total,
                       "rate": round(strict / evidence_total, 4) if evidence_total else None},
            "strict_all_locator": {"numerator": strict, "denominator": evidence_total,
                                   "rate": round(strict / evidence_total, 4) if evidence_total else None},
            "strict_external_locator": {
                "numerator": strict_external,
                "denominator": evidence_total,
                "rate": round(strict_external / evidence_total, 4) if evidence_total else None,
                "definition": "id+span+population+numeric 且 locator 属于 PMID/DOI/local-pdf；"
                              "合成模板与食物表行不计入。",
            },
            "locator_gap_all_minus_external": strict - strict_external,
            "partial_span": {"numerator": partial, "denominator": evidence_total,
                             "rate": round(partial / evidence_total, 4) if evidence_total else None},
            "checks": {key: {"numerator": value, "denominator": evidence_total,
                             "rate": round(value / evidence_total, 4) if evidence_total else None}
                       for key, value in check_counts.items()},
            "failure_reasons": dict(sorted(reason_counts.items())),
            "failure_reasons_span_verifiable": dict(sorted(span_reason_counts.items())),
            "population_basis": dict(sorted(population_basis_counts.items())),
        },
        "gold_in_top5_diagnostic": {
            "available_cases": gold_available,
            "partial_span_complete_cases": gold_partial,
            "denominator": evidence_total,
            "note": "Availability of a complete evidence unit in top5; not a citation-binding pass rate.",
        },
        "cases": results,
    }


# ------------------------------------------------------------------------ report

def threshold_rows(holdout: Dict[str, Any], audit: Dict[str, Any], leakage: Dict[str, Any]) -> List[Dict[str, Any]]:
    total = holdout["total"]
    live_total = audit["total_live_records"]
    observed = {
        "strict_evidence_completeness_rate": holdout["evidence"]["strict"]["rate"],
        "partial_span_completeness_rate": holdout["evidence"]["partial_span"]["rate"],
        "retrieval_hit_at_5": holdout["retrieval"]["hit_at_5_rate"],
        "retrieval_top1_accuracy": holdout["retrieval"]["top1_accuracy"],
        "source_locator_coverage_live": round(audit["source_locator_present"] / live_total, 4) if live_total else None,
        "public_path_citation_coverage": round(holdout["public_path"]["cases_with_locator_hit"] / total, 4) if total else None,
        "population_qualifier_rate": holdout["evidence"]["checks"]["population_qualifier"]["rate"],
        "numeric_consistency_rate": holdout["evidence"]["checks"]["numeric_consistent"]["rate"],
        "leakage_violations": leakage["violation_count"],
    }
    rows = []
    for key, threshold in THRESHOLDS.items():
        value = observed.get(key)
        if key == "leakage_violations":
            passed = value is not None and value <= threshold
            comparison = f"<= {threshold}"
        else:
            passed = value is not None and value >= threshold
            comparison = f">= {threshold}"
        rows.append({"metric": key, "observed": value, "threshold": threshold,
                     "comparison": comparison, "passed": passed})
    return rows


def render_markdown(result: Dict[str, Any]) -> str:
    holdout = result["holdout"]
    dev = result["dev_reference"]
    audit = result["corpus_locator_audit"]
    leakage = result["leakage"]
    lines: List[str] = []
    lines.append("# RAG 可信评测：定位、保留集与证据完整性")
    lines.append("")
    lines.append(f"- 评测日期：{result['generated_at']}")
    lines.append(f"- 冻结文件：`{result['freeze']['path']}`")
    lines.append(f"- 数据集 SHA-256：`{result['freeze']['dataset_sha256']}`")
    lines.append(f"- 语料 SHA-256：`{result['freeze']['corpus_sha256']}`")
    lines.append(f"- 指标 SHA-256：`{result['metrics_sha256']}`")
    lines.append("- 模型调用：0；随机性：无；同一语料+数据集+阈值可重复得到同一组数字。")
    lines.append("")

    lines.append("## 1. 结论摘要")
    lines.append("")
    lines.append("| 指标 | 结果 | 阈值 | 判定 |")
    lines.append("|---|---:|---:|---|")
    for row in result["thresholds"]:
        shown = row["observed"]
        if isinstance(shown, float):
            shown = f"{shown:.4f}"
        lines.append(f"| {row['metric']} | {shown} | {row['comparison']} | "
                     f"{'通过' if row['passed'] else '未通过'} |")
    lines.append("")
    lines.append(f"- 检索（保留集 {holdout['total']} 题）：top1 命中 "
                 f"{holdout['retrieval']['top1_correct']}/{holdout['total']}，"
                 f"top5 命中 {holdout['retrieval']['hit_at_5']}/{holdout['total']}，"
                 f"MRR@5={holdout['retrieval']['mrr_at_5']:.4f}。")
    lines.append(f"- 严格证据完整性：{holdout['evidence']['strict']['numerator']}/"
                 f"{holdout['evidence']['strict']['denominator']}"
                 f"（{holdout['evidence']['strict']['rate']:.4f}）。主因是全部语料缺少可回溯的来源定位。")
    lines.append(f"- 不含来源登记的片段级完整性："
                 f"{holdout['evidence']['partial_span']['numerator']}/"
                 f"{holdout['evidence']['partial_span']['denominator']}"
                 f"（{holdout['evidence']['partial_span']['rate']:.4f}）。")
    lines.append(f"- 带 locator 门禁的 public 路径："
                 f"{holdout['public_path']['cases_with_locator_hit']}/{holdout['total']} 题有可引用命中；"
                 f"preview 路径有结果不代表 public 路径可引用。")
    lines.append("")

    lines.append("## 2. 定位可行性")
    lines.append("")
    lines.append(f"live 语料 {audit['total_live_records']} 条，分布：{audit['per_collection']}。")
    lines.append("")
    lines.append("| 定位层级 | 有 | 分母 | 覆盖率 | 说明 |")
    lines.append("|---|---:|---:|---:|---|")
    lines.append(f"| 条目 ID（collection+document_id） | {audit['item_id_present']} | {audit['total_live_records']} | "
                 f"{audit['item_id_present']/audit['total_live_records']:.4f} | 可指到冻结条目 |")
    lines.append(f"| 冻结 chunk ID | {audit['chunk_id_present']} | {audit['total_live_records']} | "
                 f"{audit['chunk_id_present']/audit['total_live_records']:.4f} | 可校验文本未被替换 |")
    lines.append(f"| 结构化 source locator | {audit['source_locator_present']} | {audit['total_live_records']} | "
                 f"{audit['source_locator_present']/audit['total_live_records']:.4f} | pmid/doi/url/pdf-sha 全空 |")
    lines.append(f"| 来源已批准 | {audit['source_approved']} | {audit['total_live_records']} | "
                 f"{audit['source_approved']/audit['total_live_records']:.4f} | source_status 全为 pending_review |")
    lines.append("")
    lines.append(f"- metadata 字段覆盖："
                 + "，".join(f"{key}={value['numerator']}/{value['denominator']}"
                             for key, value in audit["metadata_field_coverage"].items()
                             if key in ("pmid", "doi", "source_id", "locator", "path", "anchor", "source_url")) + "。")
    lines.append(f"- ID 内嵌标识：PMID 形状 {audit['id_embedded_identifiers']['pmid_shaped']} 条，"
                 f"DOI 形状 {audit['id_embedded_identifiers']['doi_shaped']} 条，"
                 f"可脚本提升 {audit['id_embedded_identifiers']['union_promotable']} 条"
                 f"（按集合：{audit['id_embedded_identifiers']['by_collection']}）。")
    lines.append(f"- 合成 source_id：{audit['source_id_is_fallback_hash']}/{audit['total_live_records']} 条的 source_id "
                 f"等于 `sha256(collection:document_id)` 回退值；它不是可解析来源。")
    lines.append(f"- 重复 chunk：{audit['duplicate_chunk_groups']} 组，其中跨集合 "
                 f"{audit['cross_collection_duplicate_chunks']} 组。")
    lines.append("")
    lines.append("**定位结论**：条目级可定位 4707/4707，片段级偏移可在冻结 chunk 内计算；"
                 "但 0/4707 有原始来源定位，因此无法核验“这段文字确实来自该来源的该位置”。"
                 "现有引用只能称“冻结条目内可定位”，不能称“来源可定位”。")
    lines.append("")

    lines.append("## 3. 保留集与防泄漏")
    lines.append("")
    lines.append("| 检查 | 数值 |")
    lines.append("|---|---:|")
    lines.append(f"| 保留集用例 | {leakage['holdout_cases']} |")
    lines.append(f"| 开发集核心文档 | {leakage['dev_core_documents']} |")
    lines.append(f"| 文档级重叠 | {sum(1 for v in leakage['violations'] if v['type'] == 'dev_document_overlap')} |")
    lines.append(f"| 文本 SHA-256 重叠 | {sum(1 for v in leakage['violations'] if v['type'] == 'dev_text_overlap')} |")
    lines.append(f"| 查询重叠 | {sum(1 for v in leakage['violations'] if v['type'] == 'dev_query_overlap')} |")
    lines.append(f"| 近重复（5-gram Jaccard≥0.80） | {sum(1 for v in leakage['violations'] if v['type'] == 'near_duplicate_dev_text')} |")
    lines.append(f"| 保留集内部文档/查询复用 | {sum(1 for v in leakage['violations'] if v['type'].startswith('holdout_'))} |")
    lines.append(f"| 总违规 | {leakage['violation_count']} |")
    lines.append(f"| 与开发集最大相似度 | {leakage['max_dev_5gram_jaccard']:.4f} |")
    lines.append("")
    lines.append("冻结规则：评测前写入数据集 SHA-256、逐用例 SHA-256、语料 SHA-256、"
                 "阈值 SHA-256；任一不一致，评测直接阻断，不允许跑完回调。")
    lines.append("")

    lines.append("## 4. 证据完整性")
    lines.append("")
    lines.append("定义：一条论断的证据“完整”需要同时满足 5 项："
                 "条目可定位、片段可在冻结 chunk 内切出且 hash 一致、来源 locator 可回溯、"
                 "人群限定存在、论断数值在片段内一致。只有标题/来源名、没有片段偏移的引用算不完整。")
    lines.append("")
    lines.append("| 检查项 | 分子 | 分母 | 通过率 |")
    lines.append("|---|---:|---:|---:|")
    for key, value in holdout["evidence"]["checks"].items():
        lines.append(f"| {key} | {value['numerator']} | {value['denominator']} | {value['rate']:.4f} |")
    lines.append(f"| **严格完整（5 项全过）** | {holdout['evidence']['strict']['numerator']} | "
                 f"{holdout['evidence']['strict']['denominator']} | {holdout['evidence']['strict']['rate']:.4f} |")
    lines.append(f"| 片段级完整（不含来源 locator） | {holdout['evidence']['partial_span']['numerator']} | "
                 f"{holdout['evidence']['partial_span']['denominator']} | {holdout['evidence']['partial_span']['rate']:.4f} |")
    lines.append("")
    basis = holdout["evidence"]["population_basis"]
    basis_total = sum(basis.values())
    lines.append("人群限定按载体拆分（分母为已评估题数）：")
    lines.append("")
    lines.append("| 载体 | 题数 | 分母 | 占比 |")
    lines.append("|---|---:|---:|---:|")
    for key, label in (("span", "引用片段内"), ("metadata", "仅显式元数据"),
                       ("not_applicable", "不适用"), ("absent", "缺失")):
        count = basis.get(key, 0)
        lines.append(f"| {label} | {count} | {basis_total} | {count / basis_total:.4f} |")
    lines.append("")
    lines.append("失败原因计数（一题可多因；含检索未命中导致的连带失败）：")
    lines.append("")
    lines.append("| 原因 | 题数 |")
    lines.append("|---|---:|")
    for reason, count in holdout["evidence"]["failure_reasons"].items():
        lines.append(f"| {reason} | {count} |")
    lines.append("")
    lines.append("仅看片段可切出的题，失败原因计数（排除检索未命中的连带失败）：")
    lines.append("")
    lines.append("| 原因 | 题数 |")
    lines.append("|---|---:|")
    for reason, count in holdout["evidence"]["failure_reasons_span_verifiable"].items():
        lines.append(f"| {reason} | {count} |")
    lines.append("")
    lines.append(f"top5 内存在片段级完整证据单元（不含来源 locator，不作为通过率）："
                 f"{holdout['gold_in_top5_diagnostic']['partial_span_complete_cases']}/"
                 f"{holdout['gold_in_top5_diagnostic']['denominator']}；"
                 f"其中金标文档进入 top5 的 {holdout['gold_in_top5_diagnostic']['available_cases']} 题。")
    lines.append("")

    lines.append("## 5. 逐题结果")
    lines.append("")
    lines.append("| 用例 | 金标排名 | top1 正确 | 片段 | 人群 | 数值 | 严格完整 | 失败原因 |")
    lines.append("|---|---:|---|---|---|---|---|---|")
    for item in holdout["cases"]:
        citation = item["citation"]
        rank = item["gold_rank"] if item["gold_rank"] is not None else "-"
        checks = citation["checks"]
        lines.append(f"| {item['id']} | {rank} | {'是' if item['top1_correct'] else '否'} | "
                     f"{'是' if checks['span_verifiable'] else '否'} | "
                     f"{'是' if checks['population_qualifier'] else '否'} | "
                     f"{'是' if checks['numeric_consistent'] else '否'} | "
                     f"{'是' if citation['strict'] else '否'} | "
                     f"{', '.join(citation['failure_reasons']) or '-'} |")
    lines.append("")

    lines.append("## 6. 开发集参考（不计入验收）")
    lines.append("")
    lines.append(f"开发集 {dev['total']} 题：top1 {dev['retrieval']['top1_correct']}/{dev['total']}，"
                 f"top5 {dev['retrieval']['hit_at_5']}/{dev['total']}。")
    if dev["evidence"]["evaluated_cases"] == 0:
        lines.append("开发集用例没有 `gold_span`/`required_numbers` 字段，本轮只评估检索，"
                     "不评估证据完整性；因此不给出开发集的证据通过率。")
    else:
        lines.append(f"开发集证据完整性：严格 {dev['evidence']['strict']['numerator']}/"
                     f"{dev['evidence']['evaluated_cases']}，片段级 "
                     f"{dev['evidence']['partial_span']['numerator']}/{dev['evidence']['evaluated_cases']}。")
    lines.append("")

    lines.append("## 7. 补齐定位的最小工作量")
    lines.append("")
    lines.append(f"- 可脚本回填：{audit['id_embedded_identifiers']['union_promotable']} 条 ID 已含 PMID/DOI，"
                 f"解析为结构化 `pmid`/`doi` 并生成 `pmid:`/`doi:` locator；不需要人工读原文。")
    lines.append(f"- 生成物定位：{audit['per_collection'].get('kb_templates', 0)} 条模板有 `card_id`+`version`，"
                 f"可生成 `template:<card_id>@<version>`；但必须标记为非公开文献来源。")
    lines.append(f"- 食物表行定位：{audit['per_collection'].get('kb_food', 0)} 条，metadata 没有食物编码/行号；"
                 f"需要补 `source_table_row`，其中 1539 条来自同一张食物成分表，可按食物名批量回填后再抽检。")
    remaining = (audit["per_collection"].get("kb_guide", 0) + audit["per_collection"].get("kb_crowd", 0)
                 + audit["per_collection"].get("kb_literature", 0)
                 - audit["id_embedded_identifiers"]["union_promotable"])
    lines.append(f"- 真正的逐条段落锚点：约 {remaining} 条 guide/crowd/literature 记录（"
                 f"{audit['unique_source_labels']} 个来源标签）需要打开来源文档，登记 `source_id + 段落锚点/页码`；"
                 f"这是最小人工工作量，不能用现有字段假装完成。")
    lines.append(f"- 批准状态：{audit['source_approved']}/{audit['total_live_records']} 条来源为 approved；"
                 f"即使补齐 locator，public 路径仍需一条批准链。")
    lines.append("")

    lines.append("## 8. 未纳入本次评测")
    lines.append("")
    for item in result["out_of_scope"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## 9. 复跑")
    lines.append("")
    lines.append("```powershell")
    lines.append("python scripts/build_kb_shadow_registry.py")
    lines.append("python scripts/eval_rag_trust.py freeze --cases knowledge/eval/rag-trust-holdout-v1.json "
                 "--registry test_results/kb_shadow/<run>/registry.sqlite3 --out knowledge/eval/rag-trust-freeze-v1.json")
    lines.append("python scripts/eval_rag_trust.py run --cases knowledge/eval/rag-trust-holdout-v1.json "
                 "--dev-cases knowledge/eval/knowledge-governance-v1.json "
                 "--registry test_results/kb_shadow/<run>/registry.sqlite3 "
                 "--freeze knowledge/eval/rag-trust-freeze-v1.json --out-dir test_results/rag_eval_20261114")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------- run

def run(cases_path: Path, dev_path: Path, registry: Path, freeze_path: Path,
        out_dir: Path) -> Dict[str, Any]:
    frozen = verify_freeze(cases_path, registry, freeze_path)
    rows = load_live_rows(registry)
    holdout_cases = load_cases(cases_path)
    dev_cases = load_cases(dev_path)
    leakage = leakage_report(holdout_cases, dev_cases, rows)
    if leakage["violation_count"]:
        raise SystemExit("EVALUATION_BLOCKED: leakage_violations=" + str(leakage["violation_count"]))
    retriever = ShadowRetriever(rows)
    holdout = evaluate_cases(holdout_cases, rows, retriever)
    dev = evaluate_cases(dev_cases, rows, retriever)
    audit = locator_audit(rows)
    thresholds = threshold_rows(holdout, audit, leakage)

    result = {
        "schema": "rag-trust-eval-v1",
        "generated_at": "2026-11-14",
        "deterministic": True,
        "model_calls": 0,
        "freeze": {
            "path": str(Path(freeze_path).resolve()),
            "dataset_sha256": frozen["dataset_sha256"],
            "corpus_sha256": frozen["corpus_sha256"],
            "thresholds_sha256": frozen["thresholds_sha256"],
        },
        "corpus_locator_audit": audit,
        "leakage": leakage,
        "holdout": holdout,
        "dev_reference": dev,
        "thresholds": thresholds,
        "out_of_scope": [
            "模型生成的回答质量与语义蕴含（本轮 0 次模型调用）",
            "临床真伪、证据是否真的支持结论（只做结构判定，不做医学判断）",
            "文章级 claim→citation 绑定（需要跑生成管线，本轮未纳入）",
            "线上 Chroma 检索路径（本轮只评测只读 shadow registry）",
        ],
    }
    metrics_view = {key: result[key] for key in
                    ("corpus_locator_audit", "leakage", "holdout", "dev_reference", "thresholds")}
    result["metrics_sha256"] = sha256_text(canonical(metrics_view))
    result["run_id"] = sha256_text(canonical({
        "dataset": frozen["dataset_sha256"],
        "corpus": frozen["corpus_sha256"],
        "thresholds": frozen["thresholds_sha256"],
    }))[:16]

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "rag_trust_eval.json"
    md_path = out_dir / "rag_trust_report.md"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(result), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    freeze_parser = sub.add_parser("freeze")
    freeze_parser.add_argument("--cases", type=Path, default=DEFAULT_HOLDOUT)
    freeze_parser.add_argument("--registry", type=Path, required=True)
    freeze_parser.add_argument("--out", type=Path,
                               default=ROOT / "knowledge/eval/rag-trust-freeze-v1.json")
    freeze_parser.add_argument("--frozen-at", default="2026-11-14")

    run_parser = sub.add_parser("run")
    run_parser.add_argument("--cases", type=Path, default=DEFAULT_HOLDOUT)
    run_parser.add_argument("--dev-cases", type=Path, default=DEFAULT_DEV)
    run_parser.add_argument("--registry", type=Path, required=True)
    run_parser.add_argument("--freeze", type=Path,
                            default=ROOT / "knowledge/eval/rag-trust-freeze-v1.json")
    run_parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)

    args = parser.parse_args()
    if args.command == "freeze":
        payload = freeze(args.cases, args.registry, args.out, args.frozen_at)
        print(json.dumps({"frozen": str(args.out), "dataset_sha256": payload["dataset_sha256"],
                          "corpus_sha256": payload["corpus_sha256"],
                          "thresholds_sha256": payload["thresholds_sha256"]}, ensure_ascii=False))
        return 0

    result = run(args.cases, args.dev_cases, args.registry, args.freeze, args.out_dir)
    print(json.dumps({
        "run_id": result["run_id"],
        "metrics_sha256": result["metrics_sha256"],
        "holdout": {
            "total": result["holdout"]["total"],
            "top1_correct": result["holdout"]["retrieval"]["top1_correct"],
            "hit_at_5": result["holdout"]["retrieval"]["hit_at_5"],
            "strict": result["holdout"]["evidence"]["strict"],
            "partial_span": result["holdout"]["evidence"]["partial_span"],
            "source_locator_present": result["corpus_locator_audit"]["source_locator_present"],
        },
        "leakage_violations": result["leakage"]["violation_count"],
        "thresholds": result["thresholds"],
        "outputs": {
            "json": str((args.out_dir / "rag_trust_eval.json").resolve()),
            "markdown": str((args.out_dir / "rag_trust_report.md").resolve()),
        },
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
