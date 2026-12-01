"""受控自优化服务：把各环节串成一条可执行流水线。

顺序固定：intake -> propose -> evaluate -> precheck -> approve -> apply -> rollback。
服务层**没有** auto/force 选项，也没有"自动应用"分支。
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from . import approval, apply as apply_module
from .candidates import CandidateStore
from .feedback_intake import FeedbackIntake
from .ledger import Ledger

CANDIDATES_LEDGER = "candidates.jsonl"
APPROVALS_LEDGER = approval.APPROVALS_LEDGER
APPLIED_LEDGER = apply_module.APPLIED_LEDGER
ROLLBACKS_LEDGER = apply_module.ROLLBACKS_LEDGER


class SelfOptimizationService:
    def __init__(self, data_dir: Optional[str] = None):
        self.ledger = Ledger(data_dir)
        self.intake_store = FeedbackIntake(self.ledger)
        self.candidate_store = CandidateStore(self.ledger)

    # ---------------- 反馈 -> 问题 ----------------
    def intake(self, **kwargs: Any) -> Dict[str, Any]:
        return self.intake_store.record(**kwargs)

    def stats(self, **kwargs: Any) -> Dict[str, Any]:
        return self.intake_store.stats(**kwargs)

    # ---------------- 候选 ----------------
    def propose(self, **kwargs: Any) -> Dict[str, Any]:
        from eval.self_optimization import evaluation

        lock = evaluation.verify_lock()
        candidate = self.candidate_store.create(
            eval_suite_hash=lock["suite_sha256"],
            eval_thresholds_hash=lock["thresholds_sha256"],
            **kwargs,
        )
        return {"candidate": candidate, "eval_lock": lock}

    def _report(self, candidate_id: str) -> Mapping[str, Any]:
        report = self.ledger.read_json(f"evaluations/{candidate_id}.json")
        if not isinstance(report, Mapping):
            raise ValueError(f"候选 {candidate_id} 还没有评测报告，先运行 evaluate")
        return report

    # ---------------- 独立评测 ----------------
    def evaluate(self, candidate_id: str) -> Dict[str, Any]:
        from eval.self_optimization import evaluation

        candidate = self.candidate_store.load(candidate_id)
        report = evaluation.evaluate(candidate)
        self.ledger.write_json(f"evaluations/{candidate_id}.json", report)
        self.ledger.append(
            "evaluations.jsonl",
            {
                "event": "evaluated",
                "candidate_id": candidate_id,
                "candidate_hash": candidate["content_hash"],
                "status": report["status"],
                "evaluator": report["evaluator"],
                "suite_sha256": report["suite"]["sha256"],
                "case_pass_rate": report["candidate"]["case_pass_rate"],
                "baseline_case_pass_rate": report["baseline"]["case_pass_rate"],
            },
        )
        return report

    # ---------------- 预审 / 批准 ----------------
    def precheck(
        self, *, candidate_id: str, actor: str, verdict: str, notes: str = ""
    ) -> Dict[str, Any]:
        candidate = self.candidate_store.load(candidate_id)
        report = self._report(candidate_id)
        return approval.record_precheck(
            ledger=self.ledger,
            candidate=candidate,
            report=report,
            actor=actor,
            verdict=verdict,
            notes=notes,
        )

    def approve(
        self, *, candidate_id: str, approver: str, reason: str
    ) -> Dict[str, Any]:
        from eval.self_optimization import evaluation

        candidate = self.candidate_store.load(candidate_id)
        report = self._report(candidate_id)
        evaluation.verify_lock()
        return approval.approve(
            ledger=self.ledger,
            candidate=candidate,
            report=report,
            approver=approver,
            reason=reason,
        )

    # ---------------- 生效 / 回退 ----------------
    def apply(self, candidate_id: str) -> Dict[str, Any]:
        return apply_module.apply_approved_candidate(
            candidate_id=candidate_id, ledger=self.ledger
        )

    def rollback(self, *, actor: str, reason: str) -> Dict[str, Any]:
        return apply_module.rollback(actor=actor, reason=reason, ledger=self.ledger)

    # ---------------- 评测集锁 ----------------
    def lock_eval(self, *, actor: str, reason: str) -> Dict[str, Any]:
        from eval.self_optimization import evaluation

        if not str(actor or "").strip().startswith("human:"):
            raise PermissionError("改评测锁必须由人工执行（--actor human:<name>）")
        applied_ids = {
            str(r.get("candidate_id")) for r in self.ledger.read(APPLIED_LEDGER)
        }
        in_flight: List[str] = [
            c["candidate_id"]
            for c in self.candidate_store.list()
            if c["candidate_id"] not in applied_ids
        ]
        if in_flight:
            raise ValueError(
                "存在未生效候选，拒绝改评测锁: " + ", ".join(in_flight)
            )
        lock = evaluation.lock_eval(
            actor=actor,
            reason=reason,
            changes_path=self.ledger.path("eval_changes.jsonl"),
        )
        self.ledger.append(
            "eval_changes.jsonl",
            {
                "event": "lock-recorded",
                "actor": actor,
                "reason": reason,
                "suite_sha256": lock["suite_sha256"],
                "thresholds_sha256": lock["thresholds_sha256"],
            },
        )
        return lock

    def verify_eval(self) -> Dict[str, Any]:
        from eval.self_optimization import evaluation

        try:
            lock = evaluation.verify_lock()
        except evaluation.EvalSuiteChanged as exc:
            return {
                "ok": False,
                "error": str(exc),
                "actual": evaluation.current_hashes(),
            }
        return {
            "ok": True,
            "lock": lock,
            "actual": evaluation.current_hashes(),
            "eval_dir": str(evaluation.eval_dir()),
        }

    # ---------------- 查询 ----------------
    def candidate_status(self, candidate_id: str) -> Dict[str, Any]:
        candidate = self.candidate_store.load(candidate_id)
        status = "pending"
        if self.ledger.exists(f"evaluations/{candidate_id}.json"):
            status = "evaluated"
        if approval.human_approval_for(self.ledger, candidate) is not None:
            status = "approved"
        for event in self.ledger.read(APPLIED_LEDGER):
            if event.get("candidate_id") == candidate_id:
                status = "applied"
        for event in self.ledger.read(ROLLBACKS_LEDGER):
            if event.get("candidate_id") == candidate_id:
                status = "rolled_back"
        return {"candidate_id": candidate_id, "status": status}

    def history(self, *, problem_type: Optional[str] = None) -> Dict[str, Any]:
        problems = self.intake_store.list(problem_type=problem_type)
        problem_ids = {p["problem_id"] for p in problems}
        candidates = [
            c
            for c in self.candidate_store.list()
            if not problem_ids or set(c.get("problem_ids") or []) & problem_ids
        ]
        candidate_ids = {c["candidate_id"] for c in candidates}
        approvals = [
            a
            for a in self.ledger.read(APPROVALS_LEDGER)
            if a.get("candidate_id") in candidate_ids
        ]
        applied = [
            a for a in self.ledger.read(APPLIED_LEDGER)
            if a.get("candidate_id") in candidate_ids
        ]
        rollbacks = [
            r for r in self.ledger.read(ROLLBACKS_LEDGER)
            if r.get("candidate_id") in candidate_ids
        ]
        prechecks = [
            p for p in self.ledger.read(approval.PRECHECKS_LEDGER)
            if p.get("candidate_id") in candidate_ids
        ]
        return {
            "problem_type": problem_type,
            "problems": problems,
            "candidates": [
                {
                    "candidate_id": c["candidate_id"],
                    "rule_id": c["rule_id"],
                    "kind": c["kind"],
                    "content_hash": c["content_hash"],
                }
                for c in candidates
            ],
            "prechecks": prechecks,
            "approvals": approvals,
            "applied": applied,
            "rollbacks": rollbacks,
            "state": self.ledger.read_json(apply_module.STATE_FILE),
        }
