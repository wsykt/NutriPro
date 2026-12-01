# -*- coding: utf-8 -*-
"""食物口径只读盘点（T8 / 契约 C02）。

为什么先做盘点
--------------
C02 原文：

> 当前 Food 实体未见显式生熟字段，**不足以判断整库口径**；
> 本轮也没有通过读取所有实际记录证明口径一致。执行者应只读核对实际表结构、
> 导入脚本、来源登记和单条记录，输出"明确生/明确熟/加工/未知"的证据清单。

所以第一步不是改数据，是**搞清楚现在是什么情况**。

只读
----
这个脚本**不写任何东西**。它只读 `food` 表并输出报告。
理由：口径一旦改错，整个营养计算全错且很难发现（用户不会察觉、系统不报错）。
所以在有证据之前，宁可不动。

启发式不等于结论
----------------
下面的 `suspect_state()` 只是按食物名称猜"这条大概需要生熟口径"，
**它不是判定**。输出里明确标注 `needs_review`，等人工确认。

真正要落库的口径，必须有来源依据（成分表页码、产品标签、检测报告）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

# 名称里出现这些词，通常涉及生熟/加工差异，需要口径
COOKED_HINTS = ("米饭", "面条", "粥", "馒头", "包子", "饺子", "炒", "煮", "蒸", "烤",
                "熟", "汤", "炖", "卤", "炸", "煎")
RAW_HINTS = ("生", "鲜", "原料", "干", "粉")

# 这些类别几乎一定需要口径（主食、肉类、水产）
NEEDS_BASIS_CATEGORIES = ("主食", "谷物", "肉类", "禽类", "水产", "豆类")


@dataclass
class FoodRow:
    food_id: int
    food_name: str
    food_category: Optional[str]
    calorie: Optional[float]
    protein: Optional[float]
    fat: Optional[float]
    carb: Optional[float]


def suspect_state(name: str, category: Optional[str]) -> Dict[str, Any]:
    """按名称猜"是否需要口径确认"。**只是排序依据，不是结论。**

    @return {"needs_review": bool, "hint": str, "reason": str}
    """
    n = name or ""
    if any(h in n for h in COOKED_HINTS):
        return {"needs_review": True, "hint": "cooked",
                "reason": "名称含烹饪方式，生熟差异可能很大"}
    if any(h in n for h in RAW_HINTS):
        return {"needs_review": True, "hint": "raw",
                "reason": "名称含生/干/原料，需确认是否为生重"}
    if category and any(c in (category or "") for c in NEEDS_BASIS_CATEGORIES):
        return {"needs_review": True, "hint": "category",
                "reason": f"类别「{category}」通常需要生熟口径"}
    return {"needs_review": False, "hint": "unknown", "reason": "未识别出明确线索"}


def inventory(db_path: str) -> Dict[str, Any]:
    """只读盘点。返回报告字典，不写库。"""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cols = [c[1] for c in con.execute("PRAGMA table_info(food)")]
        has_state_cols = any(c in cols for c in
                             ("food_state", "preparation_method", "basis_mass_g", "edible_basis"))

        rows = con.execute("""
            SELECT food_id, food_name, food_category, calorie, protein, fat, carb
              FROM food
        """).fetchall()
    finally:
        con.close()

    items: List[Dict[str, Any]] = []
    needs = 0
    for r in rows:
        row = FoodRow(*r)
        guess = suspect_state(row.food_name, row.food_category)
        if guess["needs_review"]:
            needs += 1
        items.append({**asdict(row), **guess})

    return {
        "db": str(db_path),
        "table": "food",
        "columns": cols,
        "has_basis_columns": has_state_cols,
        "total": len(items),
        "needs_review": needs,
        "verdict": {
            "whole_table_state": "unknown",
            "reason": (
                "food 表没有任何生熟/可食部/来源版本字段，"
                "无法判断 1149 条记录的口径。按 C02，未证明每 100g 可食部时"
                "不得强填口径。"
                if not has_state_cols else
                "已有口径字段，但需要逐条核对取值是否真实（不能只看列存在）。"
            ),
        },
        "items": items,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="食物口径只读盘点（不写库）")
    ap.add_argument("--db", required=True, help="health.db 路径")
    ap.add_argument("--out", help="报告输出路径（JSON）")
    ap.add_argument("--limit", type=int, default=30, help="报告里列出的条目数")
    args = ap.parse_args()

    if not Path(args.db).exists():
        print(f"数据库不存在: {args.db}")
        return 2

    report = inventory(args.db)
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"表 food：{report['total']} 条记录")
    print(f"口径字段存在：{report['has_basis_columns']}")
    print(f"疑似需要确认口径：{report['needs_review']} 条")
    print(f"整表结论：{report['verdict']['whole_table_state']}")
    print(f"理由：{report['verdict']['reason']}")
    print("\n前 %d 条待确认：" % args.limit)
    for item in [i for i in report["items"] if i["needs_review"]][:args.limit]:
        print(f"  {item['food_id']:>5} {item['food_name'][:20]:<20} "
              f"{item['hint']:<8} {item['reason']}")
    if args.out:
        print(f"\n完整报告：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
