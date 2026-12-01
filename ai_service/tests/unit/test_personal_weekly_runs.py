# -*- coding: utf-8 -*-
"""独立周报任务：连接释放、断点恢复与并发重复提交。

用隔离 SQLite 与独立 uvicorn 进程跑真实 HTTP；取数层用同一进程内的确定性替身，
不连 Java、不调模型。重点验证：

* Windows 下读回后 SQLite 句柄释放，临时库可删除；
* 同一 run_id 冻结时区与七天窗口，逐源产物落盘，重启只补失败源；
* 并发重复提交只保留一条 run、一份摘要；
* 合法空周是 0 天，取数失败是未知；错误区间/时区在入口拒绝。
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx
import pytest

PROJ_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ_ROOT))

from agent.team.workflow_run_store import WorkflowRunStore  # noqa: E402
from agent.weekly_stats import build_weekly_stats  # noqa: E402
from utils.actor_assertion import mint_actor_assertion  # noqa: E402

TOKEN = "weekly-run-test-token"
ACTOR = 9001
END_DATE = "2026-11-21"
EVIDENCE = os.environ.get("WEEKLY_A1_EVIDENCE")


def _record(case: str, **payload):
    """按需把调用序列与行数落到证据文件；未设置环境变量时不写盘。"""
    if not EVIDENCE:
        return
    Path(EVIDENCE).parent.mkdir(parents=True, exist_ok=True)
    with open(EVIDENCE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"case": case, **payload},
                            ensure_ascii=False, default=str) + "\n")


APP_SOURCE = r'''
import json
import os
import sys
import types
from datetime import date, timedelta

from fastapi import FastAPI

from config.settings import settings

settings.INTERNAL_API_TOKEN = os.environ["WEEKLY_TOKEN"]

# 摘要 Agent 在本测试里只作为确定性替身：真实模块会连带导入 torch，
# 与 A1 要验证的持久化/恢复无关。取数与统计仍走真实 weekly_stats。
_stub = types.ModuleType("agent.weekly_report")


class _Summary:
    @staticmethod
    def summarize_facts(stats):
        return {"summary": stats["week_coverage"]["statement"],
                "coverage": stats["week_coverage"]}


_stub.WeeklyReportSummaryAgent = _Summary
sys.modules["agent.weekly_report"] = _stub

import agent.team.personal_weekly as weekly
from agent.team.personal_weekly import PersonalWeeklyRuns
from agent.team.workflow_run_store import WorkflowRunStore
from routers import personal_weekly

LOG = os.environ["WEEKLY_FAKE_LOG"]
SCENARIO_FILE = os.environ["WEEKLY_SCENARIO_FILE"]
NUTRIENTS = ("calorie", "protein", "fat", "carb",
             "dietFiber", "calcium", "dha", "folicAcid")


def _read_log():
    try:
        with open(LOG, encoding="utf-8") as fh:
            return [line.strip() for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def _log(name):
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(name + "\n")


def _scenario(user_id):
    with open(SCENARIO_FILE, encoding="utf-8") as fh:
        data = json.load(fh)
    return data.get(str(user_id), {})


def _period(days, end_date):
    end = end_date if isinstance(end_date, date) else date.fromisoformat(end_date)
    return end - timedelta(days=days - 1), end


def _coverage():
    return {
        "items_total": 1, "items_known": 1, "items_approximate": 0,
        "nutrients": {
            key: {"known": 1, "missing": 0, "approximate": 0, "coverage": 1.0}
            for key in NUTRIENTS
        },
    }


def fake_fetch(tools, name, user_id, days, end_date=None):
    calls = _read_log()
    _log(name)
    cfg = _scenario(user_id).get(name, {"mode": "success"})
    if cfg.get("mode") == "fail" or calls.count(name) < int(cfg.get("fail_times", 0)):
        return None, "TimeoutError"

    start, end = _period(days, end_date)
    result = {"since": start.isoformat(), "until": end.isoformat()}
    if name == "diet_recent":
        if cfg.get("mode") == "empty":
            meals = []
        else:
            count = int(cfg.get("recorded", days))
            days_list = [(end - timedelta(days=offset)).isoformat()
                         for offset in range(count)]
            meals = [{
                "meal_id": d + "-1", "eat_date": d, "meal_type": "午餐",
                "kcal": 500, "protein_g": 20, "fat_g": 10, "carb_g": 60,
                "coverage": _coverage(),
            } for d in days_list]
        result["meals"] = meals
        result["recorded_days"] = len(meals)
        result["calculation"] = {"calc_version": "nutrition-v3",
                                 "rules_version": "rules-v2"}
    elif name == "exercise_recent":
        result["records"] = []
        result["summary"] = {}
    else:
        result["series"] = []
        result["summary"] = {}
    return result, None


weekly.fetch_weekly_source = fake_fetch
service = PersonalWeeklyRuns(WorkflowRunStore(db_path=os.environ["WEEKLY_DB"]))
app = FastAPI()
app.include_router(personal_weekly.router)
app.dependency_overrides[personal_weekly.get_weekly_runs] = lambda: service


@app.get("/__health")
def health():
    return {"ok": True}
'''


class WeeklyServer:
    def __init__(self, root: Path):
        self.root = root
        self.db = root / "weekly.db"
        self.log = root / "calls.log"
        self.scenario = root / "scenario.json"
        self.proc = None
        self.port = None
        (root / "weekly_probe_app.py").write_text(APP_SOURCE, encoding="utf-8")
        self.scenario.write_text("{}", encoding="utf-8")

    def set_scenario(self, data):
        self.scenario.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def start(self):
        self.port = _free_port()
        env = os.environ.copy()
        env.update({
            "WEEKLY_DB": str(self.db),
            "WEEKLY_FAKE_LOG": str(self.log),
            "WEEKLY_SCENARIO_FILE": str(self.scenario),
            "WEEKLY_TOKEN": TOKEN,
            "PYTHONPATH": os.pathsep.join(
                [str(PROJ_ROOT), str(self.root), env.get("PYTHONPATH", "")]),
        })
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "weekly_probe_app:app",
             "--host", "127.0.0.1", "--port", str(self.port),
             "--log-level", "warning"],
            cwd=str(self.root), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        deadline = time.time() + 60
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out, err = self.proc.communicate(timeout=5)
                self.proc = None
                raise AssertionError(
                    f"weekly probe app exited: {out!r} {err!r}")
            try:
                if httpx.get(f"{self.base}/__health", timeout=0.5,
                             trust_env=False).status_code == 200:
                    return self
            except httpx.HTTPError:
                time.sleep(0.1)
        self.stop()
        raise AssertionError("weekly probe app did not become ready")

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        try:
            self.proc.communicate(timeout=5)
        except (ValueError, subprocess.TimeoutExpired):
            pass
        self.proc = None

    def calls(self):
        if not self.log.exists():
            return []
        return [line.strip() for line in
                self.log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _headers(subject: int) -> dict:
    return _headers_for(ACTOR, subject)


def _headers_for(actor: int, subject: int) -> dict:
    return {
        "X-Internal-Token": TOKEN,
        "X-Actor-Assertion": mint_actor_assertion(actor, subject, TOKEN),
    }


def _submit(base: str, subject: int, *, end_date: str = END_DATE,
            timezone: str = "Asia/Shanghai"):
    return httpx.post(
        f"{base}/api/v1/team/personal/weekly/runs",
        json={"timezone": timezone, "end_date": end_date},
        headers=_headers(subject), timeout=30, trust_env=False,
    )


def _recover(base: str, subject: int, run_id: str):
    return httpx.post(
        f"{base}/api/v1/team/personal/weekly/runs/{run_id}/recover",
        headers=_headers(subject), timeout=30, trust_env=False,
    )


def _db_counts(path: Path) -> dict:
    conn = sqlite3.connect(path)
    try:
        run = conn.execute("SELECT COUNT(*) FROM team_workflow_run").fetchone()[0]
        summary = conn.execute(
            "SELECT COUNT(*) FROM team_workflow_step WHERE step_id='summarize'"
        ).fetchone()[0]
        steps = conn.execute(
            "SELECT COUNT(*) FROM team_workflow_step").fetchone()[0]
        report = conn.execute(
            "SELECT COUNT(*) FROM team_workflow_run WHERE result_json IS NOT NULL"
        ).fetchone()[0]
        return {"runs": run, "summarize_steps": summary,
                "steps": steps, "reports": report}
    finally:
        conn.close()


# ---------------- 1. 连接释放 ----------------

def test_store_read_releases_sqlite_handle(tmp_path):
    db = tmp_path / "store.db"
    store = WorkflowRunStore(db_path=str(db))
    store.create({
        "run_id": "r1", "workflow_id": "personal_weekly_report",
        "entry": "user", "actor_id": 1, "subject_id": 1,
        "plan_json": "{}", "plan_digest": "d", "client_token": "t",
    })
    assert store.get("r1")["run_id"] == "r1"
    store.upsert_step("r1", 0, "diet_recent", status="succeeded",
                      artifact_valid=True, output_json={"meals": []})
    assert store.steps("r1")[0]["artifact_valid"] == 1

    os.remove(db)  # 修复前在 Windows 上抛 PermissionError(WinError 32)
    assert not db.exists()


def test_valid_artifact_not_overwritten_by_late_failure(tmp_path):
    store = WorkflowRunStore(db_path=str(tmp_path / "late.db"))
    store.create({
        "run_id": "r1", "workflow_id": "personal_weekly_report",
        "entry": "user", "actor_id": 1, "subject_id": 1,
        "plan_json": "{}", "plan_digest": "d", "client_token": "t",
    })
    store.upsert_step("r1", 0, "diet_recent", status="succeeded",
                      artifact_valid=True, output_json={"meals": [1]})
    store.upsert_step("r1", 0, "diet_recent", preserve_valid=True,
                      status="failed", artifact_valid=False,
                      error_code="fetch_failed")
    saved = store.get_step("r1", 0, "diet_recent")
    assert saved["status"] == "succeeded"
    assert json.loads(saved["output_json"]) == {"meals": [1]}


# ---------------- 2. 七天成功、重复提交与行数 ----------------

def test_seven_day_run_is_single_and_repeat_submit_reuses_it(tmp_path):
    server = WeeklyServer(tmp_path)
    server.set_scenario({
        "101": {"diet_recent": {"mode": "success", "recorded": 7}}
    })
    server.start()
    try:
        first = _submit(server.base, 101)
        assert first.status_code == 200, first.text
        view = first.json()["data"]
        assert view["status"] == "succeeded"
        assert view["period"] == {
            "since": "2026-11-15", "until": END_DATE,
            "window_days": 7, "timezone": "Asia/Shanghai",
        }
        assert view["result"]["coverage"]["recorded_days"] == 7
        assert view["result"]["data_quality"] == "complete"
        assert all(step["status"] == "succeeded" for step in view["steps"])
        run_id = view["run_id"]

        second = _submit(server.base, 101)
        assert second.status_code == 200, second.text
        assert second.json()["data"]["run_id"] == run_id

        read = httpx.get(
            f"{server.base}/api/v1/team/personal/weekly/runs/{run_id}",
            headers=_headers(101), timeout=30, trust_env=False)
        assert read.status_code == 200, read.text
        # 服务仍在运行时改名成功，说明读回后没有残留的 SQLite 句柄。
        probe = server.db.with_name("weekly.rename-probe.db")
        os.replace(server.db, probe)
        os.replace(probe, server.db)
    finally:
        server.stop()

    assert server.calls() == ["diet_recent", "exercise_recent", "body_trend"]
    counts = _db_counts(server.db)
    assert counts == {"runs": 1, "summarize_steps": 1,
                      "steps": 5, "reports": 1}
    _record("seven_day_repeat", calls=server.calls(), db=counts)
    os.remove(server.db)  # 独立进程退出后句柄必须释放


# ---------------- 3. 超时 → 重启 → 只补失败源 ----------------

def test_timeout_then_restart_reuses_saved_sources(tmp_path):
    server = WeeklyServer(tmp_path)
    server.set_scenario({
        "102": {
            "diet_recent": {"mode": "success", "recorded": 7},
            "exercise_recent": {"mode": "success", "fail_times": 1},
        }
    })
    server.start()
    try:
        first = _submit(server.base, 102)
        assert first.status_code == 200, first.text
        view = first.json()["data"]
        assert view["status"] == "needs_retry"
        assert view["result"] is None
        steps = {step["step_id"]: step for step in view["steps"]}
        assert steps["exercise_recent"]["status"] == "failed"
        assert steps["diet_recent"]["status"] == "succeeded"
        assert steps["body_trend"]["status"] == "succeeded"
        run_id = view["run_id"]
    finally:
        server.stop()

    assert server.calls() == ["diet_recent", "exercise_recent", "body_trend"]

    restarted = WeeklyServer(tmp_path)
    restarted.start()
    try:
        recovered = _recover(restarted.base, 102, run_id)
        assert recovered.status_code == 200, recovered.text
        view = recovered.json()["data"]
        assert view["run_id"] == run_id
        assert view["status"] == "succeeded"
        assert view["result"]["coverage"]["recorded_days"] == 7
    finally:
        restarted.stop()

    assert restarted.calls() == [
        "diet_recent", "exercise_recent", "body_trend", "exercise_recent",
    ]
    counts = _db_counts(restarted.db)
    assert counts == {
        "runs": 1, "summarize_steps": 1, "steps": 5, "reports": 1,
    }
    _record("timeout_restart", calls=restarted.calls(), db=counts)


# ---------------- 4. 并发重复提交 ----------------

def test_concurrent_duplicate_submit_keeps_one_run(tmp_path):
    server = WeeklyServer(tmp_path)
    server.set_scenario({
        "103": {"diet_recent": {"mode": "success", "recorded": 7}}
    })
    server.start()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_submit, server.base, 103) for _ in range(2)]
            responses = [future.result(timeout=60) for future in futures]
        assert all(response.status_code == 200 for response in responses)
        run_ids = {response.json()["data"]["run_id"] for response in responses}
        assert len(run_ids) == 1
        assert all(response.json()["data"]["status"] == "succeeded"
                   for response in responses)
    finally:
        server.stop()

    assert server.calls() == ["diet_recent", "exercise_recent", "body_trend"]
    counts = _db_counts(server.db)
    assert counts == {
        "runs": 1, "summarize_steps": 1, "steps": 5, "reports": 1,
    }
    _record("concurrent_duplicate", calls=server.calls(), db=counts)


# ---------------- 5. 空周 / 1 天 / 失败未知 ----------------

def test_run_is_scoped_to_actor_and_subject(tmp_path):
    server = WeeklyServer(tmp_path)
    server.set_scenario({
        "108": {"diet_recent": {"mode": "success", "recorded": 7}}
    })
    server.start()
    try:
        created = httpx.post(
            f"{server.base}/api/v1/team/personal/weekly/runs",
            json={"timezone": "Asia/Shanghai", "end_date": END_DATE},
            headers=_headers_for(9001, 108), timeout=60, trust_env=False)
        assert created.status_code == 200, created.text
        run_id = created.json()["data"]["run_id"]
        path = f"{server.base}/api/v1/team/personal/weekly/runs/{run_id}"

        wrong_actor = httpx.get(path, headers=_headers_for(9002, 108),
                                timeout=30, trust_env=False)
        assert wrong_actor.status_code == 404
        wrong_subject = httpx.get(path, headers=_headers_for(9001, 109),
                                  timeout=30, trust_env=False)
        assert wrong_subject.status_code == 404
        wrong_recover = httpx.post(f"{path}/recover",
                                   headers=_headers_for(9002, 108),
                                   timeout=30, trust_env=False)
        assert wrong_recover.status_code == 404

        owner = httpx.get(path, headers=_headers_for(9001, 108),
                          timeout=30, trust_env=False)
        assert owner.status_code == 200
        assert owner.json()["data"]["run_id"] == run_id
    finally:
        server.stop()

    # 越权查询/恢复没有触发第二次取数。
    assert server.calls() == ["diet_recent", "exercise_recent", "body_trend"]
    _record("identity_scope", calls=server.calls(), db=_db_counts(server.db))


def test_empty_week_is_zero_days_and_one_day_stays_one(tmp_path):
    server = WeeklyServer(tmp_path)
    server.set_scenario({
        "104": {"diet_recent": {"mode": "empty"}},
        "105": {"diet_recent": {"mode": "success", "recorded": 1}},
    })
    server.start()
    try:
        empty = _submit(server.base, 104)
        assert empty.status_code == 200, empty.text
        empty_view = empty.json()["data"]
        assert empty_view["status"] == "succeeded"
        assert empty_view["result"]["coverage"]["recorded_days"] == 0
        assert empty_view["result"]["data_quality"] == "no_records"
        assert "均无饮食记录" in empty_view["result"]["coverage"]["statement"]

        one_day = _submit(server.base, 105)
        assert one_day.status_code == 200, one_day.text
        one_day_view = one_day.json()["data"]
        assert one_day_view["result"]["coverage"]["recorded_days"] == 1
    finally:
        server.stop()

    assert len(server.calls()) == 6
    counts = _db_counts(server.db)
    assert counts["runs"] == 2
    _record("empty_and_one_day", calls=server.calls(), db=counts)


def test_diet_failure_keeps_days_unknown(tmp_path):
    server = WeeklyServer(tmp_path)
    server.set_scenario({"106": {"diet_recent": {"mode": "fail"}}})
    server.start()
    try:
        response = _submit(server.base, 106)
        assert response.status_code == 200, response.text
        view = response.json()["data"]
        assert view["status"] == "needs_retry"
        assert view["result"] is None
        steps = {step["step_id"]: step for step in view["steps"]}
        assert steps["diet_recent"]["status"] == "failed"
    finally:
        server.stop()

    assert _db_counts(server.db)["summarize_steps"] == 0
    _record("diet_failure", calls=server.calls(), db=_db_counts(server.db))


def test_failed_or_empty_diet_never_fakes_coverage():
    start, end = date(2026, 11, 15), date(2026, 11, 21)

    def failed(tools, name, user_id, days, end_date):
        if name == "diet_recent":
            return None, "TimeoutError"
        return {"since": start.isoformat(), "until": end.isoformat()}, None

    stats = build_weekly_stats(1, tools=object(), end_date=end,
                               source_reader=failed)
    assert stats["data_quality"] == "fetch_failed"
    assert stats["week_coverage"]["recorded_days"] is None
    assert "未成功获取" in stats["week_coverage"]["statement"]

    def empty(tools, name, user_id, days, end_date):
        if name == "diet_recent":
            return {"since": start.isoformat(), "until": end.isoformat(),
                    "meals": [], "recorded_days": 0}, None
        return {"since": start.isoformat(), "until": end.isoformat()}, None

    stats = build_weekly_stats(1, tools=object(), end_date=end,
                               source_reader=empty)
    assert stats["data_quality"] == "no_records"
    assert stats["week_coverage"]["recorded_days"] == 0


# ---------------- 6. 错误区间 / 时区 ----------------

def test_invalid_period_and_timezone_are_rejected_before_creating_run(tmp_path):
    server = WeeklyServer(tmp_path)
    server.start()
    try:
        today = date.today().isoformat()
        response = _submit(server.base, 107, end_date=today)
        assert response.status_code == 400
        assert response.json()["detail"] == "WEEKLY_PERIOD_INVALID"

        response = _submit(server.base, 107, timezone="Mars/Olympus")
        assert response.status_code == 400
        assert response.json()["detail"] == "WEEKLY_PERIOD_INVALID"
    finally:
        server.stop()

    assert server.calls() == []
    counts = _db_counts(server.db)
    assert counts["runs"] == 0
    _record("invalid_period", calls=server.calls(), db=counts)
