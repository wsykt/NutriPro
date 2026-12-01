# -*- coding: utf-8 -*-
"""检索质量小评测（改检索逻辑前先有基线）。

做法：12 条真实问法 × 每条一个"期望命中的关键短语"，跑 ``parallel_retrieve``，
统计 hit@1 / hit@3 / hit@5。改任何检索逻辑前后各跑一次，用数字说话。

为什么不用完整 RAG 评测集：那要跑 LLM 生成答案、耗时长且受模型波动影响。
本评测只测**检索层**（确定性、秒级），正好对应"上下文里有没有该有的知识"。

用法：
    python scripts/eval_retrieval.py            # 当前实现
    python scripts/eval_retrieval.py --verbose  # 打印每条命中详情
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# (问法, 期望命中短语集合——命中任一即算对)
CASES = [
    ("高血压能吃咸菜吗", ["高血压膳食原则", "高血压", "隐形盐"]),
    ("痛风可以吃海鲜吗", ["痛风", "嘌呤", "高尿酸"]),
    ("血糖高的人早餐吃什么", ["糖尿病", "低GI", "早餐搭配"]),
    ("孕期能不能喝咖啡", ["咖啡因", "孕期", "咖啡"]),
    ("健身后多久补充蛋白粉", ["训练后", "蛋白粉", "健身后", "抗阻", "运动营养", "运动前"]),
    ("糖尿病人能吃水果吗", ["水果", "GI", "低GI"]),
    ("减脂期晚上饿了吃什么", ["加餐", "夜宵", "热量", "坚果"]),
    ("老年人蛋白质怎么补", ["老年", "肌少", "蛋白质"]),
    ("吃华法林能吃绿叶菜吗", ["华法林", "维生素K", "绿叶"]),
    ("外卖怎么点更健康", ["外卖", "外食", "点餐"]),
    ("每天喝多少水合适", ["饮水", "喝水", "ml"]),
    ("孩子挑食怎么办", ["儿童", "青少年", "挑食", "生长"]),
]


def run(verbose: bool = False):
    from services.knowledge_router import knowledge_router
    hit1 = hit3 = hit5 = 0
    detail = []
    for q, expect in CASES:
        hits = knowledge_router.parallel_retrieve(q, top_k=5, agent="qa")
        docs = [((h.get("document") or h.get("content") or "")) for h in hits]
        rank = None
        for i, d in enumerate(docs, 1):
            if any(e in d for e in expect):
                rank = i
                break
        hit1 += rank == 1
        hit3 += bool(rank and rank <= 3)
        hit5 += bool(rank)
        detail.append((q, rank, docs))
        if verbose:
            print(f"\nQ: {q}  → 命中位次 {rank}")
            for i, d in enumerate(docs, 1):
                print(f"  {i}. {d.replace(chr(10), ' ')[:56]}")
    n = len(CASES)
    print(f"\n检索评测（{n} 条）")
    print(f"  hit@1 = {hit1}/{n} = {hit1 / n:.0%}")
    print(f"  hit@3 = {hit3}/{n} = {hit3 / n:.0%}")
    print(f"  hit@5 = {hit5}/{n} = {hit5 / n:.0%}")
    if not verbose:
        for q, rank, _ in detail:
            if rank is None or rank > 3:
                print(f"  △ 弱项：{q}（位次 {rank}）")
    return {"hit1": hit1, "hit3": hit3, "hit5": hit5, "n": n}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    run(verbose=args.verbose)
