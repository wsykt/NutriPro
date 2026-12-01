# -*- coding: utf-8 -*-
"""把 metadata.locator 回填到 source.locator（数据搬移，不涉及审批语义）。

只处理：collection in (kb_guide, kb_crowd)、metadata 有 locator、source.locator 为空的记录。
默认 dry-run；--apply 才写库。幂等：重复执行更新 0 条。

用法：
  python scripts/backfill_source_locator.py --registry <registry.sqlite3>
  python scripts/backfill_source_locator.py --registry <registry.sqlite3> --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from typing import Dict, List

COLLECTIONS = ("kb_guide", "kb_crowd")


def backfill(registry: str, apply: bool = False) -> Dict[str, object]:
    con = sqlite3.connect(registry)
    con.row_factory = sqlite3.Row
    rows = []
    for r in con.execute(
        "select a.document_id, a.collection_name, a.source_id, a.metadata_json, "
        "s.locator as source_locator from alias a join source s on s.source_id=a.source_id "
        "where a.collection_name in ('kb_guide','kb_crowd')"
    ):
        meta = json.loads(r["metadata_json"] or "{}")
        locator = (meta.get("locator") or "").strip()
        if not locator:
            continue
        if str(r["source_locator"] or "").strip():
            continue
        rows.append((r["source_id"], locator, r["document_id"]))

    by_source: Dict[str, str] = {}
    conflicts: List[str] = []
    for source_id, locator, document_id in rows:
        if source_id in by_source and by_source[source_id] != locator:
            conflicts.append(document_id)
            continue
        by_source[source_id] = locator

    if apply and by_source:
        con.executemany("update source set locator=? where source_id=?",
                        [(loc, sid) for sid, loc in by_source.items()])
        con.commit()
    remaining = con.execute(
        "select count(*) from alias a join source s on s.source_id=a.source_id "
        "where a.collection_name in ('kb_guide','kb_crowd') "
        "and a.metadata_json like '%\"locator\"%' and (s.locator is null or s.locator='')"
    ).fetchone()[0]
    con.close()
    return {
        "registry": registry,
        "applied": apply,
        "rows_candidate": len(rows),
        "sources_updated": len(by_source),
        "conflicts": conflicts,
        "remaining_empty": remaining,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="回填 source.locator（来自 metadata.locator）")
    ap.add_argument("--registry", required=True)
    ap.add_argument("--apply", action="store_true", help="真正写库；缺省只统计")
    args = ap.parse_args()
    print(json.dumps(backfill(args.registry, args.apply), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
