# -*- coding: utf-8 -*-
"""导出**参照食物库**到 ``data/food_reference.json``（自包含、可版本控制）。

为什么需要这个文件
--------------------------------------------------------------------------
AI 侧食物数值的线上来源是 Java 的 ``health.db.food`` 表（1149 条）。
实测它混着脏数据，且**能量守恒判据抓不全**——最典型的是"菠菜"：

    1149 条库：菠菜 168 kcal / 蛋白 4.5 / 碳水 40.1   ← 能量自洽（182≈168）
    真实值    ：菠菜  24 kcal / 蛋白 2.6 / 碳水  2.8

这条**能量自洽但绝对值离谱**，纯靠守恒判不出来（要外部知识）。
解决办法是引入第二个来源做交叉验证：``health-main`` 项目里的同名库
只有 155 条，但更干净（脏数据率 1.3% vs 3.9%），且 GI 值全填了。
同名交集 = 155（B 的名称完全被 A 覆盖），其中只有 5 条数值冲突，
逐条核对后 **B 全对**（菠菜 23 / 香菜 23 / 青椒 23 / 姜 41 / 大蒜 126）。

把 B 固化成仓库内的 JSON，好处是：
  * 不依赖别的工程目录（那个目录随时可能被删）
  * 可版本控制、可 diff、可写单测
  * 加载时"同名覆盖"，冲突以参照值为准

用法：
    python scripts/export_food_reference.py [--src 路径] [--out 路径]
"""

import argparse
import io
import json
import os
import sqlite3
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ_ROOT)

DEFAULT_OUT = os.path.join(PROJ_ROOT, "data", "food_reference.json")

# 默认源：health-main 项目（同名但清洗过的精简库）
# PROJ_ROOT = ai_service，上一级是 nutripro-ai-native，再上一级才是工作区根
_WORKSPACE = os.path.dirname(os.path.dirname(PROJ_ROOT))
_DEFAULT_SRC = os.path.join(
    _WORKSPACE, "health-main", "backend-health", "data", "health.db")

FIELDS = ("calorie", "protein", "carb", "fat", "diet_fiber",
          "gi_value", "calcium", "folic_acid", "dha")


def export(src: str, out: str) -> dict:
    if not os.path.exists(src):
        raise SystemExit(f"参照库不存在：{src}\n请用 --src 指定。")

    conn = sqlite3.connect(src)
    cur = conn.cursor()
    cur.execute(f"""SELECT food_name, food_category, {', '.join(FIELDS)}
                    FROM food""")
    rows = cur.fetchall()
    conn.close()

    data = {}
    for r in rows:
        name = (r[0] or "").strip()
        if not name:
            continue
        rec = {"category": r[1] or ""}
        for i, f in enumerate(FIELDS, start=2):
            v = r[i]
            rec[f] = float(v) if isinstance(v, (int, float)) else None
        data[name] = rec

    # 自身体检：参照库里能量不自洽的条目**不导出**（不能拿脏数据当基准）
    from agent.food_quality import check_nutrition, OK
    dropped = []
    for name, rec in list(data.items()):
        verdict = check_nutrition(rec["calorie"], rec["protein"],
                                  rec["carb"], rec["fat"])["verdict"]
        if verdict != OK:
            dropped.append(name)
            del data[name]

    os.makedirs(os.path.dirname(out), exist_ok=True)
    with io.open(out, "w", encoding="utf-8") as f:
        json.dump({
            "_meta": {
                "source": os.path.basename(src),
                "count": len(data),
                "dropped_not_self_consistent": dropped,
            },
            "foods": data,
        }, f, ensure_ascii=False, indent=1)
    return {"count": len(data), "dropped": dropped, "out": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=_DEFAULT_SRC)
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()
    r = export(args.src, args.out)
    print(f"导出 {r['count']} 条 → {r['out']}")
    if r["dropped"]:
        print(f"  剔除（自身能量不自洽）：{r['dropped']}")


if __name__ == "__main__":
    main()
