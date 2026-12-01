"""AI 服务异步任务管理（阶段一·举措5）

将耗时的 LLM 任务（科普文章生成 / 一日饮食方案 / 食材菜谱推荐 / 个性化运动方案 /
营养分析等）从 FastAPI 事件循环卸载到受控线程池执行，避免同步 LLM 调用阻塞整个服务：

1. 通用异步任务接口：
   - POST /api/v1/tasks/submit     → 立即返回 task_id
   - GET  /api/v1/tasks/{task_id}  → 轮询进度与结果
2. 现有长任务端点统一经 run_in_thread 卸载（等价 asyncio.to_thread，但线程数受控）

线程池大小 = MAX_LLM_CONCURRENCY（默认 5），与 LLM 并发上限对齐，
防止并发请求打爆本地 Ollama / 云端 DeepSeek。

状态机：PENDING → RUNNING → SUCCESS / FAILED
"""

import asyncio
import contextvars
import functools
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

from config.settings import settings
from utils.log_config import get_logger

logger = get_logger("async_task")

_MAX_RETAINED_TASKS = 200
_MAX_WORKERS = max(2, getattr(settings, "MAX_LLM_CONCURRENCY", 5))
# 有界准入：容量 = 工作线程数 + 排队上限。队列满时立刻/限时失败，
# 不再像无界队列那样把请求无限留在内存里（2026-11-14）。
_QUEUE_MAX = max(0, getattr(settings, "AI_TASK_QUEUE_MAX", 50))
_QUEUE_TIMEOUT = max(0.0, getattr(settings, "AI_TASK_QUEUE_TIMEOUT", 5.0))


class TaskQueueFullError(RuntimeError):
    """线程池 + 队列都已满，且未等待（立即拒绝）。

    单独成类是为了让 FastAPI 能把它映射成 503 + ``AI_QUEUE_FULL``，
    与"模型超时""参数错误"区分开 —— 调用方据此决定重试还是降级。
    """

    code = "AI_QUEUE_FULL"


class TaskQueueTimeoutError(RuntimeError):
    """等待队列空位超时（等待了但仍然没有空位）。"""

    code = "AI_QUEUE_TIMEOUT"


class AsyncTaskService:
    """线程池任务管理：提交即返回 task_id，后台线程执行并登记状态"""

    def __init__(self, max_workers: Optional[int] = None,
                 queue_max: Optional[int] = None,
                 queue_timeout: Optional[float] = None) -> None:
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._max_workers = max(1, int(max_workers or _MAX_WORKERS))
        self._queue_max = max(0, int(_QUEUE_MAX if queue_max is None else queue_max))
        self._queue_timeout = max(
            0.0, float(_QUEUE_TIMEOUT if queue_timeout is None else queue_timeout))
        # BoundedSemaphore 同时约束"运行中 + 排队中"的总数：
        # 信号量没有空位 = 线程全忙且排队已达上限。
        self._capacity = threading.BoundedSemaphore(
            self._max_workers + self._queue_max)
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="ai-task",
        )
        # 持久化（T6）：内存仍是热路径，库是"重启后还在"的底账。
        # 初始化失败不能让服务起不来 —— 降级为纯内存并告警。
        self._store = None
        try:
            from tasks.background_store import BackgroundTaskStore
            self._store = BackgroundTaskStore()
            # 上次进程遗留的 PENDING/RUNNING 标成 UNCERTAIN：
            # 我们不知道它跑完没有，不能假装失败（会让用户以为可安全重试）
            self._store.mark_interrupted_as_uncertain()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"后台任务持久化不可用，降级为纯内存：{e}")

    # ---------------- 对外接口 ----------------

    def submit(self, task_type: str, fn: Callable, *args, **kwargs) -> str:
        """提交任务到后台线程池，立即返回 task_id。

        准入是**非阻塞**的：没有空位就立刻抛 ``TaskQueueFullError``（→503），
        不在请求线程里干等。需要等一会儿的调用方用 ``run_in_thread``，
        它会按 ``AI_TASK_QUEUE_TIMEOUT`` 限时等待。
        """
        self._acquire_slot(0.0, task_type)
        task_id = self._new_task_id()
        try:
            self._enqueue(task_id, task_type, fn, args, kwargs)
        except BaseException:
            # 入池失败（如线程池已关闭）：把刚占的槽还回去，避免容量泄漏
            self._release_slot()
            raise
        return task_id

    def submit_workflow(self, workflow, owner: str = "local", *,
                        resume: bool = True, lease_ttl: float = 60.0) -> str:
        """提交一个**有阶段**的工作流（T6）。

        与 `submit(fn)` 的区别：失败后可以接着跑，不用从头。
        每完成一个阶段就把产物写进检查点；重试时已完成的阶段直接复用。

        @param workflow  tasks.workflow.Workflow
        @param owner     worker 标识，用于租约（同一任务只允许一个 owner 跑）
        @param resume    True 时复用检查点
        """
        from tasks.checkpoint_store import CheckpointStore
        from tasks.workflow import WorkflowRunner

        self._acquire_slot(0.0, workflow.task_type)
        task_id = self._new_task_id()
        if self._store is None:
            # 没有持久化就没有租约和检查点 —— 退化成普通任务，但仍能跑
            logger.warning("持久化不可用，工作流将以无检查点模式运行")
            try:
                self._enqueue(task_id, workflow.task_type, _run_workflow_no_checkpoint,
                              (workflow,), {})
            except BaseException:
                self._release_slot()
                raise
            return task_id

        runner = WorkflowRunner(
            task_id, workflow,
            store=self._store,
            ckpt=CheckpointStore(self._store.db_path),
            owner=owner,
            lease_ttl=lease_ttl,
        )
        # 把成本快照塞进 kwargs，让 _run 完成后能记录
        try:
            self._enqueue(task_id, workflow.task_type, runner.execute, (resume,), {})
        except BaseException:
            self._release_slot()
            raise
        return task_id

    def _new_task_id(self) -> str:
        return f"task-{uuid.uuid4().hex[:12]}"

    def _enqueue(self, task_id: str, task_type: str, fn: Callable,
                 args: tuple, kwargs: dict) -> None:
        with self._lock:
            self._tasks[task_id] = {
                "task_id": task_id,
                "type": task_type,
                "status": "PENDING",
                "message": "任务已提交，等待线程池调度",
                "submit_time": time.time(),
                "finish_time": None,
                "elapsed_ms": None,
            }
            self._trim_locked()
            snapshot = dict(self._tasks[task_id])
        self._persist(snapshot)
        logger.info(f"异步任务已提交 task_id={task_id} type={task_type}")
        try:
            future = self._executor.submit(self._run, task_id, fn, args, kwargs)
        except Exception as e:  # noqa: BLE001
            self._update(task_id, status="FAILED", message="任务入池失败",
                         error=str(e), finish_time=time.time())
            raise
        # 排队中的任务被 shutdown(cancel_futures=True) 取消时 _run 不会执行，
        # 容量必须在这里归还，否则信号量会永久少一个槽。
        future.add_done_callback(
            lambda f: self._release_slot() if f.cancelled() else None)

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        """查询任务状态（返回快照副本，防止外部修改内部状态）。

        内存里没有时回落查库 —— 否则进程重启后所有历史任务都变成"不存在"，
        用户分不清是"从来没提交过"还是"服务重启把它弄丢了"。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task:
                return dict(task)
        if self._store:
            try:
                return self._store.get(task_id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"查询持久化任务失败 task_id={task_id}: {e}")
        return None

    def list_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        """最近任务列表（按提交时间倒序）"""
        with self._lock:
            items = [dict(t) for t in self._tasks.values()]
        items.sort(key=lambda t: t.get("submit_time", 0), reverse=True)
        return items[:limit]

    def shutdown(self) -> None:
        """关闭线程池（应用退出时调用）"""
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ---------------- 准入控制 ----------------

    def _acquire_slot(self, timeout: float, task_type: str = "") -> None:
        """占用一个"运行或排队"名额；超时/无空位抛可区分异常。"""
        if timeout and timeout > 0:
            if not self._capacity.acquire(timeout=timeout):
                raise TaskQueueTimeoutError(
                    f"AI 任务队列已满，等待 {timeout:.1f}s 仍无空位"
                    f"（运行 {self._max_workers}，排队上限 {self._queue_max}）")
            return
        if not self._capacity.acquire(blocking=False):
            raise TaskQueueFullError(
                f"AI 任务队列已满，拒绝接收新任务 type={task_type or 'unknown'}"
                f"（运行 {self._max_workers}，排队上限 {self._queue_max}）")

    def _release_slot(self) -> None:
        try:
            self._capacity.release()
        except ValueError:  # 已满额（重复释放）时不让清理路径再抛错
            pass

    # ---------------- 内部实现 ----------------

    def _run(self, task_id: str, fn: Callable, args: tuple, kwargs: dict) -> None:
        try:
            self._run_task(task_id, fn, args, kwargs)
        finally:
            self._release_slot()

    def _run_task(self, task_id: str, fn: Callable, args: tuple, kwargs: dict) -> None:
        self._update(task_id, status="RUNNING", message="任务执行中...", start_time=time.time())
        start = time.time()
        try:
            result = fn(*args, **kwargs)
            elapsed_ms = round((time.time() - start) * 1000, 1)
            with self._lock:
                task = self._tasks.get(task_id)
                if task:
                    task.update(
                        status="SUCCESS", message="任务执行成功",
                        result=result, finish_time=time.time(), elapsed_ms=elapsed_ms,
                    )
            self._persist_by_id(task_id)
            logger.info(f"异步任务完成 task_id={task_id} elapsed_ms={elapsed_ms}")
        except Exception as e:
            elapsed_ms = round((time.time() - start) * 1000, 1)
            logger.exception(f"异步任务失败 task_id={task_id}")
            with self._lock:
                task = self._tasks.get(task_id)
                if task:
                    task.update(
                        status="FAILED", message="任务执行失败",
                        error=str(e), finish_time=time.time(), elapsed_ms=elapsed_ms,
                    )
            self._persist_by_id(task_id)

    def _update(self, task_id: str, **fields) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.update(fields)
            snapshot = dict(task)
        self._persist(snapshot)

    def _persist(self, snapshot: Dict[str, Any]) -> None:
        """写持久化底账。失败只告警 —— 不能让存储问题拖垮任务本身。"""
        if not self._store or not snapshot:
            return
        try:
            self._store.upsert(snapshot)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"持久化任务失败 task_id={snapshot.get('task_id')}: {e}")

    def _persist_by_id(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            snapshot = dict(task) if task else None
        self._persist(snapshot)

    def _trim_locked(self) -> None:
        """容量控制：仅清理已完成任务，运行中任务不受影响（调用方需持有锁）"""
        if len(self._tasks) <= _MAX_RETAINED_TASKS:
            return
        done = [k for k, v in self._tasks.items()
                if v.get("status") in ("SUCCESS", "FAILED")]
        overflow = len(self._tasks) - _MAX_RETAINED_TASKS
        for key in done[:overflow]:
            del self._tasks[key]


def _run_workflow_no_checkpoint(workflow, resume: bool = True):
    """持久化不可用时的降级执行：跑完所有阶段，但没有检查点。

    没有租约也没有断点 —— 失败了就得从头来。这比整个任务跑不了要好，
    但调用方应该知道降级了（日志里有 warning）。
    """
    ctx = {}
    for stage in workflow.stages:
        ctx[stage.name] = stage.run(ctx)
    return ctx


async_task_service = AsyncTaskService()


async def run_in_thread(fn: Callable, *args, **kwargs) -> Any:
    """将阻塞调用卸载到受控线程池执行。

    等价于 asyncio.to_thread，但复用 AI 服务的受控线程池，
    并发上限与 MAX_LLM_CONCURRENCY 对齐，避免并发请求打爆模型服务。

    **必须 ``copy_context()``**（本函数存在过的最严重 bug）
    -----------------------------------------------
    ``loop.run_in_executor`` **不会**像标准库 ``asyncio.to_thread`` 那样自动
    传播 contextvars。漏掉这一步时：

    1. 中间件在请求 task 里 ``start_trace()`` → ``_current_trace_fields``
       被 set 成一个 dict（trace bucket）；
    2. ``orchestrator.chat`` 在线程池线程里跑，而**新线程的 contextvar 是
       默认值 None**（线程不继承创建者线程的 context）；
    3. orchestrator 内所有 ``add_trace_fields(...)`` 的第一行就是
       ``if bucket is None: return`` —— 于是**全部静默返回**；
    4. 中间件 ``end_trace`` 只拿到自己传的基础字段，provider / route /
       guard_* / ctx_* / flywheel_* **一个都不剩**。

    后果：整套治理体系（P0-2 指标、P1-2 评测归因、P1-4 飞轮留痕、
    P2-2 上下文留痕）在真实链路上全部失效，而**所有单元测试都直接调
    ``end_trace``，所以一路全绿**。trace 看起来在工作（有记录、有 ID），
    只是里面什么都没有 —— 典型的静默失败。

    修法与标准库 ``asyncio.to_thread`` 一致：把当前 context 复制一份带进
    线程。每个请求复制的是各自请求时刻的 context，bucket 是不同的 dict
    对象，因此并发安全；线程池线程本身的 context 不受影响。
    """
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    label = getattr(fn, "__name__", "thread")

    # 准入等待放到默认线程池里执行：既不阻塞事件循环，又能按
    # AI_TASK_QUEUE_TIMEOUT 限时等待；等不到就抛 TaskQueueTimeoutError（→503）。
    timeout_s = async_task_service._queue_timeout
    if timeout_s > 0:
        await loop.run_in_executor(
            None, functools.partial(async_task_service._acquire_slot, timeout_s, label))
    else:
        async_task_service._acquire_slot(0.0, label)

    def _call_and_release():
        try:
            return ctx.run(fn, *args, **kwargs)
        finally:
            async_task_service._release_slot()

    try:
        fut = loop.run_in_executor(
            async_task_service._executor,
            _call_and_release,
        )
    except BaseException:
        # 线程池已关闭等异常：入池都没成功，归还刚占的槽
        async_task_service._release_slot()
        raise
    return await fut
