"""AI 预审与人工批准：两条记录必须分开，批准记录不得以 AI 意见为依据。

- ``prechecks.jsonl``：AI（actor 前缀 ``ai:``）的意见，只是参考；
- ``approvals.jsonl``：只有 ``human:<name>`` 能写，且必须附带 reason、
  候选哈希、评测报告哈希与评测集哈希。

``approve`` 会校验候选/报告/评测集三者一致，并且**不看**预审结论；
预审结论仅原样记录进批准记录，字段 ``ai_precheck_is_basis`` 恒为 False。
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from .ledger import Ledger, new_id, now_iso, sha256_json

PRECHECKS_LEDGER = "prechecks.jsonl"
APPROVALS_LEDGER = "approvals.jsonl"

VALID_VERDICTS = ("pass", "concern", "fail")


def actor_type(actor: str) -> str:
    prefix, sep, _ = str(actor or "").partition(":")
    if not sep:
        return "unknown"
    return prefix.strip().lower()


def record_precheck(
    *,
    ledger: Ledger,
    candidate: Mapping[str, Any],
    report: Mapping[str, Any],
    actor: str,
    verdict: str,
    notes: str = "",
) -> Dict[str, Any]:
    if actor_type(actor) != "ai":
        raise PermissionError("预审只能由 AI 写入（--actor ai:<name>）；人工意见走 approve")
    verdict = str(verdict or "").strip().lower()
    if verdict not in VALID_VERDICTS:
        raise ValueError(f"未知预审结论: {verdict!r}，允许: {', '.join(VALID_VERDICTS)}")
    if report.get("candidate_id") != candidate.get("candidate_id"):
        raise ValueError("评测报告与候选不匹配")
    if report.get("candidate_hash") != candidate.get("content_hash"):
        raise ValueError("评测报告对应的候选哈希与当前候选不一致")

    record = {
        "event": "precheck",
        "precheck_id": new_id("pre"),
        "candidate_id": candidate["candidate_id"],
        "candidate_hash": candidate["content_hash"],
        "eval_report_hash": sha256_json(report),
        "eval_status": report.get("status"),
        "actor": actor,
        "actor_type": "ai",
        "verdict": verdict,
        "notes": str(notes or "").strip(),
        "is_approval": False,
    }
    return ledger.append(PRECHECKS_LEDGER, record)


def latest_precheck(ledger: Ledger, candidate_id: str) -> Optional[Dict[str, Any]]:
    items = [
        r for r in ledger.read(PRECHECKS_LEDGER)
        if r.get("candidate_id") == candidate_id
    ]
    return items[-1] if items else None


def approve(
    *,
    ledger: Ledger,
    candidate: Mapping[str, Any],
    report: Mapping[str, Any],
    approver: str,
    reason: str,
) -> Dict[str, Any]:
    if actor_type(approver) != "human":
        raise PermissionError(
            "批准必须由人工执行（--approver human:<name>）；AI 预审不能授权发布"
        )
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("批准必须记录原因 reason")
    if report.get("candidate_id") != candidate.get("candidate_id"):
        raise ValueError("评测报告与候选不匹配")
    if report.get("candidate_hash") != candidate.get("content_hash"):
        raise ValueError("候选内容在评测后发生变化，拒绝批准")
    if str(report.get("status")) != "pass":
        raise ValueError(f"评测未通过（status={report.get('status')}），不能批准")

    precheck = latest_precheck(ledger, str(candidate["candidate_id"]))
    if precheck is None:
        raise ValueError("缺少 AI 预审记录：先运行 precheck，再人工批准")
    if precheck.get("candidate_hash") != candidate.get("content_hash"):
        raise ValueError("AI 预审针对的候选版本已变化，需重新预审")

    record = {
        "event": "approve",
        "approval_id": new_id("appr"),
        "candidate_id": candidate["candidate_id"],
        "candidate_hash": candidate["content_hash"],
        "eval_report_hash": sha256_json(report),
        "eval_suite_hash": (report.get("suite") or {}).get("sha256"),
        "eval_status": report.get("status"),
        "approver": approver,
        "approver_type": "human",
        "reason": reason,
        "approved_at": now_iso(),
        "ai_precheck": {
            "precheck_id": precheck.get("precheck_id"),
            "actor": precheck.get("actor"),
            "verdict": precheck.get("verdict"),
            "notes": precheck.get("notes"),
            "at": precheck.get("at"),
        },
        # 明确写死：AI 预审只作参考，不构成批准依据
        "ai_precheck_is_basis": False,
    }
    return ledger.append(APPROVALS_LEDGER, record)


def human_approval_for(
    ledger: Ledger, candidate: Mapping[str, Any]
) -> Optional[Dict[str, Any]]:
    matches = [
        r
        for r in ledger.read(APPROVALS_LEDGER)
        if r.get("candidate_id") == candidate.get("candidate_id")
        and r.get("approver_type") == "human"
        and r.get("candidate_hash") == candidate.get("content_hash")
        and actor_type(str(r.get("approver") or "")) == "human"
    ]
    return matches[-1] if matches else None
