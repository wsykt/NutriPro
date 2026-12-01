# -*- coding: utf-8 -*-
"""长任务登记/单飞/取消/恢复的单测。

真正的生成用子进程跑（父进程只能杀、不能中断线程），所以这里用一个
可控的假执行器验证"父进程侧"的契约：并发只跑一份、取消真的杀进程并丢弃结果、
重启遗留任务一定落终态、超时和模型失败错误码不同。

真实流水线的杀进程/取消演练见 docs/215（手工演练，不在单测里）。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from services import generation_tasks as gt


FAKE_RUNNER = r'''
import json, os, sys, time
from pathlib import Path

job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
flags = Path(os.environ.get("FAKE_RUNNER_FLAG_DIR", ""))
(flags / "started").write_text("1", encoding="utf-8")
slow = flags / "slow"
if slow.exists():
    time.sleep(float(slow.read_text(encoding="utf-8").strip() or "1.5"))
if (flags / "fail").exists():
    Path(job["result_path"]).write_text(
        json.dumps({"error": "fake model failed"}, ensure_ascii=False), encoding="utf-8")
    print("fake model failed")
    sys.exit(2)
Path(job["result_path"]).write_text(
    json.dumps({"article": "fake article body", "checkpoint_id": "cp-fake"},
               ensure_ascii=False),
    encoding="utf-8")
'''


@pytest.fixture()
def env(tmp_path, monkeypatch):
    flags = tmp_path / "flags"
    flags.mkdir()
    monkeypatch.setenv("FAKE_RUNNER_FLAG_DIR", str(flags))
    runner = tmp_path / "fake_runner.py"
    runner.write_text(FAKE_RUNNER, encoding="utf-8")
    store = gt.GenerationTaskStore(db_path=str(tmp_path / "tasks.db"))
    service = gt.GenerationTaskService(
        store=store,
        runner_cmd=[os.sys.executable, str(runner)],
        result_root=str(tmp_path / "results"),
        poll_interval=0.05,
        heartbeat_interval=0.1,
        timeout=10,
    )
    return {
        "store": store,
        "service": service,
        "flags": flags,
        "tmp": tmp_path,
        "runner": runner,
    }


def _wait_status(store, task_id, statuses, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = store.get(task_id)
        if row and row["status"] in statuses:
            return row
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在 {timeout}s 内进入 {statuses}，"
                         f"当前={store.get(task_id)}")


def _run_in_thread(service, task_id, topic="维生素D", persona="普通人", keywords=None):
    box = {}

    def _target():
        try:
            box["result"] = service.run_mother_draft(
                task_id, topic=topic, group=persona, persona=persona,
                keywords=keywords or [],
            )
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    return thread, box


def test_same_task_concurrent_submit_runs_only_once(env):
    service, store = env["service"], env["store"]
    (env["flags"] / "slow").write_text("1.0", encoding="utf-8")

    thread, box = _run_in_thread(service, "task-dup")
    _wait_status(store, "task-dup", {gt.ST_RUNNING}, timeout=5)

    with pytest.raises(gt.TaskAlreadyRunning):
        service.run_mother_draft("task-dup", topic="维生素D", group="普通人",
                                 persona="普通人", keywords=[])
    thread.join(timeout=10)

    row = store.get("task-dup")
    assert row["status"] == gt.ST_SUCCEEDED
    assert box["result"]["status"] == gt.ST_SUCCEEDED
    # 只产生一个 attempt 目录：没有第二份生成
    runs = list(Path(env["tmp"] / "results" / "task-dup").glob("attempt-*"))
    assert len(runs) == 1


def test_same_input_after_success_replays_without_regenerating(env):
    service, store = env["service"], env["store"]
    first = service.run_mother_draft("task-replay", topic="维生素D", group="普通人",
                                     persona="普通人", keywords=[])
    (env["flags"] / "fail").write_text("1", encoding="utf-8")  # 若真的重跑就一定失败
    second = service.run_mother_draft("task-replay", topic="维生素D", group="普通人",
                                      persona="普通人", keywords=[])
    assert first["replayed"] is False
    assert second["replayed"] is True
    assert second["result"]["article"] == "fake article body"
    assert store.get("task-replay")["attempt"] == 1


def test_same_task_different_input_is_conflict(env):
    service = env["service"]
    service.run_mother_draft("task-conflict", topic="维生素D", group="普通人",
                             persona="普通人", keywords=[])
    with pytest.raises(gt.TaskInputConflict):
        service.run_mother_draft("task-conflict", topic="钙片", group="普通人",
                                 persona="普通人", keywords=[])


def test_cancel_kills_child_and_discards_result(env):
    service, store = env["service"], env["store"]
    (env["flags"] / "slow").write_text("3.0", encoding="utf-8")
    thread, box = _run_in_thread(service, "task-cancel")
    row = _wait_status(store, "task-cancel", {gt.ST_RUNNING}, timeout=5)
    worker_pid = row["worker_pid"]
    assert worker_pid and gt._pid_alive(worker_pid)

    cancelled = service.cancel("task-cancel")
    thread.join(timeout=10)

    assert isinstance(box.get("error"), gt.TaskCancelled)
    final = store.get("task-cancel")
    assert final["status"] == gt.ST_CANCELLED
    assert final["error_code"] == gt.ERR_CANCELLED
    assert final["result_path"] is None
    assert not gt._pid_alive(worker_pid)
    run_dir = Path(env["tmp"] / "results" / "task-cancel" / "attempt-1")
    assert not (run_dir / "result.json").exists()
    assert cancelled["status"] in (gt.ST_CANCEL_REQUESTED, gt.ST_CANCELLED)


def test_cancel_wins_over_late_success_commit(env):
    """取消先落地后，即使子进程已经产出结果也不得提交成功。"""
    store = env["store"]
    store.claim("task-race", gt.TASK_TYPE_MOTHER_DRAFT, "hash", {"topic": "x"})
    store.mark_running("task-race", 123456)
    assert store.mark_cancel_requested("task-race") is True
    assert store.finalize_success("task-race", "/tmp/none.json", "sha") is False
    assert store.finalize_terminal("task-race", gt.ST_CANCELLED, gt.ERR_CANCELLED,
                                   "user_cancelled", (gt.ST_CANCEL_REQUESTED,)) is True
    assert store.get("task-race")["status"] == gt.ST_CANCELLED


def test_restart_without_result_marks_interrupted(env):
    store = env["store"]
    store.claim("task-restart", gt.TASK_TYPE_MOTHER_DRAFT, "hash", {"topic": "x"})
    store.mark_running("task-restart", 999999)
    # 伪造成"上一个进程登记的任务"：不同实例 + 心跳已过期
    conn = store._conn()
    conn.execute(
        "UPDATE generation_task SET owner_pid=?, owner_started_at=?, "
        "owner_instance_id=?, heartbeat_at=? WHERE task_id=?",
        (999998, 1.0, "prev-instance", 1.0, "task-restart"))
    conn.commit()
    conn.close()

    fresh = gt.GenerationTaskService(
        store=store, runner_cmd=[os.sys.executable, str(env["runner"])],
        result_root=str(env["tmp"] / "results"), timeout=5,
    )
    assert {"task_id": "task-restart", "status": gt.ST_INTERRUPTED} in fresh.recovered
    row = store.get("task-restart")
    assert row["status"] == gt.ST_INTERRUPTED
    assert row["terminal_reason"] == "service_restart_before_result_committed"
    view = fresh.status("task-restart")
    assert view["retryable"] is True
    assert view["action"] == gt.ACT_RETRY_SAME_TASK


def test_restart_with_complete_result_recovers_as_success_and_replays(env):
    store = env["store"]
    payload = {"topic": "维生素D", "group": "普通人", "persona": "普通人",
               "keywords": [], "food_ids": []}
    seeded = {"task_type": gt.TASK_TYPE_MOTHER_DRAFT, **payload}
    store.claim("task-rec", gt.TASK_TYPE_MOTHER_DRAFT, gt.fingerprint(seeded), seeded)
    store.mark_running("task-rec", 999999)
    run_dir = Path(env["tmp"] / "results" / "task-rec" / "attempt-1")
    run_dir.mkdir(parents=True)
    (run_dir / "result.json").write_text(
        json.dumps({"article": "recovered body"}, ensure_ascii=False), encoding="utf-8")
    conn = store._conn()
    conn.execute(
        "UPDATE generation_task SET owner_pid=?, owner_started_at=?, "
        "owner_instance_id=?, heartbeat_at=? WHERE task_id=?",
        (999998, 1.0, "prev-instance", 1.0, "task-rec"))
    conn.commit()
    conn.close()

    fresh = gt.GenerationTaskService(
        store=store, runner_cmd=[os.sys.executable, str(env["runner"])],
        result_root=str(env["tmp"] / "results"), timeout=5,
    )
    row = store.get("task-rec")
    assert row["status"] == gt.ST_SUCCEEDED
    assert row["recovered"] == 1
    assert fresh.status("task-rec")["action"] == gt.ACT_REUSE_RESULT

    (env["flags"] / "fail").write_text("1", encoding="utf-8")
    replay = fresh.run_mother_draft("task-rec", topic="维生素D", group="普通人",
                                    persona="普通人", keywords=[])
    assert replay["replayed"] is True
    assert replay["recovered"] is True
    assert replay["result"]["article"] == "recovered body"


def test_restart_with_cancel_requested_marks_cancelled(env):
    store = env["store"]
    store.claim("task-cr", gt.TASK_TYPE_MOTHER_DRAFT, "hash", {"topic": "x"})
    store.mark_running("task-cr", 999999)
    store.mark_cancel_requested("task-cr")
    conn = store._conn()
    conn.execute(
        "UPDATE generation_task SET owner_pid=?, owner_started_at=?, "
        "owner_instance_id=?, heartbeat_at=? WHERE task_id=?",
        (999998, 1.0, "prev-instance", 1.0, "task-cr"))
    conn.commit()
    conn.close()
    fresh = gt.GenerationTaskService(
        store=store, result_root=str(env["tmp"] / "results"), timeout=5,
    )
    assert store.get("task-cr")["status"] == gt.ST_CANCELLED


def test_execution_timeout_is_distinct_from_model_failure(env):
    """超时与模型失败必须区分开，且判定不依赖墙钟快慢。

    墙钟做法在机器负载高时会把"子进程还没起来"误判成"执行超时"（本测试曾在
    3300 条全量里因此挂掉）。这里改为：
      * 注入可控时钟，只控制超时判定；
      * 子进程写下 ``started`` 标记作为"已就绪"事件，时钟等它出现后才越过 deadline；
      * 模型失败一路让时钟恒定 0（deadline 永不越过），只能由退出码判为失败。
    """
    store = env["store"]
    started = env["flags"] / "started"

    def _service(clock):
        return gt.GenerationTaskService(
            store=store, runner_cmd=[os.sys.executable, str(env["runner"])],
            result_root=str(env["tmp"] / "results"),
            poll_interval=0.02, heartbeat_interval=0.1, timeout=0.4,
            clock=clock,
        )

    def _wait_started(timeout=30.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if started.exists():
                return
            time.sleep(0.01)
        raise AssertionError("假执行器 30s 内未启动")

    # 1) 执行超时：子进程就绪后时钟才跳到 deadline 之后
    ready = {"value": False}

    def timeout_clock():
        if not ready["value"]:
            _wait_started()
            ready["value"] = True
            return 0.0
        return 1000.0

    service = _service(timeout_clock)
    (env["flags"] / "slow").write_text("3.0", encoding="utf-8")
    with pytest.raises(gt.TaskExecutionTimeout):
        service.run_mother_draft("task-timeout", topic="维生素D", group="普通人",
                                 persona="普通人", keywords=[])
    row = store.get("task-timeout")
    assert row["status"] == gt.ST_FAILED
    assert row["error_code"] == gt.ERR_EXECUTION_TIMEOUT
    assert store.get("task-timeout")["stage"] == "timeout"

    # 2) 模型失败：时钟恒 0，deadline 永不越过，只能靠退出码区分
    (env["flags"] / "slow").unlink()
    started.unlink()
    (env["flags"] / "fail").write_text("1", encoding="utf-8")
    model_service = _service(lambda: 0.0)
    with pytest.raises(gt.GenerationFailed):
        model_service.run_mother_draft("task-model", topic="维生素D", group="普通人",
                                       persona="普通人", keywords=[])
    row = store.get("task-model")
    assert row["status"] == gt.ST_FAILED
    assert row["error_code"] == gt.ERR_MODEL_FAILED


def test_queue_timeout_marks_failed_before_running(env, monkeypatch):
    from services import async_task_service as ats

    monkeypatch.setattr(ats.async_task_service, "_queue_timeout", 0.01)
    monkeypatch.setattr(ats.async_task_service, "_capacity", threading.BoundedSemaphore(0))
    service, store = env["service"], env["store"]
    with pytest.raises(ats.TaskQueueTimeoutError):
        service.run_mother_draft("task-queue", topic="维生素D", group="普通人",
                                 persona="普通人", keywords=[])
    row = store.get("task-queue")
    assert row["status"] == gt.ST_FAILED
    assert row["error_code"] == gt.ERR_QUEUE_TIMEOUT


def _seed_foreign_running(store, task_id, *, heartbeat_age, instance_id="other-instance",
                          owner_pid=None, owner_host=None):
    store.claim(task_id, gt.TASK_TYPE_MOTHER_DRAFT, "hash", {"topic": "x"})
    store.mark_running(task_id, worker_pid=999999)
    conn = store._conn()
    try:
        conn.execute(
            "UPDATE generation_task SET owner_pid=?, owner_started_at=?, owner_instance_id=?, "
            "owner_host=?, heartbeat_at=? WHERE task_id=?",
            (os.getpid() if owner_pid is None else owner_pid, 1.0,
             instance_id, gt._OWNER_HOST if owner_host is None else owner_host,
             time.time() - heartbeat_age, task_id),
        )
        conn.commit()
    finally:
        conn.close()


def test_stale_heartbeat_is_recovered_even_if_pid_is_alive(env):
    """PID 复用/跨机同号 PID 不能阻止恢复：心跳过期即视为持有者失联。"""
    store = env["store"]
    _seed_foreign_running(store, "task-pid-reuse", heartbeat_age=3600,
                          owner_pid=os.getppid() or os.getpid())
    assert gt._pid_alive(store.get("task-pid-reuse")["owner_pid"])

    gt.GenerationTaskService(store=store, result_root=str(env["tmp"] / "results"), timeout=5)

    row = store.get("task-pid-reuse")
    assert row["status"] == gt.ST_INTERRUPTED
    assert row["terminal_reason"] == "service_restart_before_result_committed"


def test_fresh_heartbeat_from_another_instance_is_not_stolen(env):
    """另一个 worker 仍在心跳：即使 PID 不是本进程，也不能抢它的任务。"""
    store = env["store"]
    _seed_foreign_running(store, "task-other-live", heartbeat_age=0)

    gt.GenerationTaskService(store=store, result_root=str(env["tmp"] / "results"), timeout=5)

    assert store.get("task-other-live")["status"] == gt.ST_RUNNING


def test_own_instance_row_is_skipped(env):
    store = env["store"]
    _seed_foreign_running(store, "task-own", heartbeat_age=3600,
                          instance_id=gt._OWNER_INSTANCE_ID)

    gt.GenerationTaskService(store=store, result_root=str(env["tmp"] / "results"), timeout=5)

    assert store.get("task-own")["status"] == gt.ST_RUNNING


def test_legacy_row_without_instance_id_falls_back_to_heartbeat(env):
    store = env["store"]
    _seed_foreign_running(store, "task-legacy", heartbeat_age=3600, instance_id=None)

    gt.GenerationTaskService(store=store, result_root=str(env["tmp"] / "results"), timeout=5)

    assert store.get("task-legacy")["status"] == gt.ST_INTERRUPTED


def test_cancel_with_stale_lease_finalizes_without_supervisor(env):
    store = env["store"]
    service = gt.GenerationTaskService(
        store=store, result_root=str(env["tmp"] / "results"), timeout=5)
    # 服务启动后再造遗留行，避免构造时的 recover_stale 先把任务判成 interrupted
    _seed_foreign_running(store, "task-cancel-stale", heartbeat_age=3600)

    service.cancel("task-cancel-stale")

    row = store.get("task-cancel-stale")
    assert row["status"] == gt.ST_CANCELLED
    assert row["error_message"] == "user_cancelled_no_supervisor"


def test_generation_store_busy_timeout_is_configurable(tmp_path, monkeypatch):
    monkeypatch.setenv("GENERATION_TASK_DB_BUSY_TIMEOUT_MS", "20000")
    store = gt.GenerationTaskStore(db_path=str(tmp_path / "tasks.db"))

    conn = store._conn()
    try:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 20000
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


# ---------------- 路由层：文章归属作用域 ----------------

def _router_client(monkeypatch, service):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routers.generation_tasks as rg

    monkeypatch.setattr(rg, "get_generation_task_service", lambda: service)
    app = FastAPI()
    app.include_router(rg.router)
    return TestClient(app)


def _seed_task(service, task_id, article_id):
    # 只落台账，不跑子进程：路由测试关心的是作用域判定，不是执行。
    claim = service.store.claim(
        task_id, gt.TASK_TYPE_MOTHER_DRAFT, f"hash-{task_id}",
        {"topic": "维生素D"}, article_id=article_id)
    assert claim.kind == "claimed"


def test_foreign_article_sees_same_404_as_missing_task(env, monkeypatch):
    service = env["service"]
    _seed_task(service, "mine", 74)
    _seed_task(service, "theirs", 75)
    client = _router_client(monkeypatch, service)

    foreign = client.get("/api/v1/articles/mother-draft/tasks/theirs",
                         headers={"X-Article-Id": "74"})
    missing = client.get("/api/v1/articles/mother-draft/tasks/none",
                         headers={"X-Article-Id": "74"})
    assert foreign.status_code == 404
    assert foreign.json() == missing.json()
    # 不泄露任务是否存在，也不回显 task_id
    assert "theirs" not in foreign.text

    ok = client.get("/api/v1/articles/mother-draft/tasks/mine",
                    headers={"X-Article-Id": "74"})
    assert ok.status_code == 200
    assert ok.json()["data"]["task_id"] == "mine"

    no_scope = client.get("/api/v1/articles/mother-draft/tasks/mine")
    assert no_scope.status_code == 400
    assert no_scope.json()["detail"] == "ARTICLE_SCOPE_REQUIRED"


def test_task_list_cannot_enumerate_other_articles(env, monkeypatch):
    service = env["service"]
    _seed_task(service, "mine", 74)
    _seed_task(service, "theirs", 75)
    client = _router_client(monkeypatch, service)

    assert client.get("/api/v1/articles/mother-draft/tasks").status_code == 400

    scoped = client.get("/api/v1/articles/mother-draft/tasks",
                        headers={"X-Article-Id": "74"})
    assert scoped.status_code == 200
    ids = [item["task_id"] for item in scoped.json()["data"]["items"]]
    assert ids == ["mine"]


def test_cancel_foreign_article_is_not_found_and_leaves_task_untouched(env, monkeypatch):
    service = env["service"]
    _seed_task(service, "theirs", 75)
    client = _router_client(monkeypatch, service)

    resp = client.post("/api/v1/articles/mother-draft/tasks/theirs/cancel",
                       headers={"X-Article-Id": "74"})
    assert resp.status_code == 404
    assert resp.json()["detail"] == "TASK_NOT_FOUND"
    assert service.store.get("theirs")["status"] == gt.ST_QUEUED


def test_replay_with_foreign_article_scope_conflicts_instead_of_leaking(env):
    """拿别人的 task_id 配同样的输入重放，不能读到正文。"""
    service = env["service"]
    first = service.run_mother_draft(
        "task-scope", topic="维生素D", group="普通人", persona="普通人",
        article_id=75)
    assert first["status"] == "succeeded"
    assert first["result"]["article"] == "fake article body"

    replay = service.run_mother_draft(
        "task-scope", topic="维生素D", group="普通人", persona="普通人",
        article_id=75)
    assert replay.get("replayed") is True

    with pytest.raises(gt.TaskInputConflict):
        service.run_mother_draft(
            "task-scope", topic="维生素D", group="普通人", persona="普通人",
            article_id=74)
    # 不带 scope 的重放同样读不到带归属任务的内容
    with pytest.raises(gt.TaskInputConflict):
        service.run_mother_draft(
            "task-scope", topic="维生素D", group="普通人", persona="普通人")
    # 冲突路径不会把原任务内容带出来
    assert service.status("task-scope", article_id=74) is None


