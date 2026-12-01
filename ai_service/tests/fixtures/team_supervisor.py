# -*- coding: utf-8 -*-
"""验收用的分派器子进程（真实进程，可被 kill）。

测试通过 ``subprocess.Popen`` 启动本脚本，让它在独立进程里创建分派器、执行任务；
父测试随后用 taskkill 杀掉整个进程树，再启动一个新的实例验证恢复判定。
这样"重启"是真重启，不是同进程里模拟的。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_AI_SERVICE = Path(__file__).resolve().parents[2]
if str(_AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(_AI_SERVICE))

from agent.team.access_gate import DenyCrossSubjectGateway, StaticRelationGateway  # noqa: E402
from agent.team.contracts import (  # noqa: E402
    AccessAction,
    AccessDenied,
    BudgetLimits,
    TaskRequest,
)
from agent.team.dispatch import build_dispatcher  # noqa: E402
from agent.team.team_policy import TeamRunPolicy  # noqa: E402
from services.generation_tasks import TASK_TYPE_TEAM_CHAIN  # noqa: E402


def _gateway(kind: str):
    if kind == "allow":
        return StaticRelationGateway(confirmed={(101, 202)})
    if kind == "pending":
        return StaticRelationGateway(pending={(101, 202)})
    if kind == "revoked":
        return StaticRelationGateway(revoked={(101, 202)})
    return DenyCrossSubjectGateway()


def _peek_task_id(dispatcher, client_token: str):
    """按 (actor, token) 反查服务端生成的 task_id（验收用，不对外暴露）。"""
    row = dispatcher.idem.peek(101, client_token)
    return (row or {}).get("task_id")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    # 调用方只能给幂等 token；task_id 由服务端生成（docs/265 C01）。
    parser.add_argument("--client-token", required=True)
    parser.add_argument("--payload-file", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--mode", choices=["run", "status"], default="run")
    parser.add_argument("--relation", default="allow")
    parser.add_argument("--lease-seconds", type=float, default=90.0)
    parser.add_argument("--daily-token-limit", type=int, default=1000000)
    # 团队运行开关默认关闭。验收夹具必须由调用方显式授权，
    # 且只在本进程内生效，不会改写任何生产配置。
    parser.add_argument("--team-run", action="store_true")
    parser.add_argument("--run-roles", default="")
    args = parser.parse_args()

    run_policy = None
    if args.team_run:
        roles = [item.strip() for item in args.run_roles.split(",") if item.strip()]
        run_policy = TeamRunPolicy.isolated(roles)
    dispatcher = build_dispatcher(
        data_dir=args.data_dir,
        relation_gateway=_gateway(args.relation),
        daily_token_limit=args.daily_token_limit,
        run_policy=run_policy,
    )
    # 租约默认 90s（生产值），验收需要可控窗口，所以显式覆盖后再恢复一次
    dispatcher.service.lease_seconds = max(0.5, float(args.lease_seconds))
    recovered = dispatcher.service.recover_stale()
    abandoned = dispatcher.ledger.abandon_dead_owners()

    spec = json.loads(Path(args.payload_file).read_text(encoding="utf-8"))
    report = {
        "pid": os.getpid(),
        "mode": args.mode,
        "relation": args.relation,
        "lease_seconds": args.lease_seconds,
        "recovered_on_start": recovered,
        "abandoned_reservations": abandoned,
    }

    if args.mode == "run":
        limits = BudgetLimits(**spec.get("limits", {}))
        payload = {
            "steps": spec.get("steps") or [],
            "pause_after_step": spec.get("pause_after_step"),
            "pause_ms": spec.get("pause_ms") or 0,
        }
        try:
            outcome = dispatcher.submit(TaskRequest(
                actor_id=101,
                subject_id=202,
                action=AccessAction.WRITE,
                task_type=TASK_TYPE_TEAM_CHAIN,
                payload=payload,
                limits=limits,
                account_group="family-101",
                client_token=args.client_token,
            ))
            report["outcome"] = outcome.to_dict()
            task_id = outcome.task_id
        except AccessDenied as exc:
            report["denied"] = {
                "code": exc.code,
                "reason": exc.reason.value,
                "actor_id": exc.decision.actor_id,
                "subject_id": exc.decision.subject_id,
            }
            task_id = _peek_task_id(dispatcher, args.client_token)
    else:
        task_id = _peek_task_id(dispatcher, args.client_token)

    report["task_id"] = task_id
    report["state"] = dispatcher.status(task_id or "", 101)
    Path(args.report).write_text(
        json.dumps(report, ensure_ascii=False, default=str, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
