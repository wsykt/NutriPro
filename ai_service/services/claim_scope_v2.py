"""Opt-in extraction scope, separate from the frozen v1 scoring contract.

No OCR correction, inferred range, numerical conversion or clinical approval.
"""
import re

VERSION = "claim_scope_v2"
LENGTH = re.compile(r"(?<![\d.])([+\-]?\d+(?:\.\d+)?)\s*(cm(?![a-z])|厘米|mm(?![a-z])|毫米)", re.I)
RATIO_CONTEXT = re.compile(r"PDCAAS|DIAAS|比值|比率|系数|评分|\bratio\b|\bscore\b", re.I)
DECIMAL = re.compile(r"(?<![\d.])([+\-]?\d+\.\d+)(?![\d.])")
POPULATION_FACT = re.compile(r"适用(?:于|范围|对象)|面向|供餐对象|服务对象|特殊人群.*配餐|人群包括")
# Only flag explicitly parenthesized child-age text; do NOT split 617 into 6/17.
AMBIGUOUS_CHILD_AGE = re.compile(r"(?:儿童|学龄|青少年|幼儿)[^。；\n]{0,16}?[（(](\d{3})\s*岁[）)]")


def numbers(text, legacy_numbers, canonical):
    values = list(legacy_numbers(text))
    aliases = {"厘米": "cm", "毫米": "mm"}
    for match in LENGTH.finditer(text):
        unit = match.group(2).casefold()
        values.append((canonical(match.group(1)), aliases.get(unit, unit)))
    if RATIO_CONTEXT.search(text):
        for match in DECIMAL.finditer(text):
            # Do not double-classify a mass or length measurement as a ratio.
            if re.match(r"\s*(?:g|mg|kg|cm|mm|克|厘米|毫米|%|％)", text[match.end():], re.I):
                continue
            values.append((canonical(match.group(1)), "dimensionless_ratio"))
    return list(dict.fromkeys(values))


def evidence_need(text, legacy_need, extracted, has_citation):
    if extracted:
        return "numeric"
    return legacy_need(text) or ("population_fact" if has_citation and POPULATION_FACT.search(text) else None)


def ambiguous_age_tokens(text):
    return sorted({match.group(1) for match in AMBIGUOUS_CHILD_AGE.finditer(text)})
