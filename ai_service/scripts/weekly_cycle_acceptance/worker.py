# -*- coding: utf-8 -*-
"""验收用 worker 进程：真实地"抢一周槽位"或"认领后崩溃"。

用法示例：
    python worker.py dispatch --now 2026-11-09T01:00:00+00:00 --owner w1 \
        --user 5001 --lease 60 --max-attempts 3
    python worker.py claim_die --now 2026-11-09T01:00:00+00:00 \
        --owner crashed --user 6001 --lease 2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

_AI_SERVICE = Path(__file__).resolve().parents[2]
if str(_AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(_AI_SERVICE))

from proactive.store import ProactiveStore  # noqa: E402
from proactive.weekly_dispatch import (  # noqa: E402
    dispatch_due,
    iso_week_key,
)
from stub_runtime import register_stub_channel, stub_generator  # noqa: E402


def _parse_now(raw: str) -> datetime:
    value = datetime.fromisoformat(raw)
    if value.tzinfo is None:
        raise SystemExit("--now 必须带时区（验收统一用 UTC 偏移）")
    return value


def _wait_for(path: Path, timeout: float = 30.0) -> None:
    import time

    deadline = time.time() + timeout
    while not path.exists():
        if time.time() > deadline:
            raise SystemExit(f"等待起跑文件超时: {path}")
        time.sleep(0.01)


def _authorizer(kind: str):
    if kind == "none":
        return None
    if kind == "revoke":
        return lambda subscription: {
            "allowed": False, "reason": "relation_revoked", "retryable": False}
    if kind == "unavailable":
        return lambda subscription: {
            "allowed": False, "reason": "lookup_unavailable", "retryable": True}
    raise SystemExit(f"未知 authorizer: {kind}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action",
                        choices=["dispatch", "claim_die", "setup", "cancel",
                                 "reclaim"])
    parser.add_argument("--now", default="")
    parser.add_argument("--owner", default="worker")
    parser.add_argument("--user", type=int, default=None)
    parser.add_argument("--lease", type=float, default=60)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--backoff", type=int, default=60)
    parser.add_argument("--authorizer", default="none")
    parser.add_argument("--wait-file", default="")
    parser.add_argument("--spec-file", default="")
    parser.add_argument("--status", default="cancelled")
    args = parser.parse_args()

    if args.wait_file:
        _wait_for(Path(args.wait_file))

    store = ProactiveStore()

    if args.action == "setup":
        spec = json.loads(Path(args.spec_file).read_text(encoding="utf-8"))
        created = []
        for item in spec.get("subscriptions") or []:
            data = dict(item)
            user_id = data.pop("user_id")
            created.append(store.save_weekly_subscription(user_id, **data)["user_id"])
        for item in spec.get("statuses") or []:
            store.set_weekly_subscription_status(item["user_id"], item["status"])
        print(json.dumps({"action": "setup", "users": created},
                         ensure_ascii=False, default=str))
        return

    if args.action == "cancel":
        result = store.set_weekly_subscription_status(args.user, args.status)
        print(json.dumps({"action": "cancel", "user": args.user,
                          "subscription": result}, ensure_ascii=False, default=str))
        return

    if not args.now:
        raise SystemExit("dispatch/claim_die/reclaim 需要 --now")
    now = _parse_now(args.now)
    stub_channel = register_stub_channel()

    if args.action == "reclaim":
        reclaimed = store.reclaim_expired_leases(
            now, max_attempts=args.max_attempts)
        print(json.dumps({"action": "reclaim", "reclaimed": reclaimed},
                         ensure_ascii=False, default=str))
        return

    if args.action == "claim_die":
        week = iso_week_key(now)
        claim = store.claim_weekly_job(
            user_id=args.user, iso_week=week, channel=stub_channel,
            owner=args.owner, lease_seconds=int(args.lease),
            max_attempts=args.max_attempts, now=now)
        print(json.dumps({"action": "claim_die", "week": week,
                          "claim": claim}, ensure_ascii=False, default=str))
        sys.stdout.flush()
        # 模拟"认领后进程被杀"：不释放租约、不落终态。
        os._exit(9)

    results = dispatch_due(
        store,
        report_generator=stub_generator,
        now=now,
        user_id=args.user,
        owner=args.owner,
        authorizer=_authorizer(args.authorizer),
        lease_seconds=int(args.lease),
        max_attempts=args.max_attempts,
        backoff_base_seconds=args.backoff,
    )
    print(json.dumps({"action": "dispatch", "owner": args.owner,
                      "results": results}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
