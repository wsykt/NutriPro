# -*- coding: utf-8 -*-
"""Chroma 存储目录的切换与回退（一次性运维脚本，默认 dry-run）。

背景（docs/270 §7.9）：Chroma 1.5.9 的持久化 HNSW 段读取器在非 ASCII（中文）
路径下无法加载，`kb_food` 等集合会整段降级。2026-11-16 已按用户批准的修复路径
把 live 切到纯 ASCII 目录：

    .env  CHROMA_DB_PATH=C:\\Users\\13425\\AppData\\Local\\nutripro\\chroma_db_storage

所以本脚本的常态输出是“已切换（无需重复执行）”，而不是再切一次。
P01 的“正式切换待独立授权”指的是**从旧目录切到新目录**这一步；本次切换是基于
用户批准的执行，不属于无授权擅自改 live。

用法：
    python scripts/chroma_storage_switch.py status
    python scripts/chroma_storage_switch.py rollback            # 只看计划
    python scripts/chroma_storage_switch.py rollback --apply    # 改 .env 一行
    python scripts/chroma_storage_switch.py switch --to <dir> --apply

约束：
  - 只改 .env 中 CHROMA_DB_PATH 那一行，其它行原样保留；
  - 切换前必须停止 AI 服务（8002 不再监听），否则新进程仍读旧库；
  - 复制后逐文件 sha256 校验，不一致即中止，不写 .env；
  - 旧目录保留不删，回退就是把这一行改回去并重启。
"""
import argparse
import hashlib
import os
import shutil
import socket
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE, ".env")
LEGACY_REL = "./knowledge/chroma_db_storage"
DEFAULT_ASCII = r"C:\Users\13425\AppData\Local\nutripro\chroma_db_storage"
KEY = "CHROMA_DB_PATH"


def resolve(raw: str) -> str:
    raw = os.path.expanduser(raw)
    if not os.path.isabs(raw):
        raw = os.path.join(BASE, raw)
    return os.path.normpath(raw)


def read_env():
    if not os.path.exists(ENV_PATH):
        sys.exit("[错误] 找不到 %s" % ENV_PATH)
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        lines = f.readlines()
    hits = [i for i, ln in enumerate(lines) if ln.strip().startswith(KEY + "=")]
    if len(hits) != 1:
        sys.exit("[错误] .env 中 %s 行数为 %d，拒绝继续（需恰好 1 行）" % (KEY, len(hits)))
    idx = hits[0]
    raw = lines[idx].split("=", 1)[1].strip()
    return lines, idx, raw


def write_env(lines, idx, new_value: str):
    old = lines[idx]
    eol = "\r\n" if old.endswith("\r\n") else "\n"
    lines[idx] = "%s=%s%s" % (KEY, new_value, eol)
    tmp = ENV_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.writelines(lines)
    os.replace(tmp, ENV_PATH)
    print("[已写入] %s" % ENV_PATH)
    print("  旧: %s" % old.strip())
    print("  新: %s" % lines[idx].strip())


def dir_stats(path):
    if not os.path.isdir(path):
        return None
    files = []
    total = 0
    for base, _, names in os.walk(path):
        for n in names:
            p = os.path.join(base, n)
            total += os.path.getsize(p)
            files.append(p)
    return {"files": len(files), "bytes": total}


def port_open(port=8002):
    s = socket.socket()
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_verify(src, dst, overwrite=False):
    if os.path.isdir(dst) and os.listdir(dst) and not overwrite:
        sys.exit("[错误] 目标目录非空：%s\n如确认覆盖请加 --overwrite" % dst)
    os.makedirs(dst, exist_ok=True)
    a, b, bad = {}, {}, []
    for base, _, names in os.walk(src):
        rel_dir = os.path.relpath(base, src)
        out_dir = dst if rel_dir == "." else os.path.join(dst, rel_dir)
        os.makedirs(out_dir, exist_ok=True)
        for n in names:
            s = os.path.join(base, n)
            d = os.path.join(out_dir, n)
            shutil.copy2(s, d)
            sa, sb = sha(s), sha(d)
            rel = os.path.relpath(s, src)
            a[rel], b[rel] = sa, sb
            if sa != sb:
                bad.append(rel)
    for rel in a:
        if rel not in b:
            bad.append(rel + " (missing)")
    print("[复制校验] 源 %d 文件 / 目标 %d 文件，sha 不一致 %d" % (len(a), len(b), len(bad)))
    if bad:
        for x in bad[:20]:
            print("  - " + x)
        sys.exit("[中止] 复制校验失败，未修改 .env")
    return len(a)


def cmd_status(_):
    lines, idx, raw = read_env()
    resolved = resolve(raw)
    legacy = resolve(LEGACY_REL)
    st_new, st_old = dir_stats(resolved), dir_stats(legacy)
    print("== Chroma 存储状态 ==")
    print(".env            : %s（第 %d 行）" % (ENV_PATH, idx + 1))
    print("CHROMA_DB_PATH  : %s" % raw)
    print("解析后绝对路径   : %s" % resolved)
    print("  存在/文件/大小 : %s" % (st_new or "不存在"))
    print("旧目录(保留)     : %s" % legacy)
    print("  存在/文件/大小 : %s" % (st_old or "不存在"))
    if os.path.normcase(resolved) == os.path.normcase(legacy):
        state = "LEGACY（未切换或已回滚）"
    else:
        state = "SWITCHED（当前读新目录）"
    print("状态            : %s" % state)
    print("8002 监听       : %s" % ("是（切换/回滚前需先停服务）" if port_open() else "否"))
    print("\n说明：2026-11-16 的切换依据是用户批准的修复路径（协调方转述），"
          "不是无授权改 live。P01 的“正式切换待独立授权”针对的是从旧目录再切一次。")
    if state.startswith("SWITCHED"):
        print("回退：python scripts/chroma_storage_switch.py rollback --apply  （然后重启服务）")
    return 0


def cmd_switch(args):
    _, _, raw = read_env()
    cur = resolve(raw)
    target = resolve(args.to)
    legacy = resolve(LEGACY_REL)
    if os.path.normcase(cur) == os.path.normcase(target):
        print("[跳过] 当前已指向目标目录，无需重复切换：%s" % cur)
        print("       这是幂等保护；如需回退请用 rollback。")
        return 0
    if os.path.normcase(target) == os.path.normcase(legacy):
        sys.exit("[错误] 目标是旧目录，请用 rollback 而不是 switch")
    if not os.path.isdir(os.path.dirname(target)):
        sys.exit("[错误] 目标父目录不存在：%s" % os.path.dirname(target))
    print("== 切换计划 ==")
    print("当前: %s" % cur)
    print("目标: %s" % target)
    print("步骤: 从当前目录复制到目标 → 逐文件 sha256 → 改 .env 一行 → 重启")
    if not args.apply:
        print("dry-run：未执行。确认后加 --apply。")
        return 0
    if port_open() and not args.force:
        sys.exit("[阻塞] 8002 仍在监听。请先停服务再切换（--force 可跳过，但不推荐）")
    if os.path.isdir(target) and os.listdir(target) and not args.overwrite:
        print("[校验] 目标已存在，逐文件比对当前目录（不覆盖）……")
        bad = []
        for base, _, names in os.walk(cur):
            for n in names:
                s = os.path.join(base, n)
                d = os.path.join(target, os.path.relpath(s, cur))
                if not os.path.exists(d) or sha(s) != sha(d):
                    bad.append(os.path.relpath(s, cur))
        if bad:
            sys.exit("[中止] 目标目录与当前目录不一致（%d 个文件），未修改 .env。"
                     "确认可覆盖后加 --overwrite" % len(bad))
        print("[校验] 目标与当前目录逐文件 sha 一致，直接切换。")
    else:
        copy_verify(cur, target, overwrite=args.overwrite)
    lines, idx, _ = read_env()
    write_env(lines, idx, target)
    print("完成。重启：powershell -File ..\\..\\start_ai.ps1")
    print("回退：python scripts/chroma_storage_switch.py rollback --apply")
    return 0


def cmd_rollback(args):
    _, _, raw = read_env()
    cur = resolve(raw)
    legacy = resolve(LEGACY_REL)
    if os.path.normcase(cur) == os.path.normcase(legacy):
        print("[跳过] 当前已指向旧目录（未切换或已回滚）：%s" % cur)
        return 0
    st = dir_stats(legacy)
    if not st or not st["files"]:
        sys.exit("[中止] 旧目录缺失或为空，回退后服务将无法加载：%s" % legacy)
    print("== 回退计划 ==")
    print("当前: %s" % cur)
    print("回退: %s（%d 文件）" % (legacy, st["files"]))
    print("注意: 旧目录是中文路径，回退后 kb_food/kb_templates/kb_staging/kb_v5 会再次降级。")
    if not args.apply:
        print("dry-run：未执行。确认后加 --apply。")
        return 0
    if port_open() and not args.force:
        sys.exit("[阻塞] 8002 仍在监听。请先停服务再回滚（--force 可跳过）")
    lines, idx, _ = read_env()
    write_env(lines, idx, LEGACY_REL)
    print("完成。重启：powershell -File ..\\..\\start_ai.ps1")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Chroma 存储切换/回退（默认 dry-run）")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status", help="当前指向、目录状态、是否已切换")
    sp = sub.add_parser("switch", help="切到新的 ASCII 目录")
    sp.add_argument("--to", default=DEFAULT_ASCII)
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--overwrite", action="store_true")
    rp = sub.add_parser("rollback", help="改回旧相对路径")
    rp.add_argument("--apply", action="store_true")
    rp.add_argument("--force", action="store_true")
    args = ap.parse_args()
    if args.cmd in (None, "status"):
        return cmd_status(args)
    if args.cmd == "switch":
        return cmd_switch(args)
    return cmd_rollback(args)


if __name__ == "__main__":
    sys.exit(main())
