"""P10：周报持续服务（调度 / 认领 / 退订 / 重试 / 死信 / 撤权）实测。

全部用内存临时库 + 注入时钟 + mock 通道，不打真实模型/外部通道。
"""

import os
import sys
from datetime import datetime, timedelta

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from proactive import channels, weekly_dispatch  # noqa: E402
from proactive.scheduler import WeeklyDispatchScheduler  # noqa: E402
from proactive.store import ProactiveStore  # noqa: E402
from proactive.weekly_dispatch import (  # noqa: E402
    dispatch_due, due_state, iso_week_key, retry_backoff_seconds,
)

MONDAY_905 = datetime(2026, 11, 9, 9, 5)


def _store(tmp_path):
    return ProactiveStore(db_path=str(tmp_path / "weekly.db"))


def _subscribe(store, user_id=1, **kwargs):
    params = {"weekday": 1, "hour": 9, "channel": channels.IN_APP}
    params.update(kwargs)
    return store.save_weekly_subscription(user_id, **params)


def _report(user_id, iso_week):
    return {"summary": f"user={user_id} week={iso_week}", "health_score": None}


def test_default_dispatch_retries_same_closed_period_then_delivers(tmp_path, monkeypatch):
    from agent import data_tools
    from agent.weekly_report import WeeklyReportSummaryAgent

    store = _store(tmp_path)
    _subscribe(store, timezone="Asia/Bangkok")
    queries = []

    def connector(name, **params):
        queries.append((name, params))
        # First attempt returns a window that belongs to the wrong day.
        if len(queries) == 1:
            return {"since": "2026-12-29", "until": "2027-01-04", "meals": []}
        return {"since": "2026-12-28", "until": "2027-01-03", "meals": []}

    def forbidden_model(*args, **kwargs):
        pytest.fail("scheduled reports must use the deterministic summary")

    monkeypatch.setattr(data_tools, "_connector_call", connector)
    monkeypatch.setattr(WeeklyReportSummaryAgent, "chat_json", forbidden_model)
    monday = datetime(2027, 1, 4, 9, 5)
    assert dispatch_due(store, now=monday)[0]["status"] == "retry_scheduled"
    assert store.latest_weekly_deliveries(1) == []
    assert dispatch_due(store, now=monday + timedelta(days=1))[0]["status"] == "delivered"
    assert queries == [
        (name, {"user_id": "1", "days": 7, "end_date": "2027-01-03"})
        for name in ("diet_recent", "exercise_recent", "body_trend") * 2
    ]
    [delivery] = store.latest_weekly_deliveries(1)
    assert delivery["iso_week"] == "2027-W01"
    assert delivery["report"]["period"] == {
        "since": "2026-12-28", "until": "2027-01-03", "window_days": 7,
        "timezone": "Asia/Bangkok",
    }
    assert delivery["report"]["coverage"]["recorded_days"] == 0
    assert "2026-12-28 至 2027-01-03" in delivery["report"]["summary"]
    assert delivery["report"]["_dispatch"]["cost"]["model_calls"] == 0
    assert store.latest_weekly_deliveries(2) == []


# ---------------------------------------------------------------- 时区 / 静默
def test_timezone_unavailable_skips_instead_of_using_server_time(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, timezone="Not/AZone")
    state = due_state(store.get_weekly_subscription(1), MONDAY_905)
    assert state["due"] is False
    assert state["reason"] == "timezone_unavailable"

    result = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert result["status"] == "skipped"
    assert result["reason"] == "timezone_unavailable"
    assert store.latest_weekly_deliveries(1) == []


def test_quiet_hours_cross_midnight_and_same_hour_means_unset(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, hour=9, quiet_start_hour=22, quiet_end_hour=8)

    assert due_state(store.get_weekly_subscription(1),
                     datetime(2026, 11, 10, 23, 0))["reason"] == "quiet_hours"
    assert due_state(store.get_weekly_subscription(1),
                     datetime(2026, 11, 10, 7, 59))["reason"] == "quiet_hours"
    # 时段外恢复可投递（同一周还没发过）
    assert due_state(store.get_weekly_subscription(1),
                     datetime(2026, 11, 10, 12, 0))["due"] is True

    _subscribe(store, hour=9, quiet_start_hour=9, quiet_end_hour=9)
    # 起止相同 = 未设置，不能把用户静默 24 小时
    assert due_state(store.get_weekly_subscription(1), MONDAY_905)["due"] is True


def test_quiet_hours_block_real_dispatch(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, hour=9, quiet_start_hour=8, quiet_end_hour=10)
    result = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert result["status"] == "skipped"
    assert result["reason"] == "quiet_hours"
    assert store.latest_weekly_deliveries(1) == []


# ------------------------------------------------------------ 认领 / 多实例
def test_second_instance_cannot_claim_the_same_week(tmp_path):
    path = str(tmp_path / "weekly.db")
    a, b = ProactiveStore(db_path=path), ProactiveStore(db_path=path)
    _subscribe(a)
    week = iso_week_key(MONDAY_905)

    first = a.claim_weekly_job(user_id=1, iso_week=week, channel="in_app",
                               owner="instance-a", lease_seconds=120,
                               max_attempts=3, now=MONDAY_905)
    assert first["claimed"] is True
    assert first["job"]["attempts"] == 1

    second = b.claim_weekly_job(user_id=1, iso_week=week, channel="in_app",
                                owner="instance-b", lease_seconds=120,
                                max_attempts=3, now=MONDAY_905)
    assert second["claimed"] is False
    assert second["job"]["state"] == "leased"
    assert second["job"]["lease_owner"] == "instance-a"


def test_expired_lease_is_reclaimed_after_restart(tmp_path):
    store = _store(tmp_path)
    _subscribe(store)
    week = iso_week_key(MONDAY_905)

    store.claim_weekly_job(user_id=1, iso_week=week, channel="in_app",
                           owner="crashed", lease_seconds=30,
                           max_attempts=3, now=MONDAY_905)
    restarted = MONDAY_905 + timedelta(minutes=5)
    assert store.reclaim_expired_leases(restarted) == 1

    job = store.get_weekly_job(1, week)
    assert job["state"] == "retry"
    assert job["last_error"] == "lease_expired"
    assert job["attempts"] == 1  # 崩溃不计新增尝试额度

    again = store.claim_weekly_job(user_id=1, iso_week=week, channel="in_app",
                                   owner="instance-b", lease_seconds=120,
                                   max_attempts=3, now=restarted)
    assert again["claimed"] is True
    assert again["job"]["attempts"] == 2


def test_dispatch_only_delivers_once_across_two_store_instances(tmp_path):
    path = str(tmp_path / "weekly.db")
    a, b = ProactiveStore(db_path=path), ProactiveStore(db_path=path)
    _subscribe(a)

    first = dispatch_due(a, _report, now=MONDAY_905, owner="a")[0]
    second = dispatch_due(b, _report, now=MONDAY_905, owner="b")[0]
    assert first["status"] == "delivered"
    assert second["status"] == "skipped"
    assert len(b.latest_weekly_deliveries(1)) == 1


# ------------------------------------------------------------ 重试 / 死信
def test_retryable_delivery_failure_retries_without_duplicate_send(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _subscribe(store)
    calls = {"n": 0}

    def _flaky(channel, user_id, report, sender=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"status": "failed", "retryable": True,
                    "connected": True, "reason": "channel_network_error"}
        return {"status": "delivered", "retryable": False,
                "connected": True, "reason": "in_app_store"}

    monkeypatch.setattr(weekly_dispatch.channels, "deliver", _flaky)

    first = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert first["status"] == "retry_scheduled"
    assert first["next_attempt_at"]
    assert store.latest_weekly_deliveries(1) == []

    second = dispatch_due(store, _report,
                          now=MONDAY_905 + timedelta(seconds=first["backoff_seconds"]))[0]
    assert second["status"] == "delivered"
    assert second["attempts"] == 2
    assert calls["n"] == 2

    # 再扫一次：已投递，绝不重复发
    third = dispatch_due(store, _report, now=MONDAY_905 + timedelta(hours=1))[0]
    assert third["status"] == "skipped"
    assert calls["n"] == 2
    deliveries = store.latest_weekly_deliveries(1)
    assert len(deliveries) == 1
    assert deliveries[0]["status"] == "delivered"


def test_not_connected_channel_is_terminal_and_never_retried(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, channel="email")
    result = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert result["status"] == "not_connected"
    assert result["retryable"] is False
    job = store.get_weekly_job(1, iso_week_key(MONDAY_905))
    assert job["state"] == "not_connected"
    assert job["next_attempt_at"] is None


def test_retry_backoff_is_exponential_and_capped():
    assert retry_backoff_seconds(1, base=10, cap=100) == 10
    assert retry_backoff_seconds(2, base=10, cap=100) == 20
    assert retry_backoff_seconds(3, base=10, cap=100) == 40
    assert retry_backoff_seconds(9, base=10, cap=100) == 100


# ------------------------------------------------------- 退订竞态 / 撤权
def test_unsubscribe_during_generation_blocks_send(tmp_path):
    store = _store(tmp_path)
    _subscribe(store)

    def _user_cancels_then_report(subscription, iso_week):
        store.set_weekly_subscription_status(subscription["user_id"], "cancelled")
        return {"summary": "should never be delivered"}

    result = dispatch_due(store, _user_cancels_then_report, now=MONDAY_905)[0]
    assert result["status"] == "skipped"
    assert result["reason"] == "cancelled_in_flight"
    assert store.latest_weekly_deliveries(1) == []
    assert store.get_weekly_job(1, iso_week_key(MONDAY_905))["state"] == "pending"


def test_unsubscribe_inside_finalize_transaction_blocks_send(tmp_path, monkeypatch):
    """模拟"退订卡在投递交接点"：原子事务复核必须拒绝落库。"""
    store = _store(tmp_path)
    _subscribe(store)

    def _cancel_then_ack(channel, user_id, report, sender=None):
        store.set_weekly_subscription_status(user_id, "cancelled")
        return {"status": "delivered", "retryable": False,
                "connected": True, "reason": "in_app_store"}

    monkeypatch.setattr(weekly_dispatch.channels, "deliver", _cancel_then_ack)
    result = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert result["status"] == "skipped"
    assert result["reason"] == "cancelled_in_flight"
    assert result["recorded"] is False
    assert store.latest_weekly_deliveries(1) == []


def test_guardian_revoked_is_not_delivered_and_subscription_paused(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, user_id=202, actor_id=101)
    calls = {"n": 0}

    def _revoked(subscription):
        return {"allowed": False, "reason": "relation_revoked", "retryable": False}

    def _report(user_id, iso_week):
        calls["n"] += 1
        return {"summary": "leak?"}

    result = dispatch_due(store, _report, now=MONDAY_905,
                          authorizer=_revoked)[0]
    assert result["status"] == "denied"
    assert result["subscription_paused"] is True
    assert calls["n"] == 0  # 撤权后连报告都不生成
    assert store.get_weekly_subscription(202)["status"] == "paused"
    delivery = store.latest_weekly_deliveries(202)[0]
    assert delivery["status"] == "denied"
    assert "permission_denied:relation_revoked" in delivery["reason"]


def test_authorization_lookup_unavailable_retries_without_pausing(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, user_id=202, actor_id=101)

    def _unavailable(subscription):
        return {"allowed": False, "reason": "lookup_unavailable", "retryable": True}

    result = dispatch_due(store, _report, now=MONDAY_905,
                          authorizer=_unavailable)[0]
    assert result["status"] == "retry_scheduled"
    assert store.get_weekly_subscription(202)["status"] == "active"
    assert store.latest_weekly_deliveries(202) == []
    assert store.get_weekly_job(202, iso_week_key(MONDAY_905))["state"] == "retry"


def test_self_subscription_skips_relation_lookup(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, actor_id=1)

    # 本人订阅：默认鉴权直接放行，不查 Java 关系库。
    decision = weekly_dispatch._default_authorizer(
        {"user_id": "1", "actor_id": "1"})
    assert decision == {"allowed": True, "reason": "self", "retryable": False}

    result = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert result["status"] == "delivered"


def test_delivery_result_reports_unknown_cost_and_partial_scope(tmp_path):
    store = _store(tmp_path)
    _subscribe(store)

    def _partial(user_id, iso_week):
        return {"summary": "仅部分记录", "scope": "recorded_only",
                "data_quality": "insufficient", "health_score": None}

    result = dispatch_due(store, _partial, now=MONDAY_905)[0]
    assert result["status"] == "delivered"
    assert result["scope"] == "recorded_only"
    assert result["data_quality"] == "insufficient"
    assert result["cost"]["known"] is False
    assert "未知" in result["cost"]["reason"]
    stored = store.latest_weekly_deliveries(1)[0]["report"]
    assert stored["_dispatch"]["cost"]["known"] is False
    assert stored["_dispatch"]["scope"] == "recorded_only"


# --------------------------------------------------------------- 调度器
def test_scheduler_lifecycle_start_stop_is_idempotent(tmp_path):
    store = _store(tmp_path)
    scheduler = WeeklyDispatchScheduler(store, interval_seconds=60, owner="test")
    assert scheduler.running is False

    assert scheduler.start() is True
    assert scheduler.start() is False  # 已运行不重复起线程
    assert scheduler.running is True
    assert scheduler.stop() is True
    assert scheduler.stop() is False  # 已停止不重复停
    assert scheduler.status()["running"] is False


def test_scheduler_run_once_uses_injected_clock_and_summarizes(tmp_path):
    store = _store(tmp_path)
    _subscribe(store)
    scheduler = WeeklyDispatchScheduler(
        store, interval_seconds=60, owner="test",
        report_generator=_report)
    summary = scheduler.run_once(now=MONDAY_905)
    assert summary["total"] == 1
    assert summary["counts"] == {"delivered": 1}
    assert summary["errors"] == []
    assert scheduler.ticks == 1
    assert store.weekly_delivery_exists(1, iso_week_key(MONDAY_905)) is True


# --------------------------------------------------------------- 调度线程
def test_scheduler_thread_actually_ticks_without_subscriptions(tmp_path):
    """真跑一次常驻线程（空库，不触发模型）：证明调度不是只写在代码里。"""
    import time

    store = _store(tmp_path)
    scheduler = WeeklyDispatchScheduler(store, interval_seconds=1, owner="thread-test")
    assert scheduler.start() is True
    try:
        deadline = time.time() + 5
        while scheduler.ticks == 0 and time.time() < deadline:
            time.sleep(0.05)
        assert scheduler.ticks >= 1
        assert scheduler.last_tick_result["total"] == 0
        assert scheduler.last_error is None
    finally:
        assert scheduler.stop() is True


def _client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from proactive.engine import proactive_engine
    from routers import proactive as proactive_router

    store = _store(tmp_path)
    monkeypatch.setattr(proactive_engine, "store", store)
    app = FastAPI()
    app.include_router(proactive_router.router)
    return TestClient(app), store


def test_router_saves_quiet_hours_and_rejects_half_pair(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    ok = client.post("/api/v1/proactive/weekly-subscription", json={
        "user_id": 1, "action": "save", "weekday": 1, "hour": 9,
        "quiet_start_hour": 22, "quiet_end_hour": 8, "actor_id": 1,
    }).json()["data"]
    assert ok["subscription"]["quiet_start_hour"] == 22
    assert ok["subscription"]["quiet_end_hour"] == 8

    bad = client.post("/api/v1/proactive/weekly-subscription", json={
        "user_id": 1, "action": "save", "quiet_start_hour": 22,
    }).json()
    assert bad["code"] != 0


def test_router_status_endpoint_is_read_only_and_explains_capability(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    _subscribe(store)
    body = client.get("/api/v1/proactive/weekly-dispatch/status").json()["data"]
    assert body["scheduler"]["enabled"] is False
    assert "未启用" in body["scheduler"]["note"]
    assert body["jobs"] == []
    capability = {c["channel"]: c["connected"] for c in body["capability"]["channels"]}
    assert capability == {"in_app": True, "email": False, "sms": False, "push": False}
