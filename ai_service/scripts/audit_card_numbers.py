# -*- coding: utf-8 -*-
"""可复用的“卡数值 vs 摘要”审计脚本（一条命令跑完）。

用法：
    python scripts/audit_card_numbers.py \
        --registry test_results/<快照>/registry.sqlite3 \
        --out-dir test_results/<新目录> \
        [--pool card_372] \
        [--abstract-table abstract_store] \
        [--abstract-table abstract_store_xml]

输入（registry.sqlite3）要求存在三张表：
  literature_abstract_status(document_id, chunk_id, key, pmid, doi,
                              fetch_status, fetch_reason, pool)
  alias(document_id, chunk_id, original_document)
  abstract_store 或 abstract_store_xml(key, abstract_full)

输出（--out-dir）：
  card_audit.jsonl        逐卡结果：每个数值的判定、小节、摘要最近邻句
  unmatched_numbers.csv   未命中/偏移数值清单（含 nearest_sentence）
  summary.json            卡级三类分布、数值级命中率、分小节统计

口径：
  - 只读 registry，不写回、不改卡片；
  - exact / rounded / percent_decimal 记为命中；
  - near_miss = 同单位族且相对差 <= 15%；
  - no_trace = 摘要中找不到同单位近似值；
  - 1-12 的小整数与年份不计入“可核对数值”；
  - P 值单列（kind=p_value），不计入主命中率。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone

NUM_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d])")
THOUSANDS_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:[  ,]\d{3})+)(?![\d])")
SECTION_RE = re.compile(r"【([^】]{1,20})】")
EN_ANCHOR_RE = re.compile(r"\b([A-Z][A-Za-z0-9+/-]{1,14}|[A-Za-z]{4,})\b")

ONECARD = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
        "seventy": 70, "eighty": 80, "ninety": 90}
WORD_NUM_RE = re.compile(
    r"\b(" + "|".join(TENS) + r")(?:[- ](" + "|".join(ONECARD) + r"))?\b"
    r"|\b(" + "|".join(k for k in ONECARD if k not in ("one", "two", "three")) + r")\b",
    re.I,
)

UNIT_MAP = {
    "岁": "year", "年": "year", "year": "year", "years": "year", "y": "year",
    "yr": "year", "yrs": "year",
    "周": "week", "星期": "week", "week": "week", "weeks": "week", "wk": "week",
    "天": "day", "日": "day", "day": "day", "days": "day", "d": "day",
    "小时": "hour", "h": "hour", "hr": "hour", "hour": "hour", "hours": "hour",
    "分钟": "min", "min": "min", "minute": "min", "minutes": "min",
    "克": "g", "g": "g", "gram": "g", "grams": "g",
    "千克": "kg", "公斤": "kg", "kg": "kg",
    "毫克": "mg", "mg": "mg",
    "微克": "ug", "µg": "ug", "μg": "ug", "ug": "ug", "mcg": "ug",
    "microg": "ug", "microgram": "ug", "micrograms": "ug", "micrograms/day": "ug",
    "千卡": "kcal", "kcal": "kcal",
    "毫升": "ml", "ml": "ml",
    "升": "l", "l": "l",
    "%": "pct", "％": "pct", "percent": "pct", "percentage": "pct",
    "倍": "fold", "次": "time",
}
UNIT_RE = re.compile(
    r"^\s*(%|％|years?|yrs?|y|weeks?|wks?|days?|hours?|hrs?|minutes?|mins?|"
    r"grams?|g|kilograms?|kg|mg|micrograms?|µg|μg|ug|mcg|kcal|ml|mL|liters?|litres?|L|"
    r"percent|percentage|岁|年|周|星期|天|日|小时|分钟|克|千克|公斤|毫克|微克|千卡|毫升|升|倍|次)",
    re.I,
)
COMPOUND_UNIT_RE = re.compile(
    r"^\s*(g/kg(?:/d(?:ay)?)?|mg/kg(?:/d(?:ay)?)?|g/d(?:ay)?|mg/d(?:ay)?|ml/kg|mmol/L)",
    re.I,
)
MAGNITUDE = {"万": 10_000, "亿": 100_000_000}
P_VALUES = {0.05, 0.01, 0.001, 0.0001, 0.1, 0.02, 0.005}


def canon_unit(unit):
    u = (unit or "").strip().lower()
    if not u:
        return ""
    return UNIT_MAP.get(u, UNIT_MAP.get(u.rstrip("."), u))


def normalize(text):
    t = (text or "").replace("·", ".").replace("−", "-").replace("–", "-").replace("—", "-")
    t = t.replace("\u00a0", " ")
    t = THOUSANDS_RE.sub(lambda m: re.sub(r"[ ,]", "", m.group(1)), t)
    return WORD_NUM_RE.sub(lambda m: str(
        (TENS[m.group(1).lower()] + (ONECARD[m.group(2).lower()] if m.group(2) else 0))
        if m.group(1) else ONECARD[m.group(3).lower()]
    ), t)


def read_unit(text, end):
    tail = text[end:end + 24]
    m = COMPOUND_UNIT_RE.match(tail)
    if m:
        return canon_unit(m.group(1))
    m = UNIT_RE.match(tail)
    if m:
        base = canon_unit(m.group(1))
        if base in ("g", "mg") and re.match(r"^\s*(protein|body\s*weight|体重)?\s*/?\s*kg", tail[m.end():]):
            return base + "/kg"
        return base
    m2 = re.search(r"(g|mg)/(kg|d|day)", tail)
    if m2 and len(tail[:m2.start()].strip(" /")) <= 14:
        return canon_unit(m2.group(1) + "/" + m2.group(2))
    return ""


def unit_base(unit):
    u = unit or ""
    for suffix in ("/day", "/d"):
        if u.endswith(suffix):
            return u[: -len(suffix)]
    return u


def unit_ok(card_unit, abs_unit):
    if not card_unit or not abs_unit:
        return True
    return card_unit == abs_unit or unit_base(card_unit) == unit_base(abs_unit)


def classify_value(norm_text, pos, value, unit):
    prefix = norm_text[max(0, pos - 8):pos].lower()
    if ("p<" in prefix or "p <" in prefix or "p=" in prefix) and not unit:
        return "p_value"
    if not unit and value in P_VALUES and "." in norm_text[pos:pos + 6]:
        return "p_value"
    if unit == "year":
        return "age_or_duration"
    if unit in ("week", "day", "hour", "min"):
        return "duration"
    if unit == "pct":
        return "percent"
    if unit in ("g", "kg", "mg", "ug", "kcal", "ml", "l", "g/kg", "mg/kg", "count"):
        return "dose_or_amount"
    return "count"


def extract_numbers(text):
    norm = normalize(text)
    out = []
    for m in NUM_RE.finditer(norm):
        raw = m.group(1)
        try:
            value = float(raw)
        except ValueError:
            continue
        tail = norm[m.end():m.end() + 6]
        mult, unit = 1, ""
        mm = re.match(r"^\s*(万|亿)", tail)
        if mm:
            mult, unit = MAGNITUDE[mm.group(1)], "count"
        else:
            unit = read_unit(norm, m.end())
        if raw.isdigit() and len(raw) == 4 and 1900 <= value <= 2100 and mult == 1:
            continue
        final = value * mult
        out.append({
            "raw": raw, "value": final, "multiplier": mult,
            "decimals": len(raw.split(".")[1]) if "." in raw else 0,
            "unit": unit, "pos": m.start(),
            "kind": classify_value(norm, m.start(), final, unit),
        })
    return out, norm


def find_match(card_num, abs_nums):
    c, unit = card_num["value"], card_num["unit"]
    for a in abs_nums:
        if abs(a["value"] - c) < 1e-9 and unit_ok(unit, a["unit"]):
            return "exact", a
    p = card_num["decimals"]
    for a in abs_nums:
        if not unit_ok(unit, a["unit"]):
            continue
        if p > 0 and abs(round(a["value"], p) - c) < 1e-9:
            return "rounded", a
        if p == 0 and a["decimals"] > 0 and abs(round(a["value"]) - c) < 1e-9:
            return "rounded", a
    if unit == "pct":
        for a in abs_nums:
            if a["unit"] and a["unit"] != "pct":
                continue
            if a["value"] <= 1.5 and abs(a["value"] * 100 - c) < 0.5:
                return "percent_decimal", a
            if a["value"] <= 1.5 and abs(a["value"] - c / 100) < 0.005:
                return "percent_decimal", a
    return None, None


def same_family(card_unit, abs_unit):
    if not card_unit and not abs_unit:
        return True
    if card_unit and abs_unit:
        return unit_base(card_unit) == unit_base(abs_unit)
    return card_unit == "count" and not abs_unit


def sentence_at(text, pos, width=280):
    left = max([text.rfind(ch, 0, pos) for ch in ".!?;。！？；"] + [-1]) + 1
    rights = [text.find(ch, pos) for ch in ".!?;。！？；"]
    rights = [r for r in rights if r >= 0]
    right = (min(rights) + 1) if rights else len(text)
    if right - left > width:
        left = max(left, pos - width // 2)
        right = min(right, left + width)
    return text[left:right].strip()


def nearest(card_num, abs_nums, abstract_text):
    candidates = [a for a in abs_nums if same_family(card_num["unit"], a["unit"])]
    family = bool(candidates)
    if not candidates:
        candidates = abs_nums
    if not candidates:
        return None, "", False
    c = card_num["value"]
    best = min(candidates, key=lambda a: abs(a["value"] - c) / max(abs(c), abs(a["value"]), 1e-9))
    rel = abs(best["value"] - c) / max(abs(c), abs(best["value"]), 1e-9)
    return best, sentence_at(abstract_text, best["pos"]), bool(family and rel <= 0.15)


def card_sections(doc):
    parts = SECTION_RE.split(doc or "")
    sections = {"_pre": parts[0].strip()} if parts else {}
    for i in range(1, len(parts) - 1, 2):
        sections[parts[i]] = parts[i + 1].strip()
    return sections


def section_ranges(sections):
    spans, cursor = [], 0
    for name, text in sections.items():
        if name in ("_pre", "标题", "来源"):
            continue
        spans.append((name, cursor, cursor + len(text)))
        cursor += len(text) + 1
    return spans


def audit_card(row, abstract_text):
    doc = row["original_document"] or ""
    sections = card_sections(doc)
    body = "\n".join(v for k, v in sections.items() if k not in ("标题", "来源"))
    spans = section_ranges(sections)
    abs_nums, abs_norm = extract_numbers(abstract_text or "")

    items = []
    for cn in extract_numbers(body)[0]:
        cn["section"] = next((n for n, s, e in spans if s <= cn["pos"] < e), "")
        status, matched = find_match(cn, abs_nums)
        if status is None:
            near, snippet, is_near = nearest(cn, abs_nums, abs_norm)
            cn["status"] = "near_miss" if is_near else "no_trace"
            cn["nearest_value"] = near["raw"] if near else ""
            cn["nearest_unit"] = near["unit"] if near else ""
            cn["nearest_sentence"] = snippet or ""
        else:
            cn["status"] = status
            cn["nearest_value"] = matched["raw"]
            cn["nearest_unit"] = matched["unit"]
            cn["nearest_sentence"] = ""
        items.append(cn)

    checkable = [it for it in items if it["kind"] != "p_value" and
                 (it["decimals"] > 0 or it["unit"] or abs(it["value"]) > 12)]
    p_values = [it for it in items if it["kind"] == "p_value"]
    matched = sum(1 for it in checkable if it["status"] in ("exact", "rounded", "percent_decimal"))
    near = sum(1 for it in checkable if it["status"] == "near_miss")
    unmatched = len(checkable) - matched
    rate = (matched / len(checkable)) if checkable else 0.0

    if not checkable:
        relation = "qualitative"
    elif unmatched == 0:
        relation = "faithful"
    elif near >= 1 and near >= max(1, unmatched * 0.5):
        relation = "shifted"
    elif rate >= 0.5:
        relation = "shifted"
    else:
        relation = "no_correspondence"

    anchors = [a for a in EN_ANCHOR_RE.findall(body) if len(a) >= 3]
    return {
        "document_id": row["document_id"], "chunk_id": row["chunk_id"], "key": row["key"],
        "pmid": row["pmid"], "doi": row["doi"], "title": sections.get("标题", ""),
        "fetch_status": row["fetch_status"], "fetch_reason": row["fetch_reason"],
        "abstract_len": len(abstract_text or ""),
        "raw_numbers": len(items), "checkable_numbers": len(checkable),
        "p_value_numbers": len(p_values),
        "p_value_unverifiable": sum(1 for it in p_values if it["status"] == "no_trace"),
        "matched": matched, "unmatched": unmatched, "near_miss": near,
        "match_rate": round(rate, 4), "relation": relation,
        "relation_confidence": "high" if len(checkable) >= 3 else "low",
        "anchor_total": len(anchors),
        "anchor_hits": sum(1 for a in anchors if a.lower() in (abstract_text or "").lower()),
        "numbers": items,
    }


def load(registry, pool, abstract_table):
    con = sqlite3.connect(registry)
    con.row_factory = sqlite3.Row
    rows = list(con.execute("""
        select s.document_id, s.chunk_id, s.key, s.pmid, s.doi,
               s.fetch_status, s.fetch_reason, a.original_document
        from literature_abstract_status s
        join alias a on a.document_id=s.document_id and a.chunk_id=s.chunk_id
        where s.pool=?
        group by s.document_id
    """, (pool,)))
    abstracts = {r["key"]: (r["abstract_full"] or "") for r in con.execute(
        f"select key, abstract_full from {abstract_table}")}
    con.close()
    return rows, abstracts


def pct(n, d):
    return round(n / d, 4) if d else 0.0


def main():
    ap = argparse.ArgumentParser(description="卡数值 vs 摘要 审计")
    ap.add_argument("--registry", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--pool", default="card_372")
    ap.add_argument("--abstract-table", default="abstract_store")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    rows, abstracts = load(args.registry, args.pool, args.abstract_table)
    results = [audit_card(row, abstracts.get(row["key"], "")) for row in rows]

    with open(os.path.join(args.out_dir, "card_audit.jsonl"), "w", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    fields = ["document_id", "pmid", "doi", "title", "value", "unit", "kind", "section",
              "status", "nearest_value", "nearest_unit", "nearest_sentence"]
    with open(os.path.join(args.out_dir, "unmatched_numbers.csv"), "w",
              encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in results:
            for it in r["numbers"]:
                if it["status"] in ("exact", "rounded", "percent_decimal"):
                    continue
                w.writerow({
                    "document_id": r["document_id"], "pmid": r["pmid"], "doi": r["doi"],
                    "title": r["title"], "value": it["raw"], "unit": it["unit"],
                    "kind": it["kind"], "section": it["section"], "status": it["status"],
                    "nearest_value": it.get("nearest_value", ""),
                    "nearest_unit": it.get("nearest_unit", ""),
                    "nearest_sentence": it.get("nearest_sentence", ""),
                })

    comparable = [r for r in results if r["fetch_status"] == "ok"]
    relations = Counter(r["relation"] for r in comparable)
    statuses = Counter(
        it["status"] for r in comparable for it in r["numbers"]
        if it["kind"] != "p_value" and
        (it["decimals"] > 0 or it["unit"] or abs(it["value"]) > 12))
    section_status = defaultdict(Counter)
    for r in comparable:
        for it in r["numbers"]:
            if it["kind"] != "p_value" and (it["decimals"] > 0 or it["unit"] or abs(it["value"]) > 12):
                section_status[it["section"]][it["status"]] += 1

    summary = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "source_snapshot": args.registry,
        "abstract_table": args.abstract_table,
        "pool": args.pool,
        "cards_total": len(results),
        "cards_with_abstract": len(comparable),
        "cards_without_abstract": len(results) - len(comparable),
        "relation_counts": dict(relations),
        "relation_pct": {k: pct(v, len(comparable)) for k, v in relations.items()},
        "relation_counts_high_confidence": dict(
            Counter(r["relation"] for r in comparable if r["relation_confidence"] == "high")),
        "checkable_number_status": dict(statuses),
        "checkable_number_status_pct": {k: pct(v, sum(statuses.values())) for k, v in statuses.items()},
        "section_status_counts": {k: dict(v) for k, v in section_status.items()},
        "cards_with_zero_raw_numbers": sum(1 for r in comparable if r["raw_numbers"] == 0),
        "cards_with_zero_checkable": sum(1 for r in comparable if r["checkable_numbers"] == 0),
        "cards_checkable_numbers_dist": dict(sorted(
            Counter(r["checkable_numbers"] for r in comparable).items())),
        "p_value_mentions": sum(r["p_value_numbers"] for r in comparable),
        "p_value_unverifiable": sum(r["p_value_unverifiable"] for r in comparable),
    }
    with open(os.path.join(args.out_dir, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
