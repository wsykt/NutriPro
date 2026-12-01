# -*- coding: utf-8 -*-
"""P04：文章三角色跨服务闭环的真实进程检查。

这些用例启动真正的 ``content_workflow_supervisor`` 进程，再由协调器启动
真实的 ``agent.team.roles.content.runner`` 子进程；模型/检索只在
``sitecustomize`` 的外部边界被替换成固定夹具。kill 使用操作系统级
``taskkill /T``，不是模拟时钟。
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
REPO = AI_SERVICE.parent
SUPERVISOR = AI_SERVICE / "tests" / "fixtures" / "content_workflow_supervisor.py"
DOUBLES = AI_SERVICE / "tests" / "fixtures" / "content_doubles"
SAMPLE = REPO / "docs" / "samples" / "母稿-增肌蛋白质-修订V3-待审.md"
ACTOR = 101

pytestmark = pytest.mark.skipif(os.name != "nt", reason="kill 检查使用 Windows taskkill")


def _env(data_dir: Path, *, sleep: float = 0.0,
         no_evidence: bool = False) -> dict:
    env = os.environ.copy()
    parts = [str(AI_SERVICE), str(DOUBLES)]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONIOENCODING"] = "utf-8"
    env["NUTRIPRO_CONTENT_DOUBLES"] = "1"
    env["NUTRIPRO_CONTENT_OUT"] = str(data_dir / "out")
    env["NUTRIPRO_CONTENT_DRAFT"] = str(SAMPLE)
    env["NUTRIPRO_STAGE2_MARKER"] = str(data_dir / "stage2.marker")
    env["NUTRIPRO_STAGE2_SLEEP"] = str(sleep)
    if no_evidence:
        env["NUTRIPRO_CONTENT_NO_EVIDENCE"] = "1"
    return env


def _args(mode, data_dir, report, **extra):
    argv = [sys.executable, str(SUPERVISOR), "--mode", mode,
            "--data-dir", str(data_dir), "--report", str(report)]
    for key, value in extra.items():
        if value is None:
            continue
        argv.extend([f"--{key.replace('_', '-')}", str(value)])
    return argv


def _run(mode, data_dir, *, stage2_sleep=0.0, no_evidence=False, **extra):
    report = data_dir / f"report-{mode}-{time.time_ns()}.json"
    proc = subprocess.run(
        _args(mode, data_dir, report, **extra),
        cwd=str(AI_SERVICE),
        env=_env(data_dir, sleep=stage2_sleep, no_evidence=no_evidence),
        capture_output=True, text=True, timeout=180,
    )
    assert report.is_file(), proc.stdout + proc.stderr
    return json.loads(report.read_text(encoding="utf-8")), proc


def _start(mode, data_dir, *, stage2_sleep=0.0, **extra):
    report = data_dir / f"report-{mode}-{time.time_ns()}.json"
    proc = subprocess.Popen(
        _args(mode, data_dir, report, **extra),
        cwd=str(AI_SERVICE), env=_env(data_dir, sleep=stage2_sleep),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    return proc, report


def _marker(data_dir: Path) -> int:
    path = data_dir / "stage2.marker"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0


def _task_db(data_dir: Path) -> Path:
    return data_dir / "tasks" / "generation_tasks.db"


def _wait_running(data_dir: Path, needle: str, timeout: float = 90.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        db = _task_db(data_dir)
        if db.is_file():
            conn = sqlite3.connect(str(db))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT task_id, worker_pid, status, payload_json "
                    "FROM generation_task WHERE status IN ('queued','running') "
                    "ORDER BY created_at DESC").fetchall()
            finally:
                conn.close()
            for row in rows:
                payload = row["payload_json"] or ""
                if needle in payload:
                    last = dict(row)
                    if row["worker_pid"]:
                        return last
        time.sleep(0.2)
    raise AssertionError(f"没有等到包含 {needle!r} 的运行中任务：{last}")


def _latest_run_id(data_dir: Path) -> str:
    conn = sqlite3.connect(str(data_dir / "runs.sqlite3"))
    try:
        row = conn.execute(
            "SELECT run_id FROM team_workflow_run ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert row, "没有 run 行"
    return str(row[0])


def _kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                   capture_output=True, text=True, timeout=30)


def test_normal_run_produces_candidate_from_real_runner(tmp_path):
    report, proc = _run("submit", tmp_path, visible_refs="")
    assert report.get("ok"), (report, proc.stdout, proc.stderr)
    view = report["view"]

    assert view["display_state"] in {"candidate", "pending_review"}
    assert view["candidate"]["chars"] > 0
    assert view["publication_allowed"] is False
    assert view["published"] is False
    assert _marker(tmp_path) == 1
    assert all(step["status"] == "succeeded" for step in view["steps"])


def test_missing_evidence_blocks_instead_of_fabricating(tmp_path):
    report, proc = _run("submit", tmp_path, no_evidence=True)
    view = report.get("view") or {}

    assert view.get("candidate", {}).get("chars", 0) == 0
    assert view.get("publication_allowed") is False
    assert view.get("display_state") in {"failed", "interrupted", "partial"}
    writing = [s for s in view.get("steps", []) if s["step_id"] == "writing"]
    assert writing and writing[0]["status"] != "succeeded"
    assert _marker(tmp_path) == 0, "缺证据时不应调用写作模型"


def test_kill_child_then_recover_finishes(tmp_path):
    proc, report_path = _start(
        "submit", tmp_path, stage2_sleep=30)
    try:
        running = _wait_running(tmp_path, '"role_id": "writing"')
        pid = int(running["worker_pid"])
        task_id = str(running["task_id"])
        assert pid > 0
        _kill_tree(pid)
    finally:
        proc.wait(timeout=90)

    run_id = _latest_run_id(tmp_path)
    recovered, recovered_proc = _run(
        "recover", tmp_path, run_id=run_id, visible_refs="")
    view = recovered.get("view") or {}

    assert recovered.get("ok"), (recovered, recovered_proc.stdout)
    assert recovered["view"]["candidate"]["chars"] > 0
    assert recovered["view"]["display_state"] in {"candidate", "pending_review"}
    assert all(step["status"] == "succeeded" for step in recovered["view"]["steps"])
    assert _marker(tmp_path) >= 1, "恢复后写作阶段必须真正跑完"

    conn = sqlite3.connect(str(_task_db(tmp_path)))
    try:
        row = conn.execute(
            "SELECT status, worker_pid, attempt FROM generation_task WHERE task_id=?",
            (str(recovered["view"]["steps"][1]["task_id"]),)).fetchone()
    finally:
        conn.close()
    assert row is not None and row[0] == "succeeded" and row[2] >= 2, row

    (tmp_path / "kill-recovery.json").write_text(json.dumps({
        "killed_pid": pid,
        "killed_task_id": task_id,
        "run_id": run_id,
        "recovered_writing_task_id": recovered["view"]["steps"][1]["task_id"],
        "recovered_writing_attempt": row[2],
        "recovered_writing_worker_pid": row[1],
        "stage2_calls": _marker(tmp_path),
        "recovered_display_state": view.get("display_state"),
        "submit_report": json.loads(report_path.read_text(encoding="utf-8")),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_save_failure_then_recover_does_not_call_model_again(tmp_path):
    failed, _ = _run("submit", tmp_path, fail_save_after="writing")
    assert failed.get("ok") is False
    assert _marker(tmp_path) == 1

    run_id = _latest_run_id(tmp_path)
    recovered, _ = _run("recover", tmp_path, run_id=run_id, visible_refs="")

    assert recovered.get("ok"), recovered
    assert recovered["view"]["candidate"]["chars"] > 0
    assert _marker(tmp_path) == 1, "已成功的写作任务不得重跑模型"


def test_repeated_recover_keeps_one_candidate(tmp_path):
    first, _ = _run("submit", tmp_path)
    assert first.get("ok"), first
    run_id = first["view"]["run_id"]
    writing_id = first["view"]["candidate"]["writing_task_id"]
    chars = first["view"]["candidate"]["chars"]

    for _ in range(2):
        again, _ = _run("recover", tmp_path, run_id=run_id)
        assert again.get("ok"), again
        assert again["view"]["candidate"]["writing_task_id"] == writing_id
        assert again["view"]["candidate"]["chars"] == chars

    conn = sqlite3.connect(str(tmp_path / "runs.sqlite3"))
    try:
        runs = conn.execute("SELECT COUNT(*) FROM team_workflow_run").fetchone()[0]
    finally:
        conn.close()
    assert runs == 1
    assert _marker(tmp_path) == 1


def test_cancel_then_late_result_does_not_resurrect(tmp_path):
    proc, _ = _start("submit", tmp_path, stage2_sleep=30)
    running = _wait_running(tmp_path, '"role_id": "writing"')
    task_id = str(running["task_id"])

    cancelled, _ = _run("cancel-task", tmp_path, task_id=task_id)
    assert cancelled.get("ok"), cancelled
    proc.wait(timeout=90)

    run_dir = tmp_path / "tasks" / "generation-tasks" / task_id
    late = run_dir / "result.json"
    late.parent.mkdir(parents=True, exist_ok=True)
    late.write_text(json.dumps({
        "success": True, "article": "# late write", "pmids": [111]}),
        encoding="utf-8")

    status, _ = _run("status-task", tmp_path, task_id=task_id)
    row = status.get("row") or {}
    assert row.get("status") in {"cancelled", "canceled"}, row
    # 迟到写入不能把已取消的任务重新变成"有结果可复用"。
    assert not row.get("result_available"), row

    conn = sqlite3.connect(str(_task_db(tmp_path)))
    try:
        db_row = conn.execute(
            "SELECT status, result_path, result_sha256 FROM generation_task "
            "WHERE task_id=?", (task_id,)).fetchone()
    finally:
        conn.close()
    assert db_row is not None and db_row[0] == "cancelled", db_row
    assert not db_row[1] and not db_row[2], "取消后不得再挂结果文件"
