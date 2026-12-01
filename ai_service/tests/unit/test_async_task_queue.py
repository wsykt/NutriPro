"""AI 后台任务队列上限（docs/210 第 9 节）。

改造前 ThreadPoolExecutor 队列无界：模型慢时请求无限排队、不返回失败。
改造后容量 = 工作线程 + 排队上限，满了分别抛：
- TaskQueueFullError（立即拒绝，submit 路径）
- TaskQueueTimeoutError（等待超时，run_in_thread 路径）
两者都由 main.py 映射成 503 + 可区分的 code。
"""

import asyncio
import threading
import time

import pytest

import services.async_task_service as ats


def test_submit_rejects_immediately_when_capacity_exhausted():
    svc = ats.AsyncTaskService(max_workers=1, queue_max=0, queue_timeout=0)
    started = threading.Event()
    release = threading.Event()

    def block():
        started.set()
        release.wait(5)

    try:
        svc.submit("blocking", block)
        assert started.wait(2), "占位任务未启动"

        with pytest.raises(ats.TaskQueueFullError) as exc:
            svc.submit("rejected", lambda: None)
        assert exc.value.code == "AI_QUEUE_FULL"
    finally:
        release.set()
        svc.shutdown()


def test_run_in_thread_times_out_when_capacity_exhausted(monkeypatch):
    svc = ats.AsyncTaskService(max_workers=1, queue_max=0, queue_timeout=0.05)
    monkeypatch.setattr(ats, "async_task_service", svc)
    started = threading.Event()
    release = threading.Event()

    def block():
        started.set()
        release.wait(5)

    async def scenario():
        first = asyncio.create_task(ats.run_in_thread(block))
        loop = asyncio.get_running_loop()
        assert await loop.run_in_executor(None, started.wait, 2), "占位任务未启动"

        with pytest.raises(ats.TaskQueueTimeoutError) as exc:
            await ats.run_in_thread(lambda: None)
        assert exc.value.code == "AI_QUEUE_TIMEOUT"

        release.set()
        await first

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        svc.shutdown()


def test_slot_is_released_after_task_finishes():
    svc = ats.AsyncTaskService(max_workers=1, queue_max=0, queue_timeout=0)
    done = threading.Event()

    try:
        for _ in range(2):
            svc.submit("quick", lambda: done.set())
            assert done.wait(2), "任务未执行完成"
            done.clear()
            # 槽位在 _run 的 finally 里归还，可能略晚于任务体返回
            time.sleep(0.1)
    finally:
        svc.shutdown()
