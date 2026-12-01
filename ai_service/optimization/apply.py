"""唯一生效入口：``apply_approved_candidate``。

防止自动生效的结构保证：

- 函数签名没有 force / skip / auto / dry_run 参数，调用方无法绕过审批；
- 函数体第一段就是 ``_require_human_approval``，从审批台账里找
  ``approver_type == "human"`` 且候选哈希一致的最新记录，没有就抛
  ``ApprovalRequired``；
- 生效范围只有 ``state.json``（声明式规则配置），不写任何业务源码；
- 每次生效前把当前状态快照到 ``snapshots/v<old>.json``，回退即恢复快照。
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Mapping, Optional

from .approval import actor_type, human_approval_for
from .candidates import CandidateStore
from .ledger import Ledger, new_id, now_iso, sha256_json

APPLIED_LEDGER = "applied.jsonl"
ROLLBACKS_LEDGER = "rollbacks.jsonl"
STATE_FILE = "state.json"
EMPTY_STATE = {
    "schema": "self-optimization-state-v1",
    "version": 0,
    "updated_at": None,
    "rules": {},
    "applied": [],
}


class ApprovalRequired(RuntimeError):
    """没有人工批准，不允许生效。"""


class NothingToRollback(RuntimeError):
    """当前没有可回退的版本。"""


def _require_human_approval(ledger: Ledger, candidate: Mapping[str, Any]) -> Dict[str, Any]:
    approval = human_approval_for(ledger, candidate)
    if approval is None:
        raise ApprovalRequired(
            "ApprovalRequired: 候选缺少人工批准记录（approver_type=human），拒绝生效"
        )
    if not str(approval.get("reason") or "").strip():
        raise ApprovalRequired("ApprovalRequired: 批准记录缺少原因，拒绝生效")
    return approval


def apply_approved_candidate(
    *, candidate_id: str, ledger: Optional[Ledger] = None
) -> Dict[str, Any]:
    """应用一个已获人工批准的候选（唯一的生效路径）。"""
    ledger = ledger or Ledger()
    candidate = CandidateStore(ledger).load(candidate_id)

    # 1) 人工批准是硬前置，且不存在任何跳过分支
    approval = _require_human_approval(ledger, candidate)

    # 2) 评测必须通过、报告必须对应当前候选、评测集必须未变
    from eval.self_optimization import evaluation

    lock = evaluation.verify_lock()
    report = ledger.read_json(f"evaluations/{candidate_id}.json")
    if not isinstance(report, Mapping):
        raise ApprovalRequired("ApprovalRequired: 缺少独立评测报告，拒绝生效")
    if report.get("candidate_hash") != candidate.get("content_hash"):
        raise ValueError("评测报告与当前候选不一致，拒绝生效")
    if str(report.get("status")) != "pass":
        raise ValueError(f"评测未通过（status={report.get('status')}），拒绝生效")
    if (report.get("suite") or {}).get("sha256") != lock.get("suite_sha256"):
        raise ValueError("评测所用评测集与当前锁不一致，拒绝生效")

    state = ledger.read_json(STATE_FILE) or copy.deepcopy(EMPTY_STATE)
    old_version = int(state.get("version") or 0)

    # 3) 生效前快照当前（旧）状态，作为回退点
    before_snapshot = f"snapshots/v{old_version}.json"
    if not ledger.exists(before_snapshot):
        ledger.write_json(before_snapshot, state)

    new_state = copy.deepcopy(state)
    new_state["version"] = old_version + 1
    new_state["updated_at"] = now_iso()
    rules = dict(new_state.get("rules") or {})
    rules[str(candidate["rule_id"])] = {
        "candidate_id": candidate["candidate_id"],
        "kind": candidate["kind"],
        "payload": candidate["payload"],
        "affected_paths": candidate["affected_paths"],
        "approval_id": approval["approval_id"],
    }
    new_state["rules"] = rules
    applied_list = list(new_state.get("applied") or [])
    applied_list.append(
        {
            "version": new_state["version"],
            "candidate_id": candidate["candidate_id"],
            "rule_id": candidate["rule_id"],
            "at": new_state["updated_at"],
        }
    )
    new_state["applied"] = applied_list

    after_snapshot = f"snapshots/v{new_state['version']}.json"
    ledger.write_json(after_snapshot, new_state)
    ledger.write_json(STATE_FILE, new_state)

    record = {
        "event": "apply",
        "apply_id": new_id("apply"),
        "candidate_id": candidate["candidate_id"],
        "candidate_hash": candidate["content_hash"],
        "approval_id": approval["approval_id"],
        "approver": approval["approver"],
        "rule_id": candidate["rule_id"],
        "from_version": old_version,
        "to_version": new_state["version"],
        "before_snapshot": before_snapshot,
        "after_snapshot": after_snapshot,
        "before_hash": sha256_json(state),
        "after_hash": sha256_json(new_state),
        "affected_paths": candidate["affected_paths"],
    }
    ledger.append(APPLIED_LEDGER, record)
    return {
        "applied": record,
        "state": new_state,
        "approval": {
            "approval_id": approval["approval_id"],
            "approver": approval["approver"],
            "reason": approval["reason"],
            "at": approval.get("approved_at") or approval.get("at"),
            "ai_precheck_is_basis": approval.get("ai_precheck_is_basis", False),
        },
    }


def rollback(
    *, actor: str, reason: str, ledger: Optional[Ledger] = None
) -> Dict[str, Any]:
    """恢复到上一个已知良好状态；必须记录谁、何时、为什么。"""
    ledger = ledger or Ledger()
    actor = str(actor or "").strip()
    reason = str(reason or "").strip()
    if actor_type(actor) != "human":
        raise PermissionError("回退必须由人工执行（--actor human:<name>）")
    if not reason:
        raise ValueError("回退必须记录原因 reason")

    state = ledger.read_json(STATE_FILE)
    if not isinstance(state, Mapping) or int(state.get("version") or 0) <= 0:
        raise NothingToRollback("当前没有已生效版本，无可回退")

    from_version = int(state["version"])
    to_version = from_version - 1
    target = ledger.read_json(f"snapshots/v{to_version}.json")
    if not isinstance(target, Mapping):
        raise NothingToRollback(f"缺少快照 snapshots/v{to_version}.json，无法回退")

    previous = ledger.read(APPLIED_LEDGER)
    last_apply = previous[-1] if previous else {}

    ledger.write_json(STATE_FILE, target)
    record = {
        "event": "rollback",
        "rollback_id": new_id("rb"),
        "actor": actor,
        "actor_type": "human",
        "reason": reason,
        "from_version": from_version,
        "to_version": to_version,
        "candidate_id": last_apply.get("candidate_id"),
        "apply_id": last_apply.get("apply_id"),
        "state_before_hash": sha256_json(state),
        "state_after_hash": sha256_json(target),
    }
    ledger.append(ROLLBACKS_LEDGER, record)
    return {"rollback": record, "state": dict(target)}
