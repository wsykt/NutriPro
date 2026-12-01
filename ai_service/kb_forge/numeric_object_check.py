# -*- coding: utf-8 -*-
"""Detect "same number, different object" mismatches between a claim and evidence.

This is a deterministic guard, not a semantic entailment check. It only flags:

- the same numeric token attached to clearly different object groups
  (e.g. milk volume vs drinking water);
- the same numeric token attached to non-overlapping population bands
  (e.g. 7-12 months vs 2-5 years).

It does not judge whether a value is clinically correct, and it does not flag a
value conflict when the object and population are the same.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Set, Tuple

NUMBER_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])")
CONTEXT_WINDOW = 30

# Object groups that must not be substituted for one another when the number matches.
OBJECT_GROUPS: Dict[str, Tuple[str, ...]] = {
    "milk": ("奶量", "饮奶", "牛奶", "配方奶", "母乳"),
    "water": ("饮水", "喝水", "饮用水"),
    "oil": ("烹调油", "食用油", "油脂"),
    "salt": ("食盐", "盐"),
    "energy": ("kcal", "千卡", "能量"),
    "protein": ("蛋白质",),
    "fiber": ("膳食纤维", "纤维"),
    "vegetable": ("蔬菜",),
    "fruit": ("水果",),
}

# Only these object pairs are treated as clearly different objects.
# Other combinations are ignored to avoid false positives.
EXCLUSIVE_PAIRS = {
    frozenset(("milk", "water")),
    frozenset(("oil", "water")),
    frozenset(("salt", "water")),
    frozenset(("vegetable", "fruit")),
    frozenset(("protein", "fiber")),
}

POPULATION_RE = re.compile(r"(\d+)\s*(?:[-~～－至到]\s*(\d+))?\s*(月龄|个月|岁|周岁)")


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def _canonical_number(raw: str) -> str:
    try:
        value = float(raw)
    except ValueError:
        return raw
    text = f"{value:.10f}".rstrip("0").rstrip(".")
    return text or "0"


def _numbers(text: str) -> Set[str]:
    return {_canonical_number(match.group(1)) for match in NUMBER_RE.finditer(_normalize(text))}


def _context(text: str, start: int, end: int) -> str:
    return text[max(0, start - CONTEXT_WINDOW):min(len(text), end + CONTEXT_WINDOW)]


def _nearest_objects(context: str, number_offset: int) -> List[str]:
    """Return the object group(s) closest to the number inside the context."""
    distances: Dict[str, int] = {}
    for group, keywords in OBJECT_GROUPS.items():
        for keyword in keywords:
            for match in re.finditer(re.escape(keyword), context):
                distance = abs(match.start() - number_offset)
                if group not in distances or distance < distances[group]:
                    distances[group] = distance
    if not distances:
        return []
    nearest = min(distances.values())
    return sorted(group for group, distance in distances.items() if distance == nearest)


def _populations(text: str) -> List[Dict[str, Any]]:
    result = []
    for match in POPULATION_RE.finditer(_normalize(text)):
        low = int(match.group(1))
        high = int(match.group(2)) if match.group(2) else low
        unit = match.group(3)
        kind = "month" if unit in ("月龄", "个月") else "year"
        result.append({"kind": kind, "low": low, "high": high, "raw": match.group(0)})
    return result


def _nearest_populations(context: str, number_offset: int) -> List[Dict[str, Any]]:
    """Return the population band closest to the number inside the context."""
    matches = list(POPULATION_RE.finditer(context))
    if not matches:
        return []

    containing = [m for m in matches if m.start() <= number_offset <= m.end()]
    if containing:
        chosen = containing[0]
    else:
        preceding = [m for m in matches if m.end() <= number_offset]
        following = [m for m in matches if m.start() >= number_offset]
        if preceding:
            chosen = max(preceding, key=lambda m: m.end())
        elif following:
            chosen = min(following, key=lambda m: m.start())
        else:
            return []

    low = int(chosen.group(1))
    high = int(chosen.group(2)) if chosen.group(2) else low
    unit = chosen.group(3)
    return [{
        "kind": "month" if unit in ("月龄", "个月") else "year",
        "low": low,
        "high": high,
        "raw": chosen.group(0),
    }]


def _compatible_population(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    if left["kind"] != right["kind"]:
        return False
    return left["low"] <= right["high"] and right["low"] <= left["high"]


def detect_numeric_object_mismatches(claim: str, evidence: str) -> List[Dict[str, Any]]:
    """Return findings where a shared number is attached to a different object/population."""
    claim_text = _normalize(claim)
    evidence_text = _normalize(evidence)
    shared = _numbers(claim_text) & _numbers(evidence_text)
    if not shared:
        return []

    findings = []
    for number in sorted(shared, key=float):
        claim_occurrences = [
            match for match in NUMBER_RE.finditer(claim_text)
            if _canonical_number(match.group(1)) == number
        ]
        evidence_occurrences = [
            match for match in NUMBER_RE.finditer(evidence_text)
            if _canonical_number(match.group(1)) == number
        ]
        object_mismatch = False
        population_mismatch = False
        claim_context = ""
        evidence_context = ""
        claim_objects: List[str] = []
        evidence_objects: List[str] = []
        claim_populations: List[Dict[str, Any]] = []
        evidence_populations: List[Dict[str, Any]] = []
        for claim_match in claim_occurrences:
            claim_start = max(0, claim_match.start() - CONTEXT_WINDOW)
            claim_context = _context(claim_text, claim_match.start(), claim_match.end())
            claim_objects = _nearest_objects(claim_context, claim_match.start() - claim_start)
            claim_populations = _nearest_populations(claim_context, claim_match.start() - claim_start)
            for evidence_match in evidence_occurrences:
                evidence_start = max(0, evidence_match.start() - CONTEXT_WINDOW)
                evidence_context = _context(evidence_text, evidence_match.start(), evidence_match.end())
                evidence_objects = _nearest_objects(
                    evidence_context,
                    evidence_match.start() - evidence_start,
                )
                evidence_populations = _nearest_populations(
                    evidence_context,
                    evidence_match.start() - evidence_start,
                )
                objects_differ = (
                    len(claim_objects) == 1
                    and len(evidence_objects) == 1
                    and frozenset((claim_objects[0], evidence_objects[0])) in EXCLUSIVE_PAIRS
                )
                populations_differ = bool(
                    claim_populations
                    and evidence_populations
                    and not any(
                        _compatible_population(left, right)
                        for left in claim_populations
                        for right in evidence_populations
                    )
                )
                if objects_differ:
                    object_mismatch = True
                if populations_differ:
                    population_mismatch = True
                if objects_differ or populations_differ:
                    break
            if object_mismatch or population_mismatch:
                break
        if object_mismatch or population_mismatch:
            findings.append({
                "number": number,
                "object_mismatch": object_mismatch,
                "claim_objects": claim_objects,
                "evidence_objects": evidence_objects,
                "population_mismatch": population_mismatch,
                "claim_populations": claim_populations,
                "evidence_populations": evidence_populations,
                "claim_context": claim_context,
                "evidence_context": evidence_context,
            })
    return findings


def has_mismatch(claim: str, evidence: str) -> bool:
    return bool(detect_numeric_object_mismatches(claim, evidence))
