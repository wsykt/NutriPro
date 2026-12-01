# -*- coding: utf-8 -*-
"""主动式触达 API（P3-P2）。

三个端点覆盖完整闭环：
- ``GET  /api/v1/proactive/notifications``：拉取当前可见提醒（按需评估）；
- ``POST /api/v1/proactive/opt-in``：用户显式开启/关闭（三件套之一）；
- ``POST /api/v1/proactive/action``：对单条提醒 dismiss（知道了）或
  recall（撤回——同步过 P3-P0 回滚门，内容层标记 recalled）。

设计立场：主动式是"系统对用户说话"，比"用户问系统答"风险高一档，
所以宁可少推、不可错推：所有失败路径都返回正常结构（空列表），
让前端永远能渲染，而不是弹错误。
"""

import sqlite3
from datetime import datetime

from fastapi import APIRouter, Body

from config.settings import settings
from generations.store import generation_store
from proactive import channels, reminders, weekly_dispatch
from proactive.engine import (
    RULE_EXERCISE_GAP, RULE_LUNCH_CARB_STREAK, RULE_TODAY_NO_RECORD,
    proactive_engine,
)
from utils.response_utils import error_response, success_response
from utils.log_config import get_logger

logger = get_logger("proactive")

router = APIRouter()


@router.get("/api/v1/proactive/notifications")
async def list_notifications(user_id: str = None, force: bool = False):
    """拉取主动提醒（横幅数据源）。

    查询参数：
    - ``user_id``：必填（Java 层从登录态注入）；
    - ``force``：true 时跳过评估冷却（运营手动刷新 / 测试用）。
    """
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    try:
        payload = proactive_engine.notifications_payload(user_id, force=bool(force))
    except Exception as e:
        logger.warning("主动式拉取失败（降级为空）：%s", e)
        payload = {"enabled": bool(getattr(settings, "PROACTIVE_ENABLED", True)),
                   "opt_in_required": bool(getattr(settings, "PROACTIVE_OPT_IN_REQUIRED", True)),
                   "opt_in": False, "evaluated": False, "notifications": []}
    return success_response(data=payload)


@router.post("/api/v1/proactive/opt-in")
async def set_opt_in(data: dict = Body(default={})):
    """开启/关闭主动提醒（opt-in 开关）。

    请求体::

        {"user_id": 12, "enabled": true}
    """
    user_id = data.get("user_id")
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    enabled = bool(data.get("enabled", True))
    try:
        state = proactive_engine.store.set_opt_in(user_id, enabled)
    except sqlite3.OperationalError as e:
        # 并发写竞争（重试后仍失败）→ 正常结构告知重试，不 500
        logger.warning("opt-in 写失败：%s", e)
        return success_response(data={
            "user_id": str(user_id),
            "opt_in": None,
            "opt_in_required": bool(getattr(
                settings, "PROACTIVE_OPT_IN_REQUIRED", True)),
            "ok": False,
            "message": "操作繁忙，请重试",
        })
    return success_response(data={"user_id": state["user_id"],
                                  "opt_in": state["opt_in"],
                                  "opt_in_required": bool(getattr(
                                      settings, "PROACTIVE_OPT_IN_REQUIRED", True))})


@router.post("/api/v1/proactive/action")
async def notification_action(data: dict = Body(default={})):
    """对一条提醒执行 dismiss / recall。

    请求体::

        {"user_id": 12, "notification_id": "ab12...", "action": "dismiss" | "recall",
         "reason": "不适用"}   # reason 仅 recall 有意义

    - dismiss：用户已知晓，横幅消失（内容层不动——内容本身没错）；
    - recall ：撤回该提醒（**过 P3-P0 门**：generations 记录 status→recalled，
      此后任何消费方（含未来推送渠道）都不应再展示它）。
    """
    user_id = data.get("user_id")
    notification_id = str(data.get("notification_id") or "").strip()
    action = str(data.get("action") or "").strip().lower()
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    if not notification_id:
        return error_response(message="notification_id 必填", code=400, detail="MISSING_NOTIFICATION_ID")
    if action not in ("dismiss", "recall", "disable_rule"):
        return error_response(message="action 必须为 dismiss / recall / disable_rule",
                              code=400, detail="INVALID_ACTION")

    if action == "disable_rule":
        rule_id = str(data.get("rule_id") or "").strip()
        if rule_id not in (RULE_EXERCISE_GAP, RULE_LUNCH_CARB_STREAK,
                           RULE_TODAY_NO_RECORD):
            return error_response(message="rule_id 非法", code=400,
                                  detail="INVALID_RULE_ID")
        pref = proactive_engine.store.set_rule_enabled(user_id, rule_id, False)
        return success_response(data={**pref, "message": "已关闭此类提醒，之后不再推送"})

    if action == "dismiss":
        try:
            rec = proactive_engine.store.update_status(
                user_id, notification_id, "dismissed")
        except sqlite3.OperationalError as e:
            # 并发写竞争（重试后仍失败）→ 正常结构告知重试，不 500
            logger.warning("dismiss 写失败：%s", e)
            return success_response(data={
                "notification_id": notification_id,
                "ok": False,
                "message": "操作繁忙，请重试",
            })
        if rec is None:
            return error_response(message="提醒不存在", code=404, detail="NOT_FOUND")
        # 终态冻结是设计（如已 recalled 再 dismiss 不互切）：如实回报本次
        # 是否真的改了状态、当前实际状态是什么（P2-2）。
        return success_response(data={
            "notification_id": notification_id,
            "status": "dismissed",
            "delivery_updated": bool(rec.get("updated")),
            "current_status": rec.get("status"),
        })

    # ---- recall：回滚门 + 交付状态 双写 ----
    try:
        gen = generation_store.recall(
            notification_id, user_id=user_id,
            reason=str(data.get("reason") or "用户/运营撤回"))
    except KeyError:
        return error_response(message="提醒不存在", code=404, detail="NOT_FOUND")
    except PermissionError:
        return error_response(message="无权操作该提醒", code=403, detail="FORBIDDEN")
    except sqlite3.OperationalError as e:
        # 内容层撤回写竞争（generation 状态未知）→ 不 500，交由用户重试
        logger.warning("recall 内容层写失败：%s", e)
        return success_response(data={
            "notification_id": notification_id,
            "ok": False,
            "message": "操作繁忙，请重试",
        })
    try:
        delivery = proactive_engine.store.update_status(
            user_id, notification_id, "recalled")
    except sqlite3.OperationalError as e:
        # generation 已撤回是既成事实；交付状态更新失败只记 error，
        # 返回部分成功 + 明示，不让整个请求 500（两库状态不再互相等待）。
        logger.error(
            "recall 交付状态更新失败（generation 已撤回）：user=%s gen=%s err=%s",
            user_id, notification_id, e)
        return success_response(data={
            "notification_id": notification_id,
            "status": "recalled",
            "generation_status": gen["status"],
            "delivery_updated": False,
            "current_status": None,
            "ok": False,
            "message": "内容已撤回，横幅状态更新失败，请稍后刷新",
        })
    # delivery_updated 如实反映"本次是否真的迁移了交付状态"：
    # 终态互切（如先 dismiss 再 recall）时行不更新，返回 updated=False
    # + 当前实际状态，而不是看到非 None 就谎称已撤回（P2-2）。
    return success_response(data={
        "notification_id": notification_id,
        "status": "recalled",
        "generation_status": gen["status"],
        "delivery_updated": bool(delivery and delivery.get("updated")),
        "current_status": (delivery or {}).get("status"),
    })


# ----------------------------------------------------------------------
# 周报订阅（docs/213）
# ----------------------------------------------------------------------

def _subscription_payload(subscription: dict) -> dict:
    selected = channels.channel_status(subscription.get("channel") or channels.IN_APP)
    return {
        "subscription": subscription,
        "channels": channels.all_channel_statuses(),
        "channel_connected": selected["connected"],
        "channel_notice": selected["notice"],
        # 能力边界如实说明：只有 in_app 是真投递，其余通道未接入。
        "delivery_capability": {
            "connected": selected["connected"],
            "quiet_hours": {
                "start": subscription.get("quiet_start_hour"),
                "end": subscription.get("quiet_end_hour"),
            },
            "note": (
                "站内周报写入站内记录后可在本页查看；未接入的通道只保存订阅，"
                "不会伪造发送成功。"
            ),
        },
    }


@router.get("/api/v1/proactive/weekly-subscription")
async def get_weekly_subscription(user_id: str = None):
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    subscription = proactive_engine.store.get_weekly_subscription(user_id)
    return success_response(data=_subscription_payload(subscription))


@router.post("/api/v1/proactive/weekly-subscription")
async def update_weekly_subscription(data: dict = Body(default={})):
    """保存 / 暂停 / 恢复 / 取消周报订阅。

    状态全部落库（active / paused / cancelled），重启后仍有效；取消后
    dispatch 会在发送前再次校验，不会继续发送。

    请求体::

        {"user_id": 12, "action": "save" | "pause" | "resume" | "cancel",
         "weekday": 1, "hour": 9, "channel": "in_app",
         "timezone": "Asia/Shanghai", "user_profile": {...},
         "quiet_start_hour": 22, "quiet_end_hour": 8, "actor_id": 12}

    静默时段可跨零点（22 → 8）；两值必须同时提供，起止相同视为未设置。
    ``actor_id`` 只在代管场景由可信服务端注入；缺省即本人。
    """
    user_id = data.get("user_id")
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")

    action = str(data.get("action") or "save").strip().lower()
    if action not in ("save", "pause", "resume", "cancel"):
        return error_response(message="action 必须为 save / pause / resume / cancel",
                              code=400, detail="INVALID_ACTION")

    store = proactive_engine.store
    if action == "save":
        channel = str(data.get("channel") or channels.IN_APP)
        if channel not in channels.CHANNEL_LABELS:
            return error_response(message="channel 非法", code=400,
                                  detail="INVALID_CHANNEL")
        try:
            weekday = int(data.get("weekday", 1))
            hour = int(data.get("hour", 9))
        except (TypeError, ValueError):
            return error_response(message="weekday/hour 必须为整数", code=400,
                                  detail="INVALID_SCHEDULE")
        if weekday < 1 or weekday > 7 or hour < 0 or hour > 23:
            return error_response(message="weekday 需在 1-7，hour 需在 0-23",
                                  code=400, detail="INVALID_SCHEDULE")

        raw_start = data.get("quiet_start_hour")
        raw_end = data.get("quiet_end_hour")
        if (raw_start in (None, "")) != (raw_end in (None, "")):
            return error_response(message="静默时段需同时提供起止小时",
                                  code=400, detail="INVALID_QUIET_HOURS")
        quiet_start = quiet_end = None
        if raw_start not in (None, ""):
            try:
                quiet_start, quiet_end = int(raw_start), int(raw_end)
            except (TypeError, ValueError):
                return error_response(message="静默小时必须为整数", code=400,
                                      detail="INVALID_QUIET_HOURS")
            if not (0 <= quiet_start <= 23 and 0 <= quiet_end <= 23):
                return error_response(message="静默小时需在 0-23", code=400,
                                      detail="INVALID_QUIET_HOURS")

        subscription = store.save_weekly_subscription(
            user_id,
            weekday=weekday,
            hour=hour,
            channel=channel,
            timezone=str(data.get("timezone")
                         or getattr(settings, "WEEKLY_REPORT_TIMEZONE", "Asia/Shanghai")),
            enabled=bool(data.get("enabled", True)),
            profile=data.get("user_profile") or data.get("profile"),
            actor_id=data.get("actor_id"),
            quiet_start_hour=quiet_start,
            quiet_end_hour=quiet_end,
        )
    else:
        status = {"pause": "paused", "resume": "active", "cancel": "cancelled"}[action]
        subscription = store.set_weekly_subscription_status(user_id, status)
        if subscription is None:
            return error_response(message="尚未订阅周报", code=404,
                                  detail="NOT_SUBSCRIBED")

    return success_response(data=_subscription_payload(subscription))


@router.get("/api/v1/proactive/weekly-reports")
async def latest_weekly_reports(user_id: str = None, limit: int = 5):
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    deliveries = proactive_engine.store.latest_weekly_deliveries(user_id, limit=limit)
    return success_response(data={"deliveries": deliveries})


@router.post("/api/v1/proactive/weekly-report/dispatch")
async def dispatch_weekly_reports(data: dict = Body(default={})):
    """幂等下发到期周报，供外部 cron 调用。

    - 同一用户同一 ISO 周最多一次（唯一约束兜底）；
    - 取消/暂停在发送前重新校验；
    - 没有真实凭据的通道返回 ``not_connected``，不会伪造成功。
    """
    now = None
    raw_now = data.get("now")
    if raw_now:
        try:
            now = datetime.fromisoformat(str(raw_now))
        except ValueError:
            return error_response(message="now 需为 ISO 时间", code=400,
                                  detail="INVALID_NOW")
    user_id = data.get("user_id")
    try:
        results = weekly_dispatch.dispatch_due(
            proactive_engine.store,
            now=now,
            user_id=user_id,
            dry_run=bool(data.get("dry_run", False)),
        )
    except Exception as e:  # 下发是批处理，失败要可解释而不是 500
        logger.error("周报下发失败：%s", e)
        return success_response(data={"results": [], "ok": False,
                                      "message": f"下发失败：{type(e).__name__}"})
    return success_response(data={"results": results})


@router.get("/api/v1/proactive/weekly-dispatch/status")
async def weekly_dispatch_status(limit: int = 20):
    """周报持续服务的可观测面：调度状态 + 在途/死信任务。

    只读，不触发任何生成或发送。调度未启用时 ``scheduler.enabled=false``，
    但仍返回任务表，便于确认"是不是有任务堆着没人跑"。
    """
    from proactive.scheduler import get_scheduler

    scheduler = get_scheduler()
    jobs = proactive_engine.store.list_weekly_jobs(limit=limit)
    counts = {}
    for job in jobs:
        state = job.get("state") or "unknown"
        counts[state] = counts.get(state, 0) + 1
    dead_letters = [j for j in jobs if j.get("state") == "dead_letter"]
    return success_response(data={
        "scheduler": scheduler.status() if scheduler else {
            "enabled": False,
            "running": False,
            "note": (
                "进程内调度未启用（WEEKLY_DISPATCH_SCHEDULE_ENABLED=false）。"
                "可继续由外部 cron 调用 dispatch 端点；仓库内未提供 cron 配置。"
            ),
        },
        "job_counts": counts,
        "dead_letters": dead_letters,
        "jobs": jobs,
        "capability": {
            "channels": channels.all_channel_statuses(),
            "note": "只有 in_app 是真实投递；email/sms/push 未接通。",
        },
    })


# ----------------------------------------------------------------------
# 用户定时提醒（personal.reminder）
# ----------------------------------------------------------------------

def _reminder_payload(reminder: dict, occurrences: list) -> dict:
    selected = channels.channel_status(reminder.get("channel") or channels.IN_APP)
    if selected["connected"]:
        notice = "站内提醒到点后写入本页触发记录；同一时点只触发一次。"
    else:
        notice = "该渠道未接通：到点只记录 not_connected，不会伪造发送成功。"
    return {
        "schedule": reminder,
        "occurrences": occurrences,
        "next_due_local": reminders.next_due_local(reminder),
        "channel_connected": selected["connected"],
        "channel_notice": notice,
    }


@router.get("/api/v1/proactive/reminders")
async def list_reminders(user_id: str = None, limit: int = 20):
    """站内提醒列表：定义 + 每个定义的历史触发结果（同源 reminder_delivery）。"""
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    store = proactive_engine.store
    schedules = store.list_reminders(user_id, include_inactive=True)
    items = []
    for schedule in schedules:
        rid = schedule.get("reminder_id")
        occurrences = store.latest_reminder_deliveries(
            user_id, reminder_id=rid, limit=limit)
        items.append(_reminder_payload(schedule, occurrences))
    jobs = store.list_reminder_jobs(limit=50)
    job_counts = {}
    for job in jobs:
        state = job.get("state") or "unknown"
        job_counts[state] = job_counts.get(state, 0) + 1
    return success_response(data={
        "enabled": bool(getattr(settings, "REMINDER_SCHEDULE_ENABLED", False)),
        "reminders": items,
        "channels": channels.all_channel_statuses(),
        "job_counts": job_counts,
        "capability": {
            "note": (
                "站内提醒到点后写入站内记录，可在本页查看；email/sms/push "
                "未接通，会如实记为 not_connected，不会伪造发送成功。"
            ),
            "late_window_seconds": int(getattr(
                settings, "REMINDER_LATE_WINDOW_SECONDS", 300)),
        },
    })


@router.post("/api/v1/proactive/reminders")
async def update_reminder(data: dict = Body(default={})):
    """保存 / 取消 / 完成一条用户定时提醒。

    请求体::

        {"user_id": 12, "action": "save" | "cancel" | "complete",
         "reminder_id": "可选，更新已有", "title": "喝水", "message": "...",
         "timezone": "Asia/Shanghai", "hour": 9, "minute": 0,
         "repeat": "once" | "daily", "start_date": "2026-11-22",
         "channel": "in_app", "quiet_start_hour": 22, "quiet_end_hour": 8}

    取消/完成按 ``user_id + reminder_id`` 更新；不存在与属他人返回同一个
    404 结构，不泄露存在性。
    """
    user_id = data.get("user_id")
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")

    action = str(data.get("action") or "save").strip().lower()
    if action not in ("save", "cancel", "complete"):
        return error_response(message="action 必须为 save / cancel / complete",
                              code=400, detail="INVALID_ACTION")

    store = proactive_engine.store
    if action in ("cancel", "complete"):
        reminder_id = str(data.get("reminder_id") or "").strip()
        if not reminder_id:
            return error_response(message="reminder_id 必填", code=400,
                                  detail="MISSING_REMINDER_ID")
        status = "cancelled" if action == "cancel" else "completed"
        reminder = store.set_reminder_status(user_id, reminder_id, status)
        if reminder is None:
            return error_response(message="提醒不存在", code=404, detail="NOT_FOUND")
        occurrences = store.latest_reminder_deliveries(
            user_id, reminder_id=reminder_id, limit=20)
        return success_response(data=_reminder_payload(reminder, occurrences))

    if not bool(getattr(settings, "REMINDER_SCHEDULE_ENABLED", False)):
        return error_response(
            message="提醒功能未启用（REMINDER_SCHEDULE_ENABLED=false）",
            code=403, detail="FEATURE_DISABLED")

    title = str(data.get("title") or "").strip()
    message = str(data.get("message") or "").strip()
    if not title or not message:
        return error_response(message="title/message 必填", code=400,
                              detail="MISSING_CONTENT")
    if len(title) > 120 or len(message) > 1000:
        return error_response(message="title 最多 120 字、message 最多 1000 字",
                              code=400, detail="CONTENT_TOO_LONG")

    repeat = str(data.get("repeat") or "once").strip().lower()
    if repeat not in ("once", "daily"):
        return error_response(message="repeat 必须为 once / daily", code=400,
                              detail="INVALID_REPEAT")
    try:
        hour = int(data.get("hour", 9))
        minute = int(data.get("minute", 0))
    except (TypeError, ValueError):
        return error_response(message="hour/minute 必须为整数", code=400,
                              detail="INVALID_SCHEDULE")
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return error_response(message="hour 需在 0-23，minute 需在 0-59",
                              code=400, detail="INVALID_SCHEDULE")

    start_date = str(data.get("start_date") or "").strip()
    try:
        datetime.fromisoformat(start_date)
    except ValueError:
        return error_response(message="start_date 需为 YYYY-MM-DD", code=400,
                              detail="INVALID_START_DATE")

    timezone_name = str(
        data.get("timezone")
        or getattr(settings, "WEEKLY_REPORT_TIMEZONE", "Asia/Shanghai"))
    try:
        weekly_dispatch.resolve_timezone(timezone_name)
    except weekly_dispatch.TimezoneUnavailable:
        # 时区不可用不静默保存：否则该提醒永远无法按用户时区判定。
        return error_response(message=f"时区不可用：{timezone_name}", code=400,
                              detail="INVALID_TIMEZONE")

    channel = str(data.get("channel") or channels.IN_APP)
    if channel not in channels.CHANNEL_LABELS:
        return error_response(message="channel 非法", code=400,
                              detail="INVALID_CHANNEL")

    raw_start = data.get("quiet_start_hour")
    raw_end = data.get("quiet_end_hour")
    if (raw_start in (None, "")) != (raw_end in (None, "")):
        return error_response(message="静默时段需同时提供起止小时", code=400,
                              detail="INVALID_QUIET_HOURS")
    quiet_start = quiet_end = None
    if raw_start not in (None, ""):
        try:
            quiet_start, quiet_end = int(raw_start), int(raw_end)
        except (TypeError, ValueError):
            return error_response(message="静默小时必须为整数", code=400,
                                  detail="INVALID_QUIET_HOURS")
        if not (0 <= quiet_start <= 23 and 0 <= quiet_end <= 23):
            return error_response(message="静默小时需在 0-23", code=400,
                                  detail="INVALID_QUIET_HOURS")

    saved = store.create_reminder(
        user_id=user_id,
        reminder_id=str(data.get("reminder_id") or "").strip() or None,
        title=title, message=message, timezone=timezone_name,
        hour=hour, minute=minute, repeat=repeat, start_date=start_date,
        channel=channel,
        quiet_start_hour=quiet_start, quiet_end_hour=quiet_end,
    )
    if not saved.get("reminder"):
        return error_response(message="提醒不存在", code=404, detail="NOT_FOUND")
    reminder = saved["reminder"]
    occurrences = store.latest_reminder_deliveries(
        user_id, reminder_id=reminder["reminder_id"], limit=20)
    payload = _reminder_payload(reminder, occurrences)
    payload["created"] = bool(saved.get("created"))
    return success_response(data=payload)


@router.post("/api/v1/proactive/reminders/dispatch")
async def dispatch_reminders(data: dict = Body(default={})):
    """手动推进一轮提醒下发（隔离验收 / 外部 cron 可用）。

    与常驻调度共用 ``reminders.dispatch_due``，幂等由时点唯一约束兜底。
    """
    if not bool(getattr(settings, "REMINDER_SCHEDULE_ENABLED", False)):
        return error_response(
            message="提醒功能未启用（REMINDER_SCHEDULE_ENABLED=false）",
            code=403, detail="FEATURE_DISABLED")
    now = None
    raw_now = data.get("now")
    if raw_now:
        try:
            now = datetime.fromisoformat(str(raw_now))
        except ValueError:
            return error_response(message="now 需为 ISO 时间", code=400,
                                  detail="INVALID_NOW")
    try:
        results = reminders.dispatch_due(
            proactive_engine.store, now=now, user_id=data.get("user_id"))
    except Exception as e:  # noqa: BLE001 - 批处理失败要可解释而非 500
        logger.error("提醒下发失败：%s", e)
        return success_response(data={"results": [], "ok": False,
                                      "message": f"下发失败：{type(e).__name__}"})
    return success_response(data={"results": results})


@router.get("/api/v1/proactive/reminders/status")
async def reminder_dispatch_status(limit: int = 20):
    """提醒服务的可观测面：调度开关 + 在途/死信任务（只读）。"""
    from proactive.scheduler import get_scheduler

    scheduler = get_scheduler()
    jobs = proactive_engine.store.list_reminder_jobs(limit=limit)
    counts = {}
    for job in jobs:
        state = job.get("state") or "unknown"
        counts[state] = counts.get(state, 0) + 1
    return success_response(data={
        "enabled": bool(getattr(settings, "REMINDER_SCHEDULE_ENABLED", False)),
        "scheduler": scheduler.status() if scheduler else {
            "enabled": False,
            "running": False,
            "note": (
                "进程内调度未启用（REMINDER_SCHEDULE_ENABLED=false）。"
                "可继续由外部 cron 调用 /api/v1/proactive/reminders/dispatch。"
            ),
        },
        "job_counts": counts,
        "dead_letters": [j for j in jobs if j.get("state") == "dead_letter"],
        "jobs": jobs,
        "capability": {
            "channels": channels.all_channel_statuses(),
            "note": "只有 in_app 是真实投递；email/sms/push 未接通。",
        },
    })


@router.get("/api/v1/proactive/rule-prefs")
async def get_rule_prefs(user_id: str = None):
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    store = proactive_engine.store
    rules = [
        {"rule_id": rule_id, "enabled": store.is_rule_enabled(user_id, rule_id)}
        for rule_id in (RULE_EXERCISE_GAP, RULE_LUNCH_CARB_STREAK,
                        RULE_TODAY_NO_RECORD)
    ]
    return success_response(data={"rules": rules})


@router.post("/api/v1/proactive/rule-pref")
async def set_rule_pref(data: dict = Body(default={})):
    user_id = data.get("user_id")
    rule_id = str(data.get("rule_id") or "").strip()
    if user_id in (None, ""):
        return error_response(message="user_id 必填", code=400, detail="MISSING_USER_ID")
    if rule_id not in (RULE_EXERCISE_GAP, RULE_LUNCH_CARB_STREAK,
                       RULE_TODAY_NO_RECORD):
        return error_response(message="rule_id 非法", code=400,
                              detail="INVALID_RULE_ID")
    pref = proactive_engine.store.set_rule_enabled(
        user_id, rule_id, bool(data.get("enabled", True)))
    return success_response(data=pref)
