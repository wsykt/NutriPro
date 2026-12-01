# -*- coding: utf-8 -*-
"""语义检索评测（T7）—— BGE 向量 vs BM25 基线。

为什么做这个
------------
BM25 基线卡在 18.5%。诊断显示两类失败：

1. **47 条"文档对了、段落不对"** —— 排序问题
2. **41 条"完全没找对文件"** —— 语义 gap

第 2 类 BM25 无解：用户问「血糖生成指数按数值怎么分级？」，语料写「表1 GI的分类要求」，
bigram 重叠只有 `GI`。这需要语义理解。

已有的 BM25 参数（k1/b）**不动**，这个脚本只做独立对照。

关键实现细节
------------
**查询加前缀，文档不加。**

BGE 的官方用法是：查询前加 `为这个句子生成向量以用于检索: `，文档直接编码。
项目里 `vector/embedder.py` 的 `encode()` 对**所有**文本都加了前缀 ——
这对文档编码是错的，会让文档向量偏离查询空间。

所以这里自己调 `model.encode`，不走那个封装。

缓存
----
3529 个 chunk 编码要 5-6 分钟（CPU）。向量存 npz，重跑时直接加载。

用法
----
    python scripts/eval_semantic.py --md-dir <md> --mapping <map> --dataset <json>
    python scripts/eval_semantic.py ... --mode hybrid   # 向量 + BM25 融合
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.knowledge_gate import load_dataset, ref_key, usable_evidence  # noqa: E402
from scripts.build_kb_chunks import build, load_mapping  # noqa: E402

MODEL_DIR = "models/bge-base-zh-v1.5"
# BGE 官方查询前缀。只加在查询上，文档不加。
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


def _load_model():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(MODEL_DIR, local_files_only=True, device="cpu")


def encode_chunks(chunks: List[Any], cache: Optional[str] = None) -> np.ndarray:
    """编码所有 chunk。有缓存且**指纹一致**才复用。

    旧实现只比 `vec.shape[0] == len(chunks)` —— 条数一样就用旧向量，
    正文改了完全看不出来，评测结果会被旧向量抵消。
    现在指纹覆盖 文本 + 模型身份 + 编码设置，任何一项变了都重新编码。
    """
    from kb_forge.vector_cache import load_or_encode, model_descriptor

    # 文档：anchor + 正文，**不加查询前缀**
    texts = [f"{c.anchor} {c.text}" for c in chunks]

    def _encode(batch: List[str]) -> np.ndarray:
        model = _load_model()
        t0 = time.time()
        vec = model.encode(batch, normalize_embeddings=True, batch_size=32,
                           show_progress_bar=False)
        print(f"编码 {len(batch)} 个 chunk：{time.time()-t0:.1f}s")
        return vec

    vec, info = load_or_encode(
        cache, texts, _encode,
        model_id=json.dumps(model_descriptor(MODEL_DIR), sort_keys=True),
        normalize=True, prefix='document',
        extra={'purpose': 't7-eval', 'model_dir': MODEL_DIR},
    )
    if info['hit']:
        print(f"向量缓存命中：{cache}")
    elif cache:
        print(f"向量缓存未命中（{info['reason']}），已重新编码")
    return vec


def encode_queries(queries: List[str]) -> np.ndarray:
    model = _load_model()
    # 查询：**加前缀**
    texts = [QUERY_PREFIX + q for q in queries]
    return model.encode(texts, normalize_embeddings=True, batch_size=32,
                        show_progress_bar=False)


def evaluate_mode(chunks, chunk_vec, items, query_vec, *, mode: str,
                  bm25_weight: float = 0.5) -> Dict[str, Any]:
    """跑评测。

    @param mode "vector" 纯向量 / "hybrid" 向量+BM25 分数融合
    """
    from kb_forge.chunk_retriever import ChunkRetriever

    id_list = [c.id for c in chunks]
    # 同 id 的多段（页内切分）：向量检索时按 id 去重取最高分
    id_to_indices: Dict[str, List[int]] = {}
    for i, cid in enumerate(id_list):
        id_to_indices.setdefault(cid, []).append(i)

    bm25 = ChunkRetriever(chunks) if mode == "hybrid" else None

    hit = 0
    details = []
    for case, qv in zip(items, query_vec):
        if case.get("type") != "evidence" or case.get("status") == "blocked":
            continue

        sims = chunk_vec @ qv                      # 已归一化，点积即余弦

        # 同 id 取最高分
        id_scores: Dict[str, float] = {}
        for cid, idxs in id_to_indices.items():
            id_scores[cid] = float(np.max(sims[idxs]))

        if mode == "hybrid":
            # BM25 分数归一化到 0-1 后与余弦融合
            bm_hits = bm25.search(case["query"], top_k=50)
            if bm_hits:
                peak = max(h.score for h in bm_hits) or 1.0
                for h in bm_hits:
                    id_scores[h.id] = (bm25_weight * (h.score / peak)
                                       + (1 - bm25_weight) * id_scores.get(h.id, 0.0))

        top = sorted(id_scores.items(), key=lambda kv: kv[1], reverse=True)[:5]
        top_ids = {ref_key(t[0]) for t in top}
        rel = {ref_key(x) for x in (case.get("relevant_ids") or [])}
        ok = bool(rel & top_ids)
        if ok:
            hit += 1
        details.append({"case": case["id"], "hit": ok,
                        "top": [t[0].split("#")[-1][:20] for t in top[:3]]})

    total = len([c for c in items
                 if c.get("type") == "evidence" and c.get("status") != "blocked"])
    return {"mode": mode, "hit": hit, "total": total,
            "hit_at_5": round(hit / total, 4) if total else 0.0,
            "details": details}


def main() -> int:
    ap = argparse.ArgumentParser(description="语义检索评测")
    ap.add_argument("--md-dir", required=True)
    ap.add_argument("--mapping")
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--cache", default="eval/datasets/t7-v5/chunk_vecs.npz")
    ap.add_argument("--out")
    ap.add_argument("--mode", default="vector", choices=["vector", "hybrid"])
    args = ap.parse_args()

    chunks = build(args.md_dir, load_mapping(args.mapping))
    items = load_dataset(args.dataset)["items"]
    print(f"chunk: {len(chunks)}  题目: {len(items)}")

    chunk_vec = encode_chunks(chunks, args.cache)

    # 只编码证据题（拒答题不参与 Hit@5）
    ev = [c for c in items if c.get("type") == "evidence" and c.get("status") != "blocked"]
    queries = [c["query"] for c in ev]
    query_vec = encode_queries(queries)
    print(f"编码查询：{len(queries)} 条")

    result = evaluate_mode(chunks, chunk_vec, ev, query_vec, mode=args.mode)

    print(f"\n**{result['mode']} Hit@5 = {result['hit_at_5']:.1%}**"
          f"（{result['hit']}/{result['total']}）")
    print(f"对照：BM25 基线 18.5%")

    if args.out:
        Path(args.out).write_text(
            json.dumps({k: v for k, v in result.items() if k != "details"},
                       ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
