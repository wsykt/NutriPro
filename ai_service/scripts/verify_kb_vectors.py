# -*- coding: utf-8 -*-
"""校验 ChromaDB 里的向量是否由**当前语料**算出（只读，不重写集合）。

为什么需要这个
--------------
缓存指纹修好之后，能保证"以后不会再用旧向量"。但**已经入库的那批**呢？

旧缓存按 id 复用，完全可能出现这种情况：

    正文改成 A'，id 没变 → 缓存命中 → 向量还是按 A 算的
    → 库里 document 字段是 A'，embedding 却是 A 的

这种情况下检索结果和文档对不上，而任何只比条数、只比 id 的检查都看不出来。

三项检查
--------
A. **id 集合**：当前切分出的 chunk id 与集合里的 id 是否完全一致
B. **文档文本**：逐条比 `document` 字段与当前 chunk 正文
C. **向量**：抽样重新编码，与库里存的 embedding 比

C 是唯一能发现"文档新、向量旧"的检查，但它要跑模型，所以抽样。
抽样是**确定性**的（按 id 排序等距取），不是随机 —— 结果可复现。

注意一个既有设计差异（不是 bug，但比对时必须按它来）
--------------------------------------------------
入库时：
    document  = c.text            ← 库里存的
    embedding = encode(anchor + ' ' + c.text)   ← 向量是按这个算的
所以校验向量要用 `anchor + 文本`，校验文档只用 `文本`。
搞反了会得到"全部不匹配"的假报警。

用法
----
    python scripts/verify_kb_vectors.py --md-dir <md> --mapping <mapping.json>
    python scripts/verify_kb_vectors.py ... --sample 40 --out result.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_kb_chunks import build, load_mapping  # noqa: E402
from config.settings import resolve_chroma_db_path  # noqa: E402

COLLECTION = "kb_v5"
CHROMA_PATH = resolve_chroma_db_path()
MODEL_DIR = "models/bge-base-zh-v1.5"
# 向量比对的容差。同一模型同一输入在 CPU 上应逐位相同；
# 留一点余量给不同 BLAS 实现的累加顺序差异。
ABS_TOL = 1e-3


def get_collection(name: str):
    import chromadb
    from chromadb.config import Settings

    client = chromadb.PersistentClient(
        path=CHROMA_PATH,
        settings=Settings(anonymized_telemetry=False, allow_reset=False),
    )
    return client.get_collection(name)


def sample_ids(ids: List[str], n: int) -> List[str]:
    """按排序后等距抽样 —— 确定性，换台机器也是同一批。"""
    ordered = sorted(ids)
    if n >= len(ordered):
        return ordered
    step = len(ordered) / float(n)
    return [ordered[int(i * step)] for i in range(n)]


def run(md_dir: str, mapping: str | None, *, collection: str = COLLECTION,
        sample: int = 40) -> Dict[str, Any]:
    chunks = build(md_dir, load_mapping(mapping))
    by_id = {c.id: c for c in chunks}
    col = get_collection(collection)
    stored = col.get(include=["documents", "metadatas"])
    stored_ids = set(stored["ids"])
    stored_doc = dict(zip(stored["ids"], stored["documents"]))

    # A. id 集合
    chunk_ids = set(by_id)
    missing = sorted(chunk_ids - stored_ids)
    extra = sorted(stored_ids - chunk_ids)
    check_a = {
        "chunk_ids": len(chunk_ids),
        "collection_ids": len(stored_ids),
        "missing_in_collection": len(missing),
        "extra_in_collection": len(extra),
        "samples_missing": missing[:5],
        "samples_extra": extra[:5],
        "pass": not missing and not extra,
    }

    # B. 文档文本
    common = sorted(chunk_ids & stored_ids)
    diff_docs = [i for i in common if (stored_doc.get(i) or "") != by_id[i].text]
    check_b = {
        "compared": len(common),
        "mismatched": len(diff_docs),
        "samples": [{"id": i,
                     "stored_prefix": (stored_doc.get(i) or "")[:60],
                     "current_prefix": by_id[i].text[:60]} for i in diff_docs[:5]],
        "pass": not diff_docs,
    }

    # C. 向量抽样
    pick = sample_ids(common, sample)
    got = col.get(ids=pick, include=["embeddings"])
    emb = {i: v for i, v in zip(got["ids"], got["embeddings"])}

    from sentence_transformers import SentenceTransformer
    t0 = time.time()
    model = SentenceTransformer(MODEL_DIR, local_files_only=True, device="cpu")
    texts = [f"{by_id[i].anchor} {by_id[i].text}" for i in pick]
    fresh = model.encode(texts, normalize_embeddings=True, batch_size=32,
                         show_progress_bar=False)
    elapsed = time.time() - t0

    import numpy as np
    rows = []
    for i, v in zip(pick, fresh):
        old = np.asarray(emb[i], dtype="float32")
        new = np.asarray(v, dtype="float32")
        diff = float(np.abs(old - new).max())
        cos = float(np.dot(old, new) / (np.linalg.norm(old) * np.linalg.norm(new) + 1e-12))
        rows.append({"id": i, "max_abs_diff": diff, "cosine": cos,
                     "stored_norm": float(np.linalg.norm(old)),
                     "fresh_norm": float(np.linalg.norm(new))})

    worst = max(rows, key=lambda r: r["max_abs_diff"]) if rows else None
    bad = [r for r in rows if r["max_abs_diff"] > ABS_TOL]
    check_c = {
        "sampled": len(rows),
        "mismatched": len(bad),
        "abs_tol": ABS_TOL,
        "worst": worst,
        "samples_bad": bad[:5],
        "encode_seconds": round(elapsed, 1),
        "pass": not bad,
    }

    verdict = {
        "ids_match": check_a["pass"],
        "documents_match": check_b["pass"],
        "vectors_match": check_c["pass"],
    }
    verdict["pass"] = all(verdict.values())

    return {
        "collection": collection,
        "md_dir": md_dir,
        "mapping": mapping,
        "checks": {"A_ids": check_a, "B_documents": check_b, "C_vectors": check_c},
        "verdict": verdict,
        "note": ("C 通过说明抽样那几十条的向量与当前语料一致；"
                 "不是全量证明，但能抓住「文档新、向量旧」这类整体性偏差。"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="校验库内向量与当前语料是否一致（只读）")
    ap.add_argument("--md-dir", required=True)
    ap.add_argument("--mapping")
    ap.add_argument("--collection", default=COLLECTION)
    ap.add_argument("--sample", type=int, default=40)
    ap.add_argument("--out")
    args = ap.parse_args()

    r = run(args.md_dir, args.mapping, collection=args.collection, sample=args.sample)

    a, b, c = r["checks"]["A_ids"], r["checks"]["B_documents"], r["checks"]["C_vectors"]
    print(f"集合：{r['collection']}")
    print()
    print(f"A) id 集合：chunk {a['chunk_ids']} / 库 {a['collection_ids']}"
          f"  缺 {a['missing_in_collection']} 多 {a['extra_in_collection']}"
          f"  → {'通过' if a['pass'] else '不通过'}")
    print(f"B) 文档文本：比对 {b['compared']} 条，不一致 {b['mismatched']}"
          f"  → {'通过' if b['pass'] else '不通过'}")
    if b["samples"]:
        for s in b["samples"]:
            print(f"     库：{s['stored_prefix']!r}")
            print(f"     语料：{s['current_prefix']!r}")
    print(f"C) 向量抽样：{c['sampled']} 条，超出容差 {c['mismatched']}"
          f"（容差 {c['abs_tol']}，编码耗时 {c['encode_seconds']}s）"
          f"  → {'通过' if c['pass'] else '不通过'}")
    if c["worst"]:
        w = c["worst"]
        print(f"     最差一条：max_abs_diff={w['max_abs_diff']:.2e} cosine={w['cosine']:.6f}")
    print()
    print(f"结论：{'通过' if r['verdict']['pass'] else '未通过'}  {r['verdict']}")

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"\n已写入：{args.out}")
    return 0 if r["verdict"]["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
