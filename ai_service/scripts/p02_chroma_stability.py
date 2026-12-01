# -*- coding: utf-8 -*-
"""P02：隔离快照上的 Chroma 检索稳定性探针（每次独立进程 = 一次重启）。

只查可稳定打开的三个集合（guide/crowd/literature；30 题金标全部落在这三个集合）。
输出 top1 / hit@5 / public 门禁结果，供多次运行逐题比对抖动。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

AI_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI_ROOT))
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import chromadb  # noqa: E402
from chromadb.config import Settings as ChromaSettings  # noqa: E402
from services import knowledge_policy  # noqa: E402
from vector.retriever import BGEEmbeddingFunction  # noqa: E402

COLLECTIONS = ("kb_guide", "kb_crowd", "kb_literature")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chroma", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))["cases"]
    client = chromadb.PersistentClient(
        path=args.chroma, settings=ChromaSettings(anonymized_telemetry=False)
    )
    ef = BGEEmbeddingFunction()
    collections: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    for name in COLLECTIONS:
        try:
            try:
                collections[name] = client.get_collection(name, embedding_function=ef)
            except ValueError:
                collections[name] = client.get_collection(name)
        except Exception as exc:
            errors[name] = f"{type(exc).__name__}: {str(exc)[:180]}"

    results: List[Dict[str, Any]] = []
    for case in cases:
        vec = ef([case["query"]])[0]
        merged: List[Dict[str, Any]] = []
        per_collection = {}
        for name, col in collections.items():
            try:
                r = col.query(query_embeddings=[vec], n_results=5,
                              include=["metadatas", "documents", "distances"])
                got = [{"collection": name, "id": i, "distance": float(d),
                        "metadata": m or {}, "document": doc or ""}
                       for i, d, m, doc in zip(r["ids"][0], r["distances"][0],
                                               r["metadatas"][0], r["documents"][0])]
                per_collection[name] = {"ok": True, "returned": len(got)}
                merged.extend(got)
            except Exception as exc:
                per_collection[name] = {"ok": False,
                                        "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        merged.sort(key=lambda x: x["distance"])
        top5 = merged[:5]
        gold = (case["relevant_collection"], (case.get("relevant_ids") or [""])[0])
        gold_rank = next((i for i, h in enumerate(merged, start=1)
                          if (h["collection"], h["id"]) == gold), None)
        gate_hits = [{"_id": h["id"], "_collection": h["collection"],
                      "metadata": h["metadata"]} for h in top5]
        kept, report = knowledge_policy.filter_hits(gate_hits, usage="public_citation")
        gold_in_top5 = next((h for h in top5 if (h["collection"], h["id"]) == gold), None)
        results.append({
            "id": case["id"],
            "top1": None if not merged else {
                "collection": merged[0]["collection"], "document_id": merged[0]["id"],
                "distance": round(merged[0]["distance"], 6)},
            "gold_rank": gold_rank,
            "top1_correct": bool(merged and (merged[0]["collection"], merged[0]["id"]) == gold),
            "public_kept": len(kept),
            "public_by_reason": report["by_reason"],
            "gold_in_top5": gold_in_top5 is not None,
            "gold_public": bool(gold_in_top5 and any(
                h.get("_collection") == gold[0] and h.get("_id") == gold[1] for h in kept)),
            "gold_review_status": (gold_in_top5 or {}).get("metadata", {}).get("review_status"),
            "per_collection": per_collection,
        })

    summary = {
        "cases": len(results),
        "collections_open": sorted(collections),
        "collection_errors": errors,
        "top1_correct": sum(1 for r in results if r["top1_correct"]),
        "hit_at_5": sum(1 for r in results if r["gold_rank"]),
        "gold_public": sum(1 for r in results if r["gold_public"]),
        "cases_with_public_hit": sum(1 for r in results if r["public_kept"]),
        "public_reasons": dict(Counter(k for r in results for k in r["public_by_reason"])),
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps({"summary": summary, "cases": results},
                                         ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
