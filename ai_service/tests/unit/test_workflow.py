# -*- coding: utf-8 -*-
"""工作流编排：阶段、检查点、租约、恢复（T6）。

这组用例的核心是**恢复语义**：

- 阶段失败后，已完成的阶段必须留下检查点
- 重新执行时，已完成的阶段**不重跑**
- 租约被抢走时必须立刻停（不能两边同时写）
- 成功完成后检查点清空

"不重跑"很重要：一次任务可能调用十几次模型，重跑一次就是一笔真金白银。
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tasks.budget import Budget, BudgetExceeded  # noqa: E402
from tasks.checkpoint_store import CheckpointStore  # noqa: E402
from tasks.workflow import LeaseLost, Stage, Workflow, WorkflowRunner  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    from tasks.background_store import BackgroundTaskStore
    db = str(tmp_path / "wf.db")
    store = BackgroundTaskStore(db_path=db)
    ckpt = CheckpointStore(db_path=db)
    return store, ckpt


def make_workflow(behavior="ok", budget=None):
    """三阶段工作流。behavior 控制第二个阶段的行为。"""
    calls = {"a": 0, "b": 0, "c": 0}

    def stage_a(ctx):
        calls["a"] += 1
        return {"a": 1}

    def stage_b(ctx):
        calls["b"] += 1
        if behavior == "fail_b":
            raise RuntimeError("阶段 B 失败")
        if behavior == "slow_b":
            time.sleep(0.3)
        return {"b": ctx["a"]["a"] + 1}

    def stage_c(ctx):
        calls["c"] += 1
        return {"c": ctx["b"]["b"] + 1}

    wf = Workflow(
        task_type="test_wf",
        stages=[Stage("a", stage_a), Stage("b", stage_b), Stage("c", stage_c)],
        budget=budget or Budget(max_seconds=30, max_model_calls=10, max_tokens=10000),
    )
    return wf, calls


def register_task(store, task_id="t1"):
    store.upsert({"task_id": task_id, "type": "test_wf", "status": "PENDING",
                  "submit_time": time.time()})


class TestHappyPath:
    def test_runs_all_stages(self, env):
        store, ckpt = env
        register_task(store)
        wf, calls = make_workflow()
        runner = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1")

        ctx = runner.execute()

        assert ctx == {"a": {"a": 1}, "b": {"b": 2}, "c": {"c": 3}}
        assert calls == {"a": 1, "b": 1, "c": 1}

    def test_clears_checkpoints_on_success(self, env):
        """成功后清检查点 —— 产物里可能有正文/报告，不该再留一份。"""
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow()
        WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert ckpt.completed_stages("t1") == []

    def test_releases_lease_on_success(self, env):
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow()
        WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert store.acquire_lease("t1", "w2") is True, "跑完应该释放，别人能接手"


class TestResume:
    def test_failed_stage_keeps_earlier_checkpoints(self, env):
        """阶段 B 失败 → A 的产物必须留下，否则重试要重跑 A。"""
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow("fail_b")
        with pytest.raises(RuntimeError):
            WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()

        assert ckpt.get("t1", "a") == {"a": 1}
        assert ckpt.get("t1", "b") is None

    def test_resume_skips_completed_stages(self, env):
        """**核心**：恢复时已完成的阶段不重跑 —— 重跑就是重复烧钱。"""
        store, ckpt = env
        register_task(store)

        # 第一次：B 失败
        wf1, calls1 = make_workflow("fail_b")
        with pytest.raises(RuntimeError):
            WorkflowRunner("t1", wf1, store=store, ckpt=ckpt, owner="w1").execute()
        assert calls1 == {"a": 1, "b": 1, "c": 0}

        # 第二次：正常，应该只跑 B 和 C
        store.acquire_lease("t1", "w2", ttl_seconds=0.01)
        time.sleep(0.05)
        wf2, calls2 = make_workflow("ok")
        ctx = WorkflowRunner("t1", wf2, store=store, ckpt=ckpt, owner="w2").execute()

        assert calls2 == {"a": 0, "b": 1, "c": 1}, "A 已完成，不该重跑"
        assert ctx["c"] == {"c": 3}

    def test_resume_false_reruns_everything(self, env):
        store, ckpt = env
        register_task(store)
        ckpt.save("t1", "a", {"a": 999})   # 假的历史产物

        wf, calls = make_workflow()
        ctx = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute(resume=False)

        assert calls["a"] == 1, "resume=False 时应该全部重跑"
        assert ctx["a"] == {"a": 1}, "不能沿用旧的假产物"


class TestLease:
    def test_cannot_start_when_held(self, env):
        store, ckpt = env
        register_task(store)
        store.acquire_lease("t1", "other", ttl_seconds=60)

        wf, calls = make_workflow()
        with pytest.raises(LeaseLost):
            WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert calls == {"a": 0, "b": 0, "c": 0}, "抢不到租约就不该开始执行"

    def test_heartbeat_keeps_lease_alive(self, env):
        """长任务靠心跳续租，否则跑过 TTL 就被别人抢走。"""
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow("slow_b")
        # TTL 0.6s，心跳每 0.2s 续一次，阶段 B 睡 0.3s
        runner = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1", lease_ttl=0.6)
        runner.execute()
        # 跑完已释放，别人能拿到 —— 说明中途没被别人抢
        assert store.acquire_lease("t1", "w2") is True


class TestBudget:
    def test_budget_exceeded_stops_execution(self, env):
        store, ckpt = env
        register_task(store)
        wf, calls = make_workflow(
            budget=Budget(max_seconds=0.01, max_model_calls=10, max_tokens=10000))
        time.sleep(0.02)
        with pytest.raises(BudgetExceeded):
            WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert calls["a"] == 0, "预算不足时第一步就不该跑"

    def test_cost_snapshot_available(self, env):
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow()
        runner = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1")
        runner.execute()
        cost = runner.cost()
        assert "elapsed_seconds" in cost and "budget" in cost


class TestWorkflowDefinition:
    def test_stage_names(self):
        wf, _ = make_workflow()
        assert wf.stage_names() == ["a", "b", "c"]

    def test_ctx_accumulates(self, env):
        """每个阶段能拿到前面阶段的产物 —— 这是串起来的前提。"""
        store, ckpt = env
        register_task(store)
        seen = {}

        wf = Workflow(task_type="t", stages=[
            Stage("first", lambda ctx: {"v": 1}),
            Stage("second", lambda ctx: seen.update(ctx) or {"w": ctx["first"]["v"] + 1}),
        ])
        WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert seen["first"] == {"v": 1}


class TestFencing:
    """栅栏号：租约被抢走后，旧 worker 不能再写盘。

    只靠 `lease_until` 不够 —— 租约过期后旧 worker 的 `stage.run()` 可能还在跑，
    跑完照样 `ckpt.save()`，把新 worker 的结果覆盖掉。
    `beat.lost()` 也只在**每步开始前**看一次，管不到"这一步跑完之后"。
    """

    def test_fence_increments_on_each_acquire(self, env):
        store, _ = env
        register_task(store)
        assert store.current_fence("t1") == 0, "没抢过租约时是 0"
        assert store.acquire_lease("t1", "w1") is True
        assert store.current_fence("t1") == 1
        store.release_lease("t1", "w1")
        assert store.acquire_lease("t1", "w2") is True
        assert store.current_fence("t1") == 2, "每抢一次 +1"

    def test_lease_stolen_mid_stage_blocks_save(self, env):
        """阶段执行到一半租约被抢 → 产物必须丢弃，不能覆盖新 worker。"""
        store, ckpt = env
        register_task(store)

        def stage_a(ctx):
            # 模拟"这一步跑很久，期间租约过期被别人抢走"
            store.release_lease("t1", "w1")
            assert store.acquire_lease("t1", "w2", 60) is True
            return {"a": 1}

        wf = Workflow(task_type="test_wf",
                      stages=[Stage("a", stage_a)],
                      budget=Budget(max_seconds=30, max_model_calls=10, max_tokens=10000))
        runner = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1")

        with pytest.raises(LeaseLost) as ei:
            runner.execute()

        assert "fence" in str(ei.value), f'报错要说清是栅栏问题：{ei.value}'
        # **关键断言**：旧 worker 的产物没有落盘
        assert ckpt.get("t1", "a") is None, "租约丢了还写盘，等于覆盖新 worker"

    def test_normal_run_still_saves(self, env):
        """栅栏校验不能误伤正常路径。"""
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow()
        ctx = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert ctx == {"a": {"a": 1}, "b": {"b": 2}, "c": {"c": 3}}


class TestFencing:
    """栅栏号：租约被抢走后，旧 worker 不能再写盘。

    只靠 `lease_until` 不够 —— 租约过期后旧 worker 的 `stage.run()` 可能还在跑，
    跑完照样 `ckpt.save()`，把新 worker 的结果覆盖掉。
    `beat.lost()` 也只在**每步开始前**看一次，管不到"这一步跑完之后"。
    """

    def test_fence_increments_on_each_acquire(self, env):
        store, _ = env
        register_task(store)
        assert store.current_fence("t1") == 0, "没抢过租约时是 0"
        assert store.acquire_lease("t1", "w1") is True
        assert store.current_fence("t1") == 1
        store.release_lease("t1", "w1")
        assert store.acquire_lease("t1", "w2") is True
        assert store.current_fence("t1") == 2, "每抢一次 +1"

    def test_lease_stolen_mid_stage_blocks_save(self, env):
        """阶段执行到一半租约被抢 → 产物必须丢弃，不能覆盖新 worker。"""
        store, ckpt = env
        register_task(store)

        def stage_a(ctx):
            # 模拟"这一步跑很久，期间租约过期被别人抢走"
            store.release_lease("t1", "w1")
            assert store.acquire_lease("t1", "w2", 60) is True
            return {"a": 1}

        wf = Workflow(task_type="test_wf",
                      stages=[Stage("a", stage_a)],
                      budget=Budget(max_seconds=30, max_model_calls=10, max_tokens=10000))
        runner = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1")

        with pytest.raises(LeaseLost) as ei:
            runner.execute()

        assert "fence" in str(ei.value), f'报错要说清是栅栏问题：{ei.value}'
        # **关键断言**：旧 worker 的产物没有落盘
        assert ckpt.get("t1", "a") is None, "租约丢了还写盘，等于覆盖新 worker"

    def test_normal_run_still_saves(self, env):
        """栅栏校验不能误伤正常路径。"""
        store, ckpt = env
        register_task(store)
        wf, _ = make_workflow()
        ctx = WorkflowRunner("t1", wf, store=store, ckpt=ckpt, owner="w1").execute()
        assert ctx == {"a": {"a": 1}, "b": {"b": 2}, "c": {"c": 3}}
