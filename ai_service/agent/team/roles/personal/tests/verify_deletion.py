# -*- coding: utf-8 -*-
"""删除性验证：在临时副本里删掉整组 Agent 目录，原有个人数据读写链路必须照常工作。

做法
----
1. 把 ``ai_service`` 源码树复制到临时目录（**不动工作区**，避免与并行开发/运行
   进程互相干扰；删的是副本里的目录）；
2. 生成一份探针脚本到临时目录（探针**只 import 现有业务模块**，不 import 本组
   任何文件）；
3. 在副本完整时跑一次，记录输出指纹；
4. 删掉副本里的 ``agent/team/roles/personal``，再跑一次；
5. 两次输出必须逐字节一致，否则说明原有链路被本组改动影响了。

探针覆盖：``build_personal_data_context`` / ``render_answer``（读）、
``detect_write_intent``（写回提议）、``_idempotency_key``（写回闸门）、
``build_weekly_stats``（周报）。

用法：``python agent/team/roles/personal/tests/verify_deletion.py``
成功打印 ``DELETION_OK`` 并以 0 退出；进程边界被替身接管时不假装验证过，
打印 ``DELETION_ABORT`` 并以 2 退出。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AI_SERVICE = Path(__file__).resolve().parents[5]
PERSONAL_DIR = Path(__file__).resolve().parents[1]

# 复制源码树时跳过的东西：数据库/日志/缓存/历史结果与测试自身。
# 探针只 import 业务模块，这些目录与它无关；跳过还能避免把 .env 之外的数据搬进临时目录。
_SKIP_DIRS = {
    "__pycache__", ".pytest_cache", ".git", "data", "logs", "test_results",
    "tests", "generations", ".workbuddy", ".audit-gate-tmp", ".kb-shadow-test",
    ".shadow-final-tests", "%TEMP%",
}
_SKIP_SUFFIXES = {".pyc", ".pyo", ".xml", ".log"}

PROBE = r'''
# -*- coding: utf-8 -*-
"""只依赖现有业务模块的探针；不含任何个人组 import。"""
import json
import sys
import tempfile

sys.path.insert(0, %(ai_service)r)

from config.settings import settings
from memory import store as store_mod

_tmp = tempfile.mkdtemp()
settings.LONG_TERM_MEMORY_DB_PATH = _tmp + "/memories.db"
store_mod.memory_store = store_mod.MemoryStore(db_path=_tmp + "/memories.db")

import agent.data_tools as data_tools

DATA = {
    "user_profile": {"gender": "male", "age": 30, "crowd_type": "普通成人",
                     "height_cm": 175, "weight_kg": 70},
    "diet_recent": {"user_id": 7, "until": "2026-11-15", "meals": [
        {"eat_date": "2026-11-15", "meal_type": "午餐", "total_calorie": 174,
         "items": [{"food_name": "米饭", "eat_weight": 150, "calorie": 174}]}]},
    "diet_compare": {"current": {}, "previous": {}},
    "exercise_recent": {"user_id": 7, "records": []},
    "body_trend": {"user_id": 7, "points": []},
    "adherence_stats": {"user_id": 7, "diet_days": 1},
    "foods": {"foods": [{"food_id": 1, "food_name": "米饭", "calorie": 116}]},
}
data_tools._connector_call = lambda name, **kwargs: DATA.get(name)
data_tools._connector_call_tool = lambda name, **kwargs: DATA.get(name)

from agent.data_tools import build_personal_data_context, render_answer
from agent.write_intent import detect_write_intent
from agent.weekly_stats import build_weekly_stats
from routers.connector_write import _idempotency_key

ctx = build_personal_data_context(7, "今天吃了什么")
proposal = detect_write_intent("帮我记一下午餐吃了100克米饭")
stats = build_weekly_stats(7, days=7)

payload = {
    "personal_text": (ctx or {}).get("text"),
    "pure_lookup": (ctx or {}).get("pure_lookup"),
    "failed": (ctx or {}).get("failed"),
    "answer": render_answer(ctx) if ctx else None,
    "intent": None if not proposal else {
        "connector": proposal.get("connector"),
        "summary": proposal.get("summary"),
        "eat_date": (proposal.get("params") or {}).get("eat_date"),
        "items": [(i.get("food_name"), i.get("eat_weight")) for i in proposal.get("items") or []],
    },
    "idempotency_key": _idempotency_key(
        7, "diet_add", {"eat_date": "2026-11-15", "meal_type": "午餐"}),
    "weekly": {
        "period": stats.get("period"),
        "data_quality": stats.get("data_quality"),
        "statement": (stats.get("week_coverage") or {}).get("statement"),
    },
}
print(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))
'''


def _assert_real_process_boundary() -> None:
    """进程边界必须是 stdlib 的 Popen；被替身接管时 run() 会给假结果。"""
    if getattr(subprocess.Popen, "__module__", "") != "subprocess":
        print("DELETION_ABORT：subprocess.Popen 已被替换为 "
              f"{subprocess.Popen!r}（module={getattr(subprocess.Popen, '__module__', '?')}），"
              "删除性验证没有真正执行子进程，不能据此判断业务链路。", file=sys.stderr)
        raise SystemExit(2)


def _copy_source_tree(dst: Path) -> None:
    """把 ai_service 源码树复制到临时目录（跳过数据/日志/缓存）。"""
    def _ignore(_dir, names):
        skipped = []
        for name in names:
            path = Path(_dir) / name
            if path.is_dir() and name in _SKIP_DIRS:
                skipped.append(name)
            elif path.is_file() and path.suffix in _SKIP_SUFFIXES:
                skipped.append(name)
        return skipped

    shutil.copytree(AI_SERVICE, dst, ignore=_ignore, dirs_exist_ok=True)


def _run_probe(probe_path: Path, service_root: Path, env: dict) -> str:
    proc = subprocess.run([sys.executable, str(probe_path)],
                          cwd=str(service_root),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=180, shell=False, env=env)
    if not isinstance(proc.stdout, str) or not isinstance(proc.stderr, str):
        raise SystemExit(f"探针输出没有被管道捕获（stdout={proc.stdout!r} "
                         f"stderr={proc.stderr!r}），子进程没有真正执行")
    if proc.returncode != 0:
        raise SystemExit(f"探针失败（returncode={proc.returncode}）：\n{proc.stderr}")
    lines = proc.stdout.strip().splitlines()
    if not lines:
        raise SystemExit(f"探针成功退出但没有任何输出：\n{proc.stderr}")
    return lines[-1]


def main() -> int:
    _assert_real_process_boundary()

    tmp = Path(tempfile.mkdtemp(prefix="personal_deletion_"))
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        service_copy = tmp / "ai_service"
        _copy_source_tree(service_copy)
        probe_path = tmp / "probe.py"
        probe_path.write_text(PROBE % {"ai_service": str(service_copy)}, encoding="utf-8")

        before = _run_probe(probe_path, service_copy, env)
        before_hash = hashlib.sha256(before.encode("utf-8")).hexdigest()

        # 只删副本里的个人组目录，工作区保持原样
        shutil.rmtree(service_copy / "agent" / "team" / "roles" / "personal")
        after = _run_probe(probe_path, service_copy, env)
        after_hash = hashlib.sha256(after.encode("utf-8")).hexdigest()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if before_hash != after_hash:
        print("DELETION_FAIL：删掉副本里的个人组目录后原有链路输出变化")
        print("before:", before)
        print("after :", after)
        return 1

    print("DELETION_OK")
    print("probe_sha256:", before_hash)
    print("probe_output:", before[:400])
    return 0


if __name__ == "__main__":
    sys.exit(main())
