"""命令行入口。

只暴露流程内的子命令：intake / propose / evaluate / precheck / approve /
apply / rollback / stats / history / lock-eval / verify-eval，
以及 prompt 覆盖的受控子命令 prompt-eval / prompt-eval-lock / prompt-eval-verify /
prompt-approve / prompt-apply / prompt-rollback / prompt-list。
**没有** auto / force / apply-all 之类可以跳过人工批准的入口。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .apply import ApprovalRequired, NothingToRollback
from .candidates import CandidateRejected
from .service import SelfOptimizationService
from .taxonomy import ProblemValidationError

EXIT_OK = 0
EXIT_INVALID = 2
EXIT_APPROVAL_REQUIRED = 3
EXIT_EVAL_CHANGED = 4


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=None, help="台账目录（默认 SELF_OPT_DATA_DIR）")

    parser = argparse.ArgumentParser(
        prog="self_optimization",
        description="受控自优化流程（候选永远停在待批准，除非人工批准）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("intake", parents=[common], help="登记一条问题反馈（必须带证据）")
    p.add_argument("--problem-type", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--failure-code", default="")
    p.add_argument("--evidence", action="append", required=True, help="kind:ref，可重复")
    p.add_argument("--source", default="")
    p.add_argument("--note", default="")

    p = sub.add_parser("stats", parents=[common], help="按类型/时间窗查询问题分布")
    p.add_argument("--problem-type", default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)

    p = sub.add_parser("history", parents=[common], help="查看某类问题的完整处理历史")
    p.add_argument("--problem-type", default=None)

    p = sub.add_parser("propose", parents=[common], help="创建声明式候选（停在 pending）")
    p.add_argument("--kind", required=True)
    p.add_argument("--rule-id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--problem-type", required=True)
    p.add_argument("--problem-id", action="append", required=True)
    p.add_argument("--rationale", required=True)
    p.add_argument("--created-by", required=True)
    p.add_argument("--affected-path", action="append", required=True)
    p.add_argument("--payload", default=None, help="JSON 对象")
    p.add_argument("--payload-file", default=None, help="从文件读取 JSON 对象（避免 shell 转义）")

    p = sub.add_parser("evaluate", parents=[common], help="跑独立评测（只读评测集）")
    p.add_argument("--candidate", required=True)

    p = sub.add_parser("precheck", parents=[common], help="AI 预审（不构成批准）")
    p.add_argument("--candidate", required=True)
    p.add_argument("--actor", required=True, help="ai:<name>")
    p.add_argument("--verdict", required=True, choices=["pass", "concern", "fail"])
    p.add_argument("--notes", default="")

    p = sub.add_parser("approve", parents=[common], help="人工批准（唯一授权方式）")
    p.add_argument("--candidate", required=True)
    p.add_argument("--approver", required=True, help="human:<name>")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("apply", parents=[common], help="生效（必须先有人工批准）")
    p.add_argument("--candidate", required=True)

    p = sub.add_parser("rollback", parents=[common], help="回退到上一个已知良好状态")
    p.add_argument("--actor", required=True, help="human:<name>")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("lock-eval", parents=[common], help="锁定当前评测集版本（需人工）")
    p.add_argument("--actor", required=True, help="human:<name>")
    p.add_argument("--reason", required=True)

    sub.add_parser("verify-eval", parents=[common], help="校验评测集与锁是否一致")

    p = sub.add_parser(
        "prompt-request", parents=[common],
        help="登记一条 prompt 覆盖请求（只登记，停在 pending，不写覆盖文件）")
    p.add_argument("--func-type", required=True)
    p.add_argument("--mode", required=True)
    p.add_argument("--text-file", required=True, help="候选模板全文文件（UTF-8）")
    p.add_argument("--version", default=None)
    p.add_argument("--percent", type=int, default=0)
    p.add_argument("--requested-by", default="ai:optimizer")
    p.add_argument("--reason", required=True)

    p = sub.add_parser(
        "prompt-eval", parents=[common],
        help="对已登记的 prompt 覆盖跑独立结构评测（开发集+保留集差异，不产生批准）")
    p.add_argument("--request", required=True, help="request_id（pov-...）")

    p = sub.add_parser(
        "prompt-eval-lock", parents=[common],
        help="人工重新锁定 prompt 评测用例/阈值（AI 不可调用）")
    p.add_argument("--actor", required=True, help="human:<name>")
    p.add_argument("--reason", required=True)
    p.add_argument("--changes", default=None, help="变更清单输出路径（可选）")

    sub.add_parser("prompt-eval-verify", parents=[common],
                   help="校验 prompt 评测用例/阈值与锁是否一致")

    p = sub.add_parser(
        "prompt-approve", parents=[common],
        help="人工批准一条 prompt 覆盖请求（唯一授权方式，不经 HTTP）")
    p.add_argument("--request", required=True, help="request_id（pov-...）")
    p.add_argument("--approver", required=True, help="human:<name>")
    p.add_argument("--reason", required=True)

    p = sub.add_parser(
        "prompt-apply", parents=[common],
        help="应用已批准的 prompt 覆盖（必须先有 human 批准 + 通过的 prompt-eval 报告；"
             "服务进程需 reload/重启才看到文件变更，HTTP apply 才是进程内立即生效）")
    p.add_argument("--request", required=True, help="request_id（pov-...）")
    p.add_argument("--actor", required=True, help="human:<name>")
    p.add_argument("--reason", default="")

    p = sub.add_parser(
        "prompt-rollback", parents=[common],
        help="删除覆盖文件，回到代码基线（需人工 + 原因）")
    p.add_argument("--func-type", required=True)
    p.add_argument("--mode", required=True)
    p.add_argument("--actor", required=True, help="human:<name>")
    p.add_argument("--reason", required=True)

    sub.add_parser("prompt-list", parents=[common],
                   help="列出 prompt 覆盖请求及状态（pending/approved/applied）")
    return parser


def _emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    service = SelfOptimizationService(args.data_dir)
    try:
        if args.command == "intake":
            result = service.intake(
                problem_type=args.problem_type,
                version=args.version,
                failure_code=args.failure_code,
                evidence=args.evidence,
                source=args.source,
                note=args.note,
            )
        elif args.command == "stats":
            result = service.stats(
                problem_type=args.problem_type, since=args.since, until=args.until
            )
        elif args.command == "history":
            result = service.history(problem_type=args.problem_type)
        elif args.command == "propose":
            raw = args.payload
            if args.payload_file:
                raw = Path(args.payload_file).read_text(encoding="utf-8-sig")
            if raw is None:
                raise CandidateRejected("propose 需要 --payload 或 --payload-file")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise CandidateRejected(f"payload 不是合法 JSON: {exc}") from exc
            result = service.propose(
                kind=args.kind,
                rule_id=args.rule_id,
                title=args.title,
                problem_type=args.problem_type,
                problem_ids=args.problem_id,
                rationale=args.rationale,
                payload=payload,
                affected_paths=args.affected_path,
                created_by=args.created_by,
            )
        elif args.command == "evaluate":
            result = service.evaluate(args.candidate)
        elif args.command == "precheck":
            result = service.precheck(
                candidate_id=args.candidate,
                actor=args.actor,
                verdict=args.verdict,
                notes=args.notes,
            )
        elif args.command == "approve":
            result = service.approve(
                candidate_id=args.candidate, approver=args.approver, reason=args.reason
            )
        elif args.command == "apply":
            result = service.apply(args.candidate)
        elif args.command == "rollback":
            result = service.rollback(actor=args.actor, reason=args.reason)
        elif args.command == "lock-eval":
            result = service.lock_eval(actor=args.actor, reason=args.reason)
        elif args.command == "verify-eval":
            result = service.verify_eval()
            _emit(result)
            return EXIT_OK if result.get("ok") else EXIT_EVAL_CHANGED
        elif args.command == "prompt-request":
            from generations import prompt_control

            result = prompt_control.request_override(
                func_type=args.func_type,
                mode=args.mode,
                text=Path(args.text_file).read_text(encoding="utf-8-sig"),
                version=args.version,
                percent=args.percent,
                requested_by=args.requested_by,
                reason=args.reason,
                ledger=service.ledger,
            )
        elif args.command == "prompt-eval":
            from generations import prompt_control

            result = prompt_control.evaluate_override(
                request_id=args.request, ledger=service.ledger
            )
        elif args.command == "prompt-eval-lock":
            from eval.prompt_optimization import evaluator as prompt_eval

            result = prompt_eval.lock_eval(
                actor=args.actor, reason=args.reason, changes_path=args.changes
            )
        elif args.command == "prompt-eval-verify":
            from eval.prompt_optimization import evaluator as prompt_eval

            try:
                lock = prompt_eval.verify_lock()
            except prompt_eval.PromptEvalChanged as exc:
                _emit({"ok": False, "error": "PromptEvalChanged", "detail": str(exc)})
                return EXIT_EVAL_CHANGED
            result = {"ok": True, "lock": lock}
            _emit(result)
            return EXIT_OK
        elif args.command == "prompt-approve":
            from generations import prompt_control

            result = prompt_control.approve_override(
                request_id=args.request,
                approver=args.approver,
                reason=args.reason,
                ledger=service.ledger,
            )
        elif args.command == "prompt-apply":
            from generations import prompt_control

            result = prompt_control.apply_override(
                request_id=args.request,
                applied_by=args.actor,
                reason=args.reason,
                ledger=service.ledger,
            )
        elif args.command == "prompt-rollback":
            from generations import prompt_control

            result = prompt_control.rollback_override(
                func_type=args.func_type,
                mode=args.mode,
                actor=args.actor,
                reason=args.reason,
                ledger=service.ledger,
            )
        elif args.command == "prompt-list":
            from generations import prompt_control

            result = {"requests": prompt_control.list_requests(ledger=service.ledger)}
        else:  # pragma: no cover
            parser.error(f"未知命令: {args.command}")
            return EXIT_INVALID
    except ApprovalRequired as exc:
        _emit({"ok": False, "error": "ApprovalRequired", "detail": str(exc)})
        return EXIT_APPROVAL_REQUIRED
    except Exception as exc:  # noqa: BLE001 - CLI 边界统一处理
        from eval.self_optimization.evaluation import EvalSuiteChanged
        from eval.prompt_optimization.evaluator import PromptEvalChanged
        from generations.prompt_control import PromptOverrideDenied

        if isinstance(exc, (EvalSuiteChanged, PromptEvalChanged)):
            _emit({"ok": False, "error": type(exc).__name__, "detail": str(exc)})
            return EXIT_EVAL_CHANGED
        if isinstance(exc, PromptOverrideDenied):
            # 缺人工批准 / 发起方不是 human：与候选流程一致的"待批准"退出码
            _emit({"ok": False, "error": type(exc).__name__, "detail": str(exc)})
            return EXIT_APPROVAL_REQUIRED
        if isinstance(exc, (ProblemValidationError, CandidateRejected, ValueError, KeyError, PermissionError, NothingToRollback)):
            _emit({"ok": False, "error": type(exc).__name__, "detail": str(exc)})
            return EXIT_INVALID
        raise
    _emit(result)
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
