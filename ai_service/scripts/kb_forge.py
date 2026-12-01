# -*- coding: utf-8 -*-
"""知识库扩充 CLI。

用法::

    # 1) 只看缺口（不写任何东西）
    python scripts/kb_forge.py --report

    # 2) 校验一批条目（不写库）
    python scripts/kb_forge.py --validate knowledge/expansion_batch_01.py

    # 3) 写入（默认进暂存区 kb_staging，评测通过再 promote）
    python scripts/kb_forge.py --ingest knowledge/expansion_batch_01.py

    # 4) 直入正式集合（跳过暂存与评测，必须二次确认）
    python scripts/kb_forge.py --ingest knowledge/expansion_batch_01.py \
        --direct --i-have-reviewed

    # 5) 把暂存条目提升到正式集合（同样必须二次确认）
    python scripts/kb_forge.py --promote kb_exp_xxx kb_exp_yyy --i-have-reviewed
"""

import argparse
import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_entries(path: str):
    spec = importlib.util.spec_from_file_location("kb_batch", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    entries = getattr(mod, "ALL_ENTRIES", None)
    if not entries:
        raise SystemExit(f"{path} 里没有 ALL_ENTRIES")
    return entries


def main() -> int:
    ap = argparse.ArgumentParser(description="知识库扩充：缺口分析 / 校验 / 入库")
    ap.add_argument("--report", action="store_true", help="输出覆盖报告")
    ap.add_argument("--validate", metavar="BATCH", help="校验一批条目")
    ap.add_argument("--ingest", metavar="BATCH", help="写入条目（默认暂存区）")
    ap.add_argument("--direct", action="store_true",
                    help="直入正式集合（必须同时给 --i-have-reviewed）")
    ap.add_argument("--i-have-reviewed", action="store_true", dest="reviewed",
                    help="确认该批次已人工审定；--direct 的强制前置")
    ap.add_argument("--promote", nargs="+", metavar="ID", help="暂存条目提升")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # 二次确认：`--direct` 会跳过"暂存 → 评测 → 提升"这条唯一的审核链路，
    # 把条目直接写进线上检索集合 —— 等于让模型拿没验证过的知识回答用户。
    # 原来它只是一个普通布尔开关，手滑多打一个参数就绕过了审核（S1.3 审计）。
    # 现在必须再给一次显式表态，让"绕过"成为一个不可手滑的动作。
    if args.direct and not args.reviewed:
        print("拒绝执行：--direct 会跳过暂存与评测，直接写入正式检索集合。")
        print("如该批次已人工审定并接受无评测上线，请追加 --i-have-reviewed 明确确认。")
        return 2

    if args.report:
        import chromadb
        from config.settings import settings
        from kb_forge.coverage import analyze, format_report, load_corpus
        path = settings.CHROMA_DB_PATH
        client = chromadb.PersistentClient(path=path)
        docs, crowds, counts = load_corpus(client)
        print(format_report(analyze(docs, crowds), counts))
        return 0

    if args.validate:
        from kb_forge.ingest import validate_entries
        entries = _load_entries(args.validate)
        ok, rejected = validate_entries(entries)
        print(f"校验：通过 {len(ok)} 条，拒绝 {len(rejected)} 条")
        for cid, why in rejected:
            print(f"  ✗ {cid}: {why}")
        return 0 if not rejected else 1

    if args.ingest:
        from kb_forge.ingest import ingest
        entries = _load_entries(args.ingest)
        target = None if args.direct else "kb_staging"
        out = ingest(entries, target=target, dry_run=args.dry_run)
        print(f"校验通过 {out['validated']} 条，拒绝 {out['rejected']} 条")
        for cid, why in out["rejected_detail"]:
            print(f"  ✗ {cid}: {why}")
        print(f"写入 {out['written']} 条 → {out['by_collection']}"
              f"（已存在跳过 {out['skipped_existing']}）")
        if out.get("bm25_rebuild_error"):
            print("  ⚠ BM25 重建失败：", out["bm25_rebuild_error"])
        return 0 if out["rejected"] == 0 else 1

    if args.promote:
        # 与 --direct 同一道门：提升 = 让条目进入线上检索，是"生效"动作。
        # 不带 --i-have-reviewed 就拒绝，避免手滑把 draft 条目推上线。
        if not args.reviewed:
            print("拒绝执行：--promote 会把暂存条目提升到线上检索集合。")
            print("请先完成评测，再追加 --i-have-reviewed 确认已审定这批条目。")
            return 2
        from kb_forge.ingest import promote
        out = promote(args.promote, dry_run=args.dry_run, reviewed=True)
        print(f"提升 {out['promoted']} 条 → {out['by_collection']}")
        if out.get("missing"):
            print("  跳过（缺 collection 元数据）：", out["missing"])
        if out.get("blocked"):
            print("  拒绝（审核状态不满足）：")
            for cid, why in out["blocked"][:5]:
                print(f"    ✗ {cid}: {why}")
        if out.get("error"):
            print("  ✗", out["error"])
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
