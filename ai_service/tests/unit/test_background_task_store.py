# -*- coding: utf-8 -*-
"""后台长任务持久化（T6）。

背景：``AsyncTaskService`` 之前把任务登记在内存字典里，进程重启就全丢，
还有 200 条上限会静默淘汰。用户轮询一个正在跑的任务得到"任务不存在"，
分不清是"从来没提交过"还是"服务重启把它弄丢了"。

这组用例钉住三件事：
1. 任务状态真的落库（含结果 JSON 往返）
2. 重启时遗留的 PENDING/RUNNING 标成 UNCERTAIN，**不是 FAILED**
3. 标记动作幂等
"""

import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tasks.background_store import (  # noqa: E402
    BackgroundTaskStore,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    STATUS_UNCERTAIN,
)


@pytest.fixture()
def store(tmp_path):
    return BackgroundTaskStore(db_path=str(tmp_path / "bg.db"))


def task(task_id="t1", status=STATUS_PENDING, **extra):
    d = {"task_id": task_id, "type": "probe", "status": status, "submit_time": time.time()}
    d.update(extra)
    return d


class TestPersistence:
    def test_roundtrip(self, store):
        store.upsert(task("t1", STATUS_SUCCESS, result={"ok": True, "n": 7},
                          finish_time=time.time(), elapsed_ms=12.5))
        row = store.get("t1")
        assert row is not None
        assert row["status"] == STATUS_SUCCESS
        assert row["type"] == "probe", "对外沿用 AsyncTaskService 的字段名"
        assert row["result"] == {"ok": True, "n": 7}
        assert row["elapsed_ms"] == 12.5

    def test_missing_returns_none(self, store):
        assert store.get("nope") is None

    def test_unserializable_result_does_not_crash(self, store):
        """结果里有不可序列化的对象时，持久化不能把任务本身搞挂。"""
        store.upsert(task("t1", STATUS_SUCCESS, result={"fn": lambda x: x}))
        row = store.get("t1")
        assert row["status"] == STATUS_SUCCESS
        assert row["result"] == {"_unserializable": True}

    def test_upsert_updates_existing(self, store):
        store.upsert(task("t1", STATUS_PENDING))
        store.upsert(task("t1", STATUS_RUNNING, start_time=time.time()))
        row = store.get("t1")
        assert row["status"] == STATUS_RUNNING
        assert row["start_time"] is not None

    def test_list_recent_orders_by_submit_time(self, store):
        now = time.time()
        store.upsert(task("old", submit_time=now - 100))
        store.upsert(task("new", submit_time=now))
        items = store.list_recent(10)
        assert [i["task_id"] for i in items] == ["new", "old"]

    def test_list_respects_limit(self, store):
        for i in range(5):
            store.upsert(task(f"t{i}", submit_time=time.time() + i))
        assert len(store.list_recent(2)) == 2


class TestInterruptedRecovery:
    def test_running_and_pending_become_uncertain(self, store):
        store.upsert(task("run", STATUS_RUNNING))
        store.upsert(task("pend", STATUS_PENDING))
        store.upsert(task("done", STATUS_SUCCESS))
        store.upsert(task("fail", STATUS_FAILED))

        n = store.mark_interrupted_as_uncertain()

        assert n == 2
        assert store.get("run")["status"] == STATUS_UNCERTAIN
        assert store.get("pend")["status"] == STATUS_UNCERTAIN
        # 终态不能被改写：完成的还是完成，失败的还是失败
        assert store.get("done")["status"] == STATUS_SUCCESS
        assert store.get("fail")["status"] == STATUS_FAILED

    def test_uncertain_is_not_failed(self, store):
        """关键语义：不知道跑没跑完，不能标成 FAILED。

        标 FAILED 会让用户以为可以安全重试 —— 而任务可能已经写了一半产物，
        重试会造成重复写入。UNCERTAIN 才是诚实的。
        """
        store.upsert(task("run", STATUS_RUNNING))
        store.mark_interrupted_as_uncertain()
        assert store.get("run")["status"] != STATUS_FAILED

    def test_marking_is_idempotent(self, store):
        store.upsert(task("run", STATUS_RUNNING))
        assert store.mark_interrupted_as_uncertain() == 1
        assert store.mark_interrupted_as_uncertain() == 0, "已经 UNCERTAIN 的不该被重复计数"

    def test_message_explains_what_to_do(self, store):
        store.upsert(task("run", STATUS_RUNNING))
        store.mark_interrupted_as_uncertain()
        msg = store.get("run")["message"]
        assert "重启" in msg and "幂等" in msg, f"提示要能指导用户怎么办，实际：{msg}"
