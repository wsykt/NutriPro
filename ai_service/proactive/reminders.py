"""用户定时提醒（personal.reminder）的判定与单轮下发。

纪律与周报一致，并且直接复用周报的实现，不另造调度器：

* 时区：``weekly_dispatch.resolve_timezone`` / ``local_now``；解析失败返回
  ``timezone_unavailable`` 并跳过，**不退回服务器本地时间**。
* 静默时段：``weekly_dispatch._in_quiet_hours``，支持跨零点 ``[start, end)``。
* 退避：``weekly_dispatch.retry_backoff_seconds``。
* 租约/死信：``ProactiveStore`` 的 reminder_* 方法，字段与 weekly job 同构；
  次数耗尽写 ``dead_letter`` 并占住该时点。
* 槽位：``(user_id, reminder_id, 本地日期)``，唯一约束保证同一时点只落一条。
* 迟到窗口：超过 ``REMINDER_LATE_WINDOW_SECONDS`` 记 ``missed``，不补发。

外部通道未接通时 ``channels.deliver`` 返回 ``not_connected``：如实落库、
占住时点、不重试，也不伪装成 delivered。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Any, Callable, Dict, List, Optional

from config.settings import settings
from proactive import channels
from proactive.weekly_dispatch import (
    BACKOFF_BASE_SECONDS,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    RETRYABLE_EXCEPTIONS,
    TimezoneUnavailable,
    _in_quiet_hours,
    default_owner,
    local_now,
    retry_backoff_seconds,
)

logger = logging.getLogger(__name__)

STATUS_DELIVERED = "delivered"
STATUS_NOT_CONNECTED = "not_connected"
STATUS_SKIPPED = "skipped"
STATUS_MISSED = "missed"
STATUS_DEAD_LETTER = "dead_letter"


def _late_window_seconds() -> int:
    return max(0, int(getattr(settings, "REMINDER_LATE_WINDOW_SECONDS", 300)))


def _parse_date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def reminder_due_state(
    reminder: Dict[str, Any],
    now: Optional[datetime] = None,
    late_window_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """判断此刻是否应触发，并给出可解释的原因。

    ``terminal=True`` 表示该时点应当直接落终态（skipped/missed），之后
    不再尝试；``terminal=False`` 的跳过只是"现在还没到/暂时不可判"。
    """
    status = reminder.get("status")
    if status == "cancelled":
        return {"due": False, "reason": "cancelled", "terminal": False}
    if status != "active":
        return {"due": False, "reason": f"status_{status or 'unknown'}", "terminal": False}

    timezone_name = reminder.get("timezone") or "Asia/Shanghai"
    try:
        local = local_now(timezone_name, now)
    except TimezoneUnavailable as exc:
        # 明确跳过，不拿服务器时间凑数。
        return {
            "due": False,
            "reason": "timezone_unavailable",
            "terminal": False,
            "detail": str(exc),
        }

    repeat = reminder.get("repeat") or "once"
    start = _parse_date(reminder.get("start_date"))
    today = local.date()
    if start is None:
        return {"due": False, "reason": "invalid_start_date", "terminal": True,
                "occurrence_key": today.isoformat()}

    if repeat == "once":
        if today > start:
            return {
                "due": False, "reason": "missed_window", "terminal": True,
                "occurrence_key": start.isoformat(),
                "scheduled_local_at": _scheduled_iso(start, reminder),
            }
        if today < start:
            return {"due": False, "reason": "before_schedule", "terminal": False,
                    "occurrence_key": start.isoformat()}
        occurrence_date = start
    else:
        if today < start:
            return {"due": False, "reason": "before_schedule", "terminal": False,
                    "occurrence_key": today.isoformat()}
        occurrence_date = today

    scheduled = datetime.combine(
        occurrence_date,
        time(int(reminder.get("hour") or 0), int(reminder.get("minute") or 0)),
        tzinfo=local.tzinfo,
    )
    scheduled_iso = scheduled.isoformat()
    occurrence_key = occurrence_date.isoformat()

    # 静默时段按“计划时刻”判定：22→8 的跨零点窗口内，7 点的提醒整次跳过，
    # 不等到 8 点后再补发。
    if _in_quiet_hours(
        scheduled.hour,
        reminder.get("quiet_start_hour"),
        reminder.get("quiet_end_hour"),
    ):
        return {
            "due": False, "reason": "quiet_hours", "terminal": True,
            "occurrence_key": occurrence_key,
            "scheduled_local_at": scheduled_iso,
        }

    if local < scheduled:
        return {
            "due": False, "reason": "before_schedule", "terminal": False,
            "occurrence_key": occurrence_key,
            "scheduled_local_at": scheduled_iso,
        }

    window = (_late_window_seconds() if late_window_seconds is None
              else int(late_window_seconds))
    if (local - scheduled).total_seconds() > window:
        return {
            "due": False, "reason": "missed_window", "terminal": True,
            "occurrence_key": occurrence_key,
            "scheduled_local_at": scheduled_iso,
        }

    return {
        "due": True, "reason": "due", "terminal": False,
        "occurrence_key": occurrence_key,
        "scheduled_local_at": scheduled_iso,
    }


def _scheduled_iso(day: date, reminder: Dict[str, Any]) -> str:
    return datetime.combine(
        day, time(int(reminder.get("hour") or 0), int(reminder.get("minute") or 0))
    ).isoformat()


def next_due_local(
    reminder: Dict[str, Any], now: Optional[datetime] = None,
) -> Optional[str]:
    """站内展示用的“下一次计划时刻”（ISO，带用户时区）。

    已取消/完成的不再显示“下次”；一次性提醒若计划时刻已过也返回 None，
    避免把已错过/已触发的时间伪装成未来计划。
    """
    if reminder.get("status") != "active":
        return None
    try:
        local = local_now(reminder.get("timezone") or "Asia/Shanghai", now)
    except TimezoneUnavailable:
        return None
    today = local.date()
    start = _parse_date(reminder.get("start_date"))
    if start is None:
        return None
    hour = int(reminder.get("hour") or 0)
    minute = int(reminder.get("minute") or 0)
    if (reminder.get("repeat") or "once") == "once":
        candidate = datetime.combine(start, time(hour, minute), tzinfo=local.tzinfo)
        return candidate.isoformat() if candidate >= local else None
    while today < start:
        today = start
    candidate = datetime.combine(today, time(hour, minute), tzinfo=local.tzinfo)
    if candidate < local:
        candidate += timedelta(days=1)
    return candidate.isoformat()


def _delivery_payload(
    reminder: Dict[str, Any], state: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "reminder_id": reminder.get("reminder_id"),
        "title": reminder.get("title"),
        "message": reminder.get("message"),
        "occurrence_key": state.get("occurrence_key"),
        "scheduled_local_at": state.get("scheduled_local_at"),
        "timezone": reminder.get("timezone"),
    }


def dispatch_due(
    store: Any,
    deliverer: Optional[Callable[[str, Any, Dict[str, Any]], Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
    user_id: Any = None,
    owner: Optional[str] = None,
    lease_seconds: Optional[int] = None,
    max_attempts: Optional[int] = None,
    backoff_base_seconds: Optional[int] = None,
    late_window_seconds: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """扫描并下发到期的用户提醒，返回每一步的结果（含跳过原因）。"""
    send = deliverer or channels.deliver
    owner = owner or default_owner()
    lease_seconds = (DEFAULT_LEASE_SECONDS if lease_seconds is None
                     else int(lease_seconds))
    max_attempts = (DEFAULT_MAX_ATTEMPTS if max_attempts is None
                    else int(max_attempts))
    backoff_base = (BACKOFF_BASE_SECONDS if backoff_base_seconds is None
                    else int(backoff_base_seconds))
    clock = now or datetime.now(dt_timezone.utc)
    results: List[Dict[str, Any]] = []

    # 重启补偿：崩溃进程留下的过期租约先放回重试；次数已满的转死信占槽。
    reclaimed = store.reclaim_expired_reminder_leases(
        clock, max_attempts=max_attempts)
    if reclaimed:
        logger.warning("提醒下发：回收过期租约 %d 条", reclaimed)

    for reminder in store.list_reminders(user_id, include_inactive=False):
        uid = reminder.get("user_id")
        rid = reminder.get("reminder_id")
        state = reminder_due_state(
            reminder, now=clock, late_window_seconds=late_window_seconds)
        channel = reminder.get("channel") or channels.IN_APP
        base = {
            "user_id": uid,
            "reminder_id": rid,
            "occurrence_key": state.get("occurrence_key"),
            "channel": channel,
        }

        if not state.get("due"):
            reason = state.get("reason")
            if state.get("terminal") and state.get("occurrence_key"):
                # 静默/错过也占住该时点，避免静默结束后“迟到补发”。
                delivered_status = (
                    STATUS_SKIPPED if reason == "quiet_hours" else STATUS_MISSED)
                claim = store.claim_reminder_job(
                    user_id=uid, reminder_id=rid,
                    occurrence_key=state["occurrence_key"], channel=channel,
                    owner=owner, lease_seconds=lease_seconds,
                    max_attempts=max_attempts, now=clock,
                )
                if claim.get("claimed"):
                    store.finalize_reminder_delivery(
                        user_id=uid, reminder_id=rid,
                        occurrence_key=state["occurrence_key"], channel=channel,
                        owner=owner, status=delivered_status, reason=reason,
                        scheduled_local_at=state.get("scheduled_local_at"),
                    )
                    results.append({
                        **base, "status": delivered_status, "reason": reason,
                        "delivery_status": delivered_status,
                    })
                else:
                    results.append({
                        **base, "status": "skipped",
                        "reason": claim.get("reason") or "already_handled",
                    })
                continue
            # 未到点 / 时区不可用：只记录最近判定原因，不落时点记录。
            store.mark_reminder_checked(uid, rid, reason)
            results.append({**base, "status": "skipped", "reason": reason,
                            "detail": state.get("detail")})
            continue

        claim = store.claim_reminder_job(
            user_id=uid, reminder_id=rid,
            occurrence_key=state["occurrence_key"], channel=channel,
            owner=owner, lease_seconds=lease_seconds,
            max_attempts=max_attempts, now=clock,
        )
        if not claim.get("claimed"):
            job = claim.get("job") or {}
            reason = claim.get("reason")
            if reason == "attempts_exhausted":
                reason = "already_handled:dead_letter"
            results.append({
                **base, "status": "skipped", "reason": reason,
                "job_state": job.get("state"), "attempts": job.get("attempts"),
                "next_attempt_at": job.get("next_attempt_at"),
            })
            continue

        job = claim.get("job") or {}
        attempts = int(job.get("attempts") or 1)
        base["attempts"] = attempts

        # 认领后重读：扫描开始后用户可能已取消/完成。
        fresh = store.get_reminder(uid, rid)
        if not fresh or fresh.get("status") != "active":
            store.release_reminder_job(
                user_id=uid, reminder_id=rid,
                occurrence_key=state["occurrence_key"], owner=owner,
                error="status_changed", next_attempt_at=None, state="pending")
            results.append({**base, "status": "skipped", "reason": "status_changed"})
            continue

        payload = _delivery_payload(fresh, state)
        try:
            outcome = send(channel, uid, payload)
        except RETRYABLE_EXCEPTIONS as exc:
            outcome = {
                "status": "failed", "retryable": True,
                "reason": f"channel_network_error:{type(exc).__name__}",
            }
        except Exception as exc:  # noqa: BLE001 - 供应商业务拒绝不重试
            outcome = {
                "status": "failed", "retryable": False,
                "reason": f"channel_rejected:{type(exc).__name__}",
            }

        status = str((outcome or {}).get("status") or "failed")
        reason = str((outcome or {}).get("reason") or "")

        if status == STATUS_DELIVERED:
            saved = store.finalize_reminder_delivery(
                user_id=uid, reminder_id=rid,
                occurrence_key=state["occurrence_key"], channel=channel,
                owner=owner, status=STATUS_DELIVERED, reason="ok",
                payload=payload,
                scheduled_local_at=state.get("scheduled_local_at"),
            )
            results.append({
                **base,
                "status": "delivered" if saved.get("published") else "skipped",
                "reason": saved.get("reason"),
                "delivery_status": STATUS_DELIVERED,
            })
            continue

        if status == STATUS_NOT_CONNECTED:
            # 未接通：如实落库并占槽，不重试、不伪装成功。
            saved = store.finalize_reminder_delivery(
                user_id=uid, reminder_id=rid,
                occurrence_key=state["occurrence_key"], channel=channel,
                owner=owner, status=STATUS_NOT_CONNECTED, reason=reason,
                payload=payload,
                scheduled_local_at=state.get("scheduled_local_at"),
            )
            results.append({
                **base,
                "status": "not_connected" if saved.get("published") else "skipped",
                "reason": saved.get("reason") or reason,
                "delivery_status": STATUS_NOT_CONNECTED,
            })
            continue

        if bool((outcome or {}).get("retryable")) and attempts < max_attempts:
            delay = retry_backoff_seconds(attempts, base=backoff_base)
            store.release_reminder_job(
                user_id=uid, reminder_id=rid,
                occurrence_key=state["occurrence_key"], owner=owner,
                error=reason or "retryable_failure",
                next_attempt_at=clock + timedelta(seconds=delay),
                state="retry",
            )
            results.append({
                **base, "status": "retry", "reason": reason or "retryable_failure",
                "retry_in_seconds": delay,
            })
            continue

        # 不可重试或次数耗尽：死信占住该时点，不再提供“再试一次”。
        store.mark_reminder_dead_letter(
            user_id=uid, reminder_id=rid,
            occurrence_key=state["occurrence_key"],
            reason=(reason or status or "failed")[:500],
            channel=channel,
            scheduled_local_at=state.get("scheduled_local_at"),
        )
        results.append({
            **base, "status": "dead_letter", "reason": reason or status,
            "delivery_status": STATUS_DEAD_LETTER,
        })

    return results


class ReminderDispatcher:
    """给现有调度线程调用的单轮执行器（不创建新线程）。"""

    def __init__(self, store: Any, deliverer: Optional[Callable] = None):
        self.store = store
        self.deliverer = deliverer

    def run_once(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        results = dispatch_due(self.store, deliverer=self.deliverer, now=now)
        counts: Dict[str, int] = {}
        for item in results:
            key = str(item.get("status") or "unknown")
            counts[key] = counts.get(key, 0) + 1
        return {"results": results, "counts": counts}
