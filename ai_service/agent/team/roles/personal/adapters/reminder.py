# -*- coding: utf-8 -*-
"""提醒管家适配器（reminder）——只读现状 + 如实暴露缺口。

真实落点（全部只读）：
- ``proactive.store.ProactiveStore.get_state``                opt-in 状态
- ``proactive.store.ProactiveStore.get_weekly_subscription``  周报订阅
- ``proactive.store.ProactiveStore.list_weekly_subscriptions`` 订阅列表（含暂停/取消）
- ``proactive.store.ProactiveStore.latest_weekly_deliveries``  最近投递记录
- ``proactive.store.ProactiveStore.list_reminders``             用户定时提醒定义
- ``proactive.store.ProactiveStore.latest_reminder_deliveries``  提醒每次触发结果
- ``proactive.reminders.reminder_due_state``                     提醒此刻是否应触发（纯函数）
- ``proactive.engine.ProactiveEngine.visible_notifications``    当前可见横幅
- ``proactive.weekly_dispatch.due_state``                      此刻是否该下发 + 跳过原因（纯函数）
- ``proactive.channels.all_channel_statuses`` / ``channel_status`` 通道接通状态

缺口（不写进工具白名单，单独列 blocked）：
1. **站外通道没有实现**：``proactive/channels.py`` 的 ``CONNECTED_CHANNELS`` 只有
   ``in_app``；``deliver("email"/"sms"/"push", ...)`` 一律返回 ``not_connected``，
   原因是缺供应商凭据与适配器。这里不接 ``deliver``，也不假装能发。
2. **站内提醒的定时触发在服务进程里**：``proactive/reminders.py`` 的
   ``dispatch_due`` 由 ``proactive/scheduler.py`` 的同一调度线程按
   ``REMINDER_SCHEDULE_ENABLED`` 执行，Agent 只读结果，不代触发。

写入边界：``set_opt_in`` / ``set_rule_enabled`` / ``save_weekly_subscription`` /
``record_delivery`` / ``mark_weekly_sent`` / ``deliver`` 一个都不调用——开关订阅、
改规则、发送都是用户动作或调度器的事（走 ``routers/proactive.py`` 与外部 cron），
本适配器只读。

为什么不接 ``evaluate_rules``：该函数的异常被就地吞掉并返回 ``[]``（
``proactive/engine.py::evaluate_rules`` 的 except），调用方无法区分"没有命中"和
"数据工具挂了"。把它接进 Agent 会让"评估失败"看起来像"今天没有提醒"，因此这里
只暴露真实的 ``visible_notifications``，并让 ``due_state`` 给出可解释的跳过原因。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, result_block, subject_id,
)

ROLE_ID = "reminder"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from proactive.channels import all_channel_statuses
    from proactive.engine import ProactiveEngine
    from proactive.reminders import next_due_local, reminder_due_state
    from proactive.store import ProactiveStore
    from proactive.weekly_dispatch import due_state

    uid = subject_id(inputs, ctx)
    limit = max(1, min(int(inputs.get("notification_limit") or 5), 20))

    store = ProactiveStore()
    state = store.get_state(uid)
    subscription = store.get_weekly_subscription(uid)
    subscriptions = store.list_weekly_subscriptions(uid)
    deliveries = store.latest_weekly_deliveries(uid, limit=limit)

    # 用户定时提醒：只读定义 + 每次触发结果，并给出当前判定原因。
    schedules = store.list_reminders(uid, include_inactive=True, limit=20)
    reminders: List[Dict[str, Any]] = []
    for schedule in schedules:
        rid = schedule.get("reminder_id")
        reminders.append({
            "schedule": schedule,
            "occurrences": store.latest_reminder_deliveries(
                uid, reminder_id=rid, limit=limit),
            "due_state": reminder_due_state(schedule),
            "next_due_local": next_due_local(schedule),
        })

    engine = ProactiveEngine(store=store)
    notifications = engine.visible_notifications(uid)
    channels = all_channel_statuses()
    capability = {item["channel"]: item for item in channels}

    # 是否该下发：直接复用调度器的判定，避免"Agent 自己发明一套到期规则"。
    due = due_state(subscription)
    skip_reasons: List[str] = []
    if not due.get("due"):
        skip_reasons.append(str(due.get("reason") or "not_due"))
    subscribed_channel = str(subscription.get("channel") or "in_app")
    if not capability.get(subscribed_channel, {}).get("connected"):
        # 订阅在，但通道发不出去——这和"没到期"是两回事，单独说明。
        skip_reasons.append(f"channel_not_connected:{subscribed_channel}")

    disconnected = [item for item in channels if not item.get("connected")]
    blocked: List[Dict[str, Any]] = []
    if disconnected:
        blocked.append({
            "capability": "out_of_app_delivery",
            "state": "not_implemented",
            "channels": [item["channel"] for item in disconnected],
            "reason": "未接通真实渠道：缺少供应商凭据/适配器",
            "evidence": "proactive/channels.py::CONNECTED_CHANNELS",
            "detail": "deliver() 对这些通道返回 not_connected，不会伪造发送成功",
        })
    blocked.append({
        "capability": "weekly_in_app_dispatch",
        "state": "other_process",
        "reason": "由外部 cron 调用 POST /api/v1/proactive/weekly-report/dispatch 触发",
        "evidence": "proactive/weekly_dispatch.py",
        "detail": "本服务进程内无常驻调度；Agent 不代调该入口",
    })
    blocked.append({
        "capability": "reminder_dispatch_trigger",
        "state": "other_process",
        "reason": "由服务进程内调度线程按 REMINDER_SCHEDULE_ENABLED 执行",
        "evidence": "proactive/reminders.py::dispatch_due",
        "detail": "提醒已可真实触发；Agent 只读结果，不代用户触发或写库",
    })

    output = {
        **result_block(
            status="partial",
            evidence_refs=[{"ref": f"proactive:{row.get('notification_id')}",
                            "kind": "notification",
                            "text": str(row.get("title") or "")}
                           for row in notifications],
            missing=[],
            issues=["站外通道未接通；Agent 不声称已发送"],
            proposed_actions=[],
            publication_allowed=False,
        ),
        "state": state,
        "subscription": subscription,
        "subscriptions": subscriptions,
        "latest_deliveries": deliveries,
        "notifications": notifications,
        "reminders": reminders,
        "due_state": due,
        "skip_reasons": skip_reasons,
        "channels": channels,
        "channel_capability": capability,
        "blocked": blocked,
        "write_performed": False,
    }
    notes = [
        "reminder 只读：未调用 set_opt_in / set_rule_enabled / save_weekly_subscription / deliver",
        "站内定时提醒由服务进程调度器触发，已复用周报租约/退避/死信",
        f"站外通道未接通：{', '.join(item['channel'] for item in disconnected) or '无'}",
    ]
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)
