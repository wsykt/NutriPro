# -*- coding: utf-8 -*-
"""把线上食物库（Java 的 ``health.db.food`` 表）的脏数值改成权威值。

背景
--------------------------------------------------------------------------
前几轮已经把「不信任脏数据」做进 AI 侧（``agent/food_quality.py`` 判可疑、
``agent/food_reference.py`` 用《中国食物成分表》覆盖）。但**库里本身还是错的**：
Java 的饮食记录、App 端的营养报表都还在用错值。这个脚本负责把源数据修对。

改哪些（三条都必须满足）
--------------------------------------------------------------------------
1. 能从权威源匹配到值（``data/cfcd_reference.json`` / ``food_reference.json``）
2. 且**确实有问题**：要么能量不自洽（Atwater 反算差 >30% 且 >15kcal），
   要么与权威值热量差 >30%
3. 原值非空

只改这三类，其余 1100 条一律不动——**改得越少，风险越小**。

安全措施（顺序不能变）
--------------------------------------------------------------------------
1. **整库备份**：``health.db.bak-YYYYMMDD-HHMMSS``
2. **逐条留痕**：变更写进 ``food_repair_log`` 表（旧值/新值/匹配方式/批次）
3. 单事务提交，失败整体回滚
4. ``--rollback`` 可按批次还原

用法：
    python scripts/repair_food_db.py --dry-run    # 只看会改什么
    python scripts/repair_food_db.py --apply      # 真正写入
    python scripts/repair_food_db.py --rollback <batch>   # 回滚某批
    python scripts/repair_food_db.py --list       # 列出所有批次
"""

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from typing import Dict, Optional

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ_ROOT)

DB = os.path.join(os.path.dirname(PROJ_ROOT),
                  "backend-health", "data", "health.db")

from agent.food_quality import SUSPECT, check_nutrition  # noqa: E402
from agent import food_reference as FR  # noqa: E402

NUM_FIELDS = ("calorie", "protein", "carb", "fat")
LOG_TABLE = "food_repair_log"

# ============================================================
# 三道保护规则（2026-10-18 实测踩出来的）
# ============================================================
# 1. 形态必须一致
#    原库"木耳"144kcal 其实是**水发**木耳；若改成 CFCD 的"木耳（干）"265，
#    用户记 100g 凉拌木耳会被算成 265kcal —— 比原来更错。
#    "豇豆"33（鲜）→ "豇豆（煮）"133 也是反向改错。
# 「鲜/生」是**默认形态**（用户说"菠菜"就是鲜菠菜），允许不一致；
# 其余形态词改变的是**食材本质**（干木耳 vs 水发木耳差 10 倍），必须一致。
_DEFAULT_FORMS = ("鲜", "生")
STRICT_FORMS = ("干", "熟", "蒸", "煮", "炒", "炸", "冻",
                "罐头", "脱水", "水发", "浸", "腌", "酱", "烤")

# 2. 异名不算匹配
#    "腊肉" → CFCD"腊肉（培根）"是西式培根，与中式腊肉不是一回事（457 vs 181）。
FOREIGN_NAMES = ("培根", "火腿肠", "午餐肉")

# 3. 异常值兜底：热量 <5 kcal/100g 只可能是水/茶/冰，其余一律不采用
LOW_CALORIE_OK = ("水", "茶", "冰", "矿泉水", "白开水")


def _forms(name: str) -> set:
    s = name or ""
    return {w for w in STRICT_FORMS if w in s}


def _skip_reason(food_name: str, cfcd_name: str, new_kcal) -> str:
    """返回跳过原因；空串表示可以改。"""
    if any(w in (cfcd_name or "") for w in FOREIGN_NAMES):
        return "异名食材"
    a, b = _forms(food_name), _forms(cfcd_name)
    if a != b:
        return (f"形态不一致 原{sorted(a) or '默认'} vs "
                f"权威{sorted(b) or '默认'}")
    if new_kcal is not None and new_kcal < 5 and \
            not any(w in (food_name or "") for w in LOW_CALORIE_OK):
        return f"异常低热量 {new_kcal}"
    return ""


def _connect():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_log(conn):
    conn.execute(f"""CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch TEXT NOT NULL,
        food_id INTEGER,
        food_name TEXT,
        old_calorie REAL, old_protein REAL, old_carb REAL, old_fat REAL,
        new_calorie REAL, new_protein REAL, new_carb REAL, new_fat REAL,
        match_how TEXT, cfcd_name TEXT,
        created_at TEXT
    )""")
    conn.commit()


def _load_extra(path: str) -> Dict[str, Dict]:
    """加载人工核实补充源（CDC 平台逐条核实过的四要素值）。"""
    if not path or not os.path.exists(path):
        return {}
    try:
        data = json.load(open(path, encoding="utf-8"))
        return data.get("foods") or {}
    except Exception as e:
        print(f"⚠️ 补充源加载失败（{path}）：{e}")
        return {}


def plan_changes(conn, extra: Optional[Dict[str, Dict]] = None):
    """返回需要修改的行（不写库）。

    ``extra`` 为人工核实补充源（``{"食物名": {calorie, protein, carb, fat}}``），
    优先级高于 CFCD 参照集——用于结构化数据覆盖不到、或库里**单值**错误的
    条目（如羽衣甘蓝热量 69→39，CDC 163kJ）。同样受四要素齐全规则约束。
    """
    extra = extra or {}
    rows = conn.execute(
        "SELECT food_id, food_name, calorie, protein, carb, fat, status, "
        "food_category FROM food"
    ).fetchall()

    changes, skipped = [], []
    for r in rows:
        name = r["food_name"]
        rec, how = FR.lookup(name)
        if name in extra:
            rec, how = extra[name], "cdc-verified"
        if not rec:
            continue
        old = {k: r[k] for k in NUM_FIELDS}
        if old["calorie"] in (None, 0):
            continue

        # 判定"确实有问题"：能量不自洽，或与权威值差得远
        verdict = check_nutrition(old["calorie"], old["protein"],
                                  old["carb"], old["fat"],
                                  category=r["food_category"] or "")["verdict"]
        new_kcal = rec.get("calorie")
        kcal_diff = (abs(new_kcal - old["calorie"]) / max(new_kcal, old["calorie"])
                     if new_kcal else 0)
        if verdict != SUSPECT and kcal_diff <= 0.30:
            continue

        # ⚠️ 权威值必须四要素齐全才采用。只补热量而保留旧宏量，会造出
        # "19kcal 却反算 64kcal"的新矛盾（2026-10-18 实测踩到 3 条）。
        if any(rec.get(k) is None for k in NUM_FIELDS):
            skipped.append({"food_name": name, "reason": "权威值字段不全",
                            "old_kcal": old["calorie"],
                            "new_kcal": rec.get("calorie")})
            continue

        new = {k: rec.get(k) for k in NUM_FIELDS}
        # 权威值缺字段时保留原值（不要因为缺一个字段就把整行清零）
        for k in NUM_FIELDS:
            if new[k] is None:
                new[k] = old[k]
        if all(abs((new[k] or 0) - (old[k] or 0)) < 1e-9 for k in NUM_FIELDS):
            continue

        reason = _skip_reason(name, rec.get("cfcd_name") or "", new.get("calorie"))
        if reason:
            skipped.append({"food_name": name, "reason": reason,
                            "old_kcal": old["calorie"],
                            "new_kcal": rec.get("calorie")})
            continue

        changes.append({
            "food_id": r["food_id"], "food_name": name,
            "old": old, "new": new, "match_how": how,
            "cfcd_name": rec.get("cfcd_name") or "",
            "verdict": verdict, "kcal_diff": round(kcal_diff, 3),
        })
    return changes, skipped


def backup_db():
    ts = time.strftime("%Y%m%d-%H%M%S")
    dst = f"{DB}.bak-{ts}"
    shutil.copy2(DB, dst)
    return dst


def apply_changes(conn, changes, batch):
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    with conn:                                  # 单事务，异常自动回滚
        for c in changes:
            conn.execute(
                f"INSERT INTO {LOG_TABLE} (batch, food_id, food_name,"
                " old_calorie, old_protein, old_carb, old_fat,"
                " new_calorie, new_protein, new_carb, new_fat,"
                " match_how, cfcd_name, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (batch, c["food_id"], c["food_name"],
                 c["old"]["calorie"], c["old"]["protein"],
                 c["old"]["carb"], c["old"]["fat"],
                 c["new"]["calorie"], c["new"]["protein"],
                 c["new"]["carb"], c["new"]["fat"],
                 c["match_how"], c["cfcd_name"], now))
            conn.execute(
                "UPDATE food SET calorie=?, protein=?, carb=?, fat=?"
                " WHERE food_id=?",
                (c["new"]["calorie"], c["new"]["protein"],
                 c["new"]["carb"], c["new"]["fat"], c["food_id"]))


def rollback(conn, batch):
    rows = conn.execute(
        f"SELECT * FROM {LOG_TABLE} WHERE batch=?", (batch,)
    ).fetchall()
    if not rows:
        print(f"批次 {batch} 没有记录")
        return 0
    with conn:
        for r in rows:
            conn.execute(
                "UPDATE food SET calorie=?, protein=?, carb=?, fat=?"
                " WHERE food_id=?",
                (r["old_calorie"], r["old_protein"], r["old_carb"],
                 r["old_fat"], r["food_id"]))
        conn.execute(f"DELETE FROM {LOG_TABLE} WHERE batch=?", (batch,))
    return len(rows)


def list_batches(conn):
    try:
        rows = conn.execute(
            f"SELECT batch, COUNT(*) n, MIN(created_at) t FROM {LOG_TABLE}"
            " GROUP BY batch ORDER BY t DESC").fetchall()
    except sqlite3.OperationalError:
        print("没有变更记录（表不存在）")
        return
    if not rows:
        print("没有变更记录")
        return
    for r in rows:
        print(f"  {r['batch']}  {r['n']:3d} 条  {r['t']}")


def _count_suspect(conn) -> int:
    """全库能量不自洽条数（含酒精豁免）。"""
    n = 0
    for r in conn.execute(
            "SELECT calorie, protein, carb, fat, food_category FROM food "
            "WHERE status='approved'"):
        chk = check_nutrition(r[0], r[1], r[2], r[3],
                              category=r[4] or "")
        if chk["verdict"] == SUSPECT:
            n += 1
    return n


def verify_after_apply(conn, changes, batch, pre_count) -> bool:
    """apply 后自动回归校验：**不允许把库改得更脏**。

    为什么需要：2026-10-18 N 线实测——用权威值覆盖时，若权威源缺碳水/脂肪，
    只补热量会造出"19kcal 却反算 64kcal"的**新矛盾**（当时踩了 3 条，
    靠人眼复检才发现）。现在固化成流程：

      a. 每条被改的行，修后必须能量自洽（否则这改动本身有问题）
      b. 全库可疑数不得**增加**（pre_count 为修前快照）

    任一不满足 → 打印警告与回滚命令，返回 False（调用方可决定是否回滚）。
    """
    bad = []
    for c in changes:
        r = conn.execute(
            "SELECT calorie, protein, carb, fat, food_category FROM food "
            "WHERE food_id=?", (c["food_id"],)).fetchone()
        if not r:
            continue
        chk = check_nutrition(r[0], r[1], r[2], r[3], category=r[4] or "")
        if chk["verdict"] == SUSPECT:
            bad.append((c["food_name"], chk["reason"]))

    post = _count_suspect(conn)
    ok = not bad and post <= pre_count

    print(f"\n【回归校验】批次 {batch}")
    print(f"  全库能量不自洽：{pre_count} → {post} 条"
          + ("  ✓" if post <= pre_count else "  ✗ 变多了！"))
    if bad:
        print(f"  改后仍不自洽：{len(bad)} 条  ✗")
        for name, reason in bad[:10]:
            print(f"    {name}：{reason}")
    if ok:
        print("  结论：通过 ✓（改动没有引入新的能量矛盾）")
    else:
        print("  结论：**未通过** —— 建议立即回滚：")
        print(f"    python scripts/repair_food_db.py --rollback {batch}")
    return ok


def report_status(conn):
    """只体检、不修改（供 CI / 定期巡检用）。"""
    total = conn.execute(
        "SELECT COUNT(*) FROM food WHERE status='approved'").fetchone()[0]
    sus = _count_suspect(conn)
    print(f"食物库体检：{DB}")
    if total == 0:
        print("  ⚠️ 没有 approved 条目（库为空或路径不对）")
        return 1
    print(f"  approved {total} 条，能量不自洽 {sus} 条（{sus/total:.1%}）")
    return 0 if sus == 0 else 1


def main():
    global DB
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", metavar="BATCH")
    ap.add_argument("--extra", default="data/cdc_verified.json",
                    help="人工核实补充源 JSON（CDC 平台逐条核实）")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--verify", action="store_true",
                    help="只体检不修改（CI/巡检用，有可疑条目返回码 1）")
    args = ap.parse_args()

    DB = args.db
    if not os.path.exists(DB):
        raise SystemExit(f"数据库不存在：{DB}")

    conn = _connect()
    _ensure_log(conn)

    if args.list:
        list_batches(conn)
        return

    if args.verify:
        raise SystemExit(report_status(conn))

    if args.rollback:
        n = rollback(conn, args.rollback)
        print(f"已回滚批次 {args.rollback} 的 {n} 条")
        return

    extra = _load_extra(args.extra)
    if extra:
        print(f"补充源：{args.extra}（{len(extra)} 条人工核实值）")
    changes, skipped = plan_changes(conn, extra=extra)
    print(f"待修复 {len(changes)} 条（另跳过 {len(skipped)} 条）")
    for c in changes[:15]:
        o, n = c["old"], c["new"]
        print(f"  {c['food_name']:12s} {o['calorie']:>8g} → {n['calorie']:<8g} kcal "
              f"| 蛋白 {o['protein']} → {n['protein']} [{c['match_how']}]")
    if len(changes) > 15:
        print(f"  … 另有 {len(changes) - 15} 条")
    if skipped:
        print(f"\n【跳过】{len(skipped)} 条（形态/异名/异常值）")
        for s in skipped[:12]:
            print(f"  {s['food_name']:12s} {s['old_kcal']:>7g} 不改  ← {s['reason']}")
        if len(skipped) > 12:
            print(f"  … 另有 {len(skipped) - 12} 条")

    if args.dry_run or not changes:
        print("\n（dry-run，未写入）" if args.dry_run else "\n无需修改")
        return

    if args.apply:
        pre_count = _count_suspect(conn)      # 修前快照，供回归比对
        bak = backup_db()
        print(f"已备份整库 → {bak}")
        batch = "fix-" + time.strftime("%Y%m%d-%H%M%S")
        apply_changes(conn, changes, batch)
        print(f"已写入 {len(changes)} 条，批次 {batch}")
        verify_after_apply(conn, changes, batch, pre_count)
        print(f"回滚命令：python scripts/repair_food_db.py --rollback {batch}")


if __name__ == "__main__":
    main()
