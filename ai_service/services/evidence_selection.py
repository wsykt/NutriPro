"""Versioned, deterministic citation selection; never reads evaluation answers.

This is a candidate reordering step, not an authorization or entailment verdict.
The caller still applies its existing usage gate before consuming the result.
"""
from __future__ import annotations

from copy import deepcopy
import math
import re
import unicodedata
from typing import Any, Dict, List

from services.knowledge_policy import is_usage_allowed

VERSION = "citation_selection_v1"


def _terms(value: str) -> set:
    value = unicodedata.normalize("NFKC", value).casefold()
    runs = re.findall(r"[\u3400-\u9fff]+|[a-z]{2,}", value)
    return {run[i:i + 2] for run in runs for i in range(max(1, len(run) - 1))}


def _content(hit: Dict[str, Any]) -> str:
    return str(hit.get("content") or hit.get("text") or hit.get("document") or "")


def _metadata(hit: Dict[str, Any]) -> Dict[str, Any]:
    meta = deepcopy(hit.get("metadata") or {})
    # Registry columns are supplied by its trusted adapter, not by the model.
    for name in ("review_status", "source_status", "locator"):
        if name in hit:
            meta[name] = hit[name]
    return meta


def required_population_terms(query: str) -> List[str]:
    """Literal, query-declared patient groups; unknown synonyms are not inferred.

    Conservative recall constraint, not a claim that a record applies clinically.
    These are ordinary surface forms, not a list of diseases from the eval set.
    """
    terms = []
    for match in re.finditer(r"([\u3400-\u9fff]{2,12})(?:患者|病人|人群|居民)", query):
        term = re.sub(r"^(?:(?:请问|对于|针对|关于|哪些|一般的|患有))+", "", match.group(1))
        if term and term not in ("特殊", "一般", "所有", "健康"):
            terms.append(term)
    return sorted(set(terms))


def rank_candidates(query: str, candidates: List[Dict[str, Any]], *,
                    usage: str = "public_citation") -> List[Dict[str, Any]]:
    """Keep every candidate and its score; prefer usable, relevant citations.

    Relevance guard: at least two query bigrams AND >= half the best candidate's
    query coverage. This fixed rule is independent of labels, IDs and answers.
    Unsupported candidates remain visible in diagnostics, never gain permission.
    Stable original ordering is retained within each group.
    """
    query_terms = _terms(query)
    populations = required_population_terms(query)
    overlaps = [len(query_terms & _terms(_content(hit))) for hit in candidates]
    floor = max(2, math.ceil(max(overlaps, default=0) / 2))
    ranked = []
    for index, hit in enumerate(candidates):
        item = deepcopy(hit)
        meta = _metadata(item)
        allowed, decision = is_usage_allowed(
            meta, usage, collection=str(item.get("collection") or item.get("_collection") or ""),
            record_id=str(item.get("id") or item.get("_id") or ""))
        locator = str(item.get("source_locator") or item.get("locator") or meta.get("locator") or "")
        population_missing = [term for term in populations if term not in _content(item)]
        relevant = overlaps[index] >= floor and not population_missing
        preferred = allowed and bool(locator.strip()) and relevant
        item["selection"] = {
            "version": VERSION, "original_rank": index + 1, "usage": usage,
            "usage_allowed": allowed, "has_locator": bool(locator.strip()),
            "query_overlap": overlaps[index], "relevance_floor": floor,
            "preferred": preferred, "policy_rule": decision.get("rule"),
            "query_population_terms": populations, "population_missing": population_missing,
            "is_semantic_review": False,
        }
        ranked.append(item)
    ranked.sort(key=lambda item: (not item["selection"]["preferred"],
                                  item["selection"]["original_rank"]))
    for index, item in enumerate(ranked):
        item["selection"]["rank"] = index + 1
    return ranked


def evidence_bundle(query: str, ranked: List[Dict[str, Any]], *, max_sources: int = 3) -> Dict[str, Any]:
    """Select local candidates without gold/supporting IDs or answer numbers.

    Optional companions must be relevant, allowed and from the same source file.
    Records and locators stay separate; callers must cite each relevant source.
    Same file does NOT prove population compatibility or whole-sentence support.
    """
    if type(max_sources) is not int or not 1 <= max_sources <= 5:
        raise ValueError("max_sources must be 1..5")
    usable = [hit for hit in ranked if hit.get("selection", {}).get("preferred")]
    if not usable:
        return {"version": VERSION, "items": [], "status": "insufficient",
                "is_semantic_review": False, "clinical_review_complete": False}
    first = usable[0]
    file_name = str(_metadata(first).get("original_file") or "")
    chosen = [first]
    for item in usable[1:]:
        other_file = str(_metadata(item).get("original_file") or "")
        if file_name and other_file == file_name and len(chosen) < max_sources:
            chosen.append(item)
    return {"version": VERSION, "items": deepcopy(chosen),
            "status": "selected_pending_binding", "is_semantic_review": False,
            "clinical_review_complete": False,
            "note": "Same-file recall is not entailment; preserve each source identity and check claims."}
