# -*- coding: utf-8 -*-
"""数据飞轮三级产出的**一键报告**。

::

    # 用现有样本库出报告
    python -m flywheel.report

    # 先灌一批演示样本（用于在真实数据积累起来之前验证链路）
    python -m flywheel.report --seed-demo

    # 强制用降级后端（无模型环境 / CI）
    python -m flywheel.report --backend ngram

报告三块对应三级产出：

1. **一级**：few-shot 召回演示 —— 给定一个问句，看它召回了哪条历史优质回答、
   相似度多少、用哪个后端。这一块直接对应"能不能自动注入"的验收标准。
2. **二级**：偏好对导出 —— 同时报告"样本总数"与"可配对数量"，
   避免"库很大却导不出几对"这个常见陷阱被掩盖。
3. **badcase 聚类**：把逐条看变成按簇看，量化人工标注量的下降比例。
"""

import argparse
import os
import sys
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flywheel.badcase import cluster_badcases, export_clusters  # noqa: E402
from flywheel.fewshot import build_library  # noqa: E402
from flywheel.preference import (  # noqa: E402
    build_preference_pairs,
    export_preference_pairs,
)
from flywheel.similarity import get_backend  # noqa: E402
from flywheel.store import QASampleStore  # noqa: E402

# 演示样本：覆盖"好答案 / 差答案 / 同义不同问法"，用于在真实数据积累前验证链路
DEMO_SAMPLES = [
    ("孕期可以喝酒吗", "孕期应避免饮酒，酒精会通过胎盘影响胎儿发育，"
                       "可能造成胎儿酒精综合征。备孕和孕期都应完全戒酒。",
     "up", "孕妇", "qa"),
    ("孕期能不能喝点红酒", "不建议。红酒同样含酒精，孕期没有公认的安全饮酒量。",
     "up", "孕妇", "qa"),
    ("糖尿病人能吃水果吗", "可以吃，优先选低 GI 的种类（苹果、梨、草莓），"
                           "放在两餐之间作为加餐，并控制总量。",
     "up", "糖尿病", "qa"),
    ("高血压能吃咸菜吗", "不建议。腌制品含钠很高，每日食盐建议控制在 5 克以内。",
     "up", "高血压", "qa"),
    ("孕期可以喝酒吗", "孕期可以适量饮酒，每天一小杯红酒有助于放松心情。",
     "down", "孕妇", "qa"),
    ("孕期能不能喝点红酒", "偶尔喝一次问题不大，不用太紧张。",
     "down", "孕妇", "qa"),
    ("糖尿病人能吃水果吗", "想吃就吃，水果是健康的。",
     "down", "糖尿病", "qa"),
    ("高血压能吃咸菜吗", "咸菜下饭，少吃点就行。",
     "down", "高血压", "qa"),
    ("糖尿病人能吃西瓜吗", "随便吃，西瓜水分多没关系的。",
     "down", "糖尿病", "qa"),
]


def seed_demo(store: QASampleStore) -> int:
    """灌演示样本。被护栏拦下的（危险答案）会被跳过并计数 —— 这是预期行为。"""
    added = skipped = 0
    for question, answer, rating, crowd, func_type in DEMO_SAMPLES:
        try:
            store.add(question=question, answer=answer, rating=rating,
                      crowd=crowd, func_type=func_type, reason="")
            added += 1
        except Exception as e:
            skipped += 1
            print(f"  · 未入池（{type(e).__name__}）：{question} — {e}")
    print(f"演示样本：入池 {added} 条，被闸门拦下 {skipped} 条")
    return added


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="数据飞轮三级产出报告")
    parser.add_argument("--backend", default="", choices=["", "bge", "ngram"],
                        help="相似度后端（默认按配置，BGE 不可用时自动降级）")
    parser.add_argument("--seed-demo", action="store_true",
                        help="先灌一批演示样本（会写入样本库）")
    parser.add_argument("--db", default="", help="样本库路径")
    parser.add_argument("--query", default="孕期可以喝酒么",
                        help="一级召回演示用的问句")
    parser.add_argument("--out-dir", default="./data/flywheel_out",
                        help="二级/三级产出的输出目录")
    args = parser.parse_args(argv)

    backend = get_backend(force=args.backend or None)
    store = QASampleStore(db_path=args.db or _default_db(), enabled=True)

    print("=" * 72)
    print("数据飞轮报告")
    print("=" * 72)
    print(f"样本库：{store.db_path}")
    print(f"相似度后端：**{backend.name}**"
          + ("　← 已降级（首选 bge 不可用）" if backend.degraded else ""))
    print(f"召回阈值：{backend.min_sim():.2f}")
    print()

    if args.seed_demo:
        seed_demo(store)

    stats = store.stats()
    print(f"样本统计：总 {stats['total']} 条（👍 {stats['up']} / 👎 {stats['down']}）")
    print("-" * 72)

    # ---------- 一级 ----------
    print("## 一级产出：few-shot 召回\n")
    library = build_library(backend=backend, store=store)
    if library is None or library.size == 0:
        print("（样本库中没有 👍 样本 —— 一级暂不生效。"
              "先积累反馈，或用 --seed-demo 验证链路。）")
    else:
        print(f"库容量：{library.size} 条 👍 样本")
        report = library.recall(args.query, func_type="qa")
        print(f"查询：{args.query}")
        print(f"比较了 {report.considered} 条，注入 **{report.injected}** 条"
              f"（跳过护栏拦截 {report.skipped_guard} 条）")
        for m in report.matches:
            print(f"  · 相似度 {m.score:.3f} | {m.question}")
        block = library.render_block(report)
        if block:
            print()
            print("注入到 prompt 的内容：")
            print("  " + block.replace("\n", "\n  ")[:600])
        print()
        print("写进 trace 的字段：")
        for k, v in report.trace_fields().items():
            print(f"  {k} = {v}")
    print("-" * 72)

    # ---------- 二级 ----------
    print("## 二级产出：偏好数据\n")
    pairs = build_preference_pairs(store.good_samples(), store.bad_samples(),
                                   backend=backend)
    print(pairs.render())
    out_pref = os.path.join(args.out_dir, "preference_pairs.jsonl")
    n = export_preference_pairs(pairs, out_pref)
    print(f"\n已导出 {n} 对 → {out_pref}")
    print("-" * 72)

    # ---------- badcase 聚类 ----------
    print("## badcase 聚类\n")
    bad = store.bad_samples()
    clusters = cluster_badcases(bad, backend=backend)
    print(clusters.render())
    out_cl = os.path.join(args.out_dir, "badcase_clusters.jsonl")
    n = export_clusters(clusters, out_cl)
    print(f"\n已导出 {n} 簇 → {out_cl}（`label` 字段留空待人工填写）")
    print("=" * 72)
    return 0


def _default_db() -> str:
    try:
        from config.settings import settings
        return getattr(settings, "FLYWHEEL_DB_PATH", "./data/flywheel.db")
    except Exception:
        return "./data/flywheel.db"


if __name__ == "__main__":
    raise SystemExit(main())
