# -*- coding: utf-8 -*-
"""知识来源审批写入入口（按文件批，落片段；追加式审计）。

用法：
  python scripts/kb_approval.py files  --registry <R>
  python scripts/kb_approval.py status --registry <R> --file 成人肥胖食养指南
  python scripts/kb_approval.py approve --registry <R> --file 成人肥胖食养指南 --reviewer 张三 --note "已核对原文"
  python scripts/kb_approval.py revoke  --registry <R> --file 成人肥胖食养指南 --reviewer 张三 --note "页码有误"

规则：
  - --reviewer 必须显式给出，无默认值、不写占位值；
  - 按文件展开到该文件下全部片段，同时写 alias.review_status 与 source.review_status；
  - 每次状态变化写一行 review_audit_log（追加式，不更新、不删除）；
  - 状态未变时不写审计，返回 changed=0。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Dict, List

TARGETS = {"approve": "approved", "revoke": "pending_review"}
PLACEHOLDER_REVIEWERS = {"system", "auto", "unknown", "-", "待定", "n/a", "none"}


def _ensure_schema(con: sqlite3.Connection) -> None:
    cols = {r[1] for r in con.execute("PRAGMA table_info(alias)")}
    for col in ("reviewed_by", "reviewed_at", "review_note"):
        if col not in cols:
            con.execute(f"ALTER TABLE alias ADD COLUMN {col} TEXT")
    con.execute(
        """CREATE TABLE IF NOT EXISTS review_audit_log (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               action TEXT NOT NULL,
               scope TEXT NOT NULL,
               file_name TEXT NOT NULL,
               reviewer TEXT NOT NULL,
               reviewed_at TEXT NOT NULL,
               note TEXT,
               affected_count INTEGER NOT NULL,
               source_ids TEXT NOT NULL,
               document_ids TEXT NOT NULL,
               content_hashes TEXT NOT NULL,
               registry_path TEXT NOT NULL
           )"""
    )
    con.commit()


def _resolve_file(con: sqlite3.Connection, needle: str) -> str:
    rows = [json.loads(r[0] or "{}").get("original_file") or ""
            for r in con.execute("select metadata_json from alias "
                                 "where collection_name in ('kb_guide','kb_crowd')")]
    files = sorted({f for f in rows if f})
    if needle in files:
        return needle
    matched = [f for f in files if needle in f]
    if len(matched) == 1:
        return matched[0]
    raise SystemExit(f"文件匹配失败：{'未找到' if not matched else '匹配到多个'} {matched or needle}")


def _rows_for_file(con: sqlite3.Connection, file_name: str) -> List[Dict[str, object]]:
    out = []
    for r in con.execute(
        "select a.document_id, a.collection_name, a.source_id, a.chunk_id, "
        "a.metadata_json, a.review_status, c.text, s.locator as source_locator, "
        "s.review_status as source_review_status "
        "from alias a join chunk c on c.chunk_id=a.chunk_id "
        "join source s on s.source_id=a.source_id "
        "where a.collection_name in ('kb_guide','kb_crowd')"
    ):
        meta = json.loads(r["metadata_json"] or "{}")
        if meta.get("original_file") != file_name:
            continue
        out.append({
            "document_id": r["document_id"],
            "collection": r["collection_name"],
            "source_id": r["source_id"],
            "chunk_id": r["chunk_id"],
            "review_status": r["review_status"],
            "source_review_status": r["source_review_status"],
            "locator": (meta.get("locator") or "").strip(),
            "source_locator": (r["source_locator"] or "").strip(),
            "text": r["text"] or "",
        })
    return out


def list_files(registry: str) -> Dict[str, object]:
    con = sqlite3.connect(registry)
    con.row_factory = sqlite3.Row
    all_rows = []
    for r in con.execute(
        "select a.document_id, a.metadata_json, a.review_status from alias a "
        "where a.collection_name in ('kb_guide','kb_crowd')"
    ):
        meta = json.loads(r["metadata_json"] or "{}")
        f = meta.get("original_file")
        if f:
            all_rows.append((f, r["review_status"]))
    con.close()
    agg: Dict[str, Dict[str, int]] = {}
    for f, status in all_rows:
        item = agg.setdefault(f, {"chunks": 0, "approved": 0})
        item["chunks"] += 1
        item["approved"] += int(status == "approved")
    return {"files": [{"file": k, **v} for k, v in sorted(agg.items())]}


def status(registry: str, file_name: str) -> Dict[str, object]:
    con = sqlite3.connect(registry)
    con.row_factory = sqlite3.Row
    resolved = _resolve_file(con, file_name)
    rows = _rows_for_file(con, resolved)
    con.close()
    return {
        "file": resolved,
        "chunks": len(rows),
        "approved": sum(1 for r in rows if r["review_status"] == "approved"),
        "source_approved": sum(1 for r in rows if r["source_review_status"] == "approved"),
        "missing_locator": sum(1 for r in rows if not r["locator"]),
        "missing_source_locator": sum(1 for r in rows if not r["source_locator"]),
    }


def decide(registry: str, file_name: str, action: str, reviewer: str,
           note: str = "") -> Dict[str, object]:
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise SystemExit("必须显式提供 --reviewer，系统不填默认值")
    if reviewer.lower() in PLACEHOLDER_REVIEWERS:
        raise SystemExit(f"拒绝占位批准人：{reviewer}")
    if action not in TARGETS:
        raise SystemExit(f"未知动作：{action}")
    target = TARGETS[action]

    con = sqlite3.connect(registry)
    con.row_factory = sqlite3.Row
    _ensure_schema(con)
    resolved = _resolve_file(con, file_name)
    rows = _rows_for_file(con, resolved)
    if not rows:
        raise SystemExit(f"文件下没有片段：{resolved}")

    missing = [r["document_id"] for r in rows if not (r["source_locator"] or r["locator"])]
    if missing:
        raise SystemExit(f"有 {len(missing)} 条缺 locator，先跑 backfill_source_locator.py：{missing[:3]}")

    changed = [r for r in rows
               if r["review_status"] != target or r["source_review_status"] != target]
    if not changed:
        con.close()
        return {"file": resolved, "action": action, "changed": 0, "already_in_state": True}

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for r in changed:
        con.execute(
            "update alias set review_status=?, reviewed_by=?, reviewed_at=?, review_note=? "
            "where document_id=? and collection_name=?",
            (target, reviewer, now, note, r["document_id"], r["collection"]))
    source_ids = sorted({r["source_id"] for r in changed})
    for sid in source_ids:
        con.execute("update source set review_status=? where source_id=?", (target, sid))

    hashes = {r["document_id"]: hashlib.sha256(r["text"].encode("utf-8")).hexdigest()
              for r in changed}
    con.execute(
        "insert into review_audit_log(action, scope, file_name, reviewer, reviewed_at, note, "
        "affected_count, source_ids, document_ids, content_hashes, registry_path) "
        "values (?,?,?,?,?,?,?,?,?,?,?)",
        (action, "file", resolved, reviewer, now, note, len(changed),
         json.dumps(source_ids, ensure_ascii=False),
         json.dumps([r["document_id"] for r in changed], ensure_ascii=False),
         json.dumps(hashes, ensure_ascii=False), registry))
    audit_id = con.execute("select last_insert_rowid()").fetchone()[0]
    con.commit()
    con.close()
    return {"file": resolved, "action": action, "review_status": target, "changed": len(changed),
            "source_rows": len(source_ids), "reviewer": reviewer, "reviewed_at": now,
            "audit_id": audit_id, "already_in_state": False}


def main() -> None:
    ap = argparse.ArgumentParser(description="知识来源审批（按文件）")
    ap.add_argument("command", choices=["files", "status", "approve", "revoke"])
    ap.add_argument("--registry", required=True)
    ap.add_argument("--file", default="")
    ap.add_argument("--reviewer", default="")
    ap.add_argument("--note", default="")
    args = ap.parse_args()
    if args.command == "files":
        out = list_files(args.registry)
    elif args.command == "status":
        out = status(args.registry, args.file)
    else:
        out = decide(args.registry, args.file, args.command, args.reviewer, args.note)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
