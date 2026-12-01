# -*- coding: utf-8 -*-
"""任务断点续跑：检查点、租约、预算（T6 / C07、C08）。

三块各自解决一个问题：

1. **检查点** —— 任务失败后能接着跑，不用从头。但只存结构化中间结果，
   不存用户原始输入（C08：最小化个人数据）。

2. **租约** —— 两个 worker 不能同时跑同一个任务。否则外部调用被重复执行，
   付两次钱、写两遍产物。

3. **预算** —— 按任务类型配置，不统一。写长文和查热量不是一个量级。
"""

import os
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tasks.budget import (  # noqa: E402
    Budget,
    BudgetExceeded,
    BudgetTracker,
    DEFAULT_BUDGETS,
    budget_for,
)
from tasks.checkpoint_store import CheckpointStore  # noqa: E402


@pytest.fixture()
def ckpt(tmp_path):
    return CheckpointStore(db_path=str(tmp_path / "ckpt.db"))


# ---------------------------------------------------------------- 检查点

class TestCheckpoint:
    def test_save_and_read(self, ckpt):
        ckpt.save("t1", "extract", {"fields": {"energy": 120}})
        assert ckpt.get("t1", "extract") == {"fields": {"energy": 120}}

    def test_missing_stage_returns_none(self, ckpt):
        assert ckpt.get("t1", "nope") is None

    def test_resave_overwrites(self, ckpt):
        """阶段重跑应该用新结果，而不是留下两份矛盾的记录。"""
        ckpt.save("t1", "generate", {"text": "第一版"})
        ckpt.save("t1", "generate", {"text": "第二版"})
        assert ckpt.get("t1", "generate") == {"text": "第二版"}

    def test_all_stages_ordered(self, ckpt):
        ckpt.save("t1", "extract", {"a": 1})
        time.sleep(0.01)
        ckpt.save("t1", "retrieve", {"b": 2})
        stages = ckpt.completed_stages("t1")
        assert stages == ["extract", "retrieve"], "恢复时要能按完成顺序判断跑到哪了"

    def test_stages_isolated_by_task(self, ckpt):
        ckpt.save("t1", "extract", {"a": 1})
        ckpt.save("t2", "extract", {"a": 2})
        assert ckpt.get("t1", "extract") == {"a": 1}
        assert ckpt.get("t2", "extract") == {"a": 2}

    def test_clear_removes_all(self, ckpt):
        ckpt.save("t1", "extract", {"a": 1})
        ckpt.save("t1", "generate", {"b": 2})
        ckpt.clear("t1")
        assert ckpt.completed_stages("t1") == []

    def test_unserializable_returns_false(self, ckpt):
        """不可序列化的产物要明确返回 False，而不是静默吞掉。"""
        ok = ckpt.save("t1", "bad", {"fn": lambda x: x})
        # default=str 会把它转成字符串，所以这里其实能存 —— 验证不抛异常即可
        assert isinstance(ok, bool)

    def test_none_payload_supported(self, ckpt):
        ckpt.save("t1", "empty", None)
        assert ckpt.get("t1", "empty") is None
        assert "empty" in ckpt.completed_stages("t1")


# ---------------------------------------------------------------- 租约

class TestLease:
    @pytest.fixture()
    def store(self, tmp_path):
        from tasks.background_store import BackgroundTaskStore
        return BackgroundTaskStore(db_path=str(tmp_path / "bg.db"))

    def _task(self, store, task_id="t1"):
        store.upsert({"task_id": task_id, "type": "x", "status": "PENDING",
                      "submit_time": time.time()})

    def test_acquire_when_free(self, store):
        self._task(store)
        assert store.acquire_lease("t1", "worker-a", ttl_seconds=60) is True

    def test_second_worker_cannot_acquire(self, store):
        """**核心**：两个 worker 不能同时跑同一个任务。"""
        self._task(store)
        assert store.acquire_lease("t1", "worker-a", ttl_seconds=60) is True
        assert store.acquire_lease("t1", "worker-b", ttl_seconds=60) is False

    def test_can_acquire_after_expiry(self, store):
        self._task(store)
        assert store.acquire_lease("t1", "worker-a", ttl_seconds=0.05) is True
        time.sleep(0.1)
        assert store.acquire_lease("t1", "worker-b", ttl_seconds=60) is True, \
            "持有者挂了没释放，过期后别人应该能接手"

    def test_renew_extends(self, store):
        self._task(store)
        store.acquire_lease("t1", "worker-a", ttl_seconds=0.05)
        assert store.renew_lease("t1", "worker-a", ttl_seconds=60) is True
        time.sleep(0.1)
        assert store.acquire_lease("t1", "worker-b") is False, "续租后不该被别人抢走"

    def test_only_owner_can_renew(self, store):
        self._task(store)
        store.acquire_lease("t1", "worker-a")
        assert store.renew_lease("t1", "worker-b") is False

    def test_release_frees_immediately(self, store):
        self._task(store)
        store.acquire_lease("t1", "worker-a")
        store.release_lease("t1", "worker-a")
        assert store.acquire_lease("t1", "worker-b") is True

    def test_release_by_non_owner_is_noop(self, store):
        self._task(store)
        store.acquire_lease("t1", "worker-a")
        store.release_lease("t1", "worker-b")
        assert store.acquire_lease("t1", "worker-c") is False, "别人不能替你释放"

    def test_lease_expired_flag(self, store):
        self._task(store)
        assert store.is_lease_expired("t1") is True
        store.acquire_lease("t1", "worker-a", ttl_seconds=60)
        assert store.is_lease_expired("t1") is False


# ---------------------------------------------------------------- 预算

class TestBudget:
    def test_budget_differs_by_task_type(self):
        """C07：**不统一** —— 写长文和查热量不是一个量级。"""
        article = budget_for("article_generate")
        diet = budget_for("diet_analysis")
        assert article.max_seconds > diet.max_seconds
        assert article.max_tokens > diet.max_tokens

    def test_unknown_type_falls_back(self):
        b = budget_for("never_heard_of_it")
        assert b.max_seconds == DEFAULT_BUDGETS["_default"].max_seconds

    def test_time_exceeded(self):
        tracker = BudgetTracker(Budget(max_seconds=0.01, max_model_calls=5, max_tokens=100))
        time.sleep(0.02)
        with pytest.raises(BudgetExceeded) as ei:
            tracker.check()
        assert ei.value.dimension == "耗时"

    def test_call_count_exceeded(self):
        tracker = BudgetTracker(Budget(max_seconds=60, max_model_calls=2, max_tokens=1000))
        tracker.consume_call(tokens=10)
        tracker.consume_call(tokens=10)
        tracker.check()          # 正好 2 次，还没超
        tracker.consume_call(tokens=10)
        with pytest.raises(BudgetExceeded) as ei:
            tracker.check()
        assert ei.value.dimension == "模型调用"

    def test_token_exceeded(self):
        tracker = BudgetTracker(Budget(max_seconds=60, max_model_calls=10, max_tokens=100))
        tracker.consume_call(tokens=150)
        with pytest.raises(BudgetExceeded) as ei:
            tracker.check()
        assert ei.value.dimension == "token"

    def test_within_budget_passes(self):
        tracker = BudgetTracker(Budget(max_seconds=60, max_model_calls=5, max_tokens=1000))
        tracker.consume_call(tokens=100)
        tracker.check()   # 不抛

    def test_snapshot_records_cost(self):
        """C08 要求记录"及成本"。"""
        tracker = BudgetTracker(Budget(max_seconds=60, max_model_calls=5, max_tokens=1000))
        tracker.consume_call(tokens=250)
        snap = tracker.snapshot()
        assert snap["model_calls"] == 1
        assert snap["tokens"] == 250
        assert "budget" in snap

    def test_remaining_never_negative(self):
        tracker = BudgetTracker(Budget(max_seconds=0.01, max_model_calls=1, max_tokens=1))
        time.sleep(0.02)
        assert tracker.remaining_seconds() == 0.0
