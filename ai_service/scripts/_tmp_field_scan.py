# -*- coding: utf-8 -*-
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REG = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"
KEYS = ["public_citation_eligible", "approval_state", "usage_review",
        "verified_source_tier", "is_official_guide", "source_approved"]
conn = sqlite3.connect(f"file:{REG}?mode=ro", uri=True)
counts = {k: {} for k in KEYS}
rows = conn.execute(
    "select collection_name, document_id, metadata_json from alias "
    "where collection_name in ('kb_guide','kb_crowd','kb_literature','kb_food','kb_templates')"
).fetchall()
for coll, doc, raw in rows:
    meta = json.loads(raw or "{}")
    for key in KEYS:
        if key in meta:
            value = meta[key]
            token = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
            counts[key].setdefault(token, []).append(f"{coll}:{doc}")
for key in KEYS:
    print(key, "->", {k: len(v) for k, v in counts[key].items()})
conn.close()
