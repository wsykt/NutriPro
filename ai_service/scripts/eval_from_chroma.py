# -*- coding: utf-8 -*-
"""Evaluate a selected Chroma collection, not necessarily the production data source.
Strict and file-level hits measure retrieval, not clinical correctness or activation readiness.
"""

from __future__ import annotations

import argparse
import time
import json
from datetime import datetime, timezone
from importlib.metadata import version
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import resolve_chroma_db_path  # noqa: E402
from eval.retrieval_manifest import corpus_manifest, tree_manifest, file_hash, gold_key_coverage
from eval.retrieval_report import build_report
from eval.knowledge_gate import load_dataset, ref_key, usable_evidence  # noqa: E402

MODEL_DIR = "models/bge-base-zh-v1.5"
CHROMA_PATH = resolve_chroma_db_path()
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "eval" / "datasets" / "t7-v5" / "t7_dataset_v5.json"


def main() -> int:
    ap = argparse.ArgumentParser(description="从 ChromaDB 检索评测")
    ap.add_argument("--collection", default="kb_v5")
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET))
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--out")
    ap.add_argument("--chroma-path", default=CHROMA_PATH)
    ap.add_argument("--model-dir", default=MODEL_DIR)
    ap.add_argument("--compare-exact", action="store_true", help="Compare same stored vectors using exact cosine; no re-embedding documents")
    args = ap.parse_args()

    if args.top_k < 1:
        ap.error("--top-k must be positive")

    import chromadb
    from chromadb.config import Settings
    from sentence_transformers import SentenceTransformer

    client = chromadb.PersistentClient(
        path=args.chroma_path,
        settings=Settings(anonymized_telemetry=False, allow_reset=False),
    )
    names = [c.name for c in client.list_collections()]
    if args.collection not in names:
        raise SystemExit(f"集合 {args.collection} 不存在。现有：{names}")

    col = client.get_collection(args.collection)
    print(f"集合 {args.collection}：{col.count()} 条")

    items = load_dataset(args.dataset)["items"]
    ev = usable_evidence(items)
    print(f"证据题：{len(ev)}")

    if not ev:
        raise SystemExit("没有可用证据题，未执行检索")
    if col.count() == 0:
        raise SystemExit("检索集合为空")

    started_at = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()
    include = ["documents", "metadatas"] + (["embeddings"] if args.compare_exact else [])
    corpus = col.get(include=include)
    manifest = corpus_manifest(corpus["ids"], corpus["documents"], corpus["metadatas"])
    coverage = gold_key_coverage(items, corpus["ids"])
    print(f"目标键覆盖：{coverage['target_key_available']}/{coverage['total']}")
    model_manifest = tree_manifest(args.model_dir)
    model = SentenceTransformer(args.model_dir, local_files_only=True, device="cpu")
    queries = [QUERY_PREFIX + c["query"] for c in ev]
    qvecs = model.encode(queries, normalize_embeddings=True, batch_size=32,
                         show_progress_bar=False)

    res = col.query(query_embeddings=[v.tolist() for v in qvecs],
                    n_results=min(args.top_k, col.count()), include=["metadatas", "distances"])

    if len(res["ids"]) != len(ev):
        raise ValueError("retrieval_result_count_mismatch")
    report = build_report(items, {case["id"]:ids for case,ids in zip(ev,res["ids"])}, args.top_k)
    for row, distances in zip(report["cases"], res["distances"]):
        if len(row["retrieved"]) != len(distances):
            raise ValueError("retrieval_distance_count_mismatch")
        for entry, distance in zip(row["retrieved"], distances):
            entry["distance"] = distance
    report.update(collection=args.collection, collection_count=col.count(),
                  model_path=args.model_dir, query_prefix=QUERY_PREFIX, normalize_embeddings=True,
                  collection_metadata=col.metadata, corpus_hash=manifest["sha256"],
                  corpus_hash_status="recorded", corpus_manifest=manifest,
                  gold_key_coverage=coverage,
                  model_manifest=model_manifest, production_source_verified=False,
                  started_at_utc=started_at,
                  code_hashes={str(p.relative_to(Path(__file__).resolve().parents[1])):file_hash(p)
                      for p in [Path(__file__).resolve(), Path(__file__).resolve().parents[1]/"eval/retrieval_report.py",
                                Path(__file__).resolve().parents[1]/"eval/retrieval_manifest.py",
                                Path(__file__).resolve().parents[1]/"eval/knowledge_gate.py"]},
                  dependencies={name:version(name) for name in ("chromadb","sentence-transformers","numpy")})
    if args.compare_exact:
        import numpy as np
        vectors=np.asarray(corpus["embeddings"],dtype=np.float32)
        norms=np.linalg.norm(vectors,axis=1)
        if not np.isfinite(vectors).all() or np.any(norms==0):
            raise ValueError("invalid_stored_vectors")
        vectors=vectors/norms[:,None]
        exact_results={}
        for case,qv in zip(ev,qvecs):
            scores=vectors @ (qv/np.linalg.norm(qv))
            ranked=sorted(range(len(scores)), key=lambda i:(-float(scores[i]),corpus["ids"][i]))[:args.top_k]
            exact_results[case["id"]]=[corpus["ids"][i] for i in ranked]
        exact=build_report(items,exact_results,args.top_k)
        report["exact_comparison"]={"method":"exact_cosine_same_stored_embeddings",
            "strict_hit":exact["strict_hit"],"file_level_hit":exact["file_level_hit"],
            "cases":[{"case_id":a["case_id"],"same_order":a["retrieved"]==b["retrieved"],
                "same_ids":set(v["id"] for v in a["retrieved"])==set(v["id"] for v in b["retrieved"]),
                "exact_strict_hit":b["strict_hit"],"exact_file_hit":b["file_hit"],
                "exact_ids":[v["id"] for v in b["retrieved"]]}
                for a,b in zip(report["cases"],exact["cases"])]}
        # Compare IDs only: ANN entries also carry distances.
        for row,ann in zip(report["exact_comparison"]["cases"],report["cases"]):
            row["same_order"] = row["exact_ids"] == [v["id"] for v in ann["retrieved"]]
    after=col.get(include=["documents","metadatas"])
    if corpus_manifest(after["ids"],after["documents"],after["metadatas"]) != manifest:
        raise ValueError("corpus_changed_during_evaluation")
    report["elapsed_seconds"]=round(time.perf_counter()-started,3)
    print(f"严格 Hit@{args.top_k}: {report['strict_hit']}/{report['total']}")
    print(f"文件级 Hit@{args.top_k}: {report['file_level_hit']}/{report['total']}")
    print("检索报告不代表知识启用验收；拒答、专业审核未在此执行。")
    if args.out:
        import json
        target=Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(f"已写入 {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
