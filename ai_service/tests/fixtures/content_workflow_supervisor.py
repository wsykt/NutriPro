# -*- coding: utf-8 -*-
"""P04 内容链隔离进程夹具。

用途：让测试可以真正启动、kill、重启一个装配了
``build_content_dispatcher`` → 真实 ``agent.team.roles.content.runner``
子进程的文章协调器。它只写 ``--data-dir`` 下的隔离库，不碰正式库。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

AI_SERVICE = Path(__file__).resolve().parents[2]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.coordinator import ArticleCoordinator
from agent.team.evidence_visibility import StaticEvidenceVisibility
from agent.team.roles.content.chain import (
    build_content_dispatcher,
    load_content_specs,
)
from agent.team.team_policy import RoleCatalog, TeamRunPolicy
from agent.team.workflow_catalog import ARTICLE_WORKFLOW_ID, WorkflowCatalog
from agent.team.workflow_plan import build_article_plan
from agent.team.workflow_run_store import WorkflowRunStore

ACTOR_ID = 101
SUBJECT_ID = 101
ROLES = ["content.research", "content.writing", "content.verification"]


def _parse(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True, choices=[
        "submit", "recover", "status", "cancel-task", "status-task",
        "review-packet"])
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--store", help="已有 run 库路径；默认 <data-dir>/runs.sqlite3")
    parser.add_argument("--report")
    parser.add_argument("--run-id")
    parser.add_argument("--task-id")
    parser.add_argument("--client-token")
    parser.add_argument("--topic", default="增肌期蛋白质摄入")
    parser.add_argument("--group", default="健身人群")
    parser.add_argument("--visible-refs", default="")
    parser.add_argument("--fail-save-after")
    return parser.parse_args(argv)


def _build(args):
    data_dir = Path(args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    run_policy = TeamRunPolicy.isolated(ROLES)
    dispatcher = build_content_dispatcher(
        data_dir=str(data_dir / "tasks"),
        relation_gateway=StaticRelationGateway(confirmed={(ACTOR_ID, SUBJECT_ID)}),
        run_policy=run_policy,
    )
    store = WorkflowRunStore(str(Path(args.store) if args.store
                                 else data_dir / "runs.sqlite3"))
    if args.fail_save_after:
        original = store.upsert_step
        state = {"injected": False}

        def flaky(run_id, revision, step_id, **fields):
            result = original(run_id, revision, step_id, **fields)
            if (not state["injected"] and step_id == args.fail_save_after
                    and str(fields.get("status") or "") == "succeeded"):
                state["injected"] = True
                from agent.team.workflow_run_store import RunStoreError
                raise RunStoreError("upsert_step", "p04_injected_save_failure")
            return result

        store.upsert_step = flaky

    coordinator = ArticleCoordinator(
        dispatcher, store,
        catalog=WorkflowCatalog.isolated([ARTICLE_WORKFLOW_ID]),
        role_catalog=RoleCatalog.from_registry(),
        run_policy=run_policy,
        specs=load_content_specs(),
        gate=AccessGate(StaticRelationGateway(confirmed={(ACTOR_ID, SUBJECT_ID)})),
        admin_actors={ACTOR_ID},
        evidence_visibility=StaticEvidenceVisibility(
            [item for item in args.visible_refs.split(",") if item]),
    )
    return coordinator, dispatcher


def _write(path, payload):
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                      encoding="utf-8")


def main(argv=None):
    args = _parse(argv)
    report = {"mode": args.mode, "pid": __import__("os").getpid()}
    try:
        coordinator, dispatcher = _build(args)
        service = dispatcher.service

        if args.mode == "submit":
            plan = build_article_plan(
                topic=args.topic, group=args.group,
                evidence_refs=[item for item in args.visible_refs.split(",")
                               if item])
            report["view"] = coordinator.submit(
                plan, actor_id=ACTOR_ID, subject_id=SUBJECT_ID,
                client_token=args.client_token)
        elif args.mode == "recover":
            report["view"] = coordinator.recover(
                args.run_id, actor_id=ACTOR_ID, subject_id=SUBJECT_ID)
        elif args.mode == "status":
            report["view"] = coordinator.status(
                args.run_id, actor_id=ACTOR_ID, subject_id=SUBJECT_ID)
        elif args.mode == "review-packet":
            report["view"] = coordinator.claim_review_packet(
                args.run_id, actor_id=ACTOR_ID, subject_id=SUBJECT_ID)
        elif args.mode == "cancel-task":
            report["row"] = service.cancel(args.task_id)
        elif args.mode == "status-task":
            report["row"] = service.status(args.task_id, include_result=True)
        report["ok"] = True
    except Exception as exc:  # noqa: BLE001 - 失败要原样交给测试
        report["ok"] = False
        report["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
            "code": getattr(exc, "code", ""),
        }
    _write(args.report, report)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
