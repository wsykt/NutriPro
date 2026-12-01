# -*- coding: utf-8 -*-
"""Audit where each holdout ``gold_span`` comes from.

Read-only: never writes the dataset or the corpus. For every case it records

- whether the ``gold_span`` is an exact substring of the cited corpus record
  (i.e. the gold answer was copied from the corpus itself), and
- whether an independent primary source has actually been located for it.

Primary evidence is only counted when a first-hand original (official guide,
group standard, peer-reviewed article) was verified by hand; a secondary
transcription such as an industry report does not count.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
V2 = ROOT / "knowledge/eval/rag-trust-holdout-v2.json"
OUT = ROOT / "knowledge/eval/gold-span-source-audit.json"
REGISTRY = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"

# Only entries verified against a local first-hand original count here.
PRIMARY_EVIDENCE: Dict[str, Dict[str, Any]] = {
    "ho_vegetable_daily": {
        "title": "TCNSS 012-2021 健康食堂建设管理规范",
        "kind": "group_standard_original",
        "page": 8,
        "quote": "表3 蔬菜类/g 300~500",
    },
    "ho_hyperlipidemia_oil": {
        "title": "成人高脂血症食养指南（2023年版）；血脂管理指南（2023年）",
        "kind": "official_guide_original",
        "page": "p7；p12 表10",
        "quote": "每日烹调油应不超过25g；每日20~25g",
    },
}


def main() -> int:
    data = json.loads(V2.read_text(encoding="utf-8"))
    conn = sqlite3.connect(f"file:{REGISTRY}?mode=ro", uri=True)
    rows: List[Dict[str, Any]] = []
    for index, case in enumerate(data["cases"], start=1):
        collection = case["relevant_collection"]
        document_id = (case.get("relevant_ids") or [""])[0]
        span = case.get("gold_span") or ""
        row = conn.execute(
            "select original_document, source_id from alias "
            "where collection_name=? and document_id=?",
            (collection, document_id),
        ).fetchone()
        if row is None:
            in_corpus, source_id, reason = False, None, "record_missing"
        else:
            text, source_id = row
            if not span:
                in_corpus, reason = False, "no_gold_span"
            elif span in text:
                in_corpus, reason = True, "exact_substring"
            else:
                in_corpus, reason = False, "not_exact_substring"
        primary = PRIMARY_EVIDENCE.get(case["id"])
        rows.append({
            "index": index,
            "case_id": case["id"],
            "document_id": f"{collection}:{document_id}",
            "source_id": source_id,
            "corpus_self_citation": in_corpus,
            "corpus_match": reason,
            "independent_primary_evidence": bool(primary),
            "primary_evidence": primary,
            "gold_span": span,
        })
    conn.close()

    self_cited = sum(1 for r in rows if r["corpus_self_citation"])
    with_primary = sum(1 for r in rows if r["independent_primary_evidence"])
    payload = {
        "schema": "gold-span-source-audit-v1",
        "created_at": "2026-11-14",
        "dataset": "rag-trust-holdout-v2.json",
        "note": (
            "只统计，不改数据。corpus_self_citation=true 表示 gold_span 是所引语料记录的"
            "逐字子串，即金标取自语料自身表述；independent_primary_evidence=true 仅表示"
            "已人工核到本地一手原件，二手转述不计。"
        ),
        "totals": {
            "cases": len(rows),
            "corpus_self_citation": self_cited,
            "independent_primary_evidence": with_primary,
            "no_primary_evidence": len(rows) - with_primary,
        },
        "cases": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload["totals"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
