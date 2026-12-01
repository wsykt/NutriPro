"""周报下发（docs/213 / P10）。

职责：把"用户打开页面才回答"推进到"经授权的周期服务"。约束：

* 只下发 ``status=active && enabled`` 的订阅；暂停/取消立即生效；
* 同一用户同一 ISO 周最多投递一次（``weekly_delivery`` 唯一约束 +
  ``weekly_dispatch_job`` 行级认领 + 租约，多实例/重复触发只发一次）；
* **发送前重新读取订阅状态**，退订生效点是最终落库事务（``finalize``）；
* 时区按订阅自身 ``timezone`` 换算，不拿服务器本地时间代替；时区数据
  不可用时跳过并明示，不猜；
* 静默时段命中则跳过，等过了时段下一轮自然到点；
* 失败分可重试/不可重试：可重试按指数退避、有次数上限，超限进死信，
  不会无限重生成；重试复用同一周唯一投递槽，不会给用户重复发。
  次数耗尽的终态是 ``dead_letter``：写一条占周槽位的记录（站内可见、带原因），
  同周不再重试、下一周也不会补发上一期。
* 通道返回 ``not_connected`` 时如实记录，不伪造发送成功。

调度：``scheduler.py`` 提供进程内常驻调度（默认关闭，需显式开启）；
外部 cron 也可继续调用 ``POST /api/v1/proactive/weekly-report/dispatch``，
两者共用同一套认领/租约/幂等逻辑，不建第二套。
"""

from __future__ import annotations

import logging
import os
import socket
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

try:  # Windows 未安装 tzdata 时 ZoneInfo 不可用；P10 起不再静默退回系统时区。
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - 取决于运行环境
    ZoneInfo = None  # type: ignore

from config.settings import Settings
from proactive import channels

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = getattr(Settings, "WEEKLY_REPORT_TIMEZONE", "Asia/Shanghai")
DEFAULT_LEASE_SECONDS = int(getattr(Settings, "WEEKLY_DISPATCH_LEASE_SECONDS", 120))
DEFAULT_MAX_ATTEMPTS = int(getattr(Settings, "WEEKLY_DISPATCH_MAX_ATTEMPTS", 3))
BACKOFF_BASE_SECONDS = int(getattr(Settings, "WEEKLY_DISPATCH_BACKOFF_BASE_SECONDS", 60))
BACKOFF_MAX_SECONDS = int(getattr(Settings, "WEEKLY_DISPATCH_BACKOFF_MAX_SECONDS", 3600))

# 可重试失败的统一标记：适配器/生成器抛这些异常时允许退避重试。
RETRYABLE_EXCEPTIONS = (TimeoutError, ConnectionError)


class TimezoneUnavailable(RuntimeError):
    """订阅时区无法解析（tzdata 缺失/时区名非法）。"""


class NonRetryableDispatchError(RuntimeError):
    """不可重试的生成失败（例如参数非法、数据形状永久不兼容）。"""


def default_owner() -> str:
    """任务 owner 标识：主机 + 进程 + 随机后缀，区分多实例/多线程。"""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def iso_week_key(local_now: datetime) -> str:
    year, week, _ = local_now.isocalendar()
    return f"{year}-W{week:02d}"


def resolve_timezone(timezone: str):
    """解析 IANA 时区；失败抛 ``TimezoneUnavailable``，不退回服务器时区。"""
    name = (timezone or DEFAULT_TIMEZONE).strip()
    if ZoneInfo is None:
        raise TimezoneUnavailable("zoneinfo 不可用（缺少 tzdata）")
    try:
        return ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001 - 时区名非法/数据缺失
        raise TimezoneUnavailable(f"无法解析时区 {name!r}: {exc}") from exc


def local_now(timezone: str, now: Optional[datetime] = None) -> datetime:
    """把某一时刻换算到订阅时区。

    与旧实现的区别：解析失败不再静默使用服务器本地时间——那样会让
    "跨时区用户"在错误的时间收到周报，而且看起来一切正常。
    """
    tz = resolve_timezone(timezone)
    if now is None:
        return datetime.now(tz)
    if now.tzinfo is None:
        # 注入的 naive 时间按"该时区的墙钟时间"解释（测试与运维手填都更直观）。
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def _in_quiet_hours(hour: int, start: Optional[int], end: Optional[int]) -> bool:
    """判断本地小时是否落在静默时段 ``[start, end)``；支持跨零点。"""
    if start is None or end is None:
        return False
    start, end = int(start), int(end)
    if start == end:
        return False  # 起止相同视为未设置，不做 24 小时静默
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def due_state(subscription: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """判断订阅此刻是否应当下发，并给出可解释的跳过原因。"""
    status = subscription.get("status")
    if status == "cancelled":
        return {"due": False, "reason": "cancelled"}
    if status != "active":
        return {"due": False, "reason": f"status_{status or 'unknown'}"}
    if not subscription.get("enabled", False):
        return {"due": False, "reason": "disabled"}

    try:
        local = local_now(subscription.get("timezone") or DEFAULT_TIMEZONE, now)
    except TimezoneUnavailable as exc:
        # 时区不可解析时宁可这轮不发，也不按服务器时间误发。
        logger.warning("周报时区不可用 user=%s: %s",
                       subscription.get("user_id"), exc)
        return {"due": False, "reason": "timezone_unavailable",
                "detail": str(exc)}

    week = iso_week_key(local)
    if subscription.get("last_sent_week") == week:
        return {"due": False, "reason": "already_sent_this_week", "iso_week": week}

    if _in_quiet_hours(local.hour, subscription.get("quiet_start_hour"),
                       subscription.get("quiet_end_hour")):
        return {"due": False, "reason": "quiet_hours", "iso_week": week,
                "local_hour": local.hour}

    scheduled_weekday = int(subscription.get("weekday") or 1)
    scheduled_hour = int(subscription.get("hour") or 0)
    if (local.isoweekday(), local.hour) < (scheduled_weekday, scheduled_hour):
        return {"due": False, "reason": "before_schedule", "iso_week": week}
    return {"due": True, "reason": "due", "iso_week": week}


def retry_backoff_seconds(attempts: int,
                          base: Optional[int] = None,
                          cap: Optional[int] = None) -> int:
    """指数退避：第 1 次失败等 base，第 2 次 2×base……封顶 cap。"""
    base = BACKOFF_BASE_SECONDS if base is None else int(base)
    cap = BACKOFF_MAX_SECONDS if cap is None else int(cap)
    return min(max(0, cap), max(1, base) * (2 ** max(0, int(attempts) - 1)))


def _default_report_generator(subscription: Dict[str, Any], iso_week: str) -> Dict[str, Any]:
    from agent.weekly_report import WeeklyReportSummaryAgent
    from agent.weekly_stats import build_weekly_stats

    # iso_week is the delivery slot. The previous Monday–Sunday is already closed
    # in the subscriber's timezone and stays the same across retries.
    year, week = map(int, iso_week.split("-W"))
    end_date = date.fromisocalendar(year, week, 1) - timedelta(days=1)
    stats = build_weekly_stats(
        subscription["user_id"], end_date=end_date,
        timezone=subscription.get("timezone") or DEFAULT_TIMEZONE,
    )
    if stats["data_quality"] in {"fetch_failed", "unknown"}:
        raise ConnectionError("weekly_diet_data_unavailable")
    return WeeklyReportSummaryAgent.summarize_facts(stats)


def _default_authorizer(subscription: Dict[str, Any]) -> Dict[str, Any]:
    """投递时权限复查：本人直接通过；代管人必须仍是已确认关系。

    关系数据在 Java，查询失败按"查不了"拒绝（fail-closed）。临时不可用
    （``LOOKUP_UNAVAILABLE``）不暂停订阅，交给退避重试；撤权/非关系/待确认
    则拒绝并暂停订阅，避免每周重复撞同一个门。
    """
    actor = subscription.get("actor_id") or subscription.get("user_id")
    subject = subscription.get("user_id")
    if str(actor) == str(subject):
        return {"allowed": True, "reason": "self", "retryable": False}

    from agent.team.access_gate import decide
    from agent.team.contracts import AccessAction
    from agent.team.relation_gateway import HttpRelationGateway

    try:
        actor_id, subject_id = int(actor), int(subject)
    except (TypeError, ValueError):
        return {"allowed": False, "reason": "invalid_actor", "retryable": False}
    decision = decide(actor_id, subject_id, AccessAction.READ, HttpRelationGateway())
    if decision.allowed:
        return {"allowed": True, "reason": "guardian_confirmed", "retryable": False}
    reason = decision.reason.value.lower()
    return {
        "allowed": False,
        "reason": reason,
        "retryable": reason == "lookup_unavailable",
        "detail": decision.message,
    }


def _cost_metadata(uses_default_generator: bool) -> Dict[str, Any]:
    if uses_default_generator:
        return {"known": True, "model_calls": 0, "tokens": 0,
                "reason": "站内周报使用确定性汇总，无模型调用"}
    return {
        "known": False,
        "reason": "周报生成链路未回传 token/费用，成本未知（不等于 0）",
    }


def dispatch_due(
    store: Any,
    report_generator: Optional[Callable[[Dict[str, Any], str], Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
    user_id: Any = None,
    dry_run: bool = False,
    owner: Optional[str] = None,
    authorizer: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    lease_seconds: Optional[int] = None,
    max_attempts: Optional[int] = None,
    backoff_base_seconds: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """扫描并下发到期的周报订阅。返回每一步的结果（成功与跳过都可解释）。"""
    generator = report_generator or _default_report_generator
    cost = _cost_metadata(report_generator is None)
    authorize = authorizer or _default_authorizer
    owner = owner or default_owner()
    lease_seconds = DEFAULT_LEASE_SECONDS if lease_seconds is None else int(lease_seconds)
    max_attempts = DEFAULT_MAX_ATTEMPTS if max_attempts is None else int(max_attempts)
    clock = now or datetime.now(timezone.utc)
    results: List[Dict[str, Any]] = []

    # 重启补偿：先把崩溃进程留下的过期租约放回可重试；次数已满的直接
    # 收口为 dead_letter 并占用该周槽位。
    if not dry_run:
        reclaimed = store.reclaim_expired_leases(clock, max_attempts=max_attempts)
        if reclaimed:
            logger.warning("周报下发：回收过期租约 %d 条", reclaimed)

    for sub in store.list_weekly_subscriptions(user_id):
        uid = sub.get("user_id")
        state = due_state(sub, now)
        base = {
            "user_id": uid,
            "iso_week": state.get("iso_week"),
            "channel": sub.get("channel"),
        }
        if not state["due"]:
            reason = state["reason"]
            # "本周已处理过"不等于"已发送"：未接通的通道/死信也占周槽位，
            # 必须把真实终态带出来，不能统一说成 already_sent。
            if reason == "already_sent_this_week" and state.get("iso_week"):
                terminal = store.weekly_delivery_status(uid, state["iso_week"])
                if terminal and terminal != "delivered":
                    reason = f"already_handled_this_week:{terminal}"
            results.append({**base, "status": "skipped", "reason": reason})
            continue
        iso_week = state["iso_week"]
        if store.weekly_delivery_exists(uid, iso_week):
            terminal = store.weekly_delivery_status(uid, iso_week) or "unknown"
            reason = ("already_delivered" if terminal == "delivered"
                      else f"already_handled_this_week:{terminal}")
            results.append({**base, "status": "skipped", "reason": reason})
            continue
        if dry_run:
            results.append({**base, "status": "would_send", "reason": "dry_run"})
            continue

        claim = store.claim_weekly_job(
            user_id=uid, iso_week=iso_week,
            channel=sub.get("channel") or channels.IN_APP,
            owner=owner, lease_seconds=lease_seconds,
            max_attempts=max_attempts, now=clock,
        )
        if not claim.get("claimed"):
            job = claim.get("job") or {}
            reason = claim.get("reason")
            if reason == "attempts_exhausted":
                reason = "already_handled_this_week:dead_letter"
            results.append({
                **base, "status": "skipped", "reason": reason,
                "job_state": job.get("state"), "attempts": job.get("attempts"),
                "next_attempt_at": job.get("next_attempt_at"),
            })
            continue

        job = claim.get("job") or {}
        attempts = int(job.get("attempts") or 1)
        base["attempts"] = attempts

        # 发送前重新校验：扫描开始后用户可能已暂停/取消。
        fresh = store.get_weekly_subscription(uid)
        if fresh.get("status") != "active" or not fresh.get("enabled"):
            store.release_weekly_job(
                user_id=uid, iso_week=iso_week, owner=owner,
                error="status_changed", next_attempt_at=None, state="pending")
            results.append({**base, "status": "skipped", "reason": "status_changed"})
            continue

        auth = authorize(fresh)
        if not auth.get("allowed"):
            if auth.get("retryable"):
                # 关系查询临时不可用：不暂停订阅，退避后重试。
                next_at = clock + timedelta(seconds=retry_backoff_seconds(
                    attempts, backoff_base_seconds))
                store.release_weekly_job(
                    user_id=uid, iso_week=iso_week, owner=owner,
                    error=f"auth_unavailable:{auth.get('reason')}",
                    next_attempt_at=next_at, state="retry")
                results.append({
                    **base, "status": "retry_scheduled",
                    "reason": f"auth_unavailable:{auth.get('reason')}",
                    "next_attempt_at": next_at.isoformat(timespec="seconds"),
                })
                continue
            # 撤权/非关系/待确认：拒发并暂停订阅，避免每周重复撞门。
            finalized = store.finalize_weekly_delivery(
                user_id=uid, iso_week=iso_week,
                channel=sub.get("channel") or channels.IN_APP,
                owner=owner, status="denied",
                reason=f"permission_denied:{auth.get('reason')}",
                report={}, consume_week=True, pause_subscription=True)
            if not finalized.get("published"):
                refused = _release_unpublished(store, uid, iso_week, owner, finalized)
                results.append({**base, "status": "skipped", "reason": refused,
                                "recorded": False})
                continue
            results.append({
                **base, "status": "denied",
                "reason": f"permission_denied:{auth.get('reason')}",
                "subscription_paused": True,
            })
            continue

        try:
            report = generator(fresh, iso_week)
        except NonRetryableDispatchError as exc:
            finalized = store.finalize_weekly_delivery(
                user_id=uid, iso_week=iso_week,
                channel=sub.get("channel") or channels.IN_APP,
                owner=owner, status="failed",
                reason=f"generate_failed_non_retryable:{type(exc).__name__}",
                report={}, consume_week=True)
            if not finalized.get("published"):
                refused = _release_unpublished(store, uid, iso_week, owner, finalized)
                results.append({**base, "status": "skipped", "reason": refused,
                                "recorded": False})
                _log_generation_failure(uid, iso_week, exc, attempts, max_attempts)
                continue
            results.append({**base, "status": "failed",
                            "reason": "generate_failed_non_retryable",
                            "retryable": False, "cost": cost})
            _log_generation_failure(uid, iso_week, exc, attempts, max_attempts)
            continue
        except Exception as exc:  # noqa: BLE001 - 生成失败要如实记录，不冒充成功
            _log_generation_failure(uid, iso_week, exc, attempts, max_attempts)
            if attempts >= max_attempts:
                finalized = store.finalize_weekly_delivery(
                    user_id=uid, iso_week=iso_week,
                    channel=sub.get("channel") or channels.IN_APP,
                    owner=owner, status="dead_letter",
                    reason=f"generate_failed:{type(exc).__name__}",
                    report={}, consume_week=True)
                if not finalized.get("published"):
                    refused = _release_unpublished(
                        store, uid, iso_week, owner, finalized)
                    results.append({**base, "status": "skipped", "reason": refused,
                                    "recorded": False})
                    continue
                results.append({
                    **base, "status": "dead_letter",
                    "reason": f"generate_failed:{type(exc).__name__}",
                    "retryable": False, "cost": cost,
                })
            else:
                backoff = retry_backoff_seconds(attempts, backoff_base_seconds)
                next_at = clock + timedelta(seconds=backoff)
                store.release_weekly_job(
                    user_id=uid, iso_week=iso_week, owner=owner,
                    error=f"generate_failed:{type(exc).__name__}",
                    next_attempt_at=next_at, state="retry")
                results.append({
                    **base, "status": "retry_scheduled",
                    "reason": f"generate_failed:{type(exc).__name__}",
                    "retryable": True,
                    "backoff_seconds": backoff,
                    "next_attempt_at": next_at.isoformat(timespec="seconds"),
                    "cost": cost,
                })
            continue

        if not isinstance(report, dict):
            report = {"summary": str(report),
                      "scope": "insufficient",
                      "data_quality": "insufficient"}

        # 投递前最后一次复查：生成可能耗时很久，期间用户可能已退订。
        # in_app 的最终裁决在 finalize 的原子事务里；外部通道的边界在
        # “交给供应商”这一刻，之后的退订只能保证下次不再发。
        pre_delivery = store.get_weekly_subscription(uid)
        if pre_delivery.get("status") != "active" or not pre_delivery.get("enabled"):
            store.release_weekly_job(
                user_id=uid, iso_week=iso_week, owner=owner,
                error="cancelled_in_flight", next_attempt_at=None, state="pending")
            results.append({**base, "status": "skipped",
                            "reason": "cancelled_in_flight"})
            continue

        channel = sub.get("channel") or channels.IN_APP
        outcome = channels.deliver(channel, uid, report)
        status = outcome.get("status") or "failed"

        if status == "delivered":
            dispatch_meta = {
                "attempts": attempts,
                "cost": cost,
                "scope": report.get("scope"),
                "data_quality": report.get("data_quality"),
                "channel": outcome.get("channel"),
            }
            stored = {**report, "_dispatch": dispatch_meta}
            finalized = store.finalize_weekly_delivery(
                user_id=uid, iso_week=iso_week, channel=channel,
                owner=owner, status="delivered",
                reason=outcome.get("reason", ""), report=stored)
            if finalized.get("published"):
                results.append({
                    **base, "status": "delivered", "reason": "ok",
                    "connected": True, "recorded": True,
                    "attempts": attempts,
                    "scope": report.get("scope"),
                    "data_quality": report.get("data_quality"),
                    "cost": cost,
                })
            else:
                reason = finalized.get("reason")
                if reason in ("cancelled_in_flight", "lease_lost"):
                    # 事务已回滚，job 仍是 leased；放回 pending 交给下一轮。
                    store.release_weekly_job(
                        user_id=uid, iso_week=iso_week, owner=owner,
                        error=reason, next_attempt_at=None, state="pending")
                results.append({**base, "status": "skipped", "reason": reason,
                                "recorded": False})
            continue

        retryable = bool(outcome.get("retryable", False))
        if retryable and attempts < max_attempts:
            backoff = retry_backoff_seconds(attempts, backoff_base_seconds)
            next_at = clock + timedelta(seconds=backoff)
            store.release_weekly_job(
                user_id=uid, iso_week=iso_week, owner=owner,
                error=f"delivery_failed:{status}",
                next_attempt_at=next_at, state="retry")
            results.append({
                **base, "status": "retry_scheduled",
                "reason": outcome.get("reason") or status,
                "retryable": True, "backoff_seconds": backoff,
                "next_attempt_at": next_at.isoformat(timespec="seconds"),
            })
            continue

        # 不可重试（未接通 / 供应商拒绝 / 重试超限）：终态落库并占用本周槽位。
        final_status = "failed" if retryable else status
        reason = outcome.get("reason") or status
        if retryable and attempts >= max_attempts:
            final_status = "dead_letter"
            reason = f"delivery_failed_after_{attempts}_attempts:{reason}"
        finalized = store.finalize_weekly_delivery(
            user_id=uid, iso_week=iso_week, channel=channel,
            owner=owner, status=final_status, reason=reason,
            report={}, consume_week=True)
        if not finalized.get("published"):
            refused = _release_unpublished(store, uid, iso_week, owner, finalized)
            results.append({**base, "status": "skipped", "reason": refused,
                            "recorded": False})
            continue
        results.append({
            **base, "status": final_status, "reason": reason,
            "connected": bool(outcome.get("connected", False)),
            "retryable": False,
        })

    return results


def _release_unpublished(store: Any, uid: Any, iso_week: str, owner: str,
                         finalized: Dict[str, Any]) -> Optional[str]:
    """finalize 未落库时把租约放回 pending（避免白占一个租约周期）。"""
    if finalized.get("published"):
        return None
    reason = finalized.get("reason")
    if reason in ("cancelled_in_flight", "lease_lost"):
        store.release_weekly_job(
            user_id=uid, iso_week=iso_week, owner=owner,
            error=reason, next_attempt_at=None, state="pending")
    return reason


def _log_generation_failure(uid: Any, iso_week: str, exc: Exception,
                            attempts: int, max_attempts: int) -> None:
    logger.warning(
        "周报生成失败 user=%s week=%s attempt=%d/%d: %s: %s",
        uid, iso_week, attempts, max_attempts,
        type(exc).__name__, str(exc)[:200])
