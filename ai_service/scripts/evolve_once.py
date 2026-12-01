# -*- coding: utf-8 -*-
"""跑一轮全自动优化（自进化系统 CLI）。

⚠️ 2026-11-14 起旧自动应用通道默认关闭（``evolution/gate.py``）：
- 生产环境（``APP_ENV=prod/production/prd``）永久拒绝，任何开关都打不开；
- 非生产环境也必须同时满足 ``EVOLUTION_ENABLED=true``、
  ``EVOLUTION_AUTO_APPLY_ACK=1``，并由人工用 ``--approver human:<name>``
  签发一次性票据，授权与使用都会写入 ``data/self_optimization/legacy_auto_apply.jsonl``。

用法::

    # 只看模型会怎么改（不写文件、不需要授权）—— 观察期用这个
    python scripts/evolve_once.py --dry-run

    # 非生产调试：显式开启 + 人工授权（一次性）
    EVOLUTION_ENABLED=true EVOLUTION_AUTO_APPLY_ACK=1 \
        python scripts/evolve_once.py --approver human:alice --reason "排查 qa 差评"

    # 看历史（只读，不需要授权）
    python scripts/evolve_once.py --history

替代路径：长期改进请走 ``scripts/self_optimization.py`` 的受控流程
（反馈→归类→候选→独立评测→人工批准→生效→回退）。

安全边界：本脚本只会写 ``prompts/overrides/*.json``。
门禁不通过时自动回滚该文件，不留残骸。
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evolution import gate                               # noqa: E402
from evolution.applier import DEFAULT_GATE_CMD          # noqa: E402
from evolution.loop import run_once                    # noqa: E402
from evolution.store import evolution_store            # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="全自动优化：跑一轮演化回合（默认关闭）")
    ap.add_argument("--dry-run", action="store_true", help="只提案，不改文件（无需授权）")
    ap.add_argument("--only", default=None, help="只优化某个 func_type（如 qa）")
    ap.add_argument("--mode", default="cloud", choices=["cloud", "rewrite"])
    ap.add_argument("--min-bad", type=int, default=2, help="最少差评数才动手")
    ap.add_argument("--limit", type=int, default=200, help="读取多少条差评")
    ap.add_argument("--gate", default=None,
                    help="自定义门禁 pytest 目标（空格分隔的相对路径）")
    ap.add_argument("--skip-gate", action="store_true",
                    help="跳过门禁（仍需人工票据；仅限本地调试）")
    ap.add_argument("--approver", default=None,
                    help="human:<name>，签发一次性授权票据（真实应用必需）")
    ap.add_argument("--reason", default=None, help="授权原因，写入审计台账")
    ap.add_argument("--history", action="store_true", help="查看最近演化记录")
    args = ap.parse_args()

    if args.history:
        rows = evolution_store.recent(20)
        if not rows:
            print("暂无演化记录")
            return 0
        print(f"{'时间':<20}{'目标':<16}{'状态':<10}{'版本':<16}说明")
        for r in rows:
            print(f"{r['created_at']:<20}{(r['func_type'] + '.' + r['mode']):<16}"
                  f"{r['status']:<10}{(r['version'] or '-'):<16}"
                  f"{(r['reason'] or r['rationale'] or '')[:60]}")
        print("\n统计：", evolution_store.stats())
        return 0

    ticket = None
    if not args.dry_run:
        if bool(args.approver) != bool(args.reason):
            print(json.dumps({
                "status": "blocked",
                "reason": "--approver 与 --reason 必须同时提供",
            }, ensure_ascii=False, indent=2))
            return 2
        if not args.approver:
            status = gate.status()
            print(json.dumps({
                "status": "blocked",
                "reason": status["reason"] or "HUMAN_APPROVAL_REQUIRED: 真实应用需要 --approver human:<name>",
                "gate": status,
            }, ensure_ascii=False, indent=2))
            return 2
        try:
            ticket = gate.authorize_auto_apply(
                actor=args.approver, reason=args.reason)
        except (gate.AutoApplyDenied, PermissionError, ValueError) as exc:
            print(json.dumps({
                "status": "blocked",
                "error": type(exc).__name__,
                "reason": str(exc),
                "gate": gate.status(),
            }, ensure_ascii=False, indent=2))
            return 2

    gate_cmd = None
    if args.gate:
        targets = [t if t.startswith("tests/") else f"tests/unit/{t}"
                   for t in args.gate.split()]
        gate_cmd = [sys.executable, "-m", "pytest", "-q",
                    "-p", "no:cacheprovider"] + targets

    out = run_once(
        limit=args.limit,
        min_bad=args.min_bad,
        mode=args.mode,
        only=args.only,
        gate_cmd=gate_cmd or DEFAULT_GATE_CMD,
        dry_run=args.dry_run,
        skip_gate=args.skip_gate,
        auto_apply_ticket=ticket,
    )
    if ticket:
        out["ticket_id"] = ticket["ticket_id"]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("status") in (
        "kept", "proposed", "no_signal", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
