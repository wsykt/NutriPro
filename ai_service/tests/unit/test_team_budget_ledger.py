# -*- coding: utf-8 -*-
"""预算硬上限：预扣式拒绝、并发只有一笔能过、账本不超发。"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading

import pytest

from agent.team.budget_ledger import (
    ERR_BUDGET_CHAIN_EXHAUSTED,
    STATUS_SETTLED,
    STATUS_UNKNOWN,
    TaskBudgetLedger,
)
from agent.team.contracts import (
    ERR_BUDGET_CALLS_EXHAUSTED,
    ERR_BUDGET_COST_EXHAUSTED,
    ERR_BUDGET_COST_UNKNOWN,
    ERR_BUDGET_DAILY_EXHAUSTED,
    ERR_BUDGET_TASK_EXHAUSTED,
    BudgetExhausted,
    BudgetLimits,
)

PRICE = {"cloud": 0.001, "local": 0.001, "currency": "CNY"}


def make_ledger(tmp_path, *, daily=100, price=PRICE, legacy=0, owner=None):
    return TaskBudgetLedger(
        db_path=str(tmp_path / "team_budget.db"),
        daily_token_limit=daily,
        price_lookup=lambda: price,
        legacy_daily_provider=lambda: legacy,
        owner=owner or {"instance_id": "test", "pid": os.getpid(), "host": "test-host"},
    )


def test_task_cap_rejects_the_call_that_would_exceed(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "diet_analysis", BudgetLimits(max_tokens=100, max_calls=10))

    ledger.settle(ledger.reserve("t1", run_id="r", tokens=60).ledger_id,
                  actual_tokens=60)

    calls = []
    with pytest.raises(BudgetExhausted) as exc_info:
        # 预扣失败 → 这一行之后的"模型调用"不会发生
        ledger.reserve("t1", run_id="r", tokens=50)
        calls.append("call-2")
    assert exc_info.value.code == ERR_BUDGET_TASK_EXHAUSTED
    assert exc_info.value.used == 110 and exc_info.value.limit == 100
    assert calls == []

    snap = ledger.snapshot("t1")
    assert snap["used_tokens"] == 60
    assert snap["calls"] == 1
    assert [r["status"] for r in snap["rows"]] == [STATUS_SETTLED]


def test_exact_boundary_is_allowed_then_rejected(tmp_path):
    ledger = make_ledger(tmp_path, daily=1000)
    ledger.open_task("t2", "diet_analysis", BudgetLimits(max_tokens=100))
    ledger.settle(ledger.reserve("t2", run_id="r", tokens=60).ledger_id, actual_tokens=60)
    ledger.settle(ledger.reserve("t2", run_id="r", tokens=40).ledger_id, actual_tokens=40)
    with pytest.raises(BudgetExhausted) as exc_info:
        ledger.reserve("t2", run_id="r", tokens=1)
    assert exc_info.value.code == ERR_BUDGET_TASK_EXHAUSTED
    assert ledger.snapshot("t2")["used_tokens"] == 100


def test_daily_cap_is_shared_across_tasks(tmp_path):
    ledger = make_ledger(tmp_path, daily=100)
    ledger.open_task("a", "diet_analysis", BudgetLimits(max_tokens=1000))
    ledger.open_task("b", "diet_analysis", BudgetLimits(max_tokens=1000))
    ledger.settle(ledger.reserve("a", run_id="r", tokens=60).ledger_id, actual_tokens=60)

    with pytest.raises(BudgetExhausted) as exc_info:
        ledger.reserve("b", run_id="r", tokens=50)
    assert exc_info.value.code == ERR_BUDGET_DAILY_EXHAUSTED
    assert ledger.snapshot("b")["used_tokens"] == 0
    assert ledger.snapshot("a")["used_tokens"] == 60
    assert ledger.daily_snapshot()["effective_tokens"] == 60


def test_legacy_daily_quota_counts_toward_the_same_cap(tmp_path):
    """复用的旧日额度与账本取最大值：旧机制已用 90，账本只花 5 也不能再要 20。"""
    ledger = make_ledger(tmp_path, daily=100, legacy=90)
    ledger.open_task("t3", "diet_analysis", BudgetLimits(max_tokens=1000))
    ledger.settle(ledger.reserve("t3", run_id="r", tokens=5).ledger_id, actual_tokens=5)
    with pytest.raises(BudgetExhausted) as exc_info:
        ledger.reserve("t3", run_id="r", tokens=20)
    assert exc_info.value.code == ERR_BUDGET_DAILY_EXHAUSTED
    # 两个口径看的是同一批调用，取最大值而不是相加（否则会重复计算）
    assert ledger.daily_snapshot()["effective_tokens"] == 90


def test_cost_cap_rejects_when_amount_would_exceed(tmp_path):
    ledger = make_ledger(tmp_path, daily=100000)
    ledger.open_task("t4", "diet_analysis",
                     BudgetLimits(max_tokens=10000, max_cents=0.08))
    ledger.settle(ledger.reserve("t4", run_id="r", tokens=60).ledger_id, actual_tokens=60)
    with pytest.raises(BudgetExhausted) as exc_info:
        ledger.reserve("t4", run_id="r", tokens=30)
    assert exc_info.value.code == ERR_BUDGET_COST_EXHAUSTED
    assert exc_info.value.used == pytest.approx(0.09)
    assert ledger.snapshot("t4")["used_cents"] == pytest.approx(0.06)


def test_cost_cap_without_price_fails_closed(tmp_path):
    ledger = make_ledger(tmp_path, daily=100000, price={"cloud": None, "local": None})
    ledger.open_task("t5", "diet_analysis",
                     BudgetLimits(max_tokens=10000, max_cents=1.0))
    with pytest.raises(BudgetExhausted) as exc_info:
        ledger.reserve("t5", run_id="r", tokens=60)
    assert exc_info.value.code == ERR_BUDGET_COST_UNKNOWN
    assert ledger.snapshot("t5")["calls"] == 0


def test_calls_cap(tmp_path):
    ledger = make_ledger(tmp_path, daily=100000)
    ledger.open_task("t6", "diet_analysis", BudgetLimits(max_tokens=10000, max_calls=2))
    ledger.settle(ledger.reserve("t6", run_id="r", tokens=1).ledger_id, actual_tokens=1)
    ledger.settle(ledger.reserve("t6", run_id="r", tokens=1).ledger_id, actual_tokens=1)
    with pytest.raises(BudgetExhausted) as exc_info:
        ledger.reserve("t6", run_id="r", tokens=1)
    assert exc_info.value.code == ERR_BUDGET_CALLS_EXHAUSTED


def test_concurrent_reservations_only_one_passes(tmp_path):
    ledger = make_ledger(tmp_path, daily=100000)
    ledger.open_task("race", "diet_analysis", BudgetLimits(max_tokens=100))
    barrier = threading.Barrier(2)
    results = []

    def worker():
        barrier.wait()
        try:
            results.append(ledger.reserve("race", run_id="r", tokens=60).ledger_id)
        except BudgetExhausted as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(ERR_BUDGET_TASK_EXHAUSTED) == 1
    assert sum(1 for r in results if r.startswith("led-")) == 1
    assert ledger.snapshot("race")["used_tokens"] == 60


def test_open_task_is_idempotent_and_does_not_refill(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t7", "diet_analysis", BudgetLimits(max_tokens=100))
    ledger.settle(ledger.reserve("t7", run_id="r", tokens=90).ledger_id, actual_tokens=90)
    again = ledger.open_task("t7", "diet_analysis", BudgetLimits(max_tokens=1000))
    assert again["max_tokens"] == 100
    with pytest.raises(BudgetExhausted):
        ledger.reserve("t7", run_id="r", tokens=20)


def test_overrun_is_flagged_but_blocks_next_call(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t8", "diet_analysis", BudgetLimits(max_tokens=100))
    row = ledger.settle(ledger.reserve("t8", run_id="r", tokens=40).ledger_id,
                        actual_tokens=70)
    assert row["overrun"] == 1
    assert ledger.snapshot("t8")["overrun_calls"] == 1
    with pytest.raises(BudgetExhausted):
        ledger.reserve("t8", run_id="r", tokens=40)


def test_cancel_releases_reserved_budget(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t9", "diet_analysis", BudgetLimits(max_tokens=100))
    first = ledger.reserve("t9", run_id="r", tokens=80)
    assert ledger.cancel_reservation(first.ledger_id)
    ledger.settle(ledger.reserve("t9", run_id="r", tokens=80).ledger_id, actual_tokens=80)
    assert ledger.snapshot("t9")["used_tokens"] == 80


def test_chain_last_quota_only_one_concurrent_task_passes(tmp_path):
    """并发抢链上最后一份额度：只能一方领到，另一方拿到链上限错误。"""

    ledger = make_ledger(tmp_path, daily=100000)
    ledger.open_task("a", "team_chain_v1", BudgetLimits(max_tokens=1000, max_calls=10))
    ledger.open_task("b", "team_chain_v1", BudgetLimits(max_tokens=1000, max_calls=10))
    ledger.ensure_chain("chain-race", "team_chain_v1", account_group="g")
    with sqlite3.connect(ledger.db_path) as conn:
        conn.execute("UPDATE chain_budget SET max_calls=1 WHERE chain_id='chain-race'")

    barrier = threading.Barrier(2)
    results = []

    def worker(task_id):
        barrier.wait()
        try:
            results.append(ledger.reserve(
                task_id, run_id="r", tokens=1, chain_id="chain-race").ledger_id)
        except BudgetExhausted as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=worker, args=(task_id,))
               for task_id in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(1 for item in results if item.startswith("led-")) == 1
    assert results.count(ERR_BUDGET_CHAIN_EXHAUSTED) == 1
    assert ledger.chain_snapshot("chain-race")["calls"] == 1


def test_dead_owner_reservations_become_unknown_not_refunded(tmp_path):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=30)
    old = make_ledger(tmp_path, owner={
        "instance_id": "dead-instance", "pid": dead.pid, "host": "test-host"})
    old.open_task("t10", "diet_analysis", BudgetLimits(max_tokens=100))
    old.reserve("t10", run_id="r", tokens=60)

    fresh = make_ledger(tmp_path, owner={
        "instance_id": "fresh-instance", "pid": os.getpid(), "host": "test-host"})
    assert fresh.abandon_dead_owners() == 1
    snap = fresh.snapshot("t10")
    assert snap["used_tokens"] == 60, "unknown 不等于没花钱，预扣必须继续占用"
    assert snap["rows"][0]["status"] == STATUS_UNKNOWN

    # 活着的实例不会被误清
    fresh.reserve("t10", run_id="r", tokens=10)
    assert fresh.abandon_dead_owners() == 0


def test_waiting_attempt_is_not_reported_as_upstream_billing_stopped(tmp_path):
    """等待中被外部终止：只能记 unknown，不能退还，也不能声称上游已停止计费。"""

    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=30)
    old = make_ledger(tmp_path, owner={
        "instance_id": "waiting-instance", "pid": dead.pid, "host": "test-host"})
    old.open_task("t11", "diet_analysis", BudgetLimits(max_tokens=100))
    old.reserve("t11", run_id="r", tokens=40)

    fresh = make_ledger(tmp_path, owner={
        "instance_id": "fresh-instance", "pid": os.getpid(), "host": "test-host"})
    fresh.abandon_dead_owners()

    snap = fresh.snapshot("t11")
    assert snap["used_tokens"] == 40, "预扣继续占用，不能当作已退还"
    assert snap["rows"][0]["status"] == STATUS_UNKNOWN
    # 代码里没有任何"上游已停止计费"的结论；用量语义只能是 unknown。
    assert all(row["status"] != "released" for row in snap["rows"])
