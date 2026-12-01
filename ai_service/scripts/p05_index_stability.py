# -*- coding: utf-8 -*-
"""P05：检索索引稳定性收口用的只读探针（全程在副本上跑，live 只读）。

子命令：
    snapshot  --src <dir> --dst <dir>      从源目录生成一致性副本（sqlite 用 backup API）
    hash      --dir <dir> --out <json>     逐文件 sha256 / 大小
    classify  --chroma <dir> --out <json>  按集合判定 持久索引 / WAL-only，并统计未落盘向量
    mkvectors --cases <json> --out <json>  只生成一次固定查询向量（BGE，离线）
    probe     --chroma <dir> --vectors <json> --out <json>
                                          打开客户端，逐集合 count/get/query，记录 top5 与错误

设计约束：
  - 不重算 embedding、不写任何业务元数据；
  - 打开客户端本身会让 Chroma 回放 WAL 并重写段文件，这是被测行为，不是副作用意外；
  - 段文件 sha 的“前后对比”必须在探针进程退出后由另一个进程执行 `hash` 才能反映落盘结果。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List

AI_ROOT = Path(__file__).resolve().parents[1]
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

COLLECTIONS = ("kb_guide", "kb_crowd", "kb_literature", "kb_food", "kb_templates", "kb_staging", "kb_v5")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_snapshot(args) -> int:
    src, dst = Path(args.src), Path(args.dst)
    if not src.is_dir():
        sys.exit("[错误] 源目录不存在：%s" % src)
    if dst.exists() and any(dst.iterdir()) and not args.overwrite:
        sys.exit("[错误] 目标非空：%s（确认覆盖加 --overwrite）" % dst)
    if dst.exists() and args.overwrite:
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)

    lock = src / "chroma.sqlite3"
    if not lock.exists():
        sys.exit("[错误] 源缺少 chroma.sqlite3")

    # 1) 段目录逐文件复制（不含 sqlite 及其 -wal/-shm）
    copied = []
    for item in src.iterdir():
        if item.name.startswith("chroma.sqlite3"):
            continue
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target)
            for base, _, names in os.walk(target):
                for n in names:
                    p = Path(base) / n
                    copied.append(p)
        else:
            shutil.copy2(item, target)
            copied.append(target)

    # 2) sqlite 用 backup API（只读源，保证一致快照）
    dst_db = dst / "chroma.sqlite3"
    s = sqlite3.connect("file:%s?mode=ro" % lock.as_posix(), uri=True)
    d = sqlite3.connect(str(dst_db))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()

    files = []
    for p in sorted(dst.rglob("*")):
        if p.is_file():
            files.append({"path": str(p.relative_to(dst)).replace("\\", "/"),
                          "bytes": p.stat().st_size, "sha256": sha256(p)})
    payload = {"src": str(src), "dst": str(dst), "file_count": len(files),
               "total_bytes": sum(f["bytes"] for f in files), "files": files}
    out = Path(args.out) if args.out else dst.parent / (dst.name + "_manifest.json")
    Path(out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[snapshot] %d 文件 / %d 字节 → %s" % (len(files), payload["total_bytes"], dst))
    return 0


def cmd_hash(args) -> int:
    root = Path(args.dir)
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            files.append({"path": str(p.relative_to(root)).replace("\\", "/"),
                          "bytes": p.stat().st_size, "sha256": sha256(p)})
    payload = {"dir": str(root), "file_count": len(files), "files": files}
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[hash] %d 文件 → %s" % (len(files), args.out))
    return 0


def _tables(conn: sqlite3.Connection) -> List[str]:
    return [r[0] for r in conn.execute("select name from sqlite_master where type='table'")]


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute("pragma table_info(%s)" % table)]


def cmd_classify(args) -> int:
    root = Path(args.chroma)
    db = root / "chroma.sqlite3"
    conn = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
    tables = _tables(conn)
    info: Dict[str, Any] = {"chroma": str(root), "tables": tables, "collections": {}}

    # 集合 → 向量段
    seg_rows = list(conn.execute("select id, type, scope, collection from segments"))
    segs_by_collection: Dict[str, List[str]] = {}
    seg_type: Dict[str, str] = {}
    for sid, typ, _scope, cid in seg_rows:
        segs_by_collection.setdefault(cid, []).append(sid)
        seg_type[sid] = typ

    max_seq: Dict[str, int] = {}
    if "max_seq_id" in tables:
        for sid, seq in conn.execute("select segment_id, seq_id from max_seq_id"):
            max_seq[sid] = seq

    counts: Dict[str, int] = {}
    for cid, cnt in conn.execute("select segment_id, count(*) from embeddings group by segment_id"):
        counts[cid] = cnt

    # WAL：embeddings_queue 中 seq_id 超出该段 max_seq_id 且带 vector 的条数
    wal_vec: Dict[str, int] = {}
    wal_all: Dict[str, int] = {}
    wal_seq_range: Dict[str, Any] = {}
    if "embeddings_queue" in tables:
        qcols = _columns(conn, "embeddings_queue")
        has_vec = "vector" in qcols
        vec_expr = "sum(case when vector is not null and length(vector)>0 then 1 else 0 end)" if has_vec else "0"
        for topic, total, withvec, lo, hi in conn.execute(
                "select topic, count(*), %s, min(seq_id), max(seq_id) from embeddings_queue group by topic" % vec_expr):
            wal_all[topic] = total
            wal_vec[topic] = withvec
            wal_seq_range[topic] = [lo, hi]

    # 集合级 WAL 待回放（topic = collection id）
    topic = "persistent://default/default/%s"
    for name, cid in conn.execute("select name, id from collections"):
        if name not in COLLECTIONS:
            continue
        vsegs = [s for s in segs_by_collection.get(cid, []) if "hnsw" in (seg_type.get(s) or "")]
        msegs = [s for s in segs_by_collection.get(cid, []) if "hnsw" not in (seg_type.get(s) or "")]
        pickle_present = {}
        seg_dir_info = {}
        for sid in segs_by_collection.get(cid, []):
            d = root / sid
            pickle_present[sid] = (d / "index_metadata.pickle").exists()
            if d.is_dir():
                seg_dir_info[sid] = sorted(p.name for p in d.iterdir() if p.is_file())
        max_vector = max((max_seq.get(s, -1) for s in vsegs), default=None)
        t = topic % cid
        floor = max_vector if max_vector is not None else -1
        backlog_vec = 0
        backlog_all = 0
        if "embeddings_queue" in tables and t in wal_all:
            for (v,) in conn.execute(
                    "select vector from embeddings_queue where topic=? and seq_id>?", (t, floor)):
                backlog_all += 1
                if v is not None and len(v) > 0:
                    backlog_vec += 1
        backlog_detail = {
            "topic": t,
            "max_seq_id_vector_floor": floor,
            "wal_rows_total": wal_all.get(t, 0),
            "wal_rows_with_vector": wal_vec.get(t, 0),
            "wal_rows_after_floor": backlog_all,
            "wal_vector_after_floor": backlog_vec,
            "wal_seq_range": wal_seq_range.get(t),
        }
        persistent = bool(vsegs) and all(max_seq.get(s) is not None and pickle_present.get(s) for s in vsegs)
        info["collections"][name] = {
            "id": cid,
            # 业务条数以 METADATA 段为准（embeddings 行挂在 metadata 段）
            "embeddings_rows": sum(counts.get(s, 0) for s in msegs),
            "vector_segments": vsegs,
            "metadata_segments": msegs,
            "max_seq_id_vector": max_vector,
            "index_metadata_pickle": pickle_present,
            "segment_files": seg_dir_info,
            "persistent_index": persistent,
            "classification": "persistent" if persistent else "wal_only",
            "wal_vector_backlog": backlog_vec,
            "per_vector_segment": backlog_detail,
        }
    conn.close()
    info["totals"] = {
        "collections": len(info["collections"]),
        "persistent": sorted(k for k, v in info["collections"].items() if v["persistent_index"]),
        "wal_only": sorted(k for k, v in info["collections"].items() if not v["persistent_index"]),
        "wal_vector_backlog_all": sum(v["wal_vector_backlog"] for v in info["collections"].values()),
    }
    Path(args.out).write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(info["totals"], ensure_ascii=False))
    return 0


def cmd_mkvectors(args) -> int:
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from vector.retriever import BGEEmbeddingFunction

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))["cases"]
    ef = BGEEmbeddingFunction()
    payload = {"model": "bge", "items": []}
    for c in cases:
        vec = ef([c["query"]])[0]
        payload["items"].append({"id": c["id"], "query": c["query"],
                                 "relevant_collection": c.get("relevant_collection"),
                                 "relevant_ids": c.get("relevant_ids"),
                                 "vector": [round(float(x), 7) for x in vec]})
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print("[mkvectors] %d 条 → %s" % (len(payload["items"]), args.out))
    return 0


def cmd_probe(args) -> int:
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    vectors = json.loads(Path(args.vectors).read_text(encoding="utf-8"))["items"]
    # 每个集合取一条代表性查询（取 bge 向量，不重算语料 embedding）
    probe_map = {}
    for it in vectors:
        probe_map.setdefault(it["relevant_collection"], it)

    result: Dict[str, Any] = {"chroma": args.chroma, "started_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
                              "collections": {}, "errors": {}}
    try:
        client = chromadb.PersistentClient(path=args.chroma,
                                           settings=ChromaSettings(anonymized_telemetry=False))
    except Exception as exc:
        result["fatal"] = "%s: %s" % (type(exc).__name__, str(exc))
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"fatal": result["fatal"]}, ensure_ascii=False))
        return 0

    for name in COLLECTIONS:
        entry: Dict[str, Any] = {"count": None, "get_ok": None, "query_ok": None, "error": None}
        if args.warmup:
            import time
            time.sleep(args.warmup)
        try:
            col = client.get_collection(name)
        except Exception as exc:
            entry["error"] = "get_collection %s: %s" % (type(exc).__name__, str(exc)[:300])
            result["collections"][name] = entry
            result["errors"][name] = entry["error"]
            continue
        try:
            entry["count"] = col.count()
        except Exception as exc:
            entry["error"] = "count %s: %s" % (type(exc).__name__, str(exc)[:300])
        try:
            got = col.get(limit=3, include=["metadatas"])
            entry["get_ok"] = len(got.get("ids") or [])
        except Exception as exc:
            entry["get_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
            entry["error"] = entry.get("error") or entry["get_error"]
        probe = probe_map.get(name)
        if probe:
            try:
                r = col.query(query_embeddings=[probe["vector"]], n_results=5,
                              include=["distances", "metadatas"])
                entry["query_ok"] = True
                entry["top5"] = [{"id": i, "distance": round(float(d), 6)}
                                 for i, d in zip(r["ids"][0], r["distances"][0])]
                entry["probe_id"] = probe["id"]
                entry["probe_query"] = probe["query"]
            except Exception as exc:
                entry["query_ok"] = False
                entry["query_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
                entry["error"] = entry.get("error") or entry["query_error"]
        result["collections"][name] = entry
    result["finished_at"] = __import__("datetime").datetime.now().isoformat(timespec="seconds")
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {k: ("ok" if v.get("count") is not None and not v.get("error") else (v.get("error") or "?")[:120])
               for k, v in result["collections"].items()}
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def cmd_analyze(args) -> int:
    """比对多次 reopen 的 top5 与段文件 sha（before/after 成对）。"""
    ev = Path(args.dir)
    probes = []
    for i in range(1, args.runs + 1):
        probes.append(json.loads((ev / ("%sprobe_%d.json" % (args.prefix, i))).read_text(encoding="utf-8")))

    cols = sorted(probes[0]["collections"])
    stability: Dict[str, Any] = {}
    for c in cols:
        groups: Dict[str, List[int]] = {}
        for i, p in enumerate(probes, start=1):
            e = p["collections"].get(c, {})
            sig = json.dumps(e.get("top5"), ensure_ascii=False, sort_keys=True)
            groups.setdefault(sig, []).append(i)
        stability[c] = {
            "distinct_top5": len(groups),
            "groups": [{"runs": v, "top5": json.loads(k)} for k, v in groups.items()],
        }

    def load(n: str) -> Dict[str, str]:
        d = json.loads((ev / n).read_text(encoding="utf-8"))
        return {f["path"]: f["sha256"] for f in d["files"]}

    baseline = load(args.baseline) if args.baseline else None
    run_diffs = []
    prev = baseline
    for i in range(1, args.runs + 1):
        b = load("%shash_before_%d.json" % (args.prefix, i))
        a = load("%shash_after_%d.json" % (args.prefix, i))
        changed = sorted(k for k in b if b[k] != a.get(k))
        drift = sorted(k for k in b if prev is not None and b[k] != prev.get(k))
        run_diffs.append({"run": i, "changed_in_run": changed, "vs_prev_run": drift})
        prev = a

    payload = {"runs": args.runs, "top5_stability": stability, "run_diffs": run_diffs,
               "all_collections_ok": all(
                   not p["collections"][c].get("error") for p in probes for c in cols)}
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for c, s in stability.items():
        print("%-13s distinct_top5=%d runs=%s" % (c, s["distinct_top5"],
                                                  [g["runs"] for g in s["groups"]]))
    for r in run_diffs:
        print("run %2d changed=%d %s | vs_prev=%d %s" % (
            r["run"], len(r["changed_in_run"]), r["changed_in_run"],
            len(r["vs_prev_run"]), r["vs_prev_run"]))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("snapshot"); p.add_argument("--src", required=True); p.add_argument("--dst", required=True)
    p.add_argument("--out"); p.add_argument("--overwrite", action="store_true"); p.set_defaults(fn=cmd_snapshot)

    p = sub.add_parser("hash"); p.add_argument("--dir", required=True); p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_hash)

    p = sub.add_parser("classify"); p.add_argument("--chroma", required=True); p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_classify)

    p = sub.add_parser("mkvectors"); p.add_argument("--cases", required=True); p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_mkvectors)

    p = sub.add_parser("probe"); p.add_argument("--chroma", required=True)
    p.add_argument("--vectors", required=True); p.add_argument("--out", required=True)
    p.add_argument("--warmup", type=float, default=0.0, help="每集合查询前等待秒数")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("analyze"); p.add_argument("--dir", required=True)
    p.add_argument("--runs", type=int, default=10); p.add_argument("--baseline")
    p.add_argument("--prefix", default="reopen_")
    p.add_argument("--out", required=True); p.set_defaults(fn=cmd_analyze)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
