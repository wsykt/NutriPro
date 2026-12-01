# -*- coding: utf-8 -*-
"""旧知识库迁移 CLI。

用法::

    # 1) 只看会迁多少、会拦掉什么（不写库、不向量化）
    python scripts/migrate_kb_legacy.py --report

    # 2) 写入暂存区（kb_staging），随后用 kb_forge --promote 提升
    python scripts/migrate_kb_legacy.py --write

    # 3) 只迁某几个集合
    python scripts/migrate_kb_legacy.py --report --collections kb_literature kb_crowd

默认源：``../health/ai_service/knowledge/chroma_db_storage``（旧项目）。
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 旧项目在 nutripro-ai-native 的**兄弟**目录：个人健康助手/health/ai_service
_WORKSPACE = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))   # → 个人健康助手/
DEFAULT_SRC = os.path.join(_WORKSPACE, "health", "ai_service",
                           "knowledge", "chroma_db_storage")
DEFAULT_COLLECTIONS = ["kb_literature", "kb_crowd", "kb_food", "kb_guide"]


def main() -> int:
    ap = argparse.ArgumentParser(description="从旧 Chroma 迁移知识库")
    ap.add_argument("--src", default=DEFAULT_SRC, help="旧 chroma 目录")
    ap.add_argument("--collections", nargs="+", default=DEFAULT_COLLECTIONS)
    ap.add_argument("--report", action="store_true", help="只报告不写入")
    ap.add_argument("--write", action="store_true", help="写入 kb_staging")
    ap.add_argument("--limit", type=int, default=0, help="每集合最多迁多少条（0=不限）")
    ap.add_argument("--samples", type=int, default=3, help="抽样打印条数")
    args = ap.parse_args()

    if not os.path.isdir(args.src):
        print(f"源目录不存在：{args.src}")
        return 2

    from kb_forge.migrate import (
        dedupe, deterministic_only, existing_signatures, read_legacy,
        validate_legacy,
    )

    raw = read_legacy(args.src, args.collections)
    print(f"读入 {len(raw)} 条：" + "，".join(
        f"{c}={sum(1 for r in raw if r['collection'] == c)}" for c in args.collections))

    if args.limit:
        limited = []
        for c in args.collections:
            limited.extend([r for r in raw if r["collection"] == c][: args.limit])
        raw = limited

    # 轻校验（关语义层：否则每条都调一次 LLM，1800 条直接把进程拖死）
    ok, rejected = [], {}
    print("校验中（确定性层）…", flush=True)
    with deterministic_only():
        validated = [(e, validate_legacy(e)) for e in raw]
    for e, problems in validated:
        if problems:
            rejected.setdefault(problems[0].split("（")[0], 0)
            rejected[problems[0].split("（")[0]] += 1
        else:
            ok.append(e)
    print(f"轻校验通过 {len(ok)}，拒绝 {len(raw) - len(ok)}：{rejected}")

    # 去重（批内 + 与现有库）
    kept, stats = dedupe(ok, existing_sigs=existing_signatures())
    print(f"去重后 {len(kept)} 条（{stats}）")
    print("  各集合：" + "，".join(
        f"{c}={sum(1 for r in kept if r['collection'] == c)}" for c in args.collections))

    for e in kept[: args.samples]:
        print(f"\n  [{e['collection']}] src={e['source'][:36]} crowd={e['crowd'] or '-'}")
        print(f"    {e['doc'][:110]}")

    if args.report or not args.write:
        print("\n（未写入。加 --write 写入 kb_staging）")
        return 0

    from kb_forge.ingest import ingest

    print(f"写入暂存区（{len(kept)} 条，需向量化）…", flush=True)
    # 迁移用轻校验（旧条目没有 source_text，严格守卫会按"数字无法溯源"全拒）
    from kb_forge.migrate import validate_legacy as legacy_validator
    with deterministic_only():
        out = ingest(kept, target="kb_staging", validator=legacy_validator)
    print(f"\n写入暂存区：{out['written']} 条 → {out['by_collection']}")
    print(f"  已存在跳过 {out['skipped_existing']}，入库校验拒绝 {out['rejected']}")
    print("\n下一步：用 kb_forge.py --promote <ids...> 提升到正式集合")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
