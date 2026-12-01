# -*- coding: utf-8 -*-
"""冷层检索打分分布量化（配合 memory_sim_probe 的归因结论）。

要回答两个问题：
1. 字面 Jaccard 在"短块摘要 + 口语问句"上是否天然趋于0（打分机制失效）；
2. 即使命中，块内记忆是否已被安全层/热层占满导致补不进（预算挤压）。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory.retrieval import overlap_score  # noqa: E402

# 真实感块摘要（取自 memory_sim_probe 实测结果）
BLOCKS = {
    "health": "对花生过敏；患有糖尿病；患有痛风；患有高血压",
    "diet": "晚上吃得少；早餐吃燕麦和鸡蛋",
    "goal": "正在增肌；正在减脂",
    "exercise": "早上空腹跑步三公里",
    "routine": "熬夜",
}
# 真实感用户提问
QUESTIONS = [
    "控糖晚餐怎么吃", "推荐个低脂菜谱", "我最近血压有点高要注意什么",
    "今天天气如何", "我晚上饿了能吃什么", "怎么才能瘦快点",
    "血糖高能吃水果吗", "帮我安排下周的训练", "熬夜伤肝吗",
    "花生能不能吃", "我需要控制体重吗", "早餐吃什么比较健康",
]


def main():
    print("=" * 78)
    print("A · 每个问题对全部块的打分（min_score 阈值 = 0.02）")
    print("=" * 78)
    hit_total = 0
    pairs = 0
    zero = 0
    for q in QUESTIONS:
        row = []
        for topic, summ in BLOCKS.items():
            s = overlap_score(q, f"{topic} {summ}")
            row.append(f"{topic}={s:.4f}")
            pairs += 1
            if s <= 0.0:
                zero += 1
            if s >= 0.02:
                hit_total += 1
        print(f"  {q:<16} " + "  ".join(row))
    print(f"\n  {pairs} 个(问题×块)组合中：完全 0 分 {zero} 个"
          f"（{zero * 100.0 / pairs:.0f}%），达到 min_score {hit_total} 个")

    print("\n" + "=" * 78)
    print("B · 语义相关但字面零重合的典型（打分机制的根本局限）")
    print("=" * 78)
    demos = [
        ("血糖高能吃水果吗", "health 患有糖尿病", "语义相关，字面无共同字"),
        ("我需要控制体重吗", "goal 正在减脂", "同义不同词"),
        ("帮我安排下周的训练", "exercise 早上空腹跑步三公里", "同义不同词"),
        ("熬夜伤肝吗", "routine 熬夜", "真同字（应能命中）"),
        ("花生能不能吃", "health 对花生过敏", "真同字（应能命中）"),
    ]
    for q, blk, why in demos:
        topic = blk.split()[0]
        summ = BLOCKS[topic]
        print(f"  {q:<14} vs [{topic}] {summ:<32} → {overlap_score(q, f'{topic} {summ}'):.4f}"
              f"   ({why})")

    print("\n" + "=" * 78)
    print("C · 块摘要长度 vs 命中率的量级差")
    print("=" * 78)
    print(f"  实测块摘要平均长度 ≈ "
          f"{sum(len(v) for v in BLOCKS.values()) / len(BLOCKS):.1f} 字，"
          f"而用户问题平均 ≈ "
          f"{sum(len(q) for q in QUESTIONS) / len(QUESTIONS):.1f} 字")
    print("  → Jaccard 分母是两者并集，短摘要被长问题稀释："
          "命中 1 个字 ≈ 0.05以下，2 个字才勉强过阈")


if __name__ == "__main__":
    main()