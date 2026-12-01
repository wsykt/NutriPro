# -*- coding: utf-8 -*-
"""把迁移包入库到 ChromaDB（T7 前置）。

为什么需要这一步
----------------
之前评测用的是"从 md 现切的 chunk"，线上检索用的是 ChromaDB 里的旧数据 ——
**两套东西**。这种情况下算出来的分数既不代表线上效果，也不完全代表迁移包质量。

这个脚本把迁移包的 45 个 md 切分、编码、写入 ChromaDB，
之后评测和线上就用同一份数据。

设计决定
--------
**1. 新集合 `kb_v5`，不动旧集合**

旧集合（kb_food / kb_crowd / kb_guide / kb_literature / kb_templates / kb_staging）
共 8879 条，是之前导入的。直接覆盖的风险太大 —— 如果新数据有问题，旧的就回不来了。
所以写新集合，验证通过后再切换线上检索指向它。

**2. id 用 `path#anchor`，与题库 relevant_ids 同构**

这样检索结果能直接和题库比对，不需要额外的映射表。

**3. 文档编码不加查询前缀**

BGE 是不对称的：查询加前缀、文档不加。`vector/embedder.py` 之前的 `encode()`
对文档也加了前缀，会让向量偏离训练分布。

**4. 分批写入**

3529 条一次性写入 ChromaDB 容易超时，按 500 一批。

用法
----
    python scripts/ingest_kb_v5.py --md-dir <md> --mapping <map>
    python scripts/ingest_kb_v5.py ... --verify    # 只校验不写入
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_kb_chunks import build, load_mapping  # noqa: E402
from config.settings import resolve_chroma_db_path  # noqa: E402

COLLECTION = "kb_v5"
CHROMA_PATH = resolve_chroma_db_path()
MODEL_DIR = "models/bge-base-zh-v1.5"
BATCH = 500


def get_client():
    import chromadb
    from chromadb.config import Settings
    return chromadb.PersistentClient(
        path=CHROMA_PATH,
        settings=Settings(anonymized_telemetry=False, allow_reset=False),
    )


def encode_docs(texts: List[str]) -> Any:
    """编码文档。**不加查询前缀**（BGE 的非对称用法）。"""
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(MODEL_DIR, local_files_only=True, device="cpu")
    return model.encode(texts, normalize_embeddings=True, batch_size=32,
                        show_progress_bar=False)


def ingest(md_dir: str, mapping: Optional[str], *, force: bool = False) -> Dict[str, Any]:
    chunks = build(md_dir, load_mapping(mapping))
    print(f"切分：{len(chunks)} 个 chunk")

    client = get_client()
    existing = [c.name for c in client.list_collections()]
    if COLLECTION in existing:
        if not force:
            raise SystemExit(
                f"集合 {COLLECTION} 已存在。加 --force 覆盖（会先删除）。\n"
                f"现有集合：{existing}")
        print(f"删除旧集合 {COLLECTION}")
        client.delete_collection(COLLECTION)

    col = client.create_collection(
        name=COLLECTION,
        metadata={"hnsw:space": "cosine", "source": "知识库迁移包-20261027"},
    )

    # 文档内容 = anchor + 正文。anchor 放前面，让它在向量里权重更靠前
    texts = [f"{c.anchor} {c.text}" for c in chunks]

    # 向量缓存：编码 3702 条要 6 分钟，失败重跑时不该再等一遍。
    #
    # **指纹必须覆盖实际编码的文本**。旧实现只哈希 chunk id ——
    # 正文改了、id 没改，缓存照样命中，等于把切分/提取的改动全抵消掉。
    # 现在交给 kb_forge.vector_cache，它同时覆盖 文本 + 模型身份 + 编码设置。
    from kb_forge.vector_cache import load_or_encode, model_descriptor

    cache = Path("eval/datasets/t7-v5/ingest_vecs.npz")
    vecs, cinfo = load_or_encode(
        cache, texts, encode_docs,
        model_id=json.dumps(model_descriptor(MODEL_DIR), sort_keys=True),
        normalize=True, prefix='document',
        extra={'purpose': 'kb_v5-ingest', 'model_dir': MODEL_DIR},
    )
    if cinfo['hit']:
        print(f"向量缓存命中：{cache}（{cinfo['detail'].get('rows')} 条）")
    else:
        print(f"向量未命中（{cinfo['reason']}），已重新编码并写回：{cache}")
    if cinfo['reason'] in ('format_mismatch', 'fingerprint_mismatch'):
        print(f"  原因明细：{cinfo['detail']}")

    total = 0
    for i in range(0, len(chunks), BATCH):
        part = chunks[i:i + BATCH]
        col.add(
            ids=[c.id for c in part],
            documents=[c.text for c in part],
            embeddings=[v.tolist() for v in vecs[i:i + BATCH]],
            metadatas=[{
                "path": c.path,
                "anchor": c.anchor,
                "kind": c.kind,
                "chars": c.chars,
                "source": "迁移包v5",
            } for c in part],
        )
        total += len(part)
        print(f"  写入 {total}/{len(chunks)}", end="\r")

    print(f"\n完成：{total} 条写入 {COLLECTION}")
    return {"collection": COLLECTION, "count": total, "chunks": len(chunks)}


def verify() -> Dict[str, Any]:
    """校验集合状态。**只读**。"""
    client = get_client()
    names = [c.name for c in client.list_collections()]
    if COLLECTION not in names:
        return {"exists": False, "collections": names}

    col = client.get_collection(COLLECTION)
    n = col.count()

    # 抽一条看 metadata 结构
    sample = col.get(limit=3, include=["metadatas", "documents"])
    return {
        "exists": True,
        "count": n,
        "collections": names,
        "sample_ids": sample["ids"][:3],
        "sample_meta": sample["metadatas"][:2],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="迁移包入库")
    ap.add_argument("--md-dir")
    ap.add_argument("--mapping")
    ap.add_argument("--force", action="store_true", help="覆盖已有集合")
    ap.add_argument("--verify", action="store_true", help="只校验不写入")
    args = ap.parse_args()

    if args.verify:
        r = verify()
        print(f"集合存在：{r['exists']}")
        if r["exists"]:
            print(f"条数：{r['count']}")
            print(f"样例 id：{r['sample_ids']}")
            print(f"样例 metadata：{r['sample_meta']}")
        else:
            print(f"现有集合：{r['collections']}")
        return 0 if r["exists"] else 1

    if not args.md_dir:
        raise SystemExit("需要 --md-dir")

    r = ingest(args.md_dir, args.mapping, force=args.force)
    print(f"\n校验：{verify()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
