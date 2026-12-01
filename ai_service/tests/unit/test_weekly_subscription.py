"""周报订阅 / 暂停 / 取消 / 幂等下发测试（docs/213）。"""

import os
import sys
from datetime import datetime, timezone

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from proactive import channels  # noqa: E402
from proactive.store import ProactiveStore  # noqa: E402
from proactive.weekly_dispatch import dispatch_due, due_state, iso_week_key  # noqa: E402

MONDAY_905 = datetime(2026, 11, 9, 9, 5)
MONDAY_859 = datetime(2026, 11, 9, 8, 59)


def _store(tmp_path):
    return ProactiveStore(db_path=str(tmp_path / "weekly.db"))


def _subscribe(store, user_id=1, **kwargs):
    params = {"weekday": 1, "hour": 9, "channel": channels.IN_APP}
    params.update(kwargs)
    return store.save_weekly_subscription(user_id, **params)


def _report(user_id, iso_week):
    return {"summary": f"user={user_id} week={iso_week}", "health_score": None}


def test_subscription_persists_across_store_restart(tmp_path):
    path = str(tmp_path / "weekly.db")
    store = ProactiveStore(db_path=path)
    saved = _subscribe(store, weekday=3, hour=18, channel="in_app")
    assert saved["status"] == "active"
    assert saved["subscribed"] is True

    reopened = ProactiveStore(db_path=path)
    loaded = reopened.get_weekly_subscription(1)
    assert loaded["status"] == "active"
    assert loaded["weekday"] == 3
    assert loaded["hour"] == 18
    assert loaded["channel"] == "in_app"


def test_pause_resume_cancel_are_persisted_and_block_dispatch(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, weekday=1, hour=9)

    assert due_state(store.get_weekly_subscription(1), MONDAY_905)["due"] is True

    paused = store.set_weekly_subscription_status(1, "paused")
    assert paused["status"] == "paused"
    assert due_state(paused, MONDAY_905)["reason"] == "status_paused"
    assert dispatch_due(store, _report, now=MONDAY_905) == [
        {"user_id": "1", "iso_week": None, "channel": "in_app",
         "status": "skipped", "reason": "status_paused"}
    ]

    resumed = store.set_weekly_subscription_status(1, "active")
    assert due_state(resumed, MONDAY_905)["due"] is True

    cancelled = store.set_weekly_subscription_status(1, "cancelled")
    assert cancelled["status"] == "cancelled"
    assert due_state(cancelled, MONDAY_905)["reason"] == "cancelled"
    results = dispatch_due(store, _report, now=MONDAY_905)
    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "cancelled"
    assert store.weekly_delivery_exists(1, iso_week_key(MONDAY_905)) is False


def test_cancel_between_scan_and_send_blocks_delivery(tmp_path):
    """扫描拿到 active 快照后用户取消：发送前复查必须拦住，且不留投递记录。"""
    store = _store(tmp_path)
    _subscribe(store, weekday=1, hour=9)
    snapshot = store.list_weekly_subscriptions(1)

    class _StaleScanner:
        def __init__(self, real, stale):
            self.real = real
            self.stale = stale

        def list_weekly_subscriptions(self, user_id=None):
            return self.stale

        def __getattr__(self, name):
            return getattr(self.real, name)

    store.set_weekly_subscription_status(1, "cancelled")
    results = dispatch_due(_StaleScanner(store, snapshot), _report,
                           now=MONDAY_905, user_id=1)
    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "status_changed"
    assert store.latest_weekly_deliveries(1) == []


def test_due_state_uses_each_subscription_timezone(tmp_path):
    """同一 UTC 时刻，按各自订阅时区判断是否到点（跨时区必测）。"""
    store = _store(tmp_path)
    _subscribe(store, user_id=1, weekday=1, hour=9, timezone="Asia/Shanghai")
    _subscribe(store, user_id=2, weekday=1, hour=9, timezone="Asia/Bangkok")

    # UTC 01:05 = 上海周一 09:05（到点）/ 曼谷周一 08:05（未到点）
    now = datetime(2026, 11, 9, 1, 5, tzinfo=timezone.utc)
    assert due_state(store.get_weekly_subscription(1), now)["due"] is True
    bkk = due_state(store.get_weekly_subscription(2), now)
    assert bkk["due"] is False
    assert bkk["reason"] == "before_schedule"


def test_schedule_before_time_is_not_due(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, weekday=1, hour=9)
    state = due_state(store.get_weekly_subscription(1), MONDAY_859)
    assert state["due"] is False
    assert state["reason"] == "before_schedule"


def test_in_app_dispatch_is_idempotent_across_restarts(tmp_path):
    path = str(tmp_path / "weekly.db")
    store = ProactiveStore(db_path=path)
    _subscribe(store, weekday=1, hour=9)

    first = dispatch_due(store, _report, now=MONDAY_905)
    assert first[0]["status"] == "delivered"
    assert first[0]["connected"] is True
    week = iso_week_key(MONDAY_905)
    assert store.weekly_delivery_exists(1, week) is True

    # 同一实例重复扫描
    second = dispatch_due(store, _report, now=MONDAY_905)
    assert second[0]["status"] == "skipped"
    assert second[0]["reason"] == "already_sent_this_week"

    # 模拟实例重启：状态与投递记录都在，不会重复发送
    reopened = ProactiveStore(db_path=path)
    third = dispatch_due(reopened, _report, now=MONDAY_905)
    assert third[0]["status"] == "skipped"
    deliveries = reopened.latest_weekly_deliveries(1)
    assert len(deliveries) == 1
    assert deliveries[0]["status"] == "delivered"
    assert "summary" in deliveries[0]["report"]


def test_unconnected_channel_is_not_reported_as_delivered(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, weekday=1, hour=9, channel="email")

    result = dispatch_due(store, _report, now=MONDAY_905)[0]
    assert result["status"] == "not_connected"
    assert result["connected"] is False
    assert "未接通真实渠道" in result["reason"]

    delivery = store.latest_weekly_deliveries(1)[0]
    assert delivery["status"] == "not_connected"
    assert delivery["channel"] == "email"
    assert delivery["report"] == {}


def test_channel_registry_marks_only_in_app_connected():
    statuses = {c["channel"]: c for c in channels.all_channel_statuses()}
    assert statuses["in_app"]["connected"] is True
    for channel in ("email", "sms", "push"):
        assert statuses[channel]["connected"] is False
        assert "未接通真实渠道" in statuses[channel]["notice"]


def test_generation_failure_is_recorded_not_faked(tmp_path):
    """生成失败：先按可重试排队（不落投递记录），重试耗尽后如实进死信。"""
    store = _store(tmp_path)
    _subscribe(store, weekday=1, hour=9)

    def _boom(user_id, iso_week):
        raise RuntimeError("llm down")

    first = dispatch_due(store, _boom, now=MONDAY_905, max_attempts=2)[0]
    assert first["status"] == "retry_scheduled"
    assert first["retryable"] is True
    assert first["cost"]["known"] is False
    # 可重试失败不占用本周投递槽：没有对外"已发送"记录。
    assert store.latest_weekly_deliveries(1) == []
    assert store.get_weekly_job(1, iso_week_key(MONDAY_905))["state"] == "retry"

    # 立即重扫会被退避挡住，不会无限重生成
    blocked = dispatch_due(store, _boom, now=MONDAY_905, max_attempts=2)[0]
    assert blocked["status"] == "skipped"
    assert blocked["reason"] == "not_claimable"

    # 退避到期后第二次仍失败 → 死信（而不是永远重试）
    later = MONDAY_905.replace(minute=15)
    second = dispatch_due(store, _boom, now=later, max_attempts=2)[0]
    assert second["status"] == "dead_letter"
    delivery = store.latest_weekly_deliveries(1)[0]
    assert delivery["status"] == "dead_letter"
    assert "generate_failed" in delivery["reason"]
    assert delivery["report"] == {}


def test_dry_run_does_not_write_delivery(tmp_path):
    store = _store(tmp_path)
    _subscribe(store, weekday=1, hour=9)
    result = dispatch_due(store, _report, now=MONDAY_905, dry_run=True)[0]
    assert result["status"] == "would_send"
    assert store.weekly_delivery_exists(1, iso_week_key(MONDAY_905)) is False
