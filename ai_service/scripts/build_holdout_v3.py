# -*- coding: utf-8 -*-
"""Build ``rag-trust-holdout-v3`` by correcting one case statement.

Ruling C: ``ho_hyperlipidemia_oil`` still asked the old, refuted proposition
(25-30g). v3 changes only that case's ``claim_text`` and ``required_numbers``
so the proposition matches the already-corrected ``gold_span``; the gold span
itself does not change again.

``v1`` and ``v2`` are read-only. The gold-span ledger keeps gold changes and
case-statement changes in separate sections.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
V2 = ROOT / "knowledge/eval/rag-trust-holdout-v2.json"
V3 = ROOT / "knowledge/eval/rag-trust-holdout-v3.json"
DIFF = ROOT / "knowledge/eval/rag-trust-holdout-v3.diff.json"
LEDGER = ROOT / "knowledge/eval/gold-span-change-ledger.json"
TODAY = "2026-11-14"

CASE_ID = "ho_hyperlipidemia_oil"
NEW_CLAIM = "高血脂人群每日烹调油不超过25g。"
NEW_NUMBERS = ["25"]
PRIMARY_SOURCE: Dict[str, Any] = {
    "kind": "official_guide_original",
    "title": "成人高脂血症食养指南（2023年版）；血脂管理指南（2023年）",
    "path": (
        r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\成人高脂血症食养指南（2023年版）.pdf; "
        r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\血脂管理指南（2023年）.pdf"
    ),
    "page": "p7; p12 表10",
    "quote": "每日烹调油应不超过25g; 每日20~25g",
}


def build() -> Dict[str, Any]:
    v2 = json.loads(V2.read_text(encoding="utf-8"))
    v3 = json.loads(V2.read_text(encoding="utf-8"))
    target = next((c for c in v3["cases"] if c["id"] == CASE_ID), None)
    if target is None:
        raise SystemExit(f"missing case: {CASE_ID}")
    old_claim = target["claim_text"]
    old_numbers = list(target["required_numbers"])
    if old_claim == NEW_CLAIM or old_numbers == NEW_NUMBERS:
        raise SystemExit("v2 already corrected; refusing to build v3 twice")

    target["claim_text"] = NEW_CLAIM
    target["required_numbers"] = NEW_NUMBERS

    # 除该题这两个字段外，v2 与 v3 必须完全一致。
    if [c["id"] for c in v2["cases"]] != [c["id"] for c in v3["cases"]]:
        raise SystemExit("case order changed")
    for old_case, new_case in zip(v2["cases"], v3["cases"]):
        for key in set(old_case) | set(new_case):
            if key in ("claim_text", "required_numbers") and old_case["id"] == CASE_ID:
                continue
            if old_case.get(key) != new_case.get(key):
                raise SystemExit(f"unexpected change in {old_case['id']}.{key}")

    if target["gold_span"] != next(c for c in v2["cases"] if c["id"] == CASE_ID)["gold_span"]:
        raise SystemExit("gold_span must not change in v3")

    v3["schema"] = "rag-trust-holdout-v3"
    v3["derived_from"] = "rag-trust-holdout-v2.json"
    v3["created_at"] = TODAY
    v3["change_log"] = {
        "authority": "协调方（受用户授权代裁，2026-11-14）",
        "kind": "case_statement_correction_not_gold_change",
        "based_on": "rag-trust-holdout-v2.json",
        "gold_span_changes": 0,
        "case_statement_changes": 1,
        "reason": (
            "该题原 claim_text/required_numbers 仍内嵌 25-30g 这一已被推翻的旧值，"
            "题目实际在问一个错误命题；v3 只把命题与已修正的 gold_span 对齐，"
            "不再次改金标，也不改查询、题号、阈值。依据为两份本地一手官方指南。"
        ),
        "primary_source": PRIMARY_SOURCE,
        "diff_file": DIFF.name,
    }

    V3.write_text(json.dumps(v3, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    DIFF.write_text(json.dumps({
        "schema": "rag-trust-holdout-diff-v1",
        "base": "rag-trust-holdout-v2.json",
        "target": "rag-trust-holdout-v3.json",
        "created_at": TODAY,
        "authority": "协调方（受用户授权代裁，2026-11-14）",
        "changes": [{
            "case_id": CASE_ID,
            "collection": "kb_crowd",
            "document_id": "kb_crowd_hyperlipidemia",
            "kind": "case_statement_correction",
            "gold_span_unchanged": True,
            "fields": {
                "claim_text": {"old": old_claim, "new": NEW_CLAIM},
                "required_numbers": {"old": old_numbers, "new": NEW_NUMBERS},
            },
            "reason": (
                "原命题内嵌已被推翻的 25-30g；题目在问错命题，无法用评测证明正确内容。"
            ),
            "primary_source": PRIMARY_SOURCE,
        }],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ledger = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {}
    ledger.update({
        "schema": "gold-span-change-ledger-v1",
        "updated_at": TODAY,
        "baseline": "rag-trust-holdout-v1.json",
    })
    policy = dict(ledger.get("policy") or {})
    policy.update({
        "requires_primary_source": True,
        "requires_primary_source_for_case_changes": True,
        "forbid_secondary_replacement": True,
        "fallback_status": "gold_unverifiable",
        "note": (
            "此后任何 gold_span 改动都必须引用一份一手原件（路径+页码+原文片段）；"
            "题目命题（claim_text/required_numbers）的改动同样必须引用一手原件。"
            "找不到一手原件时标 gold_unverifiable，不得换成另一个二手值。"
        ),
    })
    ledger["policy"] = policy
    totals = dict(ledger.get("totals") or {})
    totals.update({
        "changed_cases": len(ledger.get("changes") or []),
        "holdout_cases": len(v3["cases"]),
        "gold_unverifiable": sum(
            1 for c in ledger.get("changes") or [] if c.get("status") == "gold_unverifiable"
        ),
        "case_changed_cases": 1,
        "case_changes_gold_unverifiable": 0,
    })
    ledger["totals"] = totals
    ledger["case_changes"] = [{
        "case_id": CASE_ID,
        "version": "v2->v3",
        "collection": "kb_crowd",
        "document_id": "kb_crowd_hyperlipidemia",
        "gold_span_unchanged": True,
        "fields": {
            "claim_text": {"old": old_claim, "new": NEW_CLAIM},
            "required_numbers": {"old": old_numbers, "new": NEW_NUMBERS},
        },
        "reason": "原命题内嵌已被推翻的 25-30g；题目问的是错命题，属修题面，不是改金标。",
        "primary_source": PRIMARY_SOURCE,
        "status": "applied",
    }]
    LEDGER.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return {"v3": str(V3), "diff": str(DIFF), "case_changes": 1}


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
