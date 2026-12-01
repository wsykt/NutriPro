"""P10 一周时间线回放：去重 / 退订 / 撤权 / 重试 / 时区 / 静默时段。

可重复执行，不依赖模型与外部通道：
    python scripts/replay_weekly_timeline.py

产物：
    test_results/p10-20261117/timeline-replay.json
    test_results/p10-20261117/timeline-replay.md
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PROJ_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ_ROOT))

from proactive import channels  # noqa: E402
from proactive.store import ProactiveStore  # noqa: E402
from proactive.weekly_dispatch import dispatch_due, iso_week_key  # noqa: E402

OUT_DIR = PROJ_ROOT / "test_results" / "p10-20261117"


def utc(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def build(store):
    subs = [
        (1, {"channel": "in_app"}),
        (2, {"channel": "in_app"}),                       # 生成连续失败 → 死信
        (3, {"channel": "in_app"}),                       # 扫描前已取消
        (4, {"channel": "in_app"}),                       # 生成期间退订
        (205, {"channel": "in_app", "actor_id": 105}),    # 代管人被撤权
        (6, {"channel": "email"}),                        # 未接通通道
        (7, {"channel": "in_app", "quiet_start_hour": 9, "quiet_end_hour": 10}),
        (8, {"channel": "in_app", "timezone": "Asia/Bangkok"}),
    ]
    for uid, extra in subs:
        store.save_weekly_subscription(uid, weekday=1, hour=9, **extra)
    store.set_weekly_subscription_status(3, "cancelled")


def make_generator(store, attempts):
    def _gen(subscription, week):
        uid = str(subscription.get("user_id"))
        attempts[uid] = attempts.get(uid, 0) + 1
        if uid == "2":
            raise RuntimeError("模拟上游模型不可用")
        if uid == "4":
            store.set_weekly_subscription_status(uid, "cancelled")
            return {"summary": "生成完成但用户在生成期间退订"}
        return {
            "summary": f"user={uid} week={week}",
            "scope": "full_window" if uid == "1" else "recorded_only",
            "data_quality": "complete" if uid == "1" else "insufficient",
            "health_score": None,
        }
    return _gen


def authorizer(subscription):
    if str(subscription.get("user_id")) == "205":
        return {"allowed": False, "reason": "relation_revoked", "retryable": False}
    return {"allowed": True, "reason": "self", "retryable": False}


def run():
    tmp = tempfile.mkdtemp(prefix="p10-replay-")
    store = ProactiveStore(db_path=os.path.join(tmp, "weekly.db"))
    build(store)
    attempts = {}
    gen = make_generator(store, attempts)

    events = []

    def step(label, when, **kwargs):
        results = dispatch_due(store, gen, now=when, authorizer=authorizer, **kwargs)
        events.append({
            "at": when.isoformat(),
            "label": label,
            "results": results,
        })
        return results

    # 周一 08:50（上海）建好订阅；09:05 首轮扫描。
    first = step("周一 09:05 上海：首轮扫描", utc(2026, 11, 9, 1, 5))
    grace_before = store.latest_weekly_deliveries(7)
    # 周二 09:05 上海 = 周一 01:05 UTC；午间补扫演示静默结束后可投递。
    step("周一 09:06 上海：失败退避重试", utc(2026, 11, 9, 1, 6))
    step("周一 09:08 上海：再次失败 → 死信", utc(2026, 11, 9, 1, 8))
    duplicate = step("周一 09:10 上海：重复触发（多实例/人工）", utc(2026, 11, 9, 1, 10))

    # 崩溃补偿：新订阅在 09:20 被一个随后崩溃的实例认领，租约 30s。
    store.save_weekly_subscription(9, weekday=1, hour=9, channel="in_app")
    store.claim_weekly_job(
        user_id=9, iso_week=iso_week_key(datetime(2026, 11, 9, 9, 5)),
        channel="in_app", owner="crashed-instance", lease_seconds=30,
        max_attempts=3, now=utc(2026, 11, 9, 1, 20))
    recovered = step("周一 09:21 上海：重启补偿并投递", utc(2026, 11, 9, 1, 21))

    # 上海 10:05 = UTC 02:05；静默结束，曼谷也到 09:05。
    late = step("周一 10:05 上海：静默结束 + 曼谷到点", utc(2026, 11, 9, 2, 5))
    final_dup = step("周一 10:10 上海：再次重复触发", utc(2026, 11, 9, 2, 10))

    state = {}
    for uid in (1, 2, 3, 4, 205, 6, 7, 8, 9):
        deliveries = store.latest_weekly_deliveries(uid)
        job = None
        if deliveries:
            job = store.get_weekly_job(uid, deliveries[0]["iso_week"])
        state[str(uid)] = {
            "subscription_status": store.get_weekly_subscription(uid)["status"],
            "deliveries": [
                {"iso_week": d["iso_week"], "channel": d["channel"],
                 "status": d["status"], "reason": d["reason"]}
                for d in deliveries
            ],
            "job": None if not job else {
                "state": job["state"], "attempts": job["attempts"],
                "next_attempt_at": job["next_attempt_at"],
                "last_error": job["last_error"],
            },
            "generation_attempts": attempts.get(str(uid), 0),
        }

    evidence = {
        "alice_sent_once": len(state["1"]["deliveries"]) == 1,
        "duplicate_scan_sent_nothing": all(
            r["status"] == "skipped" for r in duplicate),
        "final_duplicate_sent_nothing": all(
            r["status"] == "skipped" for r in final_dup),
        "carol_cancelled_never_sent": len(state["3"]["deliveries"]) == 0,
        "dave_inflight_cancel_never_sent": len(state["4"]["deliveries"]) == 0,
        "grace_quiet_hours_blocked_then_sent":
            len(grace_before) == 0 and len(state["7"]["deliveries"]) == 1,
        "bob_dead_letter_after_3_attempts":
            state["2"]["job"]["state"] == "dead_letter"
            and state["2"]["job"]["attempts"] == 3
            and state["2"]["generation_attempts"] == 3,
        "erin_revoked_denied_and_paused":
            state["205"]["deliveries"][0]["status"] == "denied"
            and state["205"]["subscription_status"] == "paused",
        "frank_email_not_connected":
            state["6"]["deliveries"][0]["status"] == "not_connected"
            and state["6"]["job"]["next_attempt_at"] is None,
        "henry_bangkok_timezone_boundary":
            state["8"]["deliveries"][0]["status"] == "delivered"
            and state["8"]["deliveries"][0]["iso_week"]
            == iso_week_key(datetime(2026, 11, 9, 9, 5)),
        "ivy_crash_lease_recovered":
            state["9"]["deliveries"][0]["status"] == "delivered"
            and state["9"]["job"]["attempts"] == 2,
        "per_user_never_more_than_one_delivery_row": all(
            len(v["deliveries"]) <= 1 for v in state.values()),
    }
    return events, state, evidence, {
        "grace_before_quiet_end": grace_before,
        "first_scan": first,
        "recovery_scan": recovered,
        "late_scan": late,
    }


def main():
    events, state, evidence, extra = run()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "timezone_note": "用户时区按订阅解析；注入时刻为 UTC，上海=UTC+8",
        "events": events,
        "final_state": state,
        "evidence": evidence,
        "extra": extra,
        "all_pass": all(evidence.values()),
    }
    (OUT_DIR / "timeline-replay.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# P10 一周时间线回放", "",
             f"生成时间：{payload['generated_at']}", ""]
    lines.append("| 检查项 | 结果 |")
    lines.append("| --- | --- |")
    for key, ok in evidence.items():
        lines.append(f"| {key} | {'PASS' if ok else 'FAIL'} |")
    lines += ["", "## 时间线", ""]
    for event in events:
        lines.append(f"### {event['label']}（{event['at']}）")
        for r in event["results"]:
            lines.append(
                f"- user={r['user_id']} status={r['status']} "
                f"reason={r.get('reason')} attempts={r.get('attempts')}")
        lines.append("")
    lines += ["## 终态", "", "```json",
              json.dumps(state, ensure_ascii=False, indent=2), "```"]
    (OUT_DIR / "timeline-replay.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"all_pass": payload["all_pass"],
                      "evidence": evidence}, ensure_ascii=False, indent=2))
    if not payload["all_pass"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
