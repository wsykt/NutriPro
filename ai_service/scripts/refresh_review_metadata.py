# -*- coding: utf-8 -*-
"""批准/撤销后刷新 Chroma 向量元数据里的 review_status，使运行时与库内一致。

范围：只刷 registry 中该文件对应的片段，且只刷它在 registry 里所属的集合
（kb_guide / kb_crowd）；不碰 kb_staging、不碰其他文件、不重算 embedding。

幂等：逐条比对现有 metadata.review_status，相同则跳过；重复执行 changed=0。
默认 dry-run，--apply 才写。

用法：
  python scripts/refresh_review_metadata.py --registry R --file 成人肥胖食养指南
  python scripts/refresh_review_metadata.py --registry R --file 成人肥胖食养指南 --apply
  python scripts/refresh_review_metadata.py --self-test
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from config.settings import resolve_chroma_db_path  # noqa: E402

BATCH = 256


def _resolve_file(registry: str, needle: str) -> str:
    con = sqlite3.connect(registry)
    files = sorted({json.loads(r[0] or "{}").get("original_file") or ""
                    for r in con.execute("select metadata_json from alias "
                                         "where collection_name in ('kb_guide','kb_crowd')")} - {""})
    con.close()
    if needle in files:
        return needle
    matched = [f for f in files if needle in f]
    if len(matched) == 1:
        return matched[0]
    raise SystemExit(f"文件匹配失败：{'未找到' if not matched else '匹配到多个'} {matched or needle}")


def _load_targets(registry: str, file_name: str) -> List[Dict[str, str]]:
    con = sqlite3.connect(registry)
    con.row_factory = sqlite3.Row
    rows = []
    for r in con.execute(
        "select a.document_id, a.collection_name, a.review_status, "
        "a.reviewed_by, a.reviewed_at, a.metadata_json "
        "from alias a where a.collection_name in ('kb_guide','kb_crowd')"
    ):
        meta = json.loads(r["metadata_json"] or "{}")
        if meta.get("original_file") != file_name:
            continue
        rows.append({
            "document_id": r["document_id"],
            "collection": r["collection_name"],
            "review_status": r["review_status"] or "",
            "reviewed_by": r["reviewed_by"] or "",
            "reviewed_at": r["reviewed_at"] or "",
        })
    con.close()
    return rows


def _chunks(seq: List[str]):
    for i in range(0, len(seq), BATCH):
        yield seq[i:i + BATCH]


def refresh(registry: str, chroma_path: str, file_name: str, apply: bool = False) -> Dict[str, object]:
    import chromadb

    file_name = _resolve_file(registry, file_name)
    targets = _load_targets(registry, file_name)
    if not targets:
        raise SystemExit(f"registry 中找不到该文件的片段：{file_name}")
    by_coll: Dict[str, List[Dict[str, str]]] = {}
    for t in targets:
        by_coll.setdefault(t["collection"], []).append(t)

    client = chromadb.PersistentClient(path=chroma_path)
    started = time.perf_counter()
    detail: Dict[str, Dict[str, int]] = {}
    samples: List[Dict[str, str]] = []
    for coll_name, items in sorted(by_coll.items()):
        coll = client.get_collection(coll_name)
        n_changed = n_same = n_missing = 0
        for batch in _chunks(items):
            ids = [it["document_id"] for it in batch]
            got = coll.get(ids=ids, include=["metadatas"])
            exist = {i: (m or {}) for i, m in zip(got["ids"], got["metadatas"])}
            upd_ids, upd_metas = [], []
            for it in batch:
                doc = it["document_id"]
                if doc not in exist:
                    n_missing += 1
                    continue
                meta = {k: v for k, v in exist[doc].items() if not str(k).startswith("chroma:")}
                want = {"review_status": it["review_status"]}
                if it["reviewed_by"]:
                    want["reviewed_by"] = it["reviewed_by"]
                if it["reviewed_at"]:
                    want["reviewed_at"] = it["reviewed_at"]
                if all(str(meta.get(k, "")) == str(v) for k, v in want.items()):
                    n_same += 1
                    continue
                meta.update(want)
                upd_ids.append(doc)
                upd_metas.append(meta)
                if len(samples) < 3:
                    samples.append({"collection": coll_name, "document_id": doc,
                                    "before_review_status": exist[doc].get("review_status"),
                                    "after_review_status": it["review_status"]})
            if apply and upd_ids:
                coll.update(ids=upd_ids, metadatas=upd_metas)
            n_changed += len(upd_ids)
        detail[coll_name] = {"candidates": len(items), "changed": n_changed,
                             "unchanged": n_same, "missing_in_chroma": n_missing}
    elapsed = time.perf_counter() - started
    total_changed = sum(v["changed"] for v in detail.values())
    return {
        "registry": registry,
        "chroma_path": chroma_path,
        "file": file_name,
        "applied": apply,
        "chunks": len(targets),
        "would_change": total_changed if not apply else 0,
        "changed": total_changed if apply else 0,
        "unchanged": sum(v["unchanged"] for v in detail.values()),
        "missing_in_chroma": sum(v["missing_in_chroma"] for v in detail.values()),
        "by_collection": detail,
        "samples": samples,
        "elapsed_seconds": round(elapsed, 3),
        "elapsed_ms_per_chunk": round(elapsed * 1000 / max(len(targets), 1), 2),
    }


def self_test() -> Dict[str, object]:
    """不依赖真实库：临时 Chroma 里造 2 个集合并验证幂等/耗时。"""
    import chromadb

    tmp = Path(tempfile.mkdtemp(prefix="refresh_selftest_"))
    try:
        client = chromadb.PersistentClient(path=str(tmp))
        n = 300
        for name in ("kb_guide", "kb_crowd"):
            coll = client.create_collection(name, metadata={"hnsw:space": "cosine"})
            ids = [f"{name}_doc_{i}" for i in range(n)]
            coll.add(ids=ids, embeddings=[[0.001 * i] * 8 for i in range(n)],
                     metadatas=[{"collection": name, "status": "draft"} for _ in ids],
                     documents=["x" * 20 for _ in ids])
        registry = tmp / "registry.sqlite3"
        con = sqlite3.connect(registry)
        con.execute("create table alias(document_id text, collection_name text, review_status text, "
                    "reviewed_by text, reviewed_at text, metadata_json text)")
        for name in ("kb_guide", "kb_crowd"):
            for i in range(n):
                con.execute("insert into alias values (?,?,?,?,?,?)",
                            (f"{name}_doc_{i}", name, "approved", "自检用户", "2026-11-15T00:00:00+00:00",
                             json.dumps({"original_file": "自检文件.pdf"}, ensure_ascii=False)))
        con.commit()
        con.close()

        first = refresh(str(registry), str(tmp), "自检文件.pdf", apply=True)
        second = refresh(str(registry), str(tmp), "自检文件.pdf", apply=True)
        # 读回校验
        got = client.get_collection("kb_crowd").get(ids=["kb_crowd_doc_7"], include=["metadatas"])
        return {
            "self_test": True,
            "seeded": n * 2,
            "first_run": {k: first[k] for k in ("changed", "unchanged", "missing_in_chroma",
                                                "elapsed_seconds", "elapsed_ms_per_chunk")},
            "second_run": {k: second[k] for k in ("changed", "unchanged", "missing_in_chroma",
                                                  "elapsed_seconds", "elapsed_ms_per_chunk")},
            "idempotent": second["changed"] == 0 and second["unchanged"] == n * 2,
            "read_back": got["metadatas"][0],
            "other_keys_preserved": got["metadatas"][0].get("status") == "draft",
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="刷新向量元数据 review_status")
    ap.add_argument("--registry")
    ap.add_argument("--chroma-path", default=resolve_chroma_db_path())
    ap.add_argument("--file", default="")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        out = self_test()
    else:
        if not args.registry or not args.file:
            raise SystemExit("需要 --registry 与 --file（或使用 --self-test）")
        out = refresh(args.registry, args.chroma_path, args.file, args.apply)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
