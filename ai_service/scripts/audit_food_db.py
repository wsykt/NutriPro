# -*- coding: utf-8 -*-
"""食物库体检报告：列出所有**不可信**条目，供人工裁决 / 源头修库。

AI 侧已经做了止血（``agent/food_quality.py`` + ``nlu_parser`` 降权），
但那只是"不用错的数据"，**库里的错值还在**。要真正修好，得改 Java 的
``health.db.food`` 表。这份报告就是给你/DBA 的工单。

两类问题
--------------------------------------------------------------------------
1. **能量不自洽**（可全自动判定）：标称热量与宏量按 4/4/9 反算对不上。
2. **与参照集冲突**（需第二个来源）：能量自洽但绝对值离谱（菠菜 168kcal，
   真实 24kcal）。这类只能靠交叉验证发现，本脚本会一并列出。

输出按"严重度 + 日常程度"排序，方便优先处理。

用法：
    python scripts/audit_food_db.py [--db 路径] [--top N]
"""

import argparse
import os
import sqlite3
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ_ROOT)

from agent.food_quality import atwater_kcal, check_nutrition, SUSPECT  # noqa: E402

_DEFAULT_DB = os.path.join(
    os.path.dirname(PROJ_ROOT), "backend-health", "data", "health.db")


def audit(db_path: str, top: int = 0):
    if not os.path.exists(db_path):
        raise SystemExit(f"数据库不存在：{db_path}\n请用 --db 指定。")

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("""SELECT food_name, food_category, calorie, protein, carb, fat
                   FROM food WHERE status='approved'""")
    rows = cur.fetchall()
    conn.close()

    bad = []
    for name, cat, kcal, pr, cb, ft in rows:
        r = check_nutrition(kcal, pr, cb, ft, category=cat)
        if r["verdict"] == SUSPECT:
            bad.append({
                "name": name, "cat": cat or "-", "kcal": kcal,
                "protein": pr, "carb": cb, "fat": ft,
                "calc": round(atwater_kcal(pr, cb, ft), 1),
                "dev": r["deviation"], "abs": r["abs_deviation"],
                "reason": r["reason"],
            })

    # 附上权威源给的值，让这份报告可以直接当工单用
    try:
        sys.path.insert(0, PROJ_ROOT)
        from agent import food_reference as FR
        ref = FR.load()
    except Exception:
        ref = {}
    for b in bad:
        r, how = FR.lookup(b["name"]) if ref else (None, "")
        b["fix"] = r
        b["fix_how"] = how

    bad.sort(key=lambda x: -x["dev"])

    print(f"食物库体检：{db_path}")
    print(f"  共 {len(rows)} 条（approved），可疑 {len(bad)} 条 "
          f"({len(bad) / max(len(rows), 1):.1%})")

    # 与参照集冲突（能量自洽但值不同）
    try:
        import json
        ref_path = os.path.join(PROJ_ROOT, "data", "food_reference.json")
        ref = json.load(open(ref_path, encoding="utf-8")).get("foods") or {}
    except Exception:
        ref = {}

    conflicts = []
    for name, cat, kcal, pr, cb, ft in rows:
        r = ref.get(name)
        if not r or not kcal:
            continue
        rk = r.get("calorie")
        if not rk:
            continue
        if abs(kcal - rk) / max(kcal, rk) > 0.25 and \
                check_nutrition(kcal, pr, cb, ft)["verdict"] != SUSPECT:
            conflicts.append((name, cat or "-", kcal, rk, pr, r.get("protein")))

    if conflicts:
        print(f"\n【与参照集冲突】{len(conflicts)} 条"
              f"（能量自洽但绝对值离谱 → 已在加载时用参照值覆盖）")
        for c in conflicts:
            print(f"  {c[0]:10s} [{c[1]}] 库={c[2]:<7} 参照={c[3]:<7} "
                  f"蛋白 库={c[4]} 参照={c[5]}")

    fixable = sum(1 for b in bad if b["fix"])
    print(f"\n【能量不自洽】{len(bad)} 条 —— 其中 {fixable} 条已能从权威源取到正确值")
    shown = bad if not top else bad[:top]
    for b in shown:
        fx = b["fix"]
        if fx:
            fix = (f"→ 改为 {fx['calorie']:g}kcal/蛋{fx.get('protein')}"
                   f"/碳{fx.get('carb')}/脂{fx.get('fat')}（{b['fix_how']}）")
        else:
            fix = "→ 权威源无，需人工核"
        print(f"  {b['name']:12s} [{b['cat']:5s}] "
              f"标称={b['kcal']:<7g} 反算={b['calc']:<7} "
              f"差={b['abs']:<7} ({b['dev']:.0%}) {fix}")
    if top and len(bad) > top:
        print(f"  … 另有 {len(bad) - top} 条，加 --top 0 查看全部")
    return bad, conflicts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=_DEFAULT_DB)
    ap.add_argument("--top", type=int, default=0, help="只显示前 N 条，0=全部")
    args = ap.parse_args()
    audit(args.db, args.top)


if __name__ == "__main__":
    main()
