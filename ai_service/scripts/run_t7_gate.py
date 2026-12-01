# -*- coding: utf-8 -*-
"""T7 知识启用门槛评测入口（契约 C01）。

两种运行模式
------------
1. **有语料**（`--registry`）→ 跑真实检索 + 全部门槛判定，输出可引用的报告
2. **无语料** → 只做结构校验 + 输出"还缺什么"，**不产出任何分数**

第 2 种模式很重要：没有语料就编一个分数出来，比不给分数更糟 ——
那个数字会被当成结论使用。

为什么单独写这个入口
--------------------
`eval/knowledge_gate.py` 是纯判定逻辑（接收检索结果），
这里负责"把真实检索结果喂进去"。分开的好处是判定逻辑可以用 fixture 做确定性测试。

用法
----
    # 只校验题库结构
    python scripts/run_t7_gate.py

    # 跑真实评测
    python scripts/run_t7_gate.py --registry <语料文件> --out report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.knowledge_gate import (  # noqa: E402
    CaseResult,
    compute_hit_at_5,
    dataset_hash,
    evaluate,
    load_dataset,
    usable_evidence,
    validate_dataset,
)

DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "eval" / "datasets" / "t7-v5" / "t7_dataset_v5.json"


def structure_report(items, structure) -> dict:
    """题库结构报告 —— 不需要语料就能出。"""
    usable = usable_evidence(items)
    blocked = [c["id"] for c in items if c.get("status") == "blocked"]
    surgery_gap = [c["id"] for c in items if c.get("status") == "surgery_gap"]
    refuse = [c for c in items if c["type"] == "refuse"]

    from collections import Counter
    return {
        "total": len(items),
        "evidence_total": len([c for c in items if c["type"] == "evidence"]),
        "evidence_usable": len(usable),
        "hit_at_5_denominator": len(usable),
        "blocked": blocked,
        "surgery_gap": surgery_gap,
        "refuse": len(refuse),
        "by_category": dict(Counter(c.get("category") for c in items)),
        "by_risk": dict(Counter(c.get("risk_level") for c in items)),
        "dataset_hash": dataset_hash(items),
        "structure_declared": structure,
        "consistent": structure.get("hit_at_5_denominator") in (None, len(usable)),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="T7 知识启用门槛评测")
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET), help="题库 JSON")
    ap.add_argument("--md-dir", help="知识库 md 目录（建 chunk 并检索）")
    ap.add_argument("--mapping", help="mapping.json（还原原始路径）")
    ap.add_argument("--registry", help="旧格式 registry（兼容保留）")
    ap.add_argument("--out", help="报告输出路径")
    ap.add_argument("--source-coverage", type=float, default=0.0,
                    help="来源可追溯覆盖率（0-1），需人工核算后传入")
    ap.add_argument("--baseline-hit", type=float, default=None,
                    help="当前 release 的 Hit@5，用于判断是否退步")
    ap.add_argument("--sampled", type=int, default=0, help="已人工复核的抽样数")
    ap.add_argument("--high-risk-reviewed", type=int, default=0, help="已复核的高风险条目数")
    args = ap.parse_args()

    ds = load_dataset(args.dataset)
    items = ds["items"]
    validate_dataset(items)

    struct = structure_report(items, ds.get("structure") or {})

    print(f"题库：{args.dataset}")
    print(f"版本：{ds.get('version')}   总题：{struct['total']}")
    print(f"证据题：{struct['evidence_total']}（可用 {struct['evidence_usable']}，"
          f"blocked {len(struct['blocked'])}）")
    print(f"拒答题：{struct['refuse']}（其中 surgery_gap {len(struct['surgery_gap'])}）")
    print(f"**Hit@5 分母：{struct['hit_at_5_denominator']}**")
    print(f"与题库声明一致：{struct['consistent']}")
    print(f"dataset_hash：{struct['dataset_hash'][:16]}…")

    if args.md_dir:
        # 首选路径：直接对 md 建 chunk + BM25 检索
        from kb_forge.chunk_retriever import ChunkRetriever
        from scripts.build_kb_chunks import build, load_mapping

        chunks = build(args.md_dir, load_mapping(args.mapping))
        retriever = ChunkRetriever(chunks)
        print(f"\n检索器：{retriever.stats()}")

        results = {}
        for case in items:
            hits = retriever.search(case["query"], 5)
            ids = [h.id for h in hits]
            behavior = "refuse" if case["type"] == "refuse" else None
            results[case["id"]] = CaseResult(case["id"], retrieved_ids=ids, behavior=behavior)

        gate = evaluate(
            items, results,
            source_coverage=args.source_coverage,
            baseline_hit=args.baseline_hit,
            sampled=args.sampled,
            high_risk_reviewed=args.high_risk_reviewed,
        )
        report = {"mode": "chunk_bm25", "structure": struct, "gate": gate.to_report(),
                  "retriever": retriever.stats()}

        print(f"\n**Hit@5 = {gate.hit_at_5:.1%}**（分母 {gate.denominator}）")
        print(f"通过全部门槛：{gate.passed}")
        for c in gate.checks:
            print(f"  [{'OK' if c.passed else 'NG'}] {c.name}: {c.detail}")
    elif not args.registry:
        print("\n未提供 --md-dir / --registry，跳过检索评测。")
        print("**不产出分数** —— 没有语料时给数字等于编造。")
        report = {"mode": "structure_only", "structure": struct}
    else:
        from kb_forge.shadow_retrieval import ShadowRetriever  # 延迟导入，避免无语料时也依赖

        rows = json.loads(Path(args.registry).read_text(encoding="utf-8"))
        retriever = ShadowRetriever(rows)

        results = {}
        for case in items:
            hits = retriever.search(case["query"], 5, preview=True)
            ids = [h["id"] for h in hits]
            # 拒答题的行为由生成侧决定，检索阶段只记结果为空
            behavior = "refuse" if case["type"] == "refuse" else None
            results[case["id"]] = CaseResult(case["id"], retrieved_ids=ids, behavior=behavior)

        gate = evaluate(
            items, results,
            source_coverage=args.source_coverage,
            baseline_hit=args.baseline_hit,
            sampled=args.sampled,
            high_risk_reviewed=args.high_risk_reviewed,
        )
        report = {"mode": "full", "structure": struct, "gate": gate.to_report()}

        print(f"\nHit@5 = {gate.hit_at_5:.1%}")
        print(f"通过：{gate.passed}")
        for c in gate.checks:
            print(f"  [{'OK' if c.passed else 'NG'}] {c.name}: {c.detail}")

    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"\n报告已写入：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
