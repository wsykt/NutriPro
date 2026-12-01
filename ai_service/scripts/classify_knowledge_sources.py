"""生成逐条知识来源分级清单（只读 Chroma，不修改知识库）。

用法::

    python scripts/classify_knowledge_sources.py
    python scripts/classify_knowledge_sources.py --dry-run

输出：
- knowledge/governance/record-classification.jsonl：每条知识的 tier / allowed_usages / 命中规则
- knowledge/governance/source-classification-summary.json：按集合、等级、规则的汇总
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import resolve_chroma_db_path  # noqa: E402
from scripts.audit_knowledge_readonly import load_records  # noqa: E402
from services.knowledge_policy import load_policy, resolve_record  # noqa: E402

DEFAULT_CHROMA = Path(resolve_chroma_db_path()) / "chroma.sqlite3"
DEFAULT_OUTPUT = ROOT / "knowledge" / "governance"


def classify(records: List[Dict[str, Any]], policy: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for record in records:
        meta = record.get("metadata") or {}
        decision = resolve_record(
            meta,
            collection=record.get("collection", ""),
            record_id=record.get("id", ""),
            policy=policy,
        )
        rows.append(
            {
                "collection": record.get("collection", ""),
                "document_id": record.get("id", ""),
                "source": meta.get("source", ""),
                "path": meta.get("path", ""),
                "tier": decision["tier"],
                "allowed_usages": decision["allowed_usages"],
                "rule": decision["rule"],
                "reason": decision["reason"],
                "basis": decision["basis"],
            }
        )
    return rows


def summarize(rows: List[Dict[str, Any]], policy: Dict[str, Any]) -> Dict[str, Any]:
    by_collection = Counter(r["collection"] for r in rows)
    by_tier = Counter(r["tier"] for r in rows)
    by_rule = Counter(r["rule"] for r in rows)
    cross: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    usage_counts: Dict[str, int] = defaultdict(int)
    for row in rows:
        cross[row["collection"]][row["tier"]] += 1
        for usage in row["allowed_usages"]:
            usage_counts[usage] += 1
    return {
        "schema": "knowledge-source-classification-v1",
        "policy_schema": policy.get("schema"),
        "total_records": len(rows),
        "by_collection": dict(sorted(by_collection.items())),
        "by_tier": dict(sorted(by_tier.items())),
        "by_rule": dict(sorted(by_rule.items())),
        "collection_tier_matrix": {k: dict(sorted(v.items())) for k, v in sorted(cross.items())},
        "allowed_usage_counts": dict(sorted(usage_counts.items())),
        "unclassified_records": sum(1 for r in rows if r["tier"] == "U_unclassified"),
        "unclassified_examples": [
            {"collection": r["collection"], "document_id": r["document_id"], "source": r["source"]}
            for r in rows
            if r["tier"] == "U_unclassified"
        ][:20],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="生成知识来源分级清单")
    parser.add_argument("--chroma", default=str(DEFAULT_CHROMA), help="Chroma sqlite 路径")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT), help="输出目录")
    parser.add_argument("--policy", default=None, help="分级政策 JSON 路径")
    parser.add_argument("--dry-run", action="store_true", help="只打印汇总，不落盘")
    args = parser.parse_args()

    chroma = Path(args.chroma)
    if not chroma.exists():
        print(f"Chroma 数据库不存在: {chroma}", file=sys.stderr)
        return 2

    policy = load_policy(args.policy)
    records = load_records(chroma)
    rows = classify(records, policy)
    summary = summarize(rows, policy)

    if not args.dry_run:
        out = Path(args.output_dir)
        out.mkdir(parents=True, exist_ok=True)
        manifest = out / "record-classification.jsonl"
        with open(manifest, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        (out / "source-classification-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"已写入 {manifest} 和 {out / 'source-classification-summary.json'}")

    print(json.dumps({k: summary[k] for k in ("total_records", "by_tier", "by_collection")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
