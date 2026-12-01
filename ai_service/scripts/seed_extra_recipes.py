# -*- coding: utf-8 -*-
"""给菜谱库补一批**可核对**的演示菜谱（营养值由食物库现算，不手写）。

为什么不用手写数值
--------------------------------------------------------------------------
菜谱卡片上的热量/蛋白/脂肪/碳水是"每 100 g 成品"的口径。手写四舍五入的数
一旦与食材用量对不上，就会重演食物库那轮"数值系统性偏差"的问题。
所以这里反过来做：**只声明食材与克数**，营养值全部从 ``food`` 表按
``Σ(食物每100g值 × 克数/100) ÷ 总克数 × 100`` 现算，并强制通过 Atwater
自洽校验（4/9/4，容差与 ``agent/food_quality.py`` 同口径：相对 30% 且绝对 15 kcal）。

安全措施
--------------------------------------------------------------------------
1. 整库备份 ``health.db.bak-YYYYMMDD-HHMMSS``
2. 只插入**库里不存在**的菜名（幂等，可重复执行）
3. 单事务提交；``--rollback`` 按 log 文件里的 id 精确删除
4. 任一食材在库里查不到 / 营养不自洽 → **跳过该菜谱并打印原因**，绝不猜

用法：
    python scripts/seed_extra_recipes.py            # 干跑，打印将要插入的内容
    python scripts/seed_extra_recipes.py --apply    # 写入
    python scripts/seed_extra_recipes.py --rollback # 删除本脚本插入的菜谱
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(SCRIPT_DIR)
DB_PATH = os.path.abspath(os.path.join(PROJ, "..", "backend-health", "data", "health.db"))
LOG_PATH = os.path.join(PROJ, "data", "recipe_seed_log.json")

# (菜名, 描述, 标签, [(食材名, 克数), ...])
# 食材名必须是 food 表里真实存在的 approved 名称（脚本会校验）
RECIPES = [
    ("香菇滑鸡", "鸡胸肉配香菇清蒸，高蛋白低脂，健身与控脂人群的日常主菜",
     "肉类,清淡,高蛋白,健身,减脂,低GI",
     [("鸡胸脯肉", 150), ("香菇", 80), ("橄榄油", 5), ("胡萝卜", 30)]),

    ("荞麦鸡丝凉面", "荞麦配鸡丝与黄瓜，低 GI 主食，餐后血糖更平稳",
     "主食,清淡,低GI,糖尿病,减脂",
     [("荞麦", 60), ("鸡胸脯肉", 100), ("黄瓜", 100), ("橄榄油", 3)]),

    ("番茄鳕鱼", "鳕鱼低脂高蛋白、刺少，配番茄炖煮，孕期与老年人都适合",
     "水产,清淡,高蛋白,孕妇,老年人,DHA",
     [("鳕鱼", 150), ("西红柿", 120), ("橄榄油", 5)]),

    ("菠菜豆腐汤", "植物蛋白 + 深绿叶菜，补钙友好，少油少盐",
     "汤品,清淡,老年人,高血压,均衡",
     [("菠菜", 100), ("豆腐", 100), ("橄榄油", 3)]),

    ("玉米胡萝卜炒虾仁", "虾仁配玉米胡萝卜，颜色鲜亮、蛋白质充足，适合青少年",
     "水产,清淡,高蛋白,青少年,均衡",
     [("虾", 120), ("玉米", 100), ("胡萝卜", 60), ("橄榄油", 4)]),

    ("山药炖鸡腿", "去皮鸡腿配山药，口感软烂，适合咀嚼能力下降的老年人",
     "肉类,清淡,老年人,均衡",
     [("去皮鸡腿肉(生)", 150), ("山药", 120), ("香菇", 40)]),

    ("黄瓜木耳沙拉", "木耳膳食纤维高、黄瓜水分足，凉拌少油，控重与控压都合适",
     "蔬菜,清淡,低GI,减脂,高血压",
     [("木耳", 20), ("黄瓜", 150), ("橄榄油", 3)]),

    ("三文鱼糙米饭", "三文鱼提供 DHA 与优质蛋白，糙米替代精白米，饱腹更久",
     "水产,清淡,高蛋白,健身,孕妇,DHA",
     [("三文鱼", 120), ("糙米", 60), ("西兰花", 80)]),

    ("猪里脊炒西兰花", "里脊肉脂肪低，西兰花维生素 C 高，家常快手的均衡组合",
     "肉类,清淡,高蛋白,青少年,均衡",
     [("猪里脊", 120), ("西兰花", 150), ("橄榄油", 5)]),

    ("核桃酸奶杯", "无糖酸奶配核桃杏仁，早餐或加餐，补钙同时补充不饱和脂肪",
     "奶制品,清淡,老年人,均衡",
     [("无糖原味酸奶", 150), ("核桃(均值)", 15), ("杏仁(均值)", 10)]),

    ("清炖牛肉萝卜", "牛肉配胡萝卜与番茄慢炖，铁与蛋白质充足，适合成长与恢复期",
     "肉类,清淡,高蛋白,青少年,均衡",
     [("牛肉", 150), ("胡萝卜", 100), ("西红柿", 80)]),

    ("香菇豆腐煲", "全素组合，香菇提鲜、豆腐补钙，少油也能入味",
     "豆制品,清淡,老年人,高血压,均衡",
     [("香菇", 60), ("豆腐", 150), ("胡萝卜", 50), ("橄榄油", 4)]),

    ("荞麦蔬菜饼", "荞麦粉加鸡蛋与蔬菜，低 GI 主食，适合需要控糖的早餐",
     "主食,清淡,低GI,糖尿病,减脂",
     [("荞麦", 50), ("鸡蛋", 50), ("胡萝卜", 50), ("菠菜", 50)]),

    ("南瓜小米粥", "小米配南瓜，温和易消化，晚餐或加餐都合适",
     "主食,清淡,老年人,糖尿病,低GI",
     [("小米", 40), ("南瓜", 150)]),
]


def backup_db(conn):
    """用 SQLite 在线备份 API 做一致性快照。

    直接 shutil.copy2 主库文件在 WAL 模式下可能丢掉尚未 checkpoint 的事务
    （Java 后端正开着这个库），所以这里走 ``Connection.backup``。
    """
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = "%s.bak-%s" % (DB_PATH, ts)
    dst_conn = sqlite3.connect(dst)
    try:
        conn.backup(dst_conn)
    finally:
        dst_conn.close()
    print("整库备份: %s" % dst)
    return dst


def load_food(conn, name):
    row = conn.execute(
        "SELECT calorie, protein, fat, carb, diet_fiber FROM food "
        "WHERE food_name = ? AND status = 'approved' ORDER BY priority DESC LIMIT 1",
        (name,),
    ).fetchone()
    if not row:
        return None
    kcal, p, f, c, fiber = row
    p, f, c, fiber = (p or 0), (f or 0), (c or 0), (fiber or 0)
    if kcal is None:
        kcal = 4 * p + 9 * f + 4 * c
    return {"kcal": float(kcal), "protein": float(p), "fat": float(f),
            "carb": float(c), "fiber": float(fiber)}


def compute(conn, items):
    """按克数加权求每 100 g 成品营养；返回 (营养字典, 总克数) 或 (None, 原因)"""
    total_w = 0.0
    acc = {"kcal": 0.0, "protein": 0.0, "fat": 0.0, "carb": 0.0, "fiber": 0.0}
    for name, grams in items:
        food = load_food(conn, name)
        if food is None:
            return None, "食材不在食物库: %s" % name
        ratio = grams / 100.0
        for k in acc:
            acc[k] += food[k] * ratio
        total_w += grams
    if total_w <= 0:
        return None, "总克数为 0"
    per100 = {k: round(v / total_w * 100, 1) for k, v in acc.items()}

    # Atwater 自洽：相对 30% 且绝对 15 kcal（与 food_quality 双阈值同口径）
    atw = 4 * per100["protein"] + 9 * per100["fat"] + 4 * per100["carb"]
    diff = abs(atw - per100["kcal"])
    if diff > max(per100["kcal"] * 0.30, 15):
        return None, "能量不自洽: 标注 %.1f vs 反算 %.1f (差 %.1f)" % (
            per100["kcal"], atw, diff)
    return per100, total_w


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写入数据库")
    ap.add_argument("--rollback", action="store_true", help="删除本脚本插入的菜谱")
    args = ap.parse_args()

    if not os.path.exists(DB_PATH):
        print("找不到数据库: %s" % DB_PATH)
        return 1

    conn = sqlite3.connect(DB_PATH)

    if args.rollback:
        if not os.path.exists(LOG_PATH):
            print("没有 log 文件，无法回滚")
            return 1
        log = json.load(open(LOG_PATH, encoding="utf-8"))
        ids = [r["recipe_id"] for r in log.get("recipes", [])]
        if not ids:
            print("log 为空")
            return 1
        marks = ",".join("?" * len(ids))
        conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id IN (%s)" % marks, ids)
        conn.execute("DELETE FROM recipes WHERE recipe_id IN (%s)" % marks, ids)
        conn.commit()
        os.remove(LOG_PATH)
        print("已回滚 %d 个菜谱（连同食材）" % len(ids))
        return 0

    existing = {r[0] for r in conn.execute("SELECT recipe_name FROM recipes")}
    next_id = (conn.execute("SELECT COALESCE(MAX(recipe_id), 0) FROM recipes").fetchone()[0]) + 1

    planned, skipped = [], []
    for name, desc, tags, items in RECIPES:
        if name in existing:
            skipped.append((name, "同名菜谱已存在"))
            continue
        per100, info = compute(conn, items)
        if per100 is None:
            skipped.append((name, info))
            continue
        planned.append({"recipe_id": next_id, "name": name, "desc": desc, "tags": tags,
                        "items": items, "per100": per100, "weight": info})
        next_id += 1

    print("\n=== 计划插入 %d 个菜谱 ===" % len(planned))
    for p in planned:
        n = p["per100"]
        print("  %-12s %.0f kcal | 蛋白 %.1f 脂肪 %.1f 碳水 %.1f 纤维 %.1f | 成品 %d g | %s"
              % (p["name"], n["kcal"], n["protein"], n["fat"], n["carb"], n["fiber"],
                 p["weight"], p["tags"]))

    if skipped:
        print("\n=== 跳过 %d 个 ===" % len(skipped))
        for name, why in skipped:
            print("  %-12s %s" % (name, why))

    if not args.apply:
        print("\n干跑结束（未写入）。加 --apply 执行。")
        return 0

    if not planned:
        print("没有可插入的菜谱")
        return 0

    backup_db(conn)
    now_ms = int(time.time() * 1000)
    try:
        for p in planned:
            n = p["per100"]
            conn.execute(
                "INSERT INTO recipes (recipe_id, calories, carbs, created_at, description, "
                "fat, fiber, protein, recipe_name, source, tags) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (p["recipe_id"], n["kcal"], n["carb"], now_ms, p["desc"],
                 n["fat"], n["fiber"], n["protein"], p["name"], "seed", p["tags"]),
            )
            for ing, grams in p["items"]:
                conn.execute(
                    "INSERT INTO recipe_ingredients (amount, created_at, ingredient_name, "
                    "recipe_id, unit) VALUES (?,?,?,?,?)",
                    (grams, now_ms, ing, p["recipe_id"], "g"),
                )
        conn.commit()
    except Exception as e:
        conn.rollback()
        print("写入失败，已回滚: %s" % e)
        return 1
    finally:
        conn.close()

    json.dump({"batch": datetime.now().strftime("%Y%m%d-%H%M%S"),
               "recipes": [{"recipe_id": p["recipe_id"], "name": p["name"]} for p in planned]},
              open(LOG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n已插入 %d 个菜谱，回滚日志: %s" % (len(planned), LOG_PATH))
    return 0


if __name__ == "__main__":
    sys.exit(main())
