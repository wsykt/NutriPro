# -*- coding: utf-8 -*-
"""用户定时提醒（personal.reminder）测试。

覆盖：正常触发 / 未到点 / 时区不可用 / 跨零点静默 / 取消与完成 /
重启租约回收与不补发 / 失败退避与死信 / 外部通道 not_connected /
越权与不存在同构 404 / 默认开关关闭 / 与周报共用调度线程。
"""

import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from config.settings import Settings, settings  # noqa: E402
from proactive import reminders  # noqa: E402
from proactive.engine import proactive_engine  # noqa: E402
from proactive.reminders import ReminderDispatcher, dispatch_due  # noqa: E402
from proactive.scheduler import WeeklyDispatchScheduler  # noqa: E402
from proactive.store import ProactiveStore  # noqa: E402
from routers.proactive import router  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")
OCC = "2026-11-22"


def _store(tmp_path):
    return ProactiveStore(db_path=str(tmp_path / "reminders.db"))


def _now(hour, minute, second=0, tz=TZ):
    return datetime(2026, 11, 22, hour, minute, second, tzinfo=tz)


def _create(store, **overrides):
    payload = {
        "user_id": "u1",
        "title": "喝水",
        "message": "该喝水了",
        "timezone": "Asia/Shanghai",
        "hour": 9,
        "minute": 0,
        "repeat": "once",
        "start_date": OCC,
        "channel": "in_app",
    }
    payload.update(overrides)
    result = store.create_reminder(**payload)
    assert result["reminder"] is not None
    return result["reminder"]


def test_due_delivers_once_and_is_visible(tmp_path):
    store = _store(tmp_path)
    reminder = _create(store)

    results = dispatch_due(store, now=_now(9, 0, 5))

    assert [r["status"] for r in results] == ["delivered"]
    rows = store.latest_reminder_deliveries("u1")
    assert len(rows) == 1
    assert rows[0]["status"] == "delivered"
    assert rows[0]["occurrence_key"] == OCC
    assert rows[0]["payload"]["title"] == "喝水"

    job = store.get_reminder_job("u1", reminder["reminder_id"], OCC)
    assert job["state"] == "delivered"
    assert job["attempts"] == 1

    # 同一时点再跑：不重复触发、不新增记录。
    again = dispatch_due(store, now=_now(9, 1))
    assert again[0]["status"] == "skipped"
    assert len(store.latest_reminder_deliveries("u1")) == 1


def test_before_schedule_does_not_trigger(tmp_path):
    store = _store(tmp_path)
    _create(store)

    results = dispatch_due(store, now=_now(8, 59))

    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "before_schedule"
    assert store.latest_reminder_deliveries("u1") == []


def test_timezone_unavailable_skips_without_server_time_fallback(tmp_path):
    store = _store(tmp_path)
    reminder = _create(store, timezone="Mars/Olympus")

    results = dispatch_due(store, now=_now(9, 30))

    assert results[0]["status"] == "skipped"
    assert results[0]["reason"] == "timezone_unavailable"
    assert store.latest_reminder_deliveries("u1") == []
    fresh = store.get_reminder("u1", reminder["reminder_id"])
    assert fresh["last_skip_reason"] == "timezone_unavailable"
    assert reminders.next_due_local(fresh) is None


def test_cross_midnight_quiet_hours_skips_and_never_backfills(tmp_path):
    store = _store(tmp_path)
    _create(store, hour=7, quiet_start_hour=22, quiet_end_hour=8)

    results = dispatch_due(store, now=_now(7, 5))
    assert results[0]["status"] == "skipped"
    assert results[0]["delivery_status"] == "skipped"
    assert results[0]["reason"] == "quiet_hours"

    rows = store.latest_reminder_deliveries("u1")
    assert len(rows) == 1
    assert rows[0]["status"] == "skipped"
    assert rows[0]["reason"] == "quiet_hours"

    # 静默结束后不补发，仍然只有这一条跳过记录。
    later = dispatch_due(store, now=_now(8, 5))
    assert later[0]["status"] == "skipped"
    assert len(store.latest_reminder_deliveries("u1")) == 1


def test_cancel_and_complete_stop_future_triggers(tmp_path):
    store = _store(tmp_path)
    cancelled = _create(store, title="取消的")
    store.set_reminder_status("u1", cancelled["reminder_id"], "cancelled")
    assert reminders.next_due_local(store.get_reminder("u1", cancelled["reminder_id"])) is None

    completed = _create(store, title="完成的")
    store.set_reminder_status("u1", completed["reminder_id"], "completed")

    results = dispatch_due(store, now=_now(9, 5))
    assert results == []
    assert store.latest_reminder_deliveries("u1") == []


def test_cancel_after_delivery_keeps_single_record(tmp_path):
    store = _store(tmp_path)
    reminder = _create(store)
    assert dispatch_due(store, now=_now(9, 0, 5))[0]["status"] == "delivered"

    store.set_reminder_status("u1", reminder["reminder_id"], "cancelled")
    again = dispatch_due(store, now=_now(9, 2))
    assert again == []
    assert len(store.latest_reminder_deliveries("u1")) == 1


def test_restart_reclaims_expired_lease_and_retries(tmp_path):
    store = _store(tmp_path)
    reminder = _create(store)

    # 模拟进程在认领后崩溃：租约 1 秒，之后没有任何 finalize。
    claim = store.claim_reminder_job(
        user_id="u1", reminder_id=reminder["reminder_id"], occurrence_key=OCC,
        channel="in_app", owner="crashed", lease_seconds=1,
        max_attempts=3, now=_now(9, 0, 10))
    assert claim["claimed"] is True

    results = dispatch_due(store, now=_now(9, 1))

    assert results[0]["status"] == "delivered"
    assert results[0]["attempts"] == 2
    rows = store.latest_reminder_deliveries("u1")
    assert len(rows) == 1
    assert rows[0]["status"] == "delivered"


def test_restart_does_not_backfill_past_occurrence(tmp_path):
    store = _store(tmp_path)
    reminder = _create(store)

    store.claim_reminder_job(
        user_id="u1", reminder_id=reminder["reminder_id"], occurrence_key=OCC,
        channel="in_app", owner="crashed", lease_seconds=1,
        max_attempts=3, now=_now(9, 0, 10))

    # 一小时后才恢复：超过迟到窗口，记 missed 而不是补发。
    results = dispatch_due(store, now=_now(10, 0))

    assert results[0]["status"] == "missed"
    assert results[0]["reason"] == "missed_window"
    rows = store.latest_reminder_deliveries("u1")
    assert len(rows) == 1
    assert rows[0]["status"] == "missed"


def test_retryable_failure_backs_off_then_dead_letters(tmp_path):
    store = _store(tmp_path)
    _create(store)

    def boom(channel, user_id, payload):
        raise TimeoutError("network down")

    first = dispatch_due(store, now=_now(9, 0, 5), deliverer=boom,
                         max_attempts=3, backoff_base_seconds=1)
    assert first[0]["status"] == "retry"
    assert first[0]["retry_in_seconds"] == 1
    assert store.latest_reminder_deliveries("u1") == []

    second = dispatch_due(store, now=_now(9, 0, 7), deliverer=boom,
                          max_attempts=3, backoff_base_seconds=1)
    assert second[0]["status"] == "retry"

    third = dispatch_due(store, now=_now(9, 0, 9), deliverer=boom,
                         max_attempts=3, backoff_base_seconds=1)
    assert third[0]["status"] == "dead_letter"

    rows = store.latest_reminder_deliveries("u1")
    assert len(rows) == 1
    assert rows[0]["status"] == "dead_letter"
    assert "TimeoutError" in rows[0]["reason"]

    # 死信占住时点：之后不再触发、不再新增。
    fourth = dispatch_due(store, now=_now(9, 0, 20), deliverer=boom)
    assert fourth[0]["status"] == "skipped"
    assert len(store.latest_reminder_deliveries("u1")) == 1


def test_external_channel_is_not_connected_and_occupies_slot(tmp_path):
    store = _store(tmp_path)
    _create(store, channel="email")

    results = dispatch_due(store, now=_now(9, 0, 5))

    assert results[0]["status"] == "not_connected"
    rows = store.latest_reminder_deliveries("u1")
    assert len(rows) == 1
    assert rows[0]["status"] == "not_connected"
    assert "未接通" in rows[0]["reason"]

    again = dispatch_due(store, now=_now(9, 1))
    assert again[0]["status"] == "skipped"
    assert len(store.latest_reminder_deliveries("u1")) == 1


def test_cross_user_and_missing_are_isomorphic_404(tmp_path, monkeypatch):
    store = _store(tmp_path)
    reminder = _create(store, user_id="1")

    app = FastAPI()
    app.include_router(router)
    monkeypatch.setattr(proactive_engine, "store", store)
    client = TestClient(app)

    forbidden = client.post("/api/v1/proactive/reminders", json={
        "user_id": 2, "action": "cancel", "reminder_id": reminder["reminder_id"]})
    missing = client.post("/api/v1/proactive/reminders", json={
        "user_id": 2, "action": "cancel", "reminder_id": "does-not-exist"})

    assert forbidden.status_code == 404
    assert missing.status_code == 404
    assert forbidden.json() == missing.json()
    # 越权操作没有改动原提醒。
    assert store.get_reminder("1", reminder["reminder_id"])["status"] == "active"


def test_save_is_rejected_when_feature_disabled(tmp_path, monkeypatch):
    store = _store(tmp_path)
    app = FastAPI()
    app.include_router(router)
    monkeypatch.setattr(proactive_engine, "store", store)
    monkeypatch.setattr(settings, "REMINDER_SCHEDULE_ENABLED", False)
    client = TestClient(app)

    response = client.post("/api/v1/proactive/reminders", json={
        "user_id": 1, "action": "save", "title": "喝水", "message": "该喝水了",
        "hour": 9, "minute": 0, "repeat": "once", "start_date": OCC,
        "timezone": "Asia/Shanghai", "channel": "in_app"})

    assert response.status_code == 403
    assert response.json()["detail"] == "FEATURE_DISABLED"
    assert store.list_reminders(1, include_inactive=True) == []


def test_scheduler_reuses_one_thread_for_reminders(tmp_path):
    store = _store(tmp_path)
    _create(store)

    scheduler = WeeklyDispatchScheduler(
        store,
        interval_seconds=0.05,
        weekly_enabled=False,
        reminder_dispatcher=ReminderDispatcher(store),
    )
    summary = scheduler.run_once(now=_now(9, 0, 5))

    assert summary["weekly_enabled"] is False
    assert summary["reminders"]["counts"]["delivered"] == 1
    assert len(store.latest_reminder_deliveries("u1")) == 1
