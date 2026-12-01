#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""admin 口令只读核查（WP-08）。

用途
----
线上库不开放直连时，把库文件**副本**拷到本机，用这个脚本做三项检查：

1. admin 账号的创建时间 / 角色 / 口令哈希前缀（不打印完整哈希）；
2. 口令是否仍等于演示口令 ``admin123``（需要本机安装 ``bcrypt``）；
3. ``password_audit_log`` 表是否存在、最近有没有改密失败记录。

安全约束
--------
- 以 SQLite ``mode=ro`` 打开，任何写操作都会直接报错；脚本本身也不执行 DML。
- 只输出哈希的算法前缀和长度，完整哈希不出终端，避免贴日志时泄漏。
- 打印库文件 SHA256，便于核对"审的就是要审的那份副本"。

用法
----
    python audit_admin_password.py [health.db 路径]

    默认路径：backend-health/data/health.db

退出码
------
    0  检查完成，未发现风险
    2  检查完成，发现风险（admin 仍是 admin123 / 存在改密失败记录）
    1  无法完成检查（文件不存在、不是 SQLite、缺 user 表等）

注意
----
这只能回答"这份副本里 admin 的口令是不是弱口令"，不能证明线上是否被改过。
线上是否被改过，取决于 ``password_audit_log`` 里有没有记录 —— 该表随
WP-08 的迁移 SQL 上线后才开始产生数据，历史改密无法回溯。
"""

import hashlib
import os
import sqlite3
import sys

DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "health.db")
DEMO_PASSWORD = "admin123"


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def open_readonly(path):
    # Windows 盘符路径要转成 file:///C:/... 形式，sqlite 的 URI 解析才认
    posix = os.path.abspath(path).replace("\\", "/")
    uri = "file:///" + posix + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def describe_hash(hash_value):
    """只描述算法与长度，不泄露哈希本体。"""
    if not hash_value:
        return "<空>"
    prefix = hash_value[:4] if hash_value.startswith("$2") else "<非 bcrypt>"
    return "%s… (len=%d)" % (prefix, len(hash_value))


def check_demo_password(hash_value):
    """返回 (状态, 说明)。状态取值：MATCH / NO_MATCH / SKIPPED。"""
    if not hash_value:
        return "SKIPPED", "哈希为空，无法校验"
    try:
        import bcrypt  # noqa: WPS433 —— 延迟导入，没装也能跑其余检查
    except ImportError:
        return "SKIPPED", "本机未安装 bcrypt（pip install bcrypt 后可校验）"
    try:
        matched = bcrypt.checkpw(DEMO_PASSWORD.encode("utf-8"), hash_value.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        return "SKIPPED", "bcrypt 无法校验该哈希：%s" % exc
    return ("MATCH" if matched else "NO_MATCH"), ""


def main(argv):
    path = argv[1] if len(argv) > 1 else DEFAULT_DB
    path = os.path.abspath(path)

    print("== admin 口令只读核查（WP-08） ==")
    if not os.path.isfile(path):
        print("[ERROR] 文件不存在：%s" % path)
        print("        线上库需要先导出副本，例如：")
        print("        sqlite3 /path/to/health.db \".backup '/tmp/health-copy.db'\"")
        return 1

    print("库文件：%s" % path)
    print("SHA256：%s" % sha256_of(path))
    print("大小：%d 字节" % os.path.getsize(path))

    try:
        conn = open_readonly(path)
    except sqlite3.Error as exc:
        print("[ERROR] 无法以只读方式打开：%s" % exc)
        return 1

    risk = False
    try:
        cur = conn.cursor()

        # ---- 1. admin 账号 ----
        try:
            cur.execute(
                "SELECT user_id, username, password, role, created_at "
                "FROM user WHERE role = 'admin' ORDER BY user_id"
            )
            admins = cur.fetchall()
        except sqlite3.Error as exc:
            print("[ERROR] 读取 user 表失败：%s" % exc)
            return 1

        if not admins:
            print("\n[WARN] 没有 role=admin 的账号")
            cur.execute("SELECT user_id, username, role FROM user ORDER BY user_id LIMIT 10")
            for row in cur.fetchall():
                print("        user_id=%s username=%s role=%s" % row)
            risk = True
        else:
            print("\n-- admin 账号 --")
            for user_id, username, pwd, role, created_at in admins:
                print("user_id=%s username=%s role=%s created_at=%s" % (user_id, username, role, created_at))
                print("  口令哈希：%s" % describe_hash(pwd))
                status, note = check_demo_password(pwd)
                if status == "MATCH":
                    print("  [RISK] 口令仍是演示口令 %s —— 应立即在后台改密" % DEMO_PASSWORD)
                    risk = True
                elif status == "NO_MATCH":
                    print("  [OK]   口令已不是演示口令")
                else:
                    print("  [SKIP] %s" % note)

        # ---- 2. 口令审计表 ----
        print("\n-- 口令审计（password_audit_log） --")
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='password_audit_log'"
        )
        if cur.fetchone() is None:
            print("[MISSING] 表不存在：该库还没有执行 WP-08 迁移")
            print("          迁移文件：backend-health/db/migration/2026-11-13-wp08-password-audit-log.sql")
            print("          影响：上线前发生的改密无法回溯，只能靠下面的静态检查")
        else:
            cur.execute("SELECT COUNT(*) FROM password_audit_log")
            total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM password_audit_log WHERE success = 0")
            failed = cur.fetchone()[0]
            print("总记录：%d，失败：%d" % (total, failed))

            if total == 0:
                print("[INFO] 表为空：迁移执行后还没有发生过改密（或应用未重启）")
            cur.execute(
                "SELECT actor_username, target_username, reason_code, client_ip, created_at "
                "FROM password_audit_log WHERE success = 0 "
                "ORDER BY created_at DESC LIMIT 10"
            )
            failures = cur.fetchall()
            if failures:
                risk = True
                print("最近失败记录：")
                for actor, target, reason, ip, ts in failures:
                    print("  %s  actor=%s target=%s reason=%s ip=%s"
                          % (ts, actor or "-", target or "-", reason or "-", ip or "-"))
    finally:
        conn.close()

    print("\n结论：%s" % ("发现风险，见上方 [RISK]/[WARN]/失败记录" if risk else "未发现风险"))
    print("提醒：本脚本只检查这份副本，无法证明线上历史改密；历史只能查 password_audit_log。")
    return 2 if risk else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
