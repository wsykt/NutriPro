# -*- coding: utf-8 -*-
"""带检查点的任务工作流（T6）。

把三块基础组件串起来
--------------------
前一轮做了检查点、租约、预算，但它们是三个孤立的能力。这里做编排：

    抢租约 → 读已完成阶段 → 逐阶段执行（存检查点）→ 续租心跳 → 完成清理

为什么需要"阶段"
----------------
`AsyncTaskService.submit(fn)` 提交的是**一个匿名函数** —— 要么全成、要么全败，
失败后只能从头跑。对一次要调用十几次模型的任务，这个代价太高。

工作流把任务拆成有名字的阶段，每个阶段完成后把产物写进检查点。
下次重试时，已完成的阶段直接复用。

接口保持兼容
------------
`submit(fn)` 原样保留，新增 `submit_workflow(workflow)`。
既有调用方一行都不用改。

关于"恰好一次"
--------------
**不承诺**。C08 的原文是「长任务可恢复，但**不承诺外部调用恰好一次**」。
租约能防止两个 worker 同时跑，但如果进程在"外部调用已经发出、结果还没落库"
的瞬间被杀，重启后这一步会重跑 —— 外部调用就可能执行两次。

这不是能靠本地状态解决的问题，需要外部服务支持幂等键。
本模块能做的是：**让重跑的代价尽可能小**（已完成阶段不重跑），
以及**让"可能重复"这件事可见**（检查点记录每个阶段的完成时间）。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from tasks.budget import Budget, BudgetExceeded, BudgetTracker
from tasks.checkpoint_store import CheckpointStore
import logging

logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    """租约丢了（过期被别人抢走，或续租失败）。

    出现这个说明有另一个 worker 正在跑同一个任务 —— 必须立刻停下，
    否则两边都会写检查点，互相覆盖。
    """


@dataclass
class Stage:
    """一个阶段：名字 + 执行函数。

    执行函数签名：`fn(ctx: dict) -> Any`
    - `ctx` 是累积上下文：前面阶段的产物都按阶段名放在里面
    - 返回值是本阶段产物，会被写进检查点并塞进 ctx
    """
    name: str
    run: Callable[[Dict[str, Any]], Any]


@dataclass
class Workflow:
    """一个可恢复的任务定义。"""
    task_type: str
    stages: List[Stage]
    budget: Optional[Budget] = None

    def stage_names(self) -> List[str]:
        return [s.name for s in self.stages]


class _Heartbeat:
    """后台续租线程。

    没有它的话，长任务跑过 TTL 之后租约会自动过期，别的 worker 会来抢 ——
    而我们还在正常干活，结果两边都跑。
    """

    def __init__(self, store, task_id: str, owner: str, ttl: float, interval: float):
        self._store = store
        self._task_id = task_id
        self._owner = owner
        self._ttl = ttl
        self._interval = max(1.0, interval)
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        def loop():
            while not self._stop.wait(self._interval):
                try:
                    if not self._store.renew_lease(self._task_id, self._owner, self._ttl):
                        # 续不上说明租约已经不属于我们了
                        self._lost.set()
                        return
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"续租失败 task={self._task_id}: {e}")

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name=f"lease-{self._task_id[:8]}")
        self._thread.start()

    def lost(self) -> bool:
        return self._lost.is_set()

    def stop(self) -> None:
        self._stop.set()


class WorkflowRunner:
    """执行一个工作流，支持从断点恢复。"""

    def __init__(self, task_id: str, workflow: Workflow, *,
                 store, ckpt: CheckpointStore, owner: str,
                 lease_ttl: float = 60.0):
        self.task_id = task_id
        self.workflow = workflow
        self.store = store
        self.ckpt = ckpt
        self.owner = owner
        self.lease_ttl = lease_ttl
        self.tracker = BudgetTracker(workflow.budget or Budget(300, 10, 30000))

    # ---------------- 主流程 ----------------

    def execute(self, resume: bool = True) -> Dict[str, Any]:
        """执行工作流。

        @param resume True 时复用检查点里已完成的阶段；False 时全部重跑
        @return 累积上下文（各阶段产物）
        @throws LeaseLost 租约被抢走
        @throws BudgetExceeded 预算耗尽
        """
        if not self.store.acquire_lease(self.task_id, self.owner, self.lease_ttl):
            raise LeaseLost(f"任务 {self.task_id} 已被其他 worker 持有")
        # 抢到租约后立刻记下栅栏号。之后每次写盘前比对 —— 只靠 `beat.lost()`
        # 不够：它只在**每步开始前**看一次，而 `stage.run()` 可能跑很久，
        # 期间租约被抢走的话，旧 worker 跑完照样写，把新 worker 的结果覆盖掉。
        my_fence = self.store.current_fence(self.task_id)

        beat = _Heartbeat(self.store, self.task_id, self.owner,
                          self.lease_ttl, self.lease_ttl / 3)
        beat.start()

        ctx: Dict[str, Any] = {}
        try:
            done = self.ckpt.all_stages(self.task_id) if resume else {}
            for stage in self.workflow.stages:
                if stage.name in done:
                    ctx[stage.name] = done[stage.name]
                    logger.info(f"复用检查点 task={self.task_id} stage={stage.name}")
                    continue

                if beat.lost():
                    raise LeaseLost("执行中租约被抢走")

                # 每步**开始前**检查预算 —— 结束后检查等于钱已经花掉了
                self.tracker.check()

                logger.info(f"执行阶段 task={self.task_id} stage={stage.name}")
                product = stage.run(ctx)

                # 写盘前再比一次栅栏：不一致 = 租约已被别人抢走，
                # 本次产物必须丢弃，不能覆盖新 worker 的结果。
                now_fence = self.store.current_fence(self.task_id)
                if now_fence != my_fence:
                    raise LeaseLost(
                        f"阶段 {stage.name} 产物写入前发现租约已被抢走"
                        f"（fence {my_fence} → {now_fence}），本次产物已丢弃")

                ctx[stage.name] = product
                self.ckpt.save(self.task_id, stage.name, product)

            # 成功后清理检查点：产物里可能有正文/报告，任务完成不该再留一份
            self.ckpt.clear(self.task_id)
            return ctx
        finally:
            beat.stop()
            self.store.release_lease(self.task_id, self.owner)

    # ---------------- 成本 ----------------

    def cost(self) -> Dict[str, Any]:
        return self.tracker.snapshot()
