# -*- coding: utf-8 -*-
"""Relock a frozen RAG-trust evaluation after a traceable corpus change.

A relock is only allowed when the *evaluation itself* is unchanged:

- ``dataset_sha256`` identical;
- every ``case_sha256`` identical (same cases, same wording);
- ``thresholds_sha256`` identical (no threshold loosening).

Only ``corpus_sha256`` / ``registry_sha256`` may move. The new freeze carries a
``relock`` block recording the reason, the changed entries and both old/new
hashes, so a corpus edit can never silently pass as "the same frozen corpus".
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

try:  # `python -m scripts.relock_rag_freeze` 与直接执行都可用
    from scripts.eval_rag_trust import (
        freeze, load_registry, sha256_file, sha256_text, canonical,
    )
except ImportError:  # pragma: no cover
    from eval_rag_trust import (
        freeze, load_registry, sha256_file, sha256_text, canonical,
    )


ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _case_hashes(cases_path: Path) -> Dict[str, str]:
    data = _load(cases_path)
    return {
        case["id"]: sha256_text(canonical(case))
        for case in data.get("cases") or []
    }


def _changed_entries(corrections_path: Path | None) -> List[Dict[str, Any]]:
    if corrections_path is None:
        return []
    data = _load(corrections_path)
    entries = []
    for item in data.get("corrections") or []:
        entries.append({
            "ruling": item.get("ruling"),
            "collection": item.get("collection"),
            "document_id": item.get("document_id"),
            "chunk_id_before": item.get("chunk_id_before"),
            "chunk_id_after": item.get("chunk_id_after"),
            "text_sha256_before": item.get("text_sha256_before"),
            "text_sha256_after": item.get("text_sha256_after"),
            "tier_before": item.get("policy_tier_before"),
            "tier_after": item.get("policy_tier_after"),
        })
    return entries


def _stale_gold_spans(cases_path: Path, registry: Path) -> List[Dict[str, Any]]:
    """语料改动后，冻结用例的 gold_span 可能已不存在。

    重锁只允许语料变化，不允许改用例；一旦 gold_span 失配，必须换新版本
    用例并另行批准，不能靠重锁绕过。
    """
    data = _load(cases_path)
    rows = {
        (row["collection_name"], row["document_id"]): row
        for row in load_registry(registry)
    }
    stale = []
    for case in data.get("cases") or []:
        document_id = (case.get("relevant_ids") or [""])[0]
        key = (case["relevant_collection"], document_id)
        row = rows.get(key)
        if row is None:
            stale.append({
                "case_id": case["id"], "collection": key[0], "document_id": document_id,
                "problem": "gold_document_missing",
            })
        elif case["gold_span"] not in row["original_document"]:
            stale.append({
                "case_id": case["id"], "collection": key[0], "document_id": document_id,
                "problem": "gold_span_not_exact", "gold_span": case["gold_span"],
            })
    return stale


def relock(
    cases_path: Path,
    registry: Path,
    old_freeze_path: Path,
    out_path: Path,
    *,
    reason: str,
    authority: str,
    relocked_at: str,
    corrections_path: Path | None = None,
    change_summary: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    old = _load(old_freeze_path)
    actual_dataset_sha = sha256_file(cases_path)
    actual_case_sha = _case_hashes(cases_path)
    actual_thresholds_sha = sha256_text(canonical(old.get("thresholds")))

    # 评测本身必须完全未变；任何一项不一致都拒绝重锁。
    if actual_dataset_sha != old.get("dataset_sha256"):
        raise SystemExit("RELOCK_REFUSED: dataset_sha256 changed")
    if actual_case_sha != (old.get("case_sha256") or {}):
        changed = sorted(
            key for key in set(actual_case_sha) | set(old.get("case_sha256") or {})
            if actual_case_sha.get(key) != (old.get("case_sha256") or {}).get(key)
        )
        raise SystemExit("RELOCK_REFUSED: case_sha256 changed: " + ",".join(changed))
    if actual_thresholds_sha != old.get("thresholds_sha256"):
        raise SystemExit("RELOCK_REFUSED: thresholds_sha256 changed")

    stale = _stale_gold_spans(cases_path, registry)
    if stale:
        raise SystemExit(
            "RELOCK_REFUSED: holdout_gold_span_stale="
            + json.dumps(stale, ensure_ascii=False)
            + "; current_registry_sha256=" + sha256_file(registry)
            + "; previous_registry_sha256=" + str(old.get("registry_sha256"))
        )

    payload = freeze(cases_path, registry, out_path)
    if payload["corpus_sha256"] == old.get("corpus_sha256") and \
            payload["registry_sha256"] == old.get("registry_sha256"):
        raise SystemExit("RELOCK_REFUSED: corpus and registry hashes unchanged")

    payload["relock"] = {
        "authority": authority,
        "relocked_at": relocked_at,
        "reason": reason,
        "previous_freeze": str(Path(old_freeze_path).resolve()),
        "previous_registry_sha256": old.get("registry_sha256"),
        "previous_corpus_sha256": old.get("corpus_sha256"),
        "registry_sha256": payload["registry_sha256"],
        "corpus_sha256": payload["corpus_sha256"],
        "changed_entries": _changed_entries(corrections_path),
        "change_scope": change_summary or {},
        "guards": {
            "dataset_sha256_unchanged": True,
            "case_sha256_unchanged": True,
            "case_count": len(actual_case_sha),
            "thresholds_sha256_unchanged": True,
        },
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path,
                        default=ROOT / "knowledge/eval/rag-trust-holdout-v1.json")
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--old-freeze", type=Path, required=True)
    parser.add_argument("--corrections", type=Path, default=None)
    parser.add_argument("--change-summary", type=Path, default=None,
                        help="聚合变更范围 JSON（变更条数/类别/未改动计数）")
    parser.add_argument("--reason", required=True)
    parser.add_argument("--authority", required=True)
    parser.add_argument("--relocked-at", default="2026-11-14")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    payload = relock(
        args.cases,
        args.registry,
        args.old_freeze,
        args.out,
        reason=args.reason,
        authority=args.authority,
        relocked_at=args.relocked_at,
        corrections_path=args.corrections,
        change_summary=(_load(args.change_summary) if args.change_summary else None),
    )
    print(json.dumps({
        "relocked": str(args.out),
        "corpus_sha256": payload["corpus_sha256"],
        "registry_sha256": payload["registry_sha256"],
        "previous_corpus_sha256": payload["relock"]["previous_corpus_sha256"],
        "previous_registry_sha256": payload["relock"]["previous_registry_sha256"],
        "changed_entries": len(payload["relock"]["changed_entries"]),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
