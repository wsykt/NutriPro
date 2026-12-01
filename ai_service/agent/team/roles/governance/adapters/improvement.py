# -*- coding: utf-8 -*-
"""自优化：从反馈与候选里找系统性问题，产出"待人工评审"的建议。

复用的真实实现
--------------
- ``feedback.store.FeedbackStore.stats`` / ``badcases``（点踩归因）；
- ``optimization.candidates.CandidateStore.list`` / ``load``（候选与哈希校验）；
- ``eval.self_optimization.evaluation.evaluate`` / ``verify_lock``（离线评测）；
- ``optimization.ledger.Ledger.read_json``（读已有评测报告）；
- ``eval.runner.run_eval``（仅当调用方显式注入 ``answer_provider`` 与用例时）。

人工门禁
--------
本适配器**只输出** ``needs_human`` / ``reject`` 两种建议，不输出 ``approve``；
不写候选、不写预审、不写批准、不改提示词。真正生效仍走
``optimization.approval.approve``（要求 ``human:<name>``）与人工 apply 流程。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.governance.adapters import (
    blocked, data_dir_of, envelope, path_of,
)
from eval.self_optimization import evaluation as self_eval
from feedback.store import FeedbackStore
from optimization.candidates import CandidateStore
from optimization.ledger import Ledger


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    ctx = ctx or {}
    scope = str(inputs.get("problem_scope") or "").strip()
    if not scope:
        return blocked(
            "improvement", {"problem_scope": None},
            missing=["problem_scope"],
            notes=["problem_scope 是必填项（docs/266 §4.15）；不替调用方猜目标。"],
        )

    try:
        window_days = max(1, int(inputs.get("window_days") or 30))
        limit = max(1, min(int(inputs.get("limit") or 50), 500))
    except (TypeError, ValueError):
        return blocked("improvement", {"problem_scope": scope},
                       missing=["window_days"], notes=["window_days/limit 必须是整数。"])

    root = data_dir_of(ctx)
    feedback_db = path_of(ctx, "feedback_db") or str(root / "feedback.db")
    ledger_root = path_of(ctx, "self_opt_data_dir") or str(root / "self_optimization")
    ledger = Ledger(ledger_root)

    store = FeedbackStore(db_path=feedback_db)
    stats = store.stats(since_days=window_days)
    badcases = [_slim_badcase(row) for row in store.badcases(limit=limit)]

    candidates = [
        _slim_candidate(row) for row in CandidateStore(ledger=ledger).list()
    ]
    findings = _findings(stats, scope)

    candidate_report: Dict[str, Any] | None = None
    eval_result: Dict[str, Any] | None = None
    issues: List[str] = []
    missing: List[str] = []

    candidate_id = str(inputs.get("candidate_id") or "").strip()
    if candidate_id:
        loaded = _load_candidate(ledger, candidate_id)
        if isinstance(loaded, str):
            return blocked(
                "improvement",
                {"problem_scope": scope, "candidate_id": candidate_id},
                missing=["candidate_readable"], issues=[loaded],
            )
        candidate = loaded
        stored = ledger.read_json(f"evaluations/{candidate_id}.json")
        lock_ok = True
        try:
            self_eval.verify_lock()
        except Exception as exc:  # noqa: BLE001 - 锁不一致要如实带出
            lock_ok = False
            issues.append(f"EVAL_LOCK_INVALID: {exc}")

        if inputs.get("run_eval"):
            try:
                eval_result = self_eval.evaluate(candidate)
            except Exception as exc:  # noqa: BLE001 - 候选不可评测时保留原因
                issues.append(f"EVAL_FAILED: {exc}")

        candidate_report = {
            "candidate_id": candidate_id,
            "status": candidate.get("status"),
            "content_hash": candidate.get("content_hash"),
            "eval_suite_lock_ok": lock_ok,
            "stored_eval_status": (stored or {}).get("status") if isinstance(stored, dict) else None,
            "stored_eval_hash_matches": (
                isinstance(stored, dict)
                and stored.get("candidate_hash") == candidate.get("content_hash")
            ),
            "fresh_eval_status": _eval_status(eval_result),
        }
        if not isinstance(stored, dict):
            missing.append("stored_eval_report")
    else:
        missing.append("candidate_id")

    injected = _run_injected_eval(inputs, ctx)
    if injected is not None:
        eval_result = injected["report"]
        issues.extend(injected["issues"])

    recommendation = _recommend(candidate_report, eval_result, findings)
    output = {
        "problem_scope": scope,
        "window_days": window_days,
        "feedback": {"stats": stats, "badcases": badcases},
        "findings": findings,
        "candidates": candidates,
        "candidate_review": candidate_report,
        "eval": eval_result,
        "recommendation": recommendation,
        "approval_required": True,
        "publication_allowed": False,
    }
    return envelope(
        "improvement", output,
        status="complete" if candidate_report else "partial",
        evidence_refs=[feedback_db, ledger_root],
        missing=missing,
        issues=issues,
        proposed_actions=[{
            "actor": "human",
            "action": "review_candidate_and_approve",
            "target": candidate_id or None,
            "note": "候选、评测、预审、批准四步都必须留痕；Agent 只给建议。",
        }] if recommendation == "needs_human" and candidate_id else [],
        notes=[
            "建议值只有 reject / needs_human；不存在 approve 分支。",
            "未写入候选、预审、批准或提示词文件。",
            "eval.runner.run_eval 仅在调用方注入 answer_provider 时执行（外部模型边界）。",
        ],
    )


# ---------------------------------------------------------------- 内部

def _load_candidate(ledger: Ledger, candidate_id: str) -> Dict[str, Any] | str:
    try:
        return CandidateStore(ledger=ledger).load(candidate_id)
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def _run_injected_eval(inputs: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any] | None:
    """只有调用方显式给出用例与 provider 时才跑；否则如实标注未运行。"""
    raw_cases = inputs.get("cases")
    provider = ctx.get("answer_provider")
    if not raw_cases or provider is None:
        return None
    try:
        from eval.runner import run_eval
        from eval.schema import EvalCase
        cases = [EvalCase.from_dict(raw, index)
                 for index, raw in enumerate(raw_cases, start=1)]
        report = run_eval(
            cases, provider,
            threshold=float(inputs.get("threshold") or 0.6),
            apply_guard=False,
        )
        return {"report": report, "issues": []}
    except Exception as exc:  # noqa: BLE001
        return {"report": None, "issues": [f"EVAL_RUN_FAILED: {exc}"]}


def _slim_badcase(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "created_at", "trace_id", "reason", "func_type", "route",
            "prompt_version", "retrieved_count", "answer_len")
    return {key: row.get(key) for key in keys if key in row}


def _slim_candidate(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("candidate_id", "kind", "rule_id", "title", "problem_type",
            "status", "created_at", "created_by", "content_hash")
    return {key: row.get(key) for key in keys if key in row}


def _findings(stats: Dict[str, Any], scope: str) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    downs = int(stats.get("down") or 0)
    total = int(stats.get("total") or 0)
    if total and downs / total >= 0.2:
        findings.append({
            "kind": "down_rate_high",
            "value": round(downs / total, 4),
            "scope": scope,
        })
    for item in stats.get("by_reason") or []:
        if int(item.get("count") or 0) >= 3:
            findings.append({
                "kind": "repeated_reason",
                "reason": item.get("reason"),
                "count": int(item.get("count") or 0),
                "scope": scope,
            })
    for item in stats.get("by_prompt_version") or []:
        downs_i = int(item.get("downs") or 0)
        total_i = int(item.get("total") or 0)
        if downs_i >= 3 and total_i and downs_i / total_i >= 0.3:
            findings.append({
                "kind": "prompt_version_concentration",
                "prompt_version": item.get("prompt_version"),
                "downs": downs_i,
                "total": total_i,
                "scope": scope,
            })
    return findings


def _recommend(candidate_report: Dict[str, Any] | None,
               eval_result: Dict[str, Any] | None,
               findings: List[Dict[str, Any]]) -> str:
    if eval_result is not None and _eval_status(eval_result) == "fail":
        return "reject"
    if candidate_report is not None:
        if candidate_report.get("stored_eval_status") not in (None, "pass"):
            return "reject"
        if candidate_report.get("stored_eval_hash_matches") is False:
            return "reject"
        if candidate_report.get("eval_suite_lock_ok") is False:
            return "needs_human"
        return "needs_human"
    # 没有具体候选时只能给"需要人工挑候选"，不能凭空放行
    return "needs_human" if findings else "reject"


def _eval_status(report: Dict[str, Any] | None) -> str | None:
    """把 run_eval 的 ``{"summary", "results"}`` 收敛成 pass/fail 口径。"""
    if not isinstance(report, dict):
        return None
    summary = report.get("summary") or {}
    total = int(summary.get("total") or 0)
    if total <= 0:
        return None
    if int(summary.get("error_count") or 0):
        return "fail"
    return "pass" if int(summary.get("passed") or 0) >= total else "fail"
