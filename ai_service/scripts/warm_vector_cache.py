# -*- coding: utf-8 -*-
"""预热向量缓存：编码但不写数据库。

为什么单独做这一步
------------------
入库脚本把"编码"和"写 ChromaDB"绑在一起，导致：

1. 想验缓存就得连数据库一起动 —— 而 `--force` 会先删集合，风险太大
2. 编码失败（6 分钟白跑）和写入失败混在一个退出码里，不好定位

拆开之后：`warm_vector_cache.py` 只负责把向量算出来并按新格式落盘，
`ingest_kb_v5.py` 之后跑就能命中缓存，几秒完成。

**不碰数据库。** 只写 `eval/datasets/t7-v5/ingest_vecs.npz`。

用法
----
    python scripts/warm_vector_cache.py --md-dir <md>
    python scripts/warm_vector_cache.py --md-dir <md> --out result.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.vector_cache import load_or_encode, model_descriptor  # noqa: E402
from scripts.build_kb_chunks import build, load_mapping  # noqa: E402

MODEL_DIR = "models/bge-base-zh-v1.5"
CACHE_FILE = "eval/datasets/t7-v5/ingest_vecs.npz"


def encode_docs(texts: List[str]) -> Any:
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(MODEL_DIR, local_files_only=True, device="cpu")
    return model.encode(texts, normalize_embeddings=True, batch_size=32,
                        show_progress_bar=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="预热向量缓存（不写数据库）")
    ap.add_argument("--md-dir", required=True)
    ap.add_argument("--mapping")
    ap.add_argument("--out")
    args = ap.parse_args()

    chunks = build(args.md_dir, load_mapping(args.mapping))
    texts = [f"{c.anchor} {c.text}" for c in chunks]
    print(f"切分：{len(chunks)} 个 chunk")

    model_id = json.dumps(model_descriptor(MODEL_DIR), sort_keys=True)
    t0 = time.time()
    vecs, info = load_or_encode(
        CACHE_FILE, texts, encode_docs,
        model_id=model_id, normalize=True, prefix="document",
        extra={"purpose": "kb_v5-ingest", "model_dir": MODEL_DIR},
    )
    elapsed = time.time() - t0

    print(f"命中：{info['hit']}  原因：{info['reason']}")
    print(f"耗时：{elapsed:.1f}s  形状：{vecs.shape}")
    print(f"指纹：{info['fingerprint']}")
    if info.get("written"):
        print(f"已写入：{info['written']}")

    result = {
        "md_dir": args.md_dir,
        "chunk_count": len(chunks),
        "shape": list(vecs.shape),
        "hit": info["hit"],
        "reason": info["reason"],
        "fingerprint": info["fingerprint"],
        "detail": info.get("detail"),
        "seconds": round(elapsed, 1),
        "cache_file": CACHE_FILE,
        "database_touched": False,
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"已写入：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
