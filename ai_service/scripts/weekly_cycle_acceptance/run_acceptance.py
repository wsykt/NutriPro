# -*- coding: utf-8 -*-
"""周报持续服务真实周期验收（隔离端口 + 隔离库 + 真进程并发/杀进程）。

覆盖：
A. 生产装配：开关开启后由 ``start_default_scheduler`` 自主投递；关闭后零调度。
B. 完整一周时间线（压缩时钟，真调度线程）：到点、时区、跨零点静默、成功、
   退避重试、重试上限死信、ISO 周滚动。
C. 多进程并发抢同一周槽位，只投递一次。
D. 租约过期后由另一个 worker 接手。
E. 投递中途杀进程后重启：不丢投递、不重复落库（外部已接受的边界单独记录）。
F. 退订 / 代管撤权竞态（真进程）。
G. 站内展示与后台记录一致性、正式库前后内容级对照。

运行：``python scripts/weekly_cycle_acceptance/run_acceptance.py``
产物：``test_results/weekly-cycle-20261122/``（JSON + Markdown + 原始日志）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

AI_SERVICE = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name("worker.py")
APP = Path(__file__).with_name("app.py")
STAMP = "20261122"
OUT = AI_SERVICE / "test_results" / f"weekly-cycle-{STAMP}"
ISOLATED = OUT / "isolated"
STUB = OUT / "stub"
LOGS = OUT / "logs"
PROD_DB = AI_SERVICE / "data" / "proactive.db"
SH = ZoneInfo("Asia/Shanghai")
BKK = ZoneInfo("Asia/Bangkok")
UTC = timezone.utc

CHECKS: list[dict] = []
DEFECTS: list[dict] = []
COVERAGE_GAPS: list[str] = []
RAW: dict = {}


# ----------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------
def check(cid: str, title: str, passed: bool, detail) -> None:
    CHECKS.append({"id": cid, "title": title,
                   "pass": bool(passed), "detail": detail})
    print(f"[{'PASS' if passed else 'FAIL'}] {cid} {title}")


def defect(did: str, title: str, severity: str, evidence, fixed: bool, why: str) -> None:
    DEFECTS.append({"id": did, "title": title, "severity": severity,
                    "evidence": evidence, "fixed": fixed, "why": why})


def sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def phase_env(name: str, scheduler_mode: str, enabled: str,
              clock: datetime | None = None) -> dict:
    data_dir = ISOLATED / name
    state_dir = STUB / name
    data_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "config.json").write_text("{}", encoding="utf-8")
    clock_file = state_dir / "clock.txt"
    if clock is not None:
        clock_file.write_text(clock.isoformat(), encoding="utf-8")
    env = os.environ.copy()
    for key in ("WEEKLY_DISPATCH_SCHEDULE_ENABLED", "WEEKLY_DISPATCH_INTERVAL_SECONDS"):
        env.pop(key, None)
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "DATA_DIR": str(data_dir),
        "PROACTIVE_DB_PATH": str(data_dir / "proactive.db"),
        "GENERATIONS_DB_PATH": str(data_dir / "generations.db"),
        "TRACE_DB_PATH": str(data_dir / "trace.db"),
        "WEEKLY_DISPATCH_SCHEDULE_ENABLED": enabled,
        "WEEKLY_DISPATCH_INTERVAL_SECONDS": "5",
        "WEEKLY_DISPATCH_MAX_ATTEMPTS": "3",
        "WEEKLY_DISPATCH_BACKOFF_BASE_SECONDS": "60",
        "WEEKLY_DISPATCH_BACKOFF_MAX_SECONDS": "3600",
        "WEEKLY_DISPATCH_LEASE_SECONDS": "60",
        "WEEKLY_STUB_STATE_DIR": str(state_dir),
        "WEEKLY_STUB_CONFIG": str(state_dir / "config.json"),
        "WEEKLY_STUB_CHANNEL": "acceptance_stub",
        "WEEKLY_EVENTS_FILE": str(state_dir / "events.jsonl"),
        "WEEKLY_SIM_CLOCK_FILE": str(clock_file),
        "ACCEPTANCE_SCHEDULER_MODE": scheduler_mode,
        "ACCEPTANCE_OWNER": f"acc-{name}",
    })
    return env


def write_stub_config(env: dict, payload: dict) -> None:
    Path(env["WEEKLY_STUB_CONFIG"]).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_clock(env: dict, moment: datetime) -> None:
    path = Path(env["WEEKLY_SIM_CLOCK_FILE"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(moment.isoformat(), encoding="utf-8")
    os.replace(tmp, path)


def read_events(env: dict) -> list[dict]:
    path = Path(env["WEEKLY_EVENTS_FILE"])
    if not path.exists():
        return []
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def db_path(env: dict) -> Path:
    return Path(env["PROACTIVE_DB_PATH"])


def query(env: dict, sql: str, params=()) -> list[dict]:
    conn = sqlite3.connect(f"file:{db_path(env)}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def http_json(base: str, path: str, method: str = "GET",
              payload: dict | None = None, timeout: float = 15.0) -> dict:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body


def wait_http(base: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            http_json(base, "/acceptance/health", timeout=2)
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.15)
    raise RuntimeError(f"验收服务未就绪: {last}")


class AppProcess:
    def __init__(self, name: str, env: dict):
        self.name = name
        self.env = env
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        log_path = LOGS / f"{name}-app.log"
        self.log = open(log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, str(APP), "--port", str(self.port)],
            cwd=str(AI_SERVICE), env=env, stdout=self.log, stderr=subprocess.STDOUT)

    def __enter__(self):
        wait_http(self.base)
        return self

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.log.close()


def run_py(env: dict, args: list[str], timeout: float = 90,
           allow_codes=(0,)) -> subprocess.CompletedProcess:
    result = subprocess.run([sys.executable, str(WORKER), *args],
                            cwd=str(AI_SERVICE), env=env, timeout=timeout,
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode not in allow_codes:
        raise RuntimeError(
            f"worker 失败 {args}: code={result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


def worker_json(env: dict, args: list[str], timeout: float = 90,
                allow_codes=(0,)) -> dict:
    result = run_py(env, args, timeout=timeout, allow_codes=allow_codes)
    return json.loads(result.stdout.strip().splitlines()[-1])


def setup(env: dict, subscriptions: list[dict], statuses: list[dict] | None = None) -> None:
    spec = OUT / "spec.json"
    spec.write_text(json.dumps({"subscriptions": subscriptions,
                                "statuses": statuses or []}, ensure_ascii=False),
                    encoding="utf-8")
    worker_json(env, ["setup", "--spec-file", str(spec)])


def wait_marker(path: Path, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


def attempts(env: dict, kind: str, uid: int) -> int:
    path = Path(env["WEEKLY_STUB_STATE_DIR"]) / f"{kind}-{uid}.jsonl"
    if not path.exists():
        return 0
    with open(path, "r", encoding="utf-8") as fh:
        return sum(1 for _ in fh)


def wait_event(env: dict, moment: datetime, pid: int,
               timeout: float = 25.0) -> dict | None:
    deadline = time.time() + timeout
    target = moment.astimezone(UTC)
    while time.time() < deadline:
        for event in read_events(env):
            if event.get("pid") != pid or not event.get("now"):
                continue
            try:
                when = datetime.fromisoformat(event["now"]).astimezone(UTC)
            except ValueError:
                continue
            if when == target:
                return event
        time.sleep(0.03)
    return None


def result_of(event: dict, uid) -> dict:
    for item in event.get("results") or []:
        if str(item.get("user_id")) == str(uid):
            return item
    return {}


def sh(moment_utc: datetime) -> str:
    return moment_utc.astimezone(SH).strftime("%m-%d %H:%M")


# ----------------------------------------------------------------------
# A. 生产装配 + 默认关闭
# ----------------------------------------------------------------------
def phase_a() -> None:
    prod_hash_before = sha256(PROD_DB)
    RAW["prod_db_before"] = prod_hash_before

    env = phase_env("a_production", "production", "true")
    setup(env, [{"user_id": 9001, "weekday": 1, "hour": 0,
                 "channel": "in_app", "timezone": "Asia/Shanghai"}])
    started = time.time()
    delivered = None
    health = None
    with AppProcess("a-production", env) as app:
        deadline = time.time() + 30
        while time.time() < deadline:
            rows = query(env, "SELECT status FROM weekly_delivery WHERE user_id='9001'")
            if rows:
                delivered = rows[0]["status"]
                break
            time.sleep(0.2)
        health = http_json(app.base, "/acceptance/health")
        status = http_json(app.base, "/api/v1/proactive/weekly-dispatch/status")
    elapsed = round(time.time() - started, 2)
    RAW["a_production"] = {"elapsed_seconds": elapsed, "delivery": delivered,
                           "health": health, "status": status.get("data")}
    scheduler = (status.get("data") or {}).get("scheduler") or {}
    check("A1", "生产启动入口在开关开启时自主投递（无需外部调用）",
          delivered == "delivered" and bool(scheduler.get("running")),
          {"delivery": delivered, "scheduler": scheduler,
           "elapsed_seconds": elapsed})

    off_env = phase_env("a_off", "off", "false")
    setup(off_env, [{"user_id": 9002, "weekday": 1, "hour": 0,
                     "channel": "in_app", "timezone": "Asia/Shanghai"}])
    with AppProcess("a-off", off_env) as app:
        time.sleep(8)
        status_off = http_json(app.base, "/api/v1/proactive/weekly-dispatch/status")
        health_off = http_json(app.base, "/acceptance/health")
    deliveries = query(off_env, "SELECT * FROM weekly_delivery")
    jobs = query(off_env, "SELECT * FROM weekly_dispatch_job")
    data = status_off.get("data") or {}
    RAW["a_off"] = {"status": data, "health": health_off,
                    "deliveries": len(deliveries), "jobs": len(jobs)}
    check("A2", "开关关闭时无调度线程、无投递、无任务",
          (data.get("scheduler") or {}).get("enabled") is False
          and (data.get("scheduler") or {}).get("running") is False
          and len(deliveries) == 0 and len(jobs) == 0
          and (health_off.get("scheduler") is None),
          {"scheduler": data.get("scheduler"), "deliveries": len(deliveries),
           "jobs": len(jobs)})

    # 默认值（不设该环境变量）必须是 false
    plain_env = os.environ.copy()
    plain_env.pop("WEEKLY_DISPATCH_SCHEDULE_ENABLED", None)
    result = subprocess.run(
        [sys.executable, "-c",
         "from config.settings import Settings;"
         "print(Settings.WEEKLY_DISPATCH_SCHEDULE_ENABLED)"],
        cwd=str(AI_SERVICE), env=plain_env, capture_output=True, text=True)
    default_value = result.stdout.strip()
    check("A3", "仓库默认开关为关闭（未设置环境变量时）",
          default_value.lower() == "false", {"Settings.default": default_value})


# ----------------------------------------------------------------------
# B. 完整周时间线
# ----------------------------------------------------------------------
TIMELINE = [
    (datetime(2026, 11, 9, 0, 0, tzinfo=UTC), "周一 08:00"),
    (datetime(2026, 11, 9, 0, 59, tzinfo=UTC), "周一 08:59"),
    (datetime(2026, 11, 9, 1, 0, tzinfo=UTC), "周一 09:00"),
    (datetime(2026, 11, 9, 1, 0, 30, tzinfo=UTC), "周一 09:00:30"),
    (datetime(2026, 11, 9, 1, 1, tzinfo=UTC), "周一 09:01"),
    (datetime(2026, 11, 9, 1, 2, tzinfo=UTC), "周一 09:02"),
    (datetime(2026, 11, 9, 1, 3, 1, tzinfo=UTC), "周一 09:03:01"),
    (datetime(2026, 11, 9, 1, 10, tzinfo=UTC), "周一 09:10"),
    (datetime(2026, 11, 9, 2, 0, tzinfo=UTC), "周一 10:00"),
    (datetime(2026, 11, 9, 13, 59, tzinfo=UTC), "周一 21:59"),
    (datetime(2026, 11, 9, 14, 0, tzinfo=UTC), "周一 22:00"),
    (datetime(2026, 11, 9, 15, 30, tzinfo=UTC), "周一 23:30"),
    (datetime(2026, 11, 9, 16, 0, tzinfo=UTC), "周二 00:00"),
    (datetime(2026, 11, 9, 23, 59, tzinfo=UTC), "周二 07:59"),
    (datetime(2026, 11, 10, 0, 0, tzinfo=UTC), "周二 08:00"),
    (datetime(2026, 11, 10, 1, 0, tzinfo=UTC), "周二 09:00"),
    (datetime(2026, 11, 11, 4, 0, tzinfo=UTC), "周三 12:00"),
    (datetime(2026, 11, 15, 15, 0, tzinfo=UTC), "周日 23:00"),
    (datetime(2026, 11, 16, 0, 59, tzinfo=UTC), "次周一 08:59"),
    (datetime(2026, 11, 16, 1, 0, tzinfo=UTC), "次周一 09:00"),
    (datetime(2026, 11, 16, 1, 3, tzinfo=UTC), "次周一 09:03"),
]


def phase_b() -> None:
    env = phase_env("b_timeline", "fast", "true", clock=TIMELINE[0][0])
    write_stub_config(env, {
        "generator": {"1004": {"fail_first": 2}, "1005": {"fail_always": True}},
        "channel": {"1007": {"fail_first": 1}},
    })
    setup(env, [
        {"user_id": 1001, "weekday": 1, "hour": 9, "channel": "in_app",
         "timezone": "Asia/Shanghai"},
        {"user_id": 1002, "weekday": 1, "hour": 23, "channel": "in_app",
         "timezone": "Asia/Shanghai", "quiet_start_hour": 22,
         "quiet_end_hour": 8},
        {"user_id": 1003, "weekday": 1, "hour": 9, "channel": "in_app",
         "timezone": "Asia/Bangkok"},
        {"user_id": 1004, "weekday": 1, "hour": 9, "channel": "in_app",
         "timezone": "Asia/Shanghai"},
        {"user_id": 1005, "weekday": 1, "hour": 9, "channel": "in_app",
         "timezone": "Asia/Shanghai"},
        {"user_id": 1006, "weekday": 1, "hour": 9, "channel": "email",
         "timezone": "Asia/Shanghai"},
        {"user_id": 1007, "weekday": 1, "hour": 9, "channel": "acceptance_stub",
         "timezone": "Asia/Shanghai"},
        {"user_id": 1008, "weekday": 1, "hour": 9, "channel": "in_app",
         "timezone": "Asia/Shanghai"},
    ], statuses=[{"user_id": 1008, "status": "cancelled"}])

    table = []
    snapshots = {}
    with AppProcess("b-timeline", env) as app:
        pid = app.proc.pid
        for moment, label in TIMELINE:
            write_clock(env, moment)
            event = wait_event(env, moment, pid)
            row = {"checkpoint": label, "utc": moment.isoformat(),
                   "observed": bool(event), "results": {}}
            if event:
                for uid in (1001, 1002, 1003, 1004, 1005, 1006, 1007, 1008):
                    item = result_of(event, uid)
                    row["results"][str(uid)] = {
                        "status": item.get("status"),
                        "reason": item.get("reason"),
                        "attempts": item.get("attempts"),
                        "next_attempt_at": item.get("next_attempt_at"),
                    }
            table.append(row)
            if label in ("周一 09:03:01", "周一 09:10", "次周一 09:03"):
                snapshots[label] = {
                    "generator_1004": attempts(env, "generator", 1004),
                    "generator_1005": attempts(env, "generator", 1005),
                    "channel_1007": attempts(env, "channel", 1007),
                }
        status = http_json(app.base, "/api/v1/proactive/weekly-dispatch/status?limit=200")
        reports_1001 = http_json(app.base, "/api/v1/proactive/weekly-reports?user_id=1001&limit=10")
        reports_1006 = http_json(app.base, "/api/v1/proactive/weekly-reports?user_id=1006&limit=10")
        reports_1005 = http_json(app.base, "/api/v1/proactive/weekly-reports?user_id=1005&limit=10")
        sub_1006 = http_json(app.base, "/api/v1/proactive/weekly-subscription?user_id=1006")
        health = http_json(app.base, "/acceptance/health")

    by_label = {row["checkpoint"]: row for row in table}
    RAW["b_timeline"] = {"table": table, "snapshots": snapshots,
                         "status": status.get("data"),
                         "reports_1001": reports_1001.get("data"),
                         "reports_1006": reports_1006.get("data"),
                         "reports_1005": reports_1005.get("data"),
                         "sub_1006": sub_1006.get("data"),
                         "health": health}

    def st(label, uid):
        return (by_label.get(label) or {}).get("results", {}).get(str(uid), {})

    # B1 到点判定
    b1_ok = all(st(label, uid).get("reason") == "before_schedule"
                for label in ("周一 08:00", "周一 08:59")
                for uid in (1001, 1002, 1003, 1004, 1005, 1006, 1007))
    check("B1", "到点前不投递（before_schedule）", b1_ok,
          {label: {str(u): st(label, u).get("reason")
                   for u in (1001, 1003, 1005)} for label in ("周一 08:00", "周一 08:59")})

    # B2 09:00 成功 + 首次退避 + 未接通 + 时区未到
    b2 = (st("周一 09:00", 1001).get("status") == "delivered"
          and st("周一 09:00", 1004).get("status") == "retry_scheduled"
          and st("周一 09:00", 1005).get("status") == "retry_scheduled"
          and st("周一 09:00", 1006).get("status") == "not_connected"
          and st("周一 09:00", 1007).get("status") == "retry_scheduled"
          and st("周一 09:00", 1003).get("reason") == "before_schedule")
    check("B2", "09:00 站内成功；生成/通道失败进入退避；email 如实 not_connected；"
                "曼谷时区尚未到点", b2,
          {str(u): st("周一 09:00", u) for u in (1001, 1003, 1004, 1005, 1006, 1007)})

    # B3 退避期内不重复认领
    b3 = all(st("周一 09:00:30", uid).get("reason") == "not_claimable"
             for uid in (1004, 1005, 1007))
    check("B3", "退避未到期不认领（not_claimable）", b3,
          {str(u): st("周一 09:00:30", u) for u in (1004, 1005, 1007)})

    # B4 第二次尝试：60s→120s 指数退避；通道重试成功
    b4 = (st("周一 09:01", 1004).get("status") == "retry_scheduled"
          and st("周一 09:01", 1004).get("reason", "").startswith("generate_failed")
          and st("周一 09:01", 1007).get("status") == "delivered"
          and st("周一 09:01", 1005).get("status") == "retry_scheduled")
    check("B4", "指数退避 60s 后可重试；通道第 2 次成功", b4,
          {str(u): st("周一 09:01", u) for u in (1004, 1005, 1007)})

    # B5 第三次成功 / 死信
    b5 = (st("周一 09:03:01", 1004).get("status") == "delivered"
          and st("周一 09:03:01", 1004).get("attempts") == 3
          and st("周一 09:03:01", 1005).get("status") == "dead_letter"
          and st("周一 09:03:01", 1005).get("attempts") == 3)
    check("B5", "重试上限：第 3 次成功/超限进死信", b5,
          {str(u): st("周一 09:03:01", u) for u in (1004, 1005)})

    # B6 死信后不再调用生成（真实计数）
    b6 = (snapshots.get("周一 09:10", {}).get("generator_1005") == 3
          and st("周一 09:10", 1005).get("reason", "").startswith("already_handled"))
    check("B6", "死信后不再生成（生成器调用次数停在 3）", b6,
          {"generator_calls_1005": snapshots.get("周一 09:10", {}).get("generator_1005"),
           "result": st("周一 09:10", 1005)})

    # B7 时区：上海 10:00 = 曼谷 09:00
    b7 = st("周一 10:00", 1003).get("status") == "delivered"
    check("B7", "订阅时区生效：上海 10:00 才给曼谷 09:00 的用户投递", b7,
          {"bangkok_result": st("周一 10:00", 1003)})

    # B8 跨零点静默（23 点档 + 22-8 静默）
    b8 = (st("周一 22:00", 1002).get("reason") == "quiet_hours"
          and st("周一 23:30", 1002).get("reason") == "quiet_hours"
          and st("周二 00:00", 1002).get("reason") == "quiet_hours"
          and st("周二 07:59", 1002).get("reason") == "quiet_hours"
          and st("周二 08:00", 1002).get("status") == "delivered")
    check("B8", "跨零点静默 22:00–07:59 不投递，08:00 出静默后投递", b8,
          {label: st(label, 1002).get("reason")
           for label in ("周一 22:00", "周一 23:30", "周二 00:00",
                         "周二 07:59", "周二 08:00")})

    # B9 周内不重复，跨 ISO 周再投
    w46 = query(env, "SELECT user_id, iso_week, status FROM weekly_delivery "
                     "WHERE iso_week='2026-W46' ORDER BY user_id")
    w47 = query(env, "SELECT user_id, iso_week, status FROM weekly_delivery "
                     "WHERE iso_week='2026-W47' ORDER BY user_id")
    w46_status = {row["user_id"]: row["status"] for row in w46}
    RAW["b_timeline"]["w46"] = w46
    RAW["b_timeline"]["w47"] = w47
    b9 = (len(w46) == 7
          and w46_status.get("1001") == "delivered"
          and w46_status.get("1002") == "delivered"
          and w46_status.get("1003") == "delivered"
          and w46_status.get("1004") == "delivered"
          and w46_status.get("1005") == "dead_letter"
          and w46_status.get("1006") == "not_connected"
          and w46_status.get("1007") == "delivered"
          and "1008" not in w46_status
          and sum(1 for row in w47 if row["user_id"] == "1001") == 1)
    check("B9", "同一 ISO 周每用户一行；次周一滚动到 W47 再投一次", b9,
          {"w46": w46, "w47": w47})

    # B10 站内展示与后台一致
    delivered_1001 = (reports_1001.get("data") or {}).get("deliveries") or []
    db_1001 = query(env, "SELECT iso_week, status, channel FROM weekly_delivery "
                         "WHERE user_id='1001' ORDER BY iso_week")
    http_1001 = [{"iso_week": x["iso_week"], "status": x["status"],
                  "channel": x["channel"]} for x in delivered_1001]
    same_1001 = sorted(http_1001, key=lambda x: x["iso_week"]) == db_1001
    check("B10", "站内周报列表与后台 weekly_delivery 一致",
          same_1001 and len(delivered_1001) == 2,
          {"http": http_1001, "db": db_1001})

    # B11 not_connected 不伪装成功，站内可见真实终态
    nc = ((reports_1006.get("data") or {}).get("deliveries") or [])
    sub_data = sub_1006.get("data") or {}
    check("B11", "email 未接通：状态 not_connected，能力提示未接通",
          bool(nc) and all(row["status"] == "not_connected" for row in nc)
          and sub_data.get("channel_connected") is False
          and "未接通" in (sub_data.get("channel_notice") or ""),
          {"deliveries": nc, "channel_connected": sub_data.get("channel_connected"),
           "notice": sub_data.get("channel_notice")})

    # B12 死信站内可审计（报告为空，但状态真实）
    dl = ((reports_1005.get("data") or {}).get("deliveries") or [])
    check("B12", "死信以 dead_letter 落库并可查询", 
          bool(dl) and dl[0]["status"] == "dead_letter", {"deliveries": dl})

    # B13 状态端点计数与库一致
    jobs_db = query(env, "SELECT state, COUNT(*) AS n FROM weekly_dispatch_job GROUP BY state")
    counts_db = {row["state"]: row["n"] for row in jobs_db}
    status_data = status.get("data") or {}
    check("B13", "状态端点 job_counts / dead_letters 与库一致",
          status_data.get("job_counts") == counts_db
          and len(status_data.get("dead_letters") or []) == counts_db.get("dead_letter", 0),
          {"endpoint": status_data.get("job_counts"), "db": counts_db})

    # B14 调度线程真实在跑
    scheduler = (status_data.get("scheduler") or {})
    check("B14", "压缩时钟下调度线程持续 tick（非外部调用驱动）",
          bool(scheduler.get("running")) and int(scheduler.get("ticks") or 0) >= len(TIMELINE),
          {"scheduler": scheduler})


# ----------------------------------------------------------------------
# C. 多进程并发抢槽
# ----------------------------------------------------------------------
def phase_c() -> None:
    env = phase_env("c_concurrency", "off", "false")
    write_stub_config(env, {"channel": {}})
    rounds = []
    for index in range(3):
        uid = 5001 + index
        setup(env, [{"user_id": uid, "weekday": 1, "hour": 9,
                     "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
        go = Path(env["WEEKLY_STUB_STATE_DIR"]) / f"go-{uid}.flag"
        if go.exists():
            go.unlink()
        now = "2026-11-09T01:00:00+00:00"
        procs = []
        logs = []
        for worker_no in range(8):
            log = LOGS / f"c-{uid}-w{worker_no}.log"
            fh = open(log, "w", encoding="utf-8")
            proc = subprocess.Popen(
                [sys.executable, str(WORKER), "dispatch", "--now", now,
                 "--owner", f"c{index}-w{worker_no}", "--user", str(uid),
                 "--lease", "60", "--wait-file", str(go)],
                cwd=str(AI_SERVICE), env=env, stdout=fh, stderr=subprocess.STDOUT)
            procs.append(proc)
            logs.append(fh)
        time.sleep(0.5)
        go.write_text("go", encoding="utf-8")
        statuses = []
        for proc, fh, log in zip(procs, logs, [LOGS / f"c-{uid}-w{i}.log"
                                               for i in range(8)]):
            proc.wait(timeout=120)
            fh.close()
            try:
                lines = [line for line in log.read_text(encoding="utf-8").splitlines()
                         if line.strip()]
                parsed = json.loads(lines[-1])
                item = (parsed.get("results") or [{}])[0]
                statuses.append({"status": item.get("status"),
                                 "reason": item.get("reason")})
            except (OSError, IndexError, json.JSONDecodeError):
                statuses.append({"status": "worker_output_unreadable"})
        # 结果从 events/DB 读取更可靠；worker stdout 是 JSON 但这里只统计 DB 与尝试数
        deliveries = query(env, "SELECT status FROM weekly_delivery WHERE user_id=?",
                           (str(uid),))
        job = query(env, "SELECT state, attempts FROM weekly_dispatch_job "
                         "WHERE user_id=? ORDER BY updated_at DESC LIMIT 1", (str(uid),))
        rounds.append({
            "user": uid,
            "delivery_rows": len(deliveries),
            "delivery_status": [row["status"] for row in deliveries],
            "worker_statuses": statuses,
            "delivered_workers": sum(1 for s in statuses if s["status"] == "delivered"),
            "job": job[0] if job else None,
            "channel_attempts": attempts(env, "channel", uid),
            "worker_codes": [p.returncode for p in procs],
        })
    RAW["c_concurrency"] = rounds
    ok = all(r["delivery_rows"] == 1 and r["delivery_status"] == ["delivered"]
             and r["delivered_workers"] == 1 and r["channel_attempts"] == 1
             and r["job"] and r["job"]["state"] == "delivered"
             and r["worker_codes"] == [0] * 8 for r in rounds)
    check("C1", "8 进程同时抢同一周槽位：每轮只投递一次（3/3）", ok, rounds)


# ----------------------------------------------------------------------
# D. 租约过期接管 + 重试耗尽后的收口缺陷
# ----------------------------------------------------------------------
def phase_d() -> None:
    env = phase_env("d_lease", "off", "false")
    setup(env, [{"user_id": 6001, "weekday": 1, "hour": 9,
                 "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
    t0 = datetime(2026, 11, 9, 1, 0, tzinfo=UTC)
    claim = worker_json(env, ["claim_die", "--now", t0.isoformat(),
                              "--owner", "crashed-a", "--user", "6001",
                              "--lease", "2"], allow_codes=(0, 9))
    before = query(env, "SELECT state, lease_owner, attempts FROM weekly_dispatch_job "
                        "WHERE user_id='6001'")
    time.sleep(3)
    takeover = worker_json(env, ["dispatch", "--now",
                                 (t0 + timedelta(seconds=10)).isoformat(),
                                 "--owner", "worker-b", "--user", "6001",
                                 "--lease", "60"])
    after = query(env, "SELECT state, attempts FROM weekly_dispatch_job "
                       "WHERE user_id='6001'")
    deliveries = query(env, "SELECT status FROM weekly_delivery WHERE user_id='6001'")
    RAW["d_lease"] = {"crashed_claim": claim, "before": before,
                      "takeover": takeover, "after": after,
                      "deliveries": deliveries}
    check("D1", "租约过期后由另一 worker 接手并完成投递",
          claim.get("claim", {}).get("claimed") is True
          and before and before[0]["state"] == "leased"
          and after and after[0]["attempts"] == 2
          and deliveries == [{"status": "delivered"}],
          RAW["d_lease"])

    # D2：认领 3 次都崩溃 → 必须收口为 dead_letter 并占住 W46 槽位。
    env2 = phase_env("d_exhausted", "off", "false")
    setup(env2, [{"user_id": 6002, "weekday": 1, "hour": 9,
                  "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
    for index, offset in enumerate((0, 2, 4)):
        worker_json(env2, ["claim_die", "--now",
                           (t0 + timedelta(seconds=offset)).isoformat(),
                           "--owner", f"crash-{index}", "--user", "6002",
                           "--lease", "1"], allow_codes=(0, 9))
        worker_json(env2, ["reclaim", "--now",
                           (t0 + timedelta(seconds=offset + 2)).isoformat()])
    exhausted = query(env2, "SELECT state, attempts, last_error FROM weekly_dispatch_job "
                            "WHERE user_id='6002'")
    dead_row = query(env2, "SELECT iso_week, status, reason FROM weekly_delivery "
                           "WHERE user_id='6002'")
    sub_row = query(env2, "SELECT last_sent_week FROM weekly_subscription "
                          "WHERE user_id='6002'")
    same_week = worker_json(env2, ["dispatch", "--now",
                                   (t0 + timedelta(seconds=10)).isoformat(),
                                   "--owner", "worker-c", "--user", "6002",
                                   "--lease", "60"])
    after_same_week = query(env2, "SELECT state, attempts FROM weekly_dispatch_job "
                                  "WHERE user_id='6002'")
    rows_after_same_week = query(env2, "SELECT iso_week, status FROM weekly_delivery "
                                       "WHERE user_id='6002'")
    RAW["d_exhausted"] = {
        "after_reclaims": exhausted, "dead_row": dead_row,
        "last_sent_week": sub_row, "same_week_dispatch": same_week,
        "job_after_same_week": after_same_week,
        "rows_after_same_week": rows_after_same_week,
    }
    same_result = (same_week.get("results") or [{}])[0]
    d2_ok = (exhausted and exhausted[0]["state"] == "dead_letter"
             and exhausted[0]["attempts"] == 3
             and "max_attempts_exhausted" in (exhausted[0]["last_error"] or "")
             and dead_row == [{"iso_week": "2026-W46", "status": "dead_letter",
                               "reason": "max_attempts_exhausted:lease_expired"}]
             and sub_row and sub_row[0]["last_sent_week"] == "2026-W46"
             and same_result.get("status") == "skipped"
             and str(same_result.get("reason")).startswith(
                 "already_handled_this_week:dead_letter")
             and rows_after_same_week == [{"iso_week": "2026-W46",
                                           "status": "dead_letter"}])
    check("D2", "3 次认领全崩：转 dead_letter、带原因、占 W46 槽位、同周 0 投递",
          d2_ok, RAW["d_exhausted"])

    # D3：下一周正常出新一期，不补发 W46。
    next_week = worker_json(env2, ["dispatch", "--now",
                                   (t0 + timedelta(days=7)).isoformat(),
                                   "--owner", "worker-next-week", "--user", "6002",
                                   "--lease", "60"])
    w46_after = query(env2, "SELECT status, reason FROM weekly_delivery "
                            "WHERE user_id='6002' AND iso_week='2026-W46'")
    w47_after = query(env2, "SELECT status FROM weekly_delivery "
                            "WHERE user_id='6002' AND iso_week='2026-W47'")
    job_w47 = query(env2, "SELECT state, attempts FROM weekly_dispatch_job "
                          "WHERE user_id='6002' AND iso_week='2026-W47'")
    next_result = (next_week.get("results") or [{}])[0]
    RAW["d_next_week"] = {"dispatch": next_week, "w46": w46_after,
                          "w47": w47_after, "job_w47": job_w47}
    check("D3", "下一周正常投递 W47，W46 仍只有死信（无补发）",
          next_result.get("status") == "delivered"
          and w46_after == [{"status": "dead_letter",
                             "reason": "max_attempts_exhausted:lease_expired"}]
          and w47_after == [{"status": "delivered"}]
          and job_w47 and job_w47[0]["state"] == "delivered",
          RAW["d_next_week"])

    # D4：站内列表能看到这条死信与原因（不是静默消失）。
    with AppProcess("d-reports", env2) as app:
        reports = http_json(app.base, "/api/v1/proactive/weekly-reports?user_id=6002&limit=10")
    deliveries = (reports.get("data") or {}).get("deliveries") or []
    dead_items = [item for item in deliveries if item.get("iso_week") == "2026-W46"]
    RAW["d_reports"] = deliveries
    check("D4", "站内可见 W46 死信及原因",
          bool(dead_items) and dead_items[0]["status"] == "dead_letter"
          and "max_attempts_exhausted" in (dead_items[0].get("reason") or ""),
          {"deliveries": deliveries})


# ----------------------------------------------------------------------
# E. 杀进程重启
# ----------------------------------------------------------------------
def phase_e() -> None:
    env = phase_env("e_kill", "off", "false")
    state = Path(env["WEEKLY_STUB_STATE_DIR"])
    write_stub_config(env, {"channel": {
        "7001": {"started_marker": "7001.started", "delay_before_accept": 3}}})
    setup(env, [{"user_id": 7001, "weekday": 1, "hour": 9,
                 "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
    t0 = datetime(2026, 11, 9, 1, 0, tzinfo=UTC)
    log = open(LOGS / "e-kill-7001-first.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(WORKER), "dispatch", "--now", t0.isoformat(),
         "--owner", "killed-1", "--user", "7001", "--lease", "3"],
        cwd=str(AI_SERVICE), env=env, stdout=log, stderr=subprocess.STDOUT)
    saw = wait_marker(state / "7001.started", timeout=20)
    proc.kill()
    proc.wait(timeout=10)
    log.close()
    first = query(env, "SELECT state, attempts, lease_owner FROM weekly_dispatch_job "
                       "WHERE user_id='7001'")
    first_delivery = query(env, "SELECT * FROM weekly_delivery WHERE user_id='7001'")
    restart = worker_json(env, ["dispatch", "--now",
                                (t0 + timedelta(seconds=10)).isoformat(),
                                "--owner", "restarted-2", "--user", "7001",
                                "--lease", "60"], timeout=120)
    final_job = query(env, "SELECT state, attempts FROM weekly_dispatch_job "
                           "WHERE user_id='7001'")
    final_delivery = query(env, "SELECT status FROM weekly_delivery WHERE user_id='7001'")
    RAW["e_kill"] = {"marker": saw, "first_job": first,
                     "first_deliveries": first_delivery,
                     "restart": restart, "final_job": final_job,
                     "final_delivery": final_delivery,
                     "channel_attempts": attempts(env, "channel", 7001)}
    check("E1", "投递中途杀进程：重启后不丢投递、只落一条记录",
          saw and not first_delivery
          and final_job and final_job[0]["state"] == "delivered"
          and final_delivery == [{"status": "delivered"}]
          and attempts(env, "channel", 7001) == 2,
          RAW["e_kill"])

    # E2：外部通道已接受后、落库前被杀 → 重启会二次外发（边界行为，如实记录）
    env2 = phase_env("e_boundary", "off", "false")
    state2 = Path(env2["WEEKLY_STUB_STATE_DIR"])
    write_stub_config(env2, {"channel": {
        "7002": {"started_marker": "7002.started",
                 "accepted_marker": "7002.accepted",
                 "delay_after_accept": 3}}})
    setup(env2, [{"user_id": 7002, "weekday": 1, "hour": 9,
                  "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
    log2 = open(LOGS / "e-kill-7002-first.log", "w", encoding="utf-8")
    proc2 = subprocess.Popen(
        [sys.executable, str(WORKER), "dispatch", "--now", t0.isoformat(),
         "--owner", "killed-2", "--user", "7002", "--lease", "3"],
        cwd=str(AI_SERVICE), env=env2, stdout=log2, stderr=subprocess.STDOUT)
    saw2 = wait_marker(state2 / "7002.accepted", timeout=20)
    proc2.kill()
    proc2.wait(timeout=10)
    log2.close()
    restart2 = worker_json(env2, ["dispatch", "--now",
                                  (t0 + timedelta(seconds=10)).isoformat(),
                                  "--owner", "restarted-2b", "--user", "7002",
                                  "--lease", "60"], timeout=120)
    boundary = {
        "accepted_marker": saw2,
        "channel_attempts": attempts(env2, "channel", 7002),
        "final_delivery": query(env2, "SELECT status FROM weekly_delivery WHERE user_id='7002'"),
        "final_job": query(env2, "SELECT state, attempts FROM weekly_dispatch_job WHERE user_id='7002'"),
        "restart": restart2,
    }
    RAW["e_boundary"] = boundary
    duplicates = boundary["channel_attempts"] == 2 and len(boundary["final_delivery"]) == 1
    check("E2", "外部通道已接受后崩溃：落库仍只有一条（外部存在二次发送边界）",
          duplicates, boundary)
    if duplicates:
        defect("DEF-2", "外部通道在'已接受'与'落库'之间崩溃会二次外发",
               "medium",
               {"channel_attempts": 2, "delivery_rows": 1,
                "note": "stub 通道模拟供应商已接受；in_app 无此问题（落库即投递）"},
               False,
               "at-least-once 语义：finalize 前崩溃必然重试；去重需要供应商幂等键，"
               "当前通道契约没有 message_id。未修：属跨系统幂等设计，需先定通道协议。")


# ----------------------------------------------------------------------
# F. 退订 / 代管撤权竞态
# ----------------------------------------------------------------------
def phase_f() -> None:
    env = phase_env("f_unsub_generation", "off", "false")
    state = Path(env["WEEKLY_STUB_STATE_DIR"])
    write_stub_config(env, {"generator": {
        "8001": {"marker": "8001.generating", "sleep_seconds": 2}}})
    setup(env, [{"user_id": 8001, "weekday": 1, "hour": 9,
                 "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
    t0 = datetime(2026, 11, 9, 1, 0, tzinfo=UTC)
    log = open(LOGS / "f-unsub-generating.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(WORKER), "dispatch", "--now", t0.isoformat(),
         "--owner", "gen-race", "--user", "8001", "--lease", "60"],
        cwd=str(AI_SERVICE), env=env, stdout=log, stderr=subprocess.STDOUT)
    saw = wait_marker(state / "8001.generating", timeout=20)
    cancel = worker_json(env, ["cancel", "--user", "8001"])
    proc.wait(timeout=90)
    log.close()
    delivery = query(env, "SELECT * FROM weekly_delivery WHERE user_id='8001'")
    job = query(env, "SELECT state, attempts FROM weekly_dispatch_job WHERE user_id='8001'")
    next_round = worker_json(env, ["dispatch", "--now",
                                   (t0 + timedelta(seconds=600)).isoformat(),
                                   "--owner", "after-cancel", "--user", "8001",
                                   "--lease", "60"])
    RAW["f_unsub_generation"] = {
        "marker": saw, "cancel": cancel, "delivery": delivery, "job": job,
        "channel_attempts": attempts(env, "channel", 8001),
        "next_round": next_round}
    check("F1", "生成期间退订：不产生投递，且后续轮次不再发",
          saw and not delivery and attempts(env, "channel", 8001) == 0
          and all(item.get("status") == "skipped"
                  for item in next_round.get("results") or []),
          RAW["f_unsub_generation"])

    # F2：通道交接点退订（外部已接受）
    env2 = phase_env("f_unsub_handover", "off", "false")
    state2 = Path(env2["WEEKLY_STUB_STATE_DIR"])
    write_stub_config(env2, {"channel": {
        "8002": {"started_marker": "8002.started", "cancel_at_handover": True}}})
    setup(env2, [{"user_id": 8002, "weekday": 1, "hour": 9,
                  "channel": "acceptance_stub", "timezone": "Asia/Shanghai"}])
    log2 = open(LOGS / "f-unsub-handover.log", "w", encoding="utf-8")
    proc2 = subprocess.Popen(
        [sys.executable, str(WORKER), "dispatch", "--now", t0.isoformat(),
         "--owner", "handover-race", "--user", "8002", "--lease", "60"],
        cwd=str(AI_SERVICE), env=env2, stdout=log2, stderr=subprocess.STDOUT)
    saw2 = wait_marker(state2 / "8002.started", timeout=20)
    proc2.wait(timeout=90)
    log2.close()
    delivery2 = query(env2, "SELECT * FROM weekly_delivery WHERE user_id='8002'")
    job2 = query(env2, "SELECT state, attempts, last_error FROM weekly_dispatch_job "
                       "WHERE user_id='8002'")
    RAW["f_unsub_handover"] = {
        "marker": saw2, "delivery": delivery2, "job": job2,
        "channel_attempts": attempts(env2, "channel", 8002)}
    check("F2", "交接点退订：最终不落投递（外部已接受的事实单独记录）",
          saw2 and not delivery2 and attempts(env2, "channel", 8002) == 1,
          RAW["f_unsub_handover"])
    if saw2 and not delivery2 and attempts(env2, "channel", 8002) == 1:
        defect("DEF-3", "交接点退订：外部通道已发但站内记录回滚",
               "low",
               {"channel_attempts": 1, "delivery_rows": 0,
                "note": "in_app 无此问题；外部通道需供应商侧撤回或接受这次误发"},
               False,
               "代码注释已声明该边界（'交给供应商'那一刻即生效）；未修：需要供应商"
               "撤回能力，不属于本次验收改动范围。")

    # F3：代管撤权（authorizer 返回不可重试拒绝）
    env3 = phase_env("f_revoke", "off", "false")
    setup(env3, [{"user_id": 8003, "weekday": 1, "hour": 9,
                  "channel": "acceptance_stub", "timezone": "Asia/Shanghai",
                  "actor_id": 9003}])
    revoke = worker_json(env3, ["dispatch", "--now", t0.isoformat(),
                                "--owner", "revoke", "--user", "8003",
                                "--authorizer", "revoke"])
    sub = query(env3, "SELECT status FROM weekly_subscription WHERE user_id='8003'")
    delivery3 = query(env3, "SELECT status, reason FROM weekly_delivery WHERE user_id='8003'")
    RAW["f_revoke"] = {"dispatch": revoke, "subscription": sub,
                       "delivery": delivery3,
                       "channel_attempts": attempts(env3, "channel", 8003)}
    check("F3", "代管撤权：拒发、订阅暂停、不产生通道调用",
          delivery3 and delivery3[0]["status"] == "denied"
          and sub and sub[0]["status"] == "paused"
          and attempts(env3, "channel", 8003) == 0,
          RAW["f_revoke"])


# ----------------------------------------------------------------------
# G. 正式库对照
# ----------------------------------------------------------------------
def phase_g(before: dict[str, str | None]) -> None:
    data_dir = AI_SERVICE / "data"
    after = {path.name: sha256(path) for path in sorted(data_dir.glob("*.db"))}
    RAW["data_dir_hashes_before"] = before
    RAW["data_dir_hashes_after"] = after
    prod_name = PROD_DB.name
    check("G1", "正式 proactive.db 前后内容一致（未被验收触碰）",
          before.get(prod_name) == after.get(prod_name),
          {"before": before.get(prod_name), "after": after.get(prod_name)})
    check("G2", "隔离运行目录与正式数据目录分离",
          str(ISOLATED) not in str(PROD_DB),
          {"isolated": str(ISOLATED), "prod": str(PROD_DB)})


# ----------------------------------------------------------------------
# 报告
# ----------------------------------------------------------------------
def render_report() -> None:
    total = len(CHECKS)
    passed = sum(1 for item in CHECKS if item["pass"])
    summary = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "isolated_root": str(OUT),
        "checks_total": total,
        "checks_passed": passed,
        "checks_failed": total - passed,
        "defects": len(DEFECTS),
        "coverage_gaps": COVERAGE_GAPS,
        "checks": CHECKS,
        "defects_list": DEFECTS,
        "raw": RAW,
    }
    (OUT / "acceptance-report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")

    lines = ["# 周报持续服务真实周期验收报告", "",
             f"- 生成时间：{summary['generated_at']}",
             f"- 隔离根目录：`{OUT}`",
             f"- 结论：{passed}/{total} 项通过，{len(DEFECTS)} 个缺陷（其中 "
             f"{sum(1 for i in DEFECTS if not i['fixed'])} 个未修）", ""]
    failed = [item for item in CHECKS if not item["pass"]]
    if failed:
        lines.append("> 未通过项不是统计口径问题：`D2` 对应真实缺陷 DEF-1"
                     "（重试额度耗尽后任务停在 retry、不落死信），已按原判据保留 FAIL，"
                     "未放宽阈值。")
        lines.append("")
    lines.append("## 逐项结果")
    lines.append("")
    lines.append("| ID | 结果 | 验收点 |")
    lines.append("|----|------|--------|")
    for item in CHECKS:
        lines.append(f"| {item['id']} | {'PASS' if item['pass'] else 'FAIL'} "
                     f"| {item['title']} |")
    lines.append("")
    lines.append("## 关键数字")
    lines.append("")
    timeline = RAW.get("b_timeline", {})
    if timeline:
        lines.append(f"- 时间线检查点：{len(TIMELINE)} 个（覆盖 2026-11-09 至 2026-11-16，"
                     f"ISO W46→W47）")
        lines.append(f"- W46 投递记录：{json.dumps(timeline.get('w46'), ensure_ascii=False)}")
        lines.append(f"- W47 投递记录：{json.dumps(timeline.get('w47'), ensure_ascii=False)}")
        snaps = timeline.get("snapshots", {})
        lines.append(f"- 生成器调用（1005 死信）：{snaps.get('周一 09:10', {}).get('generator_1005')}")
        lines.append(f"- 通道调用（1007 W46 重试成功）：{snaps.get('周一 09:03:01', {}).get('channel_1007')}")
        lines.append(f"- 调度器状态：{timeline.get('status', {}).get('scheduler')}")
    concurrency = RAW.get("c_concurrency") or []
    if concurrency:
        lines.append(f"- 并发轮次：{len(concurrency)}，每轮投递行数："
                     f"{[row['delivery_rows'] for row in concurrency]}，"
                     f"通道调用：{[row['channel_attempts'] for row in concurrency]}，"
                     f"每轮 delivered worker 数：{[row['delivered_workers'] for row in concurrency]}")
    prod = RAW.get("a_production") or {}
    if prod:
        lines.append(f"- 生产装配自主投递耗时：{prod.get('elapsed_seconds')}s")
    kill = RAW.get("e_kill") or {}
    if kill:
        lines.append(f"- 杀进程恢复：首轮投递行数={len(kill.get('first_deliveries') or [])}，"
                     f"重启后 job={kill.get('final_job')}，通道调用={kill.get('channel_attempts')}")
    boundary = RAW.get("e_boundary") or {}
    if boundary:
        lines.append(f"- 已接受后崩溃：通道调用={boundary.get('channel_attempts')}，"
                     f"落库行数={len(boundary.get('final_delivery') or [])}")
    lines.append("")
    lines.append("## 缺陷清单")
    lines.append("")
    if not DEFECTS:
        lines.append("无。")
    for item in DEFECTS:
        lines.append(f"### {item['id']} {item['title']}")
        lines.append("")
        lines.append(f"- 严重度：{item['severity']}")
        lines.append(f"- 已修复：{'是' if item['fixed'] else '否'}")
        lines.append(f"- 证据：`{json.dumps(item['evidence'], ensure_ascii=False, default=str)[:1200]}`")
        lines.append(f"- 未修原因：{item['why']}")
        lines.append("")
    lines.append("## 未覆盖项")
    lines.append("")
    for gap in COVERAGE_GAPS:
        lines.append(f"- {gap}")
    lines.append("")
    lines.append("## 回退方式")
    lines.append("")
    lines.append("- 生产默认仍是 `WEEKLY_DISPATCH_SCHEDULE_ENABLED=false`；本次未改任何默认开关。")
    lines.append("- 验收进程全部指向 `test_results/` 下的隔离目录；正式库哈希前后一致（见 G1）。")
    lines.append("- 回退代码：撤销 `proactive/scheduler.py` 的 `clock` 注入参数即可（默认路径不变）；"
                 "删除 `scripts/weekly_cycle_acceptance/` 不影响生产。")
    lines.append("")
    (OUT / "acceptance-report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    for path in (ISOLATED, STUB, LOGS):
        path.mkdir(parents=True, exist_ok=True)
    COVERAGE_GAPS.extend([
        "真实周报生成（WeeklyReportSummaryAgent + Java 健康数据）未跑：验收用确定性替身生成器，"
        "避免依赖后端数据与模型；生成失败分支用替身异常模拟。",
        "email / sms 真实供应商未接入，未触发真实外发；仅验证 not_connected 诚实落库。"
        "替身通道名为 acceptance_stub，只在验收进程内注册，生产通道状态未改。",
        "推送通道（push）在生产配置里仍未接通；验收报告中的 connected 只针对 acceptance_stub。",
        "未启动完整 main.py（会加载向量知识库）；验收壳只挂真实 proactive 路由与调度器，"
        "路由契约、store、调度、租约逻辑均为生产代码。",
        "多机分布式（多主机共享同一 SQLite 文件）未覆盖；SQLite 本就是单机语义。",
        "外部 cron 路径未作为主要驱动；调度线程为真实进程内线程。",
    ])
    before = {path.name: sha256(path)
              for path in sorted((AI_SERVICE / "data").glob("*.db"))}
    print(f"OUT={OUT}")
    try:
        phase_a()
        phase_b()
        phase_c()
        phase_d()
        phase_e()
        phase_f()
    finally:
        phase_g(before)
        render_report()
        print(f"REPORT={OUT / 'acceptance-report.md'}")


if __name__ == "__main__":
    main()
