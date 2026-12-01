# -*- coding: utf-8 -*-
"""数据库备份与恢复（P6 / O3）。

为什么这个必须先做
------------------
方案 P6 的原话：

> O2/O3 **必须在任何正式部署前完成**，不因表格列在 P6 就拖到部署后

备份没做过演练，等于没有备份 —— 真出事的时候才发现备份是坏的、
或者恢复流程跑不通，那时候已经晚了。

三条硬要求
----------
1. **备份要原子**：用 SQLite 的 `VACUUM INTO`，而不是 `cp` 文件。
   直接复制正在写入的库可能拿到半个事务。
2. **备份要校验**：备份完立刻 `PRAGMA integrity_check` + 记录各表行数。
   备份文件存在不等于可用。
3. **恢复前先备份当前**：恢复是破坏性操作。搞错了要能退回去。

用法
----
    python scripts/backup_restore.py backup  --db data/health.db --out backups/health-20261027.db
    python scripts/backup_restore.py verify  --db backups/health-20261027.db
    python scripts/backup_restore.py restore --db data/health.db --from backups/health-20261027.db
    python scripts/backup_restore.py drill   --db data/health.db
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

# 关键表：恢复后必须存在且行数对得上
CRITICAL_TABLES = ("article", "food", "user", "article_candidate", "article_publication")


def _connect(path: str, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return sqlite3.connect(path)


def list_tables(con: sqlite3.Connection) -> List[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def table_counts(con: sqlite3.Connection, tables: List[str]) -> Dict[str, int]:
    out = {}
    for t in tables:
        try:
            out[t] = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        except sqlite3.Error:
            out[t] = -1
    return out


def inspect(db_path: str) -> Dict[str, Any]:
    """检查一个库：完整性 + 表清单 + 行数。**只读**。"""
    if not Path(db_path).exists():
        return {"ok": False, "error": "文件不存在"}
    con = _connect(db_path, readonly=True)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        tables = list_tables(con)
        counts = table_counts(con, tables)
    finally:
        con.close()
    return {
        "ok": integrity == "ok",
        "path": str(db_path),
        "size_bytes": Path(db_path).stat().st_size,
        "integrity": integrity,
        "table_count": len(tables),
        "tables": tables,
        "row_counts": counts,
    }


def backup(db_path: str, out_path: str) -> Dict[str, Any]:
    """原子备份。

    用 `VACUUM INTO` 而不是文件复制：它会生成一个**一致快照**，
    即使源库正在被写入也不会拿到半个事务。
    """
    if not Path(db_path).exists():
        raise SystemExit(f"源库不存在: {db_path}")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    if Path(out_path).exists():
        raise SystemExit(f"目标已存在，拒绝覆盖: {out_path}")

    con = _connect(db_path)
    try:
        # 路径里的单引号要转义，否则 SQL 语法错
        safe = str(out_path).replace("'", "''")
        con.execute(f"VACUUM INTO '{safe}'")
    finally:
        con.close()

    info = inspect(out_path)
    info["source"] = str(db_path)
    info["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return info


def verify(backup_path: str) -> Dict[str, Any]:
    """校验备份是否可用。

    存在不等于可用 —— 一个被截断的文件也能"存在"。
    """
    info = inspect(backup_path)
    if not info.get("ok"):
        return info
    missing = [t for t in CRITICAL_TABLES if t not in info["tables"]]
    info["missing_critical_tables"] = missing
    info["usable"] = not missing
    return info


def restore(db_path: str, backup_path: str) -> Dict[str, Any]:
    """从备份恢复。

    流程：校验备份 → 备份当前 → 覆盖 → 校验结果。

    **先备份当前**是必须的：恢复本身可能选错文件，搞错了要能退回去。
    """
    vb = verify(backup_path)
    if not vb.get("usable"):
        raise SystemExit(f"备份不可用，已中止恢复：{json.dumps(vb, ensure_ascii=False)}")

    # 1) 先把当前库备份掉（恢复搞错了还能退）
    safety = None
    if Path(db_path).exists():
        safety = f"{db_path}.before-restore-{int(time.time())}"
        shutil.copy2(db_path, safety)

    # 2) 覆盖（用 SQLite 的 backup API，比文件复制安全）
    src = _connect(backup_path, readonly=True)
    dst = _connect(db_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    # 3) 校验结果
    after = inspect(db_path)
    return {
        "restored": True,
        "from": str(backup_path),
        "safety_copy": safety,
        "after": after,
        "matches": after["row_counts"] == vb["row_counts"],
    }


def drill(db_path: str) -> Dict[str, Any]:
    """恢复演练：备份 → 恢复到临时文件 → 比对行数。

    **不碰正式库**。这是方案要求的"用隔离恢复环境验证"。
    演练通过不代表生产一定没问题，但至少能证明备份文件是可恢复的。
    """
    tmp_backup = f"{db_path}.drill-backup-{int(time.time())}.db"
    tmp_restore = f"{db_path}.drill-restore-{int(time.time())}.db"

    try:
        b = backup(db_path, tmp_backup)
        # 恢复到临时文件（模拟"从备份恢复"）
        src = _connect(tmp_backup, readonly=True)
        dst = _connect(tmp_restore)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        r = inspect(tmp_restore)
        return {
            "drill": "passed" if r["row_counts"] == b["row_counts"] and r["ok"] else "failed",
            "backup_rows": b["row_counts"],
            "restored_rows": r["row_counts"],
            "integrity": r["integrity"],
            "diff": {
                k: (b["row_counts"].get(k), r["row_counts"].get(k))
                for k in set(b["row_counts"]) | set(r["row_counts"])
                if b["row_counts"].get(k) != r["row_counts"].get(k)
            },
        }
    finally:
        for f in (tmp_backup, tmp_restore):
            try:
                Path(f).unlink(missing_ok=True)
            except OSError:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description="数据库备份/恢复/演练")
    ap.add_argument("action", choices=["backup", "verify", "restore", "drill", "inspect"])
    ap.add_argument("--db", required=True, help="目标数据库路径")
    ap.add_argument("--out", help="backup: 输出路径")
    ap.add_argument("--from", dest="src", help="restore: 备份文件路径")
    args = ap.parse_args()

    if args.action == "backup":
        if not args.out:
            raise SystemExit("backup 需要 --out")
        result = backup(args.db, args.out)
    elif args.action == "verify":
        result = verify(args.db)
    elif args.action == "restore":
        if not args.src:
            raise SystemExit("restore 需要 --from")
        result = restore(args.db, args.src)
    elif args.action == "drill":
        result = drill(args.db)
    else:
        result = inspect(args.db)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    ok = result.get("ok", True) and result.get("usable", True) and \
        result.get("drill", "passed") == "passed" and result.get("restored", True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
