# -*- coding: utf-8 -*-
"""底座三件套在同一条链路里真跑：鉴权 → 预算预扣 → 落库 → 杀进程 → 恢复。

为什么必须起真进程
------------------
恢复语义的关键是"持有者死了"。同进程里把线程杀掉、把变量改掉都证明不了租约
判定、PID 归属和结果文件校验。所以这里用 ``Popen`` 起分派器，用 ``taskkill``
杀整棵进程树，再起一个新进程走恢复。

隔离
----
子进程的 ``DATA_DIR`` / ``TOKEN_USAGE_DB`` 都指向临时目录，避免读到开发机上
真实的日用量与任务库（否则测试结果取决于当天跑过什么）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

AI_SERVICE = Path(__file__).resolve().parents[2]
SUPERVISOR = AI_SERVICE / "tests" / "fixtures" / "team_supervisor.py"


def _env(tmp_path: Path) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(AI_SERVICE)
    env["DATA_DIR"] = str(tmp_path)
    env["TOKEN_USAGE_DB"] = str(tmp_path / "token_usage.db")
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("CLOUD_PRICE_PER_TOKEN", None)
    return env


def _spec(tmp_path: Path, steps, limits, pause_after=None, pause_ms=0) -> Path:
    path = tmp_path / "spec.json"
    path.write_text(json.dumps({
        "steps": steps,
        "limits": limits,
        "pause_after_step": pause_after,
        "pause_ms": pause_ms,
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _argv(tmp_path: Path, client_token: str, spec: Path, report: Path,
          *, mode="run", relation="allow", lease=90.0, daily=100000):
    # 只传 client_token：task_id 必须由服务端生成（docs/265 C01）
    return [
        sys.executable, str(SUPERVISOR),
        "--data-dir", str(tmp_path),
        "--client-token", client_token,
        "--payload-file", str(spec),
        "--report", str(report),
        "--mode", mode,
        "--relation", relation,
        "--lease-seconds", str(lease),
        "--daily-token-limit", str(daily),
        # 运行开关默认关闭：验收进程显式授权隔离执行
        "--team-run",
    ]


def _run(tmp_path: Path, client_token: str, spec: Path, report: Path, **kwargs) -> dict:
    proc = subprocess.run(_argv(tmp_path, client_token, spec, report, **kwargs),
                          cwd=str(AI_SERVICE), env=_env(tmp_path),
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")
    return json.loads(report.read_text(encoding="utf-8"))


def _read_log(path: Path) -> list:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _count_rows(tmp_path: Path, db_name: str, table: str) -> int:
    path = tmp_path / db_name
    if not path.exists():
        return 0
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _latest_task_id(tmp_path: Path):
    from services.generation_tasks import GenerationTaskStore
    rows = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db")).list_recent(1)
    return rows[0]["task_id"] if rows else None


def _task_state(tmp_path: Path, task_id: str) -> dict:
    from services.generation_tasks import GenerationTaskStore
    row = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db")).get(task_id)
    assert row, f"任务不存在：{task_id}"
    return row


def _kill_tree(proc: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                   capture_output=True, text=True)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:  # pragma: no cover - 只有 taskkill 失败才会走到
        proc.kill()
        proc.wait(timeout=10)


# ----------------------------------------------------------------------
# 1) 越权：执行前拒绝，零副作用
# ----------------------------------------------------------------------

def test_denied_dispatch_leaves_no_task_budget_or_artifact(tmp_path):
    spec = _spec(tmp_path, [{"step_id": "s1", "tokens": 10}], {"max_tokens": 100})
    report = _run(tmp_path, "ct-denied", spec, tmp_path / "report.json",
                  relation="deny")

    assert report["denied"]["code"] == "SUBJECT_NOT_RELATED"
    assert report["denied"]["reason"] == "NOT_RELATED"
    # 不存在与无权访问同一结构：不泄露 task_id 是否存在
    assert report["state"]["found"] is False
    assert report["state"]["error_code"] == "TASK_NOT_FOUND"
    # 三张表都没有写入：鉴权在幂等认领与预算登记之前
    assert _count_rows(tmp_path, "generation_tasks.db", "generation_task") == 0
    assert _count_rows(tmp_path, "team_budget.db", "task_budget") == 0
    assert _count_rows(tmp_path, "team_idempotency.db", "team_task_idempotency") == 0
    # 没有任何阶段产物（执行进程根本没启动）
    assert not (tmp_path / "generation-tasks").exists()


def test_pending_relation_is_rejected_with_its_own_code(tmp_path):
    spec = _spec(tmp_path, [{"step_id": "s1", "tokens": 10}], {"max_tokens": 100})
    report = _run(tmp_path, "ct-pending", spec, tmp_path / "report.json",
                  relation="pending")
    assert report["denied"]["code"] == "RELATION_PENDING"


# ----------------------------------------------------------------------
# 2) 预算：跑到超限那一刻被拒，错误码明确，账本不超发
# ----------------------------------------------------------------------

def test_budget_exhaustion_blocks_the_next_call(tmp_path):
    spec = _spec(tmp_path, [
        {"step_id": "s1", "tokens": 60},
        {"step_id": "s2", "tokens": 60},
        {"step_id": "s3", "tokens": 60},
    ], {"max_tokens": 100, "max_calls": 10})
    report = _run(tmp_path, "ct-budget", spec, tmp_path / "report.json")

    assert report["outcome"]["status"] == "failed"
    assert report["outcome"]["error_code"] == "BUDGET_TASK_EXHAUSTED"
    task_id = report["task_id"]
    assert task_id, "task_id 必须由服务端生成并返回"
    task = report["state"]["task"]
    assert task["status"] == "failed"
    assert task["error_code"] == "BUDGET_TASK_EXHAUSTED"

    budget = report["state"]["budget"]
    assert budget["used_tokens"] == 60, "只有 s1 的 60 被扣，被拒的 s2 没有预扣"
    assert budget["calls"] == 1
    assert budget["budget"]["max_tokens"] == 100

    log = _read_log(tmp_path / "generation-tasks" / task_id / "execution.jsonl")
    done = [r for r in log if r["event"] == "step_done"]
    assert [r["step_id"] for r in done] == ["s1"], "超限后不得继续跑任何阶段"


# ----------------------------------------------------------------------
# 3) 恢复：杀进程重启后判定归属、接着走完、不重复执行已提交阶段
# ----------------------------------------------------------------------

def test_restart_recovers_and_does_not_repeat_committed_steps(tmp_path):
    # 调用方只持有 client_token；task_id 由服务端生成，重启后靠 token 找回同一条任务
    token = "ct-resume"
    spec = _spec(tmp_path, [
        {"step_id": "s1", "tokens": 40, "sleep_ms": 50},
        {"step_id": "s2", "tokens": 40, "sleep_ms": 50},
        {"step_id": "s3", "tokens": 40, "sleep_ms": 50},
    ], {"max_tokens": 1000, "max_calls": 10},
        pause_after="s2", pause_ms=60000)

    # --- 启动第一个进程，跑到 s2 检查点后人为停住 ---
    first = subprocess.Popen(
        _argv(tmp_path, token, spec, tmp_path / "report-1.json"),
        cwd=str(AI_SERVICE), env=_env(tmp_path),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 90
    task_id = None
    exec_log = None
    while time.time() < deadline:
        task_id = task_id or _latest_task_id(tmp_path)
        if task_id:
            exec_log = tmp_path / "generation-tasks" / task_id / "execution.jsonl"
            done = [r for r in _read_log(exec_log) if r["event"] == "step_done"]
            if len(done) >= 2:
                break
        if first.poll() is not None:
            pytest.fail("分派进程提前退出，未能进入 kill 窗口")
        time.sleep(0.05)
    else:
        _kill_tree(first)
        pytest.fail("等待两个阶段完成超时")

    before = _task_state(tmp_path, task_id)
    assert before["status"] == "running"
    assert before["attempt"] == 1
    assert before["worker_pid"] and before["owner_instance_id"]

    # --- 杀整棵进程树（模拟宕机/被 kill -9）---
    _kill_tree(first)
    assert first.poll() is not None
    still_running = _task_state(tmp_path, task_id)
    assert still_running["status"] == "running", "被杀后行状态停在 running，等租约恢复"
    assert still_running["attempt"] == 1

    # --- 租约未过期：新实例不得抢占 ---
    fresh = _run(tmp_path, token, spec, tmp_path / "report-alive.json",
                 mode="status", lease=600)
    assert not fresh["recovered_on_start"]
    assert fresh["task_id"] == task_id
    assert fresh["state"]["task"]["status"] == "running"
    assert fresh["state"]["task"]["attempt"] == 1

    # --- 租约过期：判定归属并标记中断（不假装成功）---
    time.sleep(2.0)
    stale = _run(tmp_path, token, spec, tmp_path / "report-stale.json",
                 mode="status", lease=1.5)
    assert len(stale["recovered_on_start"] or []) == 1
    interrupted = stale["state"]["task"]
    assert interrupted["status"] == "interrupted"
    assert interrupted["attempt"] == 1
    assert interrupted["error_code"] == "INTERRUPTED"

    # --- 重新提交：同 token + 同内容 → 复用同一 task_id，attempt+1 接着跑 ---
    resumed = _run(tmp_path, token, spec, tmp_path / "report-2.json", lease=1.5)
    outcome = resumed["outcome"]
    assert resumed["task_id"] == task_id, "同 token 不得另起一条任务"
    assert outcome["task_id"] == task_id
    assert _count_rows(tmp_path, "generation_tasks.db", "generation_task") == 1
    assert outcome["status"] == "succeeded"
    assert outcome["attempt"] == 2
    assert set(outcome["result"]["result"]["steps"]) == {"s1", "s2", "s3"}
    assert outcome["result"]["result"]["total_tokens"] == 120

    # 执行日志：已提交阶段只跑过一次，恢复时是 skip
    log = _read_log(exec_log)
    step_done = [(r["attempt"], r["step_id"]) for r in log if r["event"] == "step_done"]
    assert sorted(step_done) == [(1, "s1"), (1, "s2"), (2, "s3")]
    skipped = [(r["attempt"], r["step_id"]) for r in log if r["event"] == "step_skipped"]
    assert sorted(skipped) == [(2, "s1"), (2, "s2")]

    # 账本：每个阶段恰好一笔 settle，没有重复扣费
    budget = resumed["state"]["budget"]
    settled = [(r["step_id"], r["status"]) for r in budget["rows"]]
    assert sorted(settled) == [("s1", "settled"), ("s2", "settled"), ("s3", "settled")]
    assert budget["used_tokens"] == 120
    assert budget["calls"] == 3

    # 分派时写入的鉴权凭据：第二次分派同样过了权限门
    job = json.loads((tmp_path / "generation-tasks" / task_id / "attempt-2" / "job.json")
                     .read_text(encoding="utf-8"))
    assert job["access"]["allowed"] is True
    assert job["access"]["actor_id"] == 101
    assert job["access"]["subject_id"] == 202
    assert job["access"]["action"] == "WRITE"


# ----------------------------------------------------------------------
# 4) 恢复也要重新鉴权：关系被撤销后不得领取任务
# ----------------------------------------------------------------------

def test_resume_is_reauthorized_before_claim(tmp_path):
    from agent.team.access_gate import AccessGate, StaticRelationGateway
    from agent.team.budget_ledger import TaskBudgetLedger
    from agent.team.contracts import AccessAction, AccessDenied, BudgetLimits, TaskRequest
    from agent.team.dispatch import TeamDispatcher
    from agent.team.team_policy import TeamRunPolicy
    from services.generation_tasks import (
        TASK_TYPE_TEAM_CHAIN, GenerationTaskService, GenerationTaskStore, fingerprint,
    )

    ledger = TaskBudgetLedger(db_path=str(tmp_path / "team_budget.db"),
                              daily_token_limit=100000,
                              legacy_daily_provider=lambda: 0)
    store = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db"))
    service = GenerationTaskService(
        store=store, runner_cmd=[sys.executable, "-m", "tasks.team_runner"],
        result_root=str(tmp_path / "generation-tasks"))
    gateway = StaticRelationGateway(confirmed={(101, 202)})
    dispatcher = TeamDispatcher(service, ledger, AccessGate(gateway),
                                checkpoint_db=str(tmp_path / "ckpt.db"),
                                run_policy=TeamRunPolicy.isolated([]))

    token = "ct-revoked"
    request = TaskRequest(
        actor_id=101, subject_id=202,
        action=AccessAction.WRITE, task_type=TASK_TYPE_TEAM_CHAIN,
        payload={"steps": [{"step_id": "s1", "tokens": 10}]},
        limits=BudgetLimits(max_tokens=100), client_token=token)

    # 模拟"上次分派崩溃后"的状态：token 已认领、任务已判定中断（attempt=1）
    prepared = dispatcher.idem.claim(
        101, token, fingerprint(request.content_canonical()), "task-revoked")
    task_id = prepared.task_id
    store.claim(task_id, TASK_TYPE_TEAM_CHAIN, "hash-for-test",
                {"task_type": TASK_TYPE_TEAM_CHAIN})
    store.finalize_terminal(task_id, "interrupted", "INTERRUPTED",
                            "service_restart_before_result_committed",
                            ("queued", "running"))

    # 关系在两次提交之间被撤销
    gateway.confirmed.clear()
    gateway.revoked.add((101, 202))

    with pytest.raises(AccessDenied) as exc_info:
        dispatcher.submit(request)

    assert exc_info.value.code == "RELATION_REVOKED"
    row = store.get(task_id)
    assert row["status"] == "interrupted" and row["attempt"] == 1, "被拒后不得领取或重试"
    assert ledger.snapshot(task_id)["calls"] == 0
    # 幂等认领也没有被接管：越权连 token 都不能续
    assert dispatcher.idem.peek(101, token)["claim_id"] == prepared.claim_id
    assert ledger.get_task_budget(task_id) is None, "鉴权失败不能留下预算行"
