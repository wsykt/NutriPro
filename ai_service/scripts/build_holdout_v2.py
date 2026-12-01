# -*- coding: utf-8 -*-
"""Build ``rag-trust-holdout-v2`` as a version upgrade, never as a relock.

Rules enforced here:

- ``rag-trust-holdout-v1.json`` is read-only and never written.
- Exactly two ``gold_span`` values may change; every other case field and the
  case order must stay byte-identical.
- Each changed span must be an exact substring of the corrected corpus record.
- The diff and the cumulative ledger are written separately for audit.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
V1 = ROOT / "knowledge/eval/rag-trust-holdout-v1.json"
V2 = ROOT / "knowledge/eval/rag-trust-holdout-v2.json"
DIFF = ROOT / "knowledge/eval/rag-trust-holdout-v2.diff.json"
LEDGER = ROOT / "knowledge/eval/gold-span-change-ledger.json"
REGISTRY = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"
TODAY = "2026-11-14"

CHANGES: List[Dict[str, Any]] = [
    {
        "case_id": "ho_vegetable_daily",
        "collection": "kb_guide",
        "document_id": "kb_guide_2022_rec4",
        "old_span": "蔬菜每天500g以上（深色蔬菜占一半）",
        "new_span": "蔬菜每天300-500g（深色蔬菜占一半）",
        "reason": (
            "旧金标直接抄自语料自述值；该值已被一手团体标准 TCNSS 012-2021 "
            "表3“蔬菜类/g 300~500”推翻，属于修金标，不是按评测结果改题。"
        ),
        "primary_source": {
            "kind": "group_standard_original",
            "title": "TCNSS 012-2021 健康食堂建设管理规范",
            "path": r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\TCNSS 012-2021 健康食堂建设管理规范.pdf",
            "page": 8,
            "quote": "表3 蔬菜类/g 300~500",
        },
    },
    {
        "case_id": "ho_hyperlipidemia_oil",
        "collection": "kb_crowd",
        "document_id": "kb_crowd_hyperlipidemia",
        "old_span": "每日烹调油25-30g",
        "new_span": "每日烹调油不超过25g",
        "reason": (
            "旧金标把一般成人口径错误套到高血脂人群；两份本地一手官方指南"
            "均给出更低上限，属于修金标，不是按评测结果改题。"
        ),
        "primary_source": {
            "kind": "official_guide_original",
            "title": "成人高脂血症食养指南（2023年版）; 血脂管理指南（2023年）",
            "path": r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\成人高脂血症食养指南（2023年版）.pdf; C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\血脂管理指南（2023年）.pdf",
            "page": "p7; p12 表10",
            "quote": "每日烹调油应不超过25g; 每日20~25g",
        },
    },
]


def _record_text(conn: sqlite3.Connection, collection: str, document_id: str) -> str:
    row = conn.execute(
        "select original_document from alias where collection_name=? and document_id=?",
        (collection, document_id),
    ).fetchone()
    if row is None:
        raise SystemExit(f"missing record: {collection}:{document_id}")
    return row[0]


def build() -> Dict[str, Any]:
    v1 = json.loads(V1.read_text(encoding="utf-8"))
    v2 = json.loads(V1.read_text(encoding="utf-8"))
    by_id = {case["id"]: case for case in v2["cases"]}

    conn = sqlite3.connect(f"file:{REGISTRY}?mode=ro", uri=True)
    diff_entries = []
    try:
        for change in CHANGES:
            case = by_id.get(change["case_id"])
            if case is None:
                raise SystemExit(f"missing case: {change['case_id']}")
            if case["gold_span"] != change["old_span"]:
                raise SystemExit(
                    f"v1 span mismatch for {change['case_id']}: {case['gold_span']!r}"
                )
            text = _record_text(conn, change["collection"], change["document_id"])
            if change["new_span"] not in text:
                raise SystemExit(
                    f"new span not found in corpus for {change['case_id']}: "
                    f"{change['new_span']!r}"
                )
            case["gold_span"] = change["new_span"]
            diff_entries.append({
                "case_id": change["case_id"],
                "collection": change["collection"],
                "document_id": change["document_id"],
                "old_span": change["old_span"],
                "new_span": change["new_span"],
                "reason": change["reason"],
                "primary_source": change["primary_source"],
            })
    finally:
        conn.close()

    # 除两条 gold_span 外，用例必须完全一致；顺序也必须一致。
    if [c["id"] for c in v1["cases"]] != [c["id"] for c in v2["cases"]]:
        raise SystemExit("case order changed")
    for old_case, new_case in zip(v1["cases"], v2["cases"]):
        for key in set(old_case) | set(new_case):
            if key == "gold_span":
                continue
            if old_case.get(key) != new_case.get(key):
                raise SystemExit(
                    f"non-gold field changed in {old_case['id']}: {key}"
                )

    changed = sum(
        1 for old_case, new_case in zip(v1["cases"], v2["cases"])
        if old_case["gold_span"] != new_case["gold_span"]
    )
    if changed != len(CHANGES):
        raise SystemExit(f"expected {len(CHANGES)} changes, got {changed}")

    v2["schema"] = "rag-trust-holdout-v2"
    v2["derived_from"] = "rag-trust-holdout-v1.json"
    v2["created_at"] = TODAY
    v2["change_log"] = {
        "authority": "协调方（受用户授权代裁，2026-11-14）",
        "kind": "version_upgrade_not_relock",
        "gold_span_changes": len(diff_entries),
        "reason": (
            "两条金标原为语料自述值，已被更强的一手证据推翻；只修金标，"
            "不改查询、题号、阈值，也不按评测结果调题。"
        ),
        "diff_file": DIFF.name,
        "ledger_file": LEDGER.name,
    }

    V2.write_text(json.dumps(v2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    DIFF.write_text(json.dumps({
        "schema": "rag-trust-holdout-diff-v1",
        "base": "rag-trust-holdout-v1.json",
        "target": "rag-trust-holdout-v2.json",
        "created_at": TODAY,
        "authority": "协调方（受用户授权代裁，2026-11-14）",
        "changes": diff_entries,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ledger = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {}
    ledger.update({
        "schema": "gold-span-change-ledger-v1",
        "updated_at": TODAY,
        "baseline": "rag-trust-holdout-v1.json",
        "policy": {
            "requires_primary_source": True,
            "forbid_secondary_replacement": True,
            "fallback_status": "gold_unverifiable",
            "note": (
                "此后任何 gold_span 改动都必须引用一份一手原件（路径+页码+原文片段）；"
                "找不到一手原件时标 gold_unverifiable，不得换成另一个二手值。"
            ),
        },
        "totals": {
            "changed_cases": len(diff_entries),
            "holdout_cases": len(v2["cases"]),
            "gold_unverifiable": 0,
        },
    })
    ledger["changes"] = [
        {
            "case_id": item["case_id"],
            "version": "v1->v2",
            "collection": item["collection"],
            "document_id": item["document_id"],
            "old_span": item["old_span"],
            "new_span": item["new_span"],
            "reason": item["reason"],
            "primary_source": item["primary_source"],
            "status": "applied",
        }
        for item in diff_entries
    ]
    LEDGER.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return {"v2": str(V2), "diff": str(DIFF), "ledger": str(LEDGER),
            "changes": len(diff_entries)}


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
