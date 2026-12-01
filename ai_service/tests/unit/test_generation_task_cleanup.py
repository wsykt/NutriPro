# -*- coding: utf-8 -*-
"""长任务结果文件清理（docs/215 缺口 4）。

目标：终态任务的结果文件不能无限增长；但**终态行要保留**，
过期后同一 task_id 重试应得到明确的 RESULT_MISSING，而不是文件悄悄消失。
"""
from __future__ import annotations

import time
from pathlib import Path

from services import generation_tasks as gt


def _service(tmp_path):
    store = gt.GenerationTaskStore(db_path=str(tmp_path / "tasks.db"))
    return store, gt.GenerationTaskService(store=store, result_root=str(tmp_path / "results"))


def _terminal_task(store, tmp_path, task_id: str, age_days: float) -> Path:
    store.claim(task_id, gt.TASK_TYPE_MOTHER_DRAFT, f"hash-{task_id}", {"topic": task_id})
    store.mark_running(task_id, worker_pid=999999)
    result_path = tmp_path / "results" / task_id / "attempt-1" / "result.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text('{"article": "x"}', encoding="utf-8")
    assert store.finalize_success(task_id, str(result_path), "sha")
    conn = store._conn()
    try:
        conn.execute("UPDATE generation_task SET finished_at=? WHERE task_id=?",
                     (time.time() - age_days * 86400, task_id))
        conn.commit()
    finally:
        conn.close()
    return result_path


def test_expired_result_file_removed_row_kept(tmp_path):
    store, service = _service(tmp_path)
    old = _terminal_task(store, tmp_path, "old-task", 40)
    fresh = _terminal_task(store, tmp_path, "fresh-task", 1)

    stats = service.cleanup_expired()

    assert stats == {"rows": 1, "files": 1}
    assert not old.exists()
    assert fresh.exists()
    row = store.get("old-task")
    assert row is not None, "终态行必须保留，便于审计与明确报错"
    assert row["status"] == gt.ST_SUCCEEDED
    assert row["result_path"] is None
    assert store.get("fresh-task")["result_path"] is not None


def test_retention_zero_disables_cleanup(tmp_path):
    store, service = _service(tmp_path)
    old = _terminal_task(store, tmp_path, "old-task", 40)

    assert service.cleanup_expired(0) == {"rows": 0, "files": 0}
    assert old.exists()


def test_file_outside_result_root_is_not_deleted(tmp_path):
    store, service = _service(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")

    store.claim("outside-task", gt.TASK_TYPE_MOTHER_DRAFT, "hash", {"topic": "x"})
    store.mark_running("outside-task", worker_pid=999999)
    assert store.finalize_success("outside-task", str(outside), "sha")
    conn = store._conn()
    try:
        conn.execute("UPDATE generation_task SET finished_at=? WHERE task_id=?",
                     (time.time() - 40 * 86400, "outside-task"))
        conn.commit()
    finally:
        conn.close()

    stats = service.cleanup_expired()

    assert stats == {"rows": 0, "files": 0}
    assert outside.exists(), "result_root 之外的路径必须拒绝删除"
    assert store.get("outside-task")["result_path"] == str(outside)
