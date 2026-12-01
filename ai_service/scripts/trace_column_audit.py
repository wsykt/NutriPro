# -*- coding: utf-8 -*-
"""trace 表死列体检（A6，2026-10-15）。

背景：``user_id`` 列在 schema 里存在数月却**全项目无人写入**（恒 NULL），
直到记忆注入排障时才被发现。同类问题（schema 有列、无人写、无人发现）
很可能还有其他列 —— 本脚本一次性回答："哪些列其实是死的"。

判定口径：
- 非空率 = 非 NULL 行数 / 总行数；
- 非空率 < 1% 且总行数 > 20 → 标记为**疑似死列**（列存在但几乎无人写）；
- 输出每列的非空行数与占比，按占比升序（最死的排最前）。

用法::

    python scripts/trace_column_audit.py            # 默认 data/trace.db
    python scripts/trace_column_audit.py --db path/to/trace.db

退出码：0=体检完成（不论有无死列）；2=库不存在。
"""

import argparse
import os
import sqlite3
import sys

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(SERVICE_ROOT, "data", "trace.db")

# 行数门槛：样本太少时"非空率低"可能是正常的（新功能刚上），不误报
MIN_ROWS = 20
# 非空率低于此值判疑似死列
DEAD_THRESHOLD = 0.01


def audit(db_path: str) -> int:
    if not os.path.exists(db_path):
        print(f"trace 库不存在: {db_path}")
        return 2
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(traces)")]
        total = conn.execute("SELECT COUNT(*) FROM traces").fetchone()[0]
        print(f"库: {db_path}")
        print(f"总行数: {total} | 列数: {len(cols)}")
        if total == 0:
            print("空库，无法判定非空率")
            return 0
        rows = []
        for c in cols:
            n = conn.execute(
                f"SELECT COUNT(*) FROM traces WHERE \"{c}\" IS NOT NULL "
                f"AND \"{c}\" != ''").fetchone()[0]
            rows.append((c, n, n / total))
        rows.sort(key=lambda r: r[2])
        print(f"\n{'列名':<34}{'非空行数':>10}{'非空率':>9}  判定")
        print("-" * 66)
        dead = []
        for c, n, rate in rows:
            verdict = ""
            if total >= MIN_ROWS and rate < DEAD_THRESHOLD:
                verdict = "疑似死列（有人写 schema 无人写数据）"
                dead.append(c)
            elif rate < 0.5:
                verdict = "低频（可能条件写入，确认是否有意）"
            print(f"{c:<34}{n:>10}{rate:>8.1%}  {verdict}")
        print("-" * 66)
        if dead:
            print(f"\n疑似死列 {len(dead)} 个: {', '.join(dead)}")
            print("处理建议：① 确认为死列 → 从 _SCHEMA/_FIELDS/_COLUMN_TYPES "
                  "移除（或注释标注保留原因）；② 应写而未写 → 补接线。")
        else:
            print("\n未发现疑似死列。")
        return 0
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="trace 表死列体检")
    ap.add_argument("--db", default=DEFAULT_DB, help="trace.db 路径")
    args = ap.parse_args()
    return audit(args.db)


if __name__ == "__main__":
    sys.exit(main())
