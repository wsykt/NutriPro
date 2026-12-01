#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S1 staging 命令行：导入 / 对账 / 批次报告 / 回退（docs/162）。

只操作独立待审层（默认 test_results/s1-staging/food_staging.db），
**不连正式库、不写 food 表**。

用法
----
    # 导入（幂等，可重复执行）
    python ai_service/scripts/food_staging_cli.py import \
        --records test_results/official-food-crawl-20261102/export/records.json \
        --components test_results/official-food-crawl-20261102/export/components.csv \
        --artifact test_results/official-food-crawl-20261102/tool-batch-1.txt \
        --artifact test_results/official-food-crawl-20261102/tool-batch-2.txt \
        --dataset cn-cfcd-nlc --out test_results/s1-staging

    # 逐项对账（比"数够不够"更细）
    python ai_service/scripts/food_staging_cli.py verify --batch <batch_id> ...

    # 批次报告
    python ai_service/scripts/food_staging_cli.py report --batch <batch_id> --out <dir>

    # 回退（只删该内容版本，不动别的版本）
    python ai_service/scripts/food_staging_cli.py rollback --batch <batch_id> --out <dir>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
AI_SERVICE = HERE.parents[1]
REPO = AI_SERVICE.parent
sys.path.insert(0, str(AI_SERVICE))

from services.food_staging import (  # noqa: E402
    IMPORTER_VERSION,
    SCHEMA_VERSION,
    batch_report,
    connect,
    import_extract,
    init_schema,
    rollback_batch,
    sha256_file,
    verify_batch,
)

DEFAULT_DB = REPO / "test_results" / "s1-staging" / "food_staging.db"

# 已知数据集元信息。这里只登记"本批实际用过"的来源，不预填别家。
DATASETS = {
    "cn-cfcd-nlc": {
        "dataset_id": "cn-cfcd-nlc",
        "name": "中国疾控营养与健康所 食物营养成分查询平台",
        "publisher": "中国疾控中心营养与健康所",
        "edition": None,
        "release": None,
        "url": "https://nlc.chinanutri.cn/fq/",
        "licence": "页面声明未经中国疾控中心营养与健康所允许不得用于商业目的",
        "access_status": "online-query-only",
        "independence_status": "unknown",
    },
}


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {path}")


def cmd_import(args) -> int:
    out_dir = Path(args.out) if args.out else DEFAULT_DB.parent
    db_path = Path(args.db) if args.db else out_dir / "food_staging.db"
    dataset = DATASETS.get(args.dataset)
    if not dataset:
        print(f"[FATAL] 未登记的数据集: {args.dataset}", file=sys.stderr)
        return 2

    artifacts = []
    for raw in (args.artifact or []):
        path = Path(raw)
        if not path.exists():
            print(f"[FATAL] 原件不存在: {path}", file=sys.stderr)
            return 2
        artifacts.append({
            "role": "tool_transform",
            "filename": path.name,
            "sha256": sha256_file(path),
            "byte_size": path.stat().st_size,
            "media_type": "text/plain",
            "is_raw_http": False,          # 工具转换摘录，不是源站 HTML
            "raw_http_sha256": None,       # 源站原始字节 hash 仍为空
            "captured_at": args.captured_at,
            "source_url": dataset["url"],
            "note": "工具转换摘录；raw_http_sha256 为空，不能当逐字节可复核原始件",
        })
    for role, raw in (("export_json", args.records), ("export_csv", args.components)):
        path = Path(raw)
        if path.exists():
            artifacts.append({
                "role": role, "filename": path.name, "sha256": sha256_file(path),
                "byte_size": path.stat().st_size,
                "media_type": "application/json" if role == "export_json" else "text/csv",
                "is_raw_http": False, "raw_http_sha256": None,
                "captured_at": args.captured_at, "source_url": dataset["url"],
                "note": "由工具摘录再导出的中间产物，不是原始件",
            })

    result = import_extract(db_path, Path(args.records), Path(args.components),
                            dataset, artifacts)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "importerVersion": IMPORTER_VERSION,
        "db": str(db_path),
        **result.as_dict(),
    }
    if result.status == "ok":
        payload["report"] = batch_report(db_path, result.batch_id)
        _write(out_dir / "batch-report.json", payload["report"])
        _write(out_dir / "import-result.json", payload)
        print(f"[OK] 批次 {result.batch_id} | 食物 {result.foods} | 观察 {result.observations}"
              f"{'（重放，未新增）' if result.replayed else ''}")
        return 0

    _write(out_dir / "import-result.json", payload)
    print(f"[FAILED] 批次 {result.batch_id}：{result.errors}", file=sys.stderr)
    return 1


def cmd_verify(args) -> int:
    db_path = Path(args.db) if args.db else DEFAULT_DB
    result = verify_batch(db_path, args.batch, Path(args.records), Path(args.components))
    out_dir = Path(args.out) if args.out else db_path.parent
    _write(out_dir / f"verify-{args.batch}.json", result)
    print(f"[{'OK' if result['ok'] else 'MISMATCH'}] 文件 {result.get('fileRows')} 行 / "
          f"库 {result.get('dbRows')} 行 | 不一致 {result.get('mismatchCount')}")
    for item in result.get("mismatches", [])[:10]:
        print("  -", item)
    return 0 if result["ok"] else 1


def cmd_report(args) -> int:
    db_path = Path(args.db) if args.db else DEFAULT_DB
    result = batch_report(db_path, args.batch)
    out_dir = Path(args.out) if args.out else db_path.parent
    _write(out_dir / f"batch-report-{args.batch}.json", result)
    # 同时更新"最新批次"指针文件，避免旧报告被当成当前结论
    _write(out_dir / "batch-report.json", result)
    print(f"批次 {result['batchId']} | {result['status']} | "
          f"食物 {result['counts']['foods']} | 观察 {result['counts']['observations']} | "
          f"启用 {result['activationAllowed']}")
    return 0


def cmd_rollback(args) -> int:
    db_path = Path(args.db) if args.db else DEFAULT_DB
    result = rollback_batch(db_path, args.batch)
    out_dir = Path(args.out) if args.out else db_path.parent
    _write(out_dir / f"rollback-{args.batch}.json", result)
    print(f"[{result['status']}] {result}")
    return 0 if result["status"] in ("rolled_back", "not_found") else 1


def cmd_list(args) -> int:
    db_path = Path(args.db) if args.db else DEFAULT_DB
    conn = connect(db_path)
    init_schema(conn)
    rows = conn.execute(
        """SELECT batch_id, status, content_version, imported_foods,
                  imported_observations, started_at
           FROM import_batch ORDER BY started_at""").fetchall()
    for row in rows:
        print(f"{row['batch_id']}  {row['status']:<12} {row['content_version']}  "
              f"食物{row['imported_foods']} 观察{row['imported_observations']}  "
              f"{row['started_at']}")
    if not rows:
        print("（还没有批次）")
    conn.close()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="S1 staging：独立待审层导入与核对")
    parser.add_argument("--db", default=None, help=f"staging 库路径，默认 {DEFAULT_DB}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("import", help="导入一次摘录（幂等）")
    p.add_argument("--records", required=True)
    p.add_argument("--components", required=True)
    p.add_argument("--artifact", action="append", default=[],
                   help="工具转换文本；可多次指定")
    p.add_argument("--dataset", default="cn-cfcd-nlc")
    p.add_argument("--captured-at", default=None)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("verify", help="逐项对账")
    p.add_argument("--batch", required=True)
    p.add_argument("--records", required=True)
    p.add_argument("--components", required=True)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("report", help="批次报告")
    p.add_argument("--batch", required=True)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("rollback", help="回退批次")
    p.add_argument("--batch", required=True)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_rollback)

    p = sub.add_parser("list", help="列出批次")
    p.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
