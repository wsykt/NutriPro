# -*- coding: utf-8 -*-
"""Chroma 持久索引维护（docs/356，副本专用）。

背景
----
Chroma 1.5.9 的 ``LocalPersistentHnswSegment`` 只在
``_num_log_records_since_last_persist >= hnsw:sync_threshold``（默认 1000）时
才把内存索引持久化。小于 1000 行的集合很可能长期停在 **wal_only**：
只有 ``data_level0.bin / header.bin / length.bin / link_lists.bin``，
没有 ``index_metadata.pickle`` 与 sqlite ``max_seq_id``。这类集合每次新进程
首读都靠 WAL 重放，属于运行时脆弱状态。

本模块只做三件事，且**只在调用方给出的副本目录上做**：

1. ``inspect_collections``：只读 sqlite + 段目录，判定每个集合是否 persistent；
2. ``rebuild_collections``：用集合 API 读回全部行（含原向量），改名旧集合、
   新建同名集合并显式设置 ``hnsw.sync_threshold``，按原 ID / 原向量写回；
3. ``cold_start_probe``：用已有向量做查询向量，验证新进程首查与 HNSW 读取。

**不接触正式目录、不手改 SQLite/WAL、不删除 pickle。**
正式切换必须停服、备份、替换目录并在切换后跑同一探针；回退用备份目录。

注意：`cold_start_probe` 要在**新进程**里跑。同一进程若已用默认 settings 打开过
同一路径，再以不同 settings 建 PersistentClient 会报 `Chroma already exists ...
with different settings`——这恰好证明"新进程首查"必须单独测。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from chromadb.api.types import EmbeddingFunction

# 重建时显式写进 collection configuration，不改 collection metadata。
# 3 是刻意取小：只要写入几条就会触发 _persist()，避免再次落回 wal_only。
PERSIST_SYNC_THRESHOLD = 3

WAL_ONLY_FILES = {"data_level0.bin", "header.bin", "length.bin", "link_lists.bin"}
PERSIST_MARKER = "index_metadata.pickle"


class OfflineEmbeddingFunction(EmbeddingFunction):
    """只用于重建集合的占位 EF。

    Chroma 的 collection schema 只记录 ``{"type": "legacy"}``，不记录类名；
    重建时带一个 legacy EF，生产侧再用真实 ``BGEEmbeddingFunction`` 打开即可。
    读写都显式传 embeddings / query_embeddings，本函数不会真正被调用。
    """

    def __init__(self):
        pass

    def __call__(self, input):  # pragma: no cover - 显式传向量时不会走到
        raise RuntimeError("OfflineEmbeddingFunction 不计算向量；请显式传 embeddings")


# ---------------------------------------------------------------- 只读检查

def manifest(path: str | Path) -> Dict:
    """目录字节清单（文件相对路径 + 字节数 + sha256）。"""
    root = Path(path)
    files = []
    total = 0
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        data = p.read_bytes()
        total += len(data)
        files.append({
            "path": str(p.relative_to(root)).replace(os.sep, "/"),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()
    return {"path": str(root), "files": len(files), "bytes": total, "digest": digest, "entries": files}


def _collection_rows(db_path: Path) -> List[Dict]:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return [dict(r) for r in conn.execute("SELECT id, name FROM collections ORDER BY name")]


def _segments(conn: sqlite3.Connection, collection_id: str) -> List[Dict]:
    rows = conn.execute(
        "SELECT id, type, scope FROM segments WHERE collection=?", (collection_id,)
    ).fetchall()
    out = []
    for r in rows:
        # 1.5.9 的 HNSW 段目录名就是 segment id（segment_metadata 可能为空）。
        out.append({
            "id": r["id"],
            "type": r["type"],
            "scope": r["scope"],
            "segment_dir": r["id"] if "hnsw" in (r["type"] or "") else None,
        })
    return out


def inspect_collections(path: str | Path) -> Dict:
    """只读判定每个集合是否 persistent；不打开 Chroma 客户端。"""
    root = Path(path)
    db_path = root / "chroma.sqlite3"
    if not db_path.exists():
        raise FileNotFoundError(f"找不到 {db_path}")
    out = []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        for col in _collection_rows(db_path):
            segs = _segments(conn, col["id"])
            metadata_ids = [s["id"] for s in segs if s["scope"] == "METADATA"]
            rows = conn.execute(
                "SELECT COUNT(*) AS n FROM embeddings WHERE segment_id IN "
                f"({','.join('?' * len(metadata_ids))})", metadata_ids
            ).fetchone() if metadata_ids else None
            vector_dirs = []
            for seg in segs:
                if "hnsw" not in (seg["type"] or "") or not seg["segment_dir"]:
                    continue
                seg_root = root / seg["segment_dir"]
                files = sorted(p.name for p in seg_root.glob("*")) if seg_root.exists() else []
                max_seq = conn.execute(
                    "SELECT seq_id FROM max_seq_id WHERE segment_id=?", (seg["id"],)
                ).fetchone()
                vector_dirs.append({
                    "segment_id": seg["id"],
                    "path": seg["segment_dir"],
                    "files": files,
                    "persistent": PERSIST_MARKER in files,
                    "max_seq_id": max_seq["seq_id"] if max_seq else None,
                })
            persistent = bool(vector_dirs) and all(
                v["persistent"] and v["max_seq_id"] is not None for v in vector_dirs)
            out.append({
                "name": col["name"],
                "collection_id": col["id"],
                "rows": int(rows["n"] if rows else 0),
                "vector_segments": vector_dirs,
                "persistent": persistent,
                "state": "persistent" if persistent else ("wal_only" if vector_dirs else "unknown"),
            })
    return {"path": str(root), "manifest": manifest(root), "collections": out}


def copy_snapshot(src: str | Path, dst: str | Path) -> Dict:
    """整目录复制（先复制到临时目录再改名，避免读方看到半个副本）。"""
    src_p, dst_p = Path(src), Path(dst)
    if dst_p.exists():
        raise FileExistsError(f"目标已存在，拒绝覆盖: {dst_p}")
    tmp = dst_p.with_name(dst_p.name + ".copying")
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src_p, tmp)
    tmp.rename(dst_p)
    before = manifest(src_p)
    after = manifest(dst_p)
    return {
        "source": str(src_p),
        "copy": str(dst_p),
        "copy_equals_source": before["digest"] == after["digest"],
        "source_manifest": before,
        "copy_manifest": after,
    }


# ---------------------------------------------------------------- 重建

def _vectors_equal(a: Iterable[float], b: Iterable[float], tolerance: float = 1e-5) -> bool:
    return all(abs(float(x) - float(y)) <= tolerance for x, y in zip(a, b))


def rebuild_collections(path: str | Path, names: Optional[Iterable[str]] = None,
                        stamp: Optional[str] = None, verify: bool = True) -> Dict:
    """把 wal_only 集合重建为 persistent。**只应在副本目录调用。**

    - 读回原 documents / metadatas / embeddings；
    - 原集合改名 ``<name>__coldstart_orig_<stamp>``（保留回退对象）；
    - 新建同名集合，configuration 里 ``hnsw.sync_threshold=3``；
    - 按原 ID / 原文 / 原 metadata / 原向量写回；不重算 embedding；
    - 旧集合默认**不删除**，由 ``finalize_rebuild`` 在核对后删。
    """
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    root = Path(path)
    if not (root / "chroma.sqlite3").exists():
        raise FileNotFoundError(f"找不到 {root / 'chroma.sqlite3'}")
    stamp = stamp or time.strftime("%Y%m%d%H%M%S")
    client = chromadb.PersistentClient(
        path=str(root), settings=ChromaSettings(anonymized_telemetry=False)
    )
    existing = {c.name: c for c in client.list_collections()}
    targets = list(names) if names else [n for n in existing if not n.endswith("__coldstart_orig_" + stamp)]
    results = []
    for name in targets:
        if name not in existing:
            results.append({"name": name, "status": "missing"})
            continue
        col = existing[name]
        before = col.get(include=["documents", "metadatas", "embeddings"])
        ids = before.get("ids") or []
        docs = before.get("documents") or []
        metas = before.get("metadatas") or []
        embeddings = before.get("embeddings")
        if embeddings is None:
            results.append({"name": name, "status": "no_embeddings"})
            continue
        embeddings = [list(map(float, v)) for v in embeddings]
        metadata = dict(col.metadata or {})
        metadata.pop("hnsw:sync_threshold", None)
        old_name = f"{name}__coldstart_orig_{stamp}"
        col.modify(name=old_name)
        new_col = client.create_collection(
            name=name,
            metadata=metadata,
            configuration={
                "hnsw": {
                    "space": metadata.get("hnsw:space", "cosine"),
                    "sync_threshold": PERSIST_SYNC_THRESHOLD,
                }
            },
            embedding_function=OfflineEmbeddingFunction(),
        )
        if ids:
            new_col.add(ids=list(ids), documents=list(docs), metadatas=list(metas),
                        embeddings=embeddings)
        after = new_col.get(include=["documents", "metadatas", "embeddings"])
        after_ids = list(after.get("ids") or [])
        after_emb = after.get("embeddings")
        after_emb = [] if after_emb is None else [list(map(float, v)) for v in after_emb]
        id_match = after_ids == list(ids)
        vector_match = len(after_emb) == len(embeddings) and all(
            _vectors_equal(a, b) for a, b in zip(embeddings, after_emb)
        )
        results.append({
            "name": name,
            "status": "rebuilt",
            "old_name": old_name,
            "rows_before": len(ids),
            "rows_after": len(after_ids),
            "ids_match": id_match,
            "vectors_match": vector_match,
            "sync_threshold": PERSIST_SYNC_THRESHOLD,
        })
    client._system.stop() if hasattr(client, "_system") else None
    inspect = inspect_collections(root)
    if verify:
        for item in results:
            if item.get("status") == "rebuilt":
                state = next((c for c in inspect["collections"] if c["name"] == item["name"]), None)
                item["persistent"] = bool(state and state["persistent"])
    return {"path": str(root), "stamp": stamp, "results": results,
            "inspect": inspect, "manifest": inspect["manifest"]}


def prune_orphan_vector_dirs(path: str | Path) -> Dict:
    """删除 sqlite 已不再引用的 HNSW 段目录（delete_collection 不清理目录）。

    安全前提：所有现存集合都必须是 persistent，且目录名是 36 位 UUID、不在
    ``segments`` 表里。只动副本，不动正式目录。
    """
    root = Path(path)
    db_path = root / "chroma.sqlite3"
    state = inspect_collections(root)
    if not all(c["persistent"] for c in state["collections"]):
        raise RuntimeError("仍有集合不是 persistent，拒绝清理孤儿目录")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        referenced = {r[0] for r in conn.execute("SELECT id FROM segments")}
    removed = []
    for p in sorted(root.iterdir()):
        if not p.is_dir():
            continue
        name = p.name
        if len(name) != 36 or name.count("-") != 4:
            continue
        if name in referenced:
            continue
        shutil.rmtree(p)
        removed.append(name)
    return {"path": str(root), "removed": removed, "manifest": manifest(root)}


def finalize_rebuild(path: str | Path, stamp: str) -> Dict:
    """核对通过后删除 ``__coldstart_orig_<stamp>`` 旧集合。删除前再确认新集合存在。"""
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    root = Path(path)
    client = chromadb.PersistentClient(
        path=str(root), settings=ChromaSettings(anonymized_telemetry=False)
    )
    names = [c.name for c in client.list_collections()]
    removed = []
    for old in list(names):
        if not old.endswith("__coldstart_orig_" + stamp):
            continue
        new_name = old[: -len("__coldstart_orig_" + stamp)]
        if new_name not in names:
            raise RuntimeError(f"新集合 {new_name} 不存在，拒绝删除旧集合 {old}")
        client.delete_collection(old)
        removed.append(old)
    return {"path": str(root), "stamp": stamp, "removed": removed}


# ---------------------------------------------------------------- 冷启动探针

def cold_start_probe(path: str | Path, names: Optional[Iterable[str]] = None,
                     limit: int = 3) -> Dict:
    """全新进程内打开客户端并首查；查询向量取自该集合已有行，不加载 BGE。"""
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    root = Path(path)
    client = chromadb.PersistentClient(
        path=str(root), settings=ChromaSettings(anonymized_telemetry=False)
    )
    existing = {c.name: c for c in client.list_collections()}
    out = []
    for name in (list(names) if names else list(existing)):
        started = time.perf_counter()
        col = existing.get(name)
        if col is None:
            out.append({"name": name, "ok": False, "error": "collection_missing"})
            continue
        try:
            count = col.count()
            sample = col.get(limit=max(1, min(limit, count or 1)),
                             include=["embeddings", "documents"])
            vectors = sample.get("embeddings")
            if vectors is None or len(vectors) == 0:
                out.append({"name": name, "ok": count == 0, "count": count,
                            "note": "empty_or_no_embeddings"})
                continue
            res = col.query(query_embeddings=[list(map(float, vectors[0]))], n_results=min(3, count))
            out.append({
                "name": name,
                "ok": True,
                "count": count,
                "first_ids": (res.get("ids") or [[]])[0],
                "elapsed_sec": round(time.perf_counter() - started, 4),
            })
        except Exception as exc:  # 记录后继续，让调用方看到是哪一类失败
            out.append({"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}",
                        "elapsed_sec": round(time.perf_counter() - started, 4)})
    return {"path": str(root), "probe_pid": os.getpid(), "collections": out,
            "all_ok": all(item.get("ok") for item in out)}


def maintenance_plan(live_path: str | Path, copy_path: str | Path,
                     collections: Optional[Iterable[str]] = None) -> Dict:
    """输出正式切换 / 回退清单；本函数不执行任何变更。"""
    return {
        "live_path": str(live_path),
        "copy_path": str(copy_path),
        "collections": list(collections or []),
        "preconditions": [
            "确认 ai_service 已停（8002 无监听）",
            "记录正式目录 manifest，与最近一次一致",
            "确认没有并行任务打开同一副本目录",
        ],
        "switch_steps": [
            "复制正式目录为一次性备份（不要原地修改）",
            f"把 {copy_path} 复制到正式路径",
            "启动 ai_service",
            "跑 cold_start_probe：三集合 count + 首查、kb_food 对照、混合查询",
            "核对三集合 index_metadata.pickle 与 max_seq_id 均存在",
        ],
        "rollback_steps": [
            "停 ai_service",
            "把正式目录改名为 *_failed_<stamp>",
            "把切换前备份改回正式路径",
            "启动并跑同一 cold_start_probe；逻辑摘要应等于切换前 manifest",
        ],
        "version": "chroma-maintenance-v1",
    }
