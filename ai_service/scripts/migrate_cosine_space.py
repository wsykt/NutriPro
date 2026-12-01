"""Chroma 集合迁移到 cosine space（修复 L2/cosine 语义错配）。

背景
----
集合创建时**没设 `hnsw:space`**，Chroma 默认 L2 距离；而
`retriever.search()` 按 cosine 语义解释（`similarity = 1 - distance`）。

后果（实测）：相关文档的 L2 distance 常在 0.9~1.2，`1 - distance`
全落在 `MIN_SIMILARITY_THRESHOLD=0.15` 之下被过滤 ——
**检索结果长期接近空，且不报错**。
例："糖尿病人可以吃西瓜吗" vs 糖尿病条目，真实 cos = 0.525，
但 L2 distance = 0.9499 → 代码算出的 similarity = 0.05 → 被过滤。

Chroma 的集合 space **创建时确定、之后不可改**，所以必须：
  读出全部 (id, document, metadata) → 删除旧集合 → 用 cosine space
  重建 → 写回。embedding 由 chroma 的 embedding_function 自动重算。

用法：
    python scripts/migrate_cosine_space.py            # 执行迁移
    python scripts/migrate_cosine_space.py --dry-run  # 只检查不迁移
"""

import os
import shutil
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

COLLECTIONS = ("kb_food", "kb_crowd", "kb_guide", "kb_literature", "kb_templates")


def main():
    dry_run = "--dry-run" in sys.argv

    from config.settings import settings

    chroma_dir = settings.CHROMA_DB_PATH
    if not dry_run:
        backup = f"{chroma_dir}.bak-l2-{time.strftime('%Y%m%d_%H%M%S')}"
        shutil.copytree(chroma_dir, backup)
        print(f"已备份 Chroma 目录 → {backup}")

    from vector.retriever import retriever

    for name in COLLECTIONS:
        col = retriever.collections[name]
        space = (col.metadata or {}).get("hnsw:space")
        count = col.count()
        print(f"[{name}] 现有 {count} 条，space={space!r}")
        if space == "cosine":
            print(f"  已是 cosine，跳过")
            continue
        if count == 0:
            print(f"  空集合，仅重建空间设置")
        if dry_run:
            continue

        # 1) 读出全部数据
        data = col.get(include=["documents", "metadatas"])
        ids = list(data.get("ids") or [])
        docs = list(data.get("documents") or [])
        metas = list(data.get("metadatas") or [])

        # 2) 删除旧集合
        retriever.client.delete_collection(name)

        # 3) 以 cosine space 重建
        from vector.retriever import BGEEmbeddingFunction
        new_col = retriever.client.get_or_create_collection(
            name,
            embedding_function=BGEEmbeddingFunction(),
            metadata={"hnsw:space": "cosine"},
        )
        retriever.collections[name] = new_col

        # 4) 写回（分批，避免单次过大）
        batch = 200
        for i in range(0, len(ids), batch):
            new_col.upsert(
                ids=ids[i:i + batch],
                documents=docs[i:i + batch],
                metadatas=[metas[j] if j < len(metas) else {} for j in range(i, min(i + batch, len(metas)))] or None,
            )
        print(f"  已迁移 {len(ids)} 条 → cosine space（新计数 {new_col.count()}）")

    # 重建 BM25（与向量通道保持一致）
    if not dry_run:
        retriever._build_bm25_index()
        print("\nBM25 索引已重建")


if __name__ == "__main__":
    main()
