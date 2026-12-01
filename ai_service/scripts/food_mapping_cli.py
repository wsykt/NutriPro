#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S1.1 成分语义映射命令行（docs/163）。

只写映射表与版本日志，**不碰 `nutrient_observation`**，
不改 `review_status`，不碰正式库。

用法
----
    # 应用映射（幂等）
    python ai_service/scripts/food_mapping_cli.py apply --out test_results/s1-staging

    # 映射报告
    python ai_service/scripts/food_mapping_cli.py report --out test_results/s1-staging

    # 未确定清单
    python ai_service/scripts/food_mapping_cli.py undetermined --out test_results/s1-staging

    # 版本差异（默认与"未映射基线"比）
    python ai_service/scripts/food_mapping_cli.py diff --out test_results/s1-staging
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
AI_SERVICE = HERE.parents[1]
REPO = AI_SERVICE.parent
sys.path.insert(0, str(AI_SERVICE))

from services.food_mapping import (  # noqa: E402
    MAPPINGS,
    MAPPING_RULE_VERSION,
    MAPPING_VERSION,
    apply_mappings,
    diff_mappings,
    mapping_report,
    summary,
    undetermined,
    unmapped_baseline,
    validate,
)

DEFAULT_DB = REPO / "test_results" / "s1-staging" / "food_staging.db"
DATASET = "cn-cfcd-nlc"


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {path}")


def _observed_context(db_path: Path):
    """从 staging 库取"实际观察到的单位"与"分组"，避免把概念单位当观察单位。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    units: dict = {}
    groups: dict = {}
    try:
        for row in conn.execute(
                """SELECT d.label_raw,
                          GROUP_CONCAT(DISTINCT o.unit) AS units,
                          d.component_group
                   FROM nutrient_definition d
                   LEFT JOIN nutrient_observation o ON o.definition_id = d.definition_id
                   GROUP BY d.definition_id"""):
            raw = row["units"]
            units[row["label_raw"]] = raw.split(",")[0] if raw else None
            groups[row["label_raw"]] = row["component_group"]
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()
    return units, groups


def cmd_apply(args) -> int:
    out = Path(args.out) if args.out else DEFAULT_DB.parent
    db = Path(args.db) if args.db else out / "food_staging.db"

    problems = validate(MAPPINGS)
    if problems:
        _write(out / "mapping-validation.json", {"ok": False, "problems": problems})
        print(f"[FATAL] 映射校验未通过：{problems[:3]}", file=sys.stderr)
        return 2

    units, groups = _observed_context(db)
    result = apply_mappings(db, DATASET, MAPPINGS, units, groups)
    if result["status"] != "ok":
        print(f"[FATAL] 应用失败：{result}", file=sys.stderr)
        return 1

    _write(out / "mapping-apply.json", result)
    print(f"[OK] 映射 {result['written']} 项 | 版本 {result['mappingVersion']} | "
          f"观察未变 {result['observationsUnchanged']} 条 | "
          f"非 pending {result['observationsNotPending']} 条")
    return 0


def cmd_report(args) -> int:
    out = Path(args.out) if args.out else DEFAULT_DB.parent
    db = Path(args.db) if args.db else out / "food_staging.db"
    report = mapping_report(db, DATASET)
    _write(out / "mapping-report.json", report)
    _write(out / "nutrient-mapping.json", {
        "mappingVersion": MAPPING_VERSION,
        "ruleVersion": MAPPING_RULE_VERSION,
        "dataset": DATASET,
        "summary": summary(MAPPINGS),
        "concepts": {k: v for k, v in __import__(
            "services.food_mapping", fromlist=["CONCEPTS"]).CONCEPTS.items()},
        "mappings": report["mappings"],
    })
    print(f"映射 {report['mappedLabels']} 项 | 关系 {report['byRelation']} | "
          f"未确定 {report['undeterminedCount']} | 观察 {report['observations']} 条")
    return 0


def cmd_undetermined(args) -> int:
    out = Path(args.out) if args.out else DEFAULT_DB.parent
    items = undetermined(MAPPINGS)
    _write(out / "mapping-undetermined.json", {
        "mappingVersion": MAPPING_VERSION,
        "count": len(items),
        "note": "这些项不是失败，是「按现有证据只能到这」；补齐所需证据见 whatWouldResolve",
        "items": items,
    })
    for item in items:
        print(f"  - {item['labelRaw']}（{item['itemTypeLabel']}）"
              f" 候选 {item['candidateConcepts']}")
    return 0


def cmd_diff(args) -> int:
    out = Path(args.out) if args.out else DEFAULT_DB.parent
    labels = [m["labelRaw"] for m in MAPPINGS]

    if args.from_version:
        db = Path(args.db) if args.db else out / "food_staging.db"
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM nutrient_mapping WHERE dataset_id=? AND mapping_version=? "
            "ORDER BY rowid", (DATASET, args.from_version))]
        conn.close()
        if not rows:
            print(f"[FATAL] 库里没有版本 {args.from_version}", file=sys.stderr)
            return 2
        before = [{
            "labelRaw": r["label_raw"], "itemType": r["item_type"],
            "canonicalConcept": r["canonical_concept"],
            "candidateConcepts": json.loads(r["candidate_concepts"] or "[]"),
            "relation": r["relation"], "unitSystem": r["unit_system"],
            "unitExpected": r["unit_expected"],
            "aggregationRole": r["aggregation_role"],
        } for r in rows]
        before_label = args.from_version
    else:
        before = unmapped_baseline(labels)
        before_label = "baseline-unmapped"

    result = diff_mappings(before, MAPPINGS)
    result["from"] = before_label
    result["to"] = MAPPING_VERSION
    _write(out / f"mapping-diff-{before_label}-to-{MAPPING_VERSION.replace('/', '-')}.json",
           result)
    print(f"差异：{before_label} → {MAPPING_VERSION} | 变更 {result['changedCount']} 项")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="S1.1 成分语义映射")
    parser.add_argument("--db", default=None, help=f"staging 库，默认 {DEFAULT_DB}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("apply", help="应用映射（幂等）")
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("report", help="映射报告 + 映射表")
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("undetermined", help="未确定清单")
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_undetermined)

    p = sub.add_parser("diff", help="版本差异")
    p.add_argument("--from-version", default=None,
                   help="起始版本；不给则与「未映射基线」比")
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_diff)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
