# -*- coding: utf-8 -*-
"""数据维护：备份（VACUUM INTO）+ schema 版本登记（A5）。

为什么需要它
------------
本项目把状态散在 ``data/`` 下十几个 SQLite 库里（对话/记忆/任务卡/飞轮/
trace/主动提醒…），此前**没有任何备份与版本记录**：

- 误删或迁移失败 = 不可恢复；
- 改了表结构后无从判断"这个库是哪一版"，排障靠猜。

做法（两条纪律）
----------------
1. **备份用 VACUUM INTO**：SQLite 官方的在线一致快照
   （不需要停服、不会像 ``cp`` 那样拷到写了一半的文件），顺带整理碎片。
2. **版本登记用表而不是列**：给每个库建 ``schema_meta(key, value)``，
   记录 ``schema_version`` / ``store``。不改业务表结构 ——
   给十几张表各加一列的收益远小于风险。

用法::

    python scripts/db_backup.py            # 备份全部（backups/<日期>/）
    python scripts/db_backup.py --list     # 查看各库 schema 版本
    python scripts/db_backup.py --prune 7  # 只保留最近 7 天备份

建议挂每日定时任务（与自检脚本错开时间）。
"""

import argparse
import os
import sqlite3
import sys
from datetime import datetime

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(SERVICE_ROOT, "data")
BACKUP_DIR = os.path.join(SERVICE_ROOT, "backups")

# 逻辑库 → 当前 schema 版本。新增表或加列时把版本号 +1，
# 这样 --list 一眼能看出"哪个库落后了"。
STORE_VERSIONS = {
    "conversations": 1,
    "memories": 2,        # V2.1 新增 memory_blocks 表
    "task_cards": 1,
    "generations": 1,
    "proactive": 1,
    "flywheel": 1,
    "feedback": 1,
    "trace": 1,
    "token_usage": 1,
    "cache": 1,
    "food": 1,
    "templates": 1,
}


def _store_name(db_path: str) -> str:
    return os.path.splitext(os.path.basename(db_path))[0]


def _ensure_meta(conn: sqlite3.Connection, store: str, version: int) -> int:
    """登记 schema 版本（幂等）。返回库中记录的（可能是旧的）版本号。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_meta ("
        " key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    recorded = int(row[0]) if row and str(row[0]).isdigit() else 0
    if recorded < version:
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
                     ("schema_version", str(version)))
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
                     ("store", store))
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
                     ("updated_at", datetime.now().isoformat(timespec="seconds")))
        conn.commit()
        return version
    return recorded


def list_versions() -> int:
    if not os.path.isdir(DATA_DIR):
        print(f"数据目录不存在：{DATA_DIR}")
        return 1
    stale = []
    for name in sorted(os.listdir(DATA_DIR)):
        if not name.endswith(".db"):
            continue
        path = os.path.join(DATA_DIR, name)
        store = _store_name(path)
        try:
            conn = sqlite3.connect(path, timeout=5)
            tables = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            recorded = _ensure_meta(conn, store, STORE_VERSIONS.get(store, 1))
            conn.close()
        except sqlite3.Error as e:
            print(f"  ✗ {name}: 读取失败 {e}")
            continue
        want = STORE_VERSIONS.get(store, 1)
        flag = "" if recorded >= want else "  ← 需要迁移"
        if recorded < want:
            stale.append(store)
        print(f"  {name:<22} 表 {tables:>3}  schema v{recorded}（目标 v{want}）{flag}")
    if stale:
        print(f"\n有 {len(stale)} 个库版本落后：{', '.join(stale)}")
    return 0


def backup(prune_days: int = 0) -> int:
    if not os.path.isdir(DATA_DIR):
        print(f"数据目录不存在：{DATA_DIR}")
        return 1
    today = datetime.now().strftime("%Y%m%d")
    out_dir = os.path.join(BACKUP_DIR, today)
    os.makedirs(out_dir, exist_ok=True)

    ok, failed = 0, []
    for name in sorted(os.listdir(DATA_DIR)):
        if not name.endswith(".db"):
            continue
        src = os.path.join(DATA_DIR, name)
        dst = os.path.join(out_dir, name)
        try:
            conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5)
            # VACUUM INTO 产出的是一致性快照，且源库可继续读写
            conn.execute("VACUUM INTO ?", (dst,))
            conn.close()
            size = os.path.getsize(dst)
            print(f"  ✓ {name} → backups/{today}/{name}（{size / 1024:.0f} KB）")
            ok += 1
        except sqlite3.Error as e:
            failed.append(name)
            print(f"  ✗ {name}: {e}")

    if prune_days > 0:
        _prune(prune_days)
    print(f"\n备份完成：{ok} 个成功，{len(failed)} 个失败 → {out_dir}")
    return 1 if failed else 0


def _prune(keep_days: int) -> None:
    if not os.path.isdir(BACKUP_DIR):
        return
    dirs = sorted(d for d in os.listdir(BACKUP_DIR) if d.isdigit())
    for d in dirs[:-keep_days]:
        path = os.path.join(BACKUP_DIR, d)
        removed = 0
        for f in os.listdir(path):
            os.remove(os.path.join(path, f))
            removed += 1
        os.rmdir(path)
        print(f"  清理过期备份 {d}（{removed} 个文件）")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="数据备份与 schema 版本登记")
    ap.add_argument("--list", action="store_true", help="查看各库 schema 版本")
    ap.add_argument("--prune", type=int, default=0, metavar="DAYS",
                    help="备份后只保留最近 N 天")
    args = ap.parse_args(argv)

    if args.list:
        print("数据目录 schema 版本：")
        return list_versions()
    print("备份数据目录：")
    return backup(args.prune)


if __name__ == "__main__":
    sys.exit(main())
