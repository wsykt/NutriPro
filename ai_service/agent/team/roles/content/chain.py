# -*- coding: utf-8 -*-
"""研究 → 写作 → 核查 的链路调度。

调度只做三件事：
1. 读三份角色配置；
2. 每个角色各提交**一个**任务（``TeamDispatcher.submit``，复用底座台账/权限/幂等/预算）；
3. 把上游产物裁剪后作为下游输入，失败时按配置的 ``on_failure`` 终止或转交。

没有第二套任务执行路径：任务仍由 ``GenerationTaskService`` 落库并拉起子进程，
只是把 ``runner_cmd`` 换成组内执行器（因为底座 runner 只模拟步骤，且本轮不
允许修改共享文件）。

个人数据边界（本批明确）
------------------------
文章生成链路**不注入任何个人记忆/档案**：研究、写作、核查的输入只来自主题、
人群与固定证据包（``evidence_pack_ref``）；本包内不得 import ``memory`` /
``services.subject_facts`` 等个人数据模块，相关边界由
``tests/test_content_agents.py::test_content_chain_never_imports_personal_memory``
静态断言守住，防止个人数据从文章链路外泄。
"""

from __future__ import annotations

import sys
import uuid
from dataclasses import replace
from typing import Any, Dict, List, Optional

from agent.team.contracts import BudgetLimits, TaskRequest
from agent.team.dispatch import build_dispatcher
from agent.team.roles.content.spec import (
    AgentSpec, AgentSpecError, load_spec, validate_spec,
)

ROLE_SEQUENCE = ("research", "writing", "verification")
RUNNER_MODULE = "agent.team.roles.content.runner"


def build_content_dispatcher(data_dir: Optional[str] = None,
                             relation_gateway=None,
                             daily_token_limit: Optional[int] = None,
                             run_policy=None,
                             role_catalog=None):
    """在底座分派器上只替换执行器模块（其余出入口完全一致）。

    ``run_policy`` / ``role_catalog`` 透传给底座，隔离试点可用
    ``TeamRunPolicy.isolated([...])`` 只打开内容三角色，不改生产开关。
    """
    dispatcher = build_dispatcher(
        data_dir=data_dir,
        relation_gateway=relation_gateway,
        daily_token_limit=daily_token_limit,
        run_policy=run_policy,
        role_catalog=role_catalog,
    )
    dispatcher.service.runner_cmd = [sys.executable, "-m", RUNNER_MODULE]
    return dispatcher


def load_content_specs() -> Dict[str, AgentSpec]:
    specs = {role: load_spec(role) for role in ROLE_SEQUENCE}
    problems: List[str] = []
    for role, spec in specs.items():
        issues = validate_spec(spec)
        if issues:
            problems.append(f"{role}: {'；'.join(issues)}")
    if problems:
        raise AgentSpecError("content", problems)
    return specs


def run_content_chain(dispatcher, *, actor_id: int, subject_id: int,
                      topic: str, group: str, persona: Optional[str] = None,
                      keywords: Optional[List[str]] = None,
                      correction_feedback: str = "",
                      food_dataset: Any = None,
                      planning: bool = True,
                      top_n: Optional[int] = None,
                      chain_id: Optional[str] = None,
                      limits_override: Optional[BudgetLimits] = None) -> Dict[str, Any]:
    """按 研究 → 写作 → 核查 分派；返回可审计的链路报告。"""
    specs = load_content_specs()
    chain_id = chain_id or uuid.uuid4().hex

    report: Dict[str, Any] = {
        "chain_id": chain_id,
        "actor_id": actor_id,
        "subject_id": subject_id,
        "topic": topic,
        "group": group,
        "status": "running",
        "steps": [],
        "outputs": {},
    }

    # ---------------- 研究 ----------------
    research_inputs = {
        "topic": topic, "group": group, "persona": persona or group,
        "keywords": list(keywords or []),
    }
    if top_n:
        research_inputs["top_n"] = int(top_n)
    research = _submit(dispatcher, specs["research"], actor_id, subject_id,
                       chain_id, research_inputs, limits_override)
    report["steps"].append(research["step"])
    if not research["ok"]:
        return _finish_failure(dispatcher, specs, actor_id, subject_id, chain_id,
                               report, "research", research["outcome"],
                               limits_override)
    research_output = research["output"]
    report["outputs"]["research"] = research_output
    evidence_ref = research_output.get("evidence_pack_ref") or None
    report["evidence"] = _evidence_report(research_output, {}, {})

    # ---------------- 写作 ----------------
    writing_inputs = {
        "topic": topic, "group": group, "persona": persona or group,
        "keywords": list(keywords or []),
        "correction_feedback": correction_feedback,
        "food_dataset": food_dataset,
        "planning": planning,
        # 研究与写作共用同一固定证据版本；研究产物只做数量对照。
        "research": _slim_research(research_output),
    }
    if evidence_ref:
        writing_inputs["evidence_pack_ref"] = evidence_ref
        writing_inputs["expected_evidence_version"] = evidence_ref.get("evidence_version")
    writing = _submit(dispatcher, specs["writing"], actor_id, subject_id,
                      chain_id, writing_inputs, limits_override)
    report["steps"].append(writing["step"])
    if not writing["ok"]:
        return _finish_failure(dispatcher, specs, actor_id, subject_id, chain_id,
                               report, "writing", writing["outcome"],
                               limits_override)
    writing_output = writing["output"]
    report["outputs"]["writing"] = _slim_writing(writing_output)

    # ---------------- 核查 ----------------
    verification_inputs = {
        "topic": topic,
        "group": group,
        "article": writing_output.get("article") or "",
        "evidence_records": _records_for_binding(writing_output),
        "claim_ledger": writing_output.get("claim_ledger") or None,
        "research": _slim_research(research_output),
    }
    if evidence_ref:
        verification_inputs["evidence_pack_ref"] = evidence_ref
        verification_inputs["expected_evidence_version"] = (
            writing_output.get("evidence_version") or evidence_ref.get("evidence_version"))
        verification_inputs["writing"] = {
            "evidence_version": writing_output.get("evidence_version"),
            "fixed_evidence": {
                "evidence_version": (writing_output.get("fixed_evidence") or {})
                .get("evidence_version"),
            },
        }
    verification = _submit(dispatcher, specs["verification"], actor_id, subject_id,
                           chain_id, verification_inputs, limits_override)
    report["steps"].append(verification["step"])
    if not verification["ok"]:
        return _finish_failure(dispatcher, specs, actor_id, subject_id, chain_id,
                               report, "verification", verification["outcome"],
                               limits_override)
    verification_output = verification["output"]
    report["outputs"]["verification"] = verification_output
    report["evidence"] = _evidence_report(research_output, writing_output,
                                          verification_output)
    if evidence_ref and not report["evidence"]["consistent"]:
        report["status"] = "failed"
        report["failed_role"] = "verification"
        report["error_code"] = "fixed_evidence_version_changed"
        report["error_message"] = "研究、写作、核查使用的证据版本不一致"
        return report
    report["status"] = "succeeded"
    return report


# ---------------------------------------------------------------- 内部

def _submit(dispatcher, spec: AgentSpec, actor_id: int, subject_id: int,
            chain_id: str, inputs: Dict[str, Any],
            limits_override: Optional[BudgetLimits]) -> Dict[str, Any]:
    limits = limits_override or BudgetLimits(
        max_tokens=spec.budget.max_tokens,
        max_calls=spec.budget.max_calls,
    )
    # 步骤预扣 = 角色配置声明的上限；任务级 limits 可以更严（用于预算拒绝验收）
    step = {
        "step_id": spec.role_id,
        "tokens": int(spec.budget.max_tokens),
        "adapter": spec.adapter_ref(),
        "inputs": inputs,
        "model": "agent-adapter",
        "source": "cloud",
    }
    request = TaskRequest(
        actor_id=actor_id,
        subject_id=subject_id,
        action=spec.action,
        task_type="team_chain_v1",
        payload={"role_id": spec.role_id, "steps": [step], "chain_id": chain_id},
        limits=limits,
        account_group=f"content:{actor_id}",
        trace_id=chain_id,
        client_token=f"{chain_id}:{spec.role_id}",
    )
    outcome = dispatcher.submit(request)
    step_report = {
        "role_id": spec.role_id,
        "task_id": outcome.task_id,
        "status": outcome.status,
        "attempt": outcome.attempt,
        "error_code": outcome.error_code,
        "error_message": outcome.error_message,
        "replayed": outcome.replayed,
        "action": spec.action.value,
        "budget": {"max_tokens": limits.max_tokens, "max_calls": limits.max_calls},
        "declared_step_tokens": spec.budget.max_tokens,
    }
    if not outcome.ok:
        return {"ok": False, "step": step_report, "outcome": outcome, "output": {}}
    step_output = ((outcome.result or {}).get("result") or {}).get("steps", {}).get(spec.role_id)
    step_report["total_tokens"] = (((outcome.result or {}).get("result") or {})
                                   .get("total_tokens"))
    # 执行层把被跳过的步骤记在任务结果里，任务级仍可能报 succeeded。链路不能
    # 拿空产物继续下游：这一步必须收口为失败，并保留跳过原因供审计。
    blocked_reason = _blocked_reason(step_output)
    if blocked_reason:
        step_report["status"] = "blocked"
        step_report["skipped_reason"] = blocked_reason
        failed = replace(outcome, status="failed", error_code="STEP_BLOCKED",
                         error_message=f"{spec.role_id} 未实际执行：{blocked_reason}")
        return {"ok": False, "step": step_report, "outcome": failed, "output": {}}
    return {"ok": True, "step": step_report, "outcome": outcome,
            "output": (step_output or {}).get("output") or {}}


def _blocked_reason(step_output: Optional[Dict[str, Any]]) -> str:
    """识别执行层「未真正运行」的步骤记录；返回可审计原因，否则空串。"""
    if not isinstance(step_output, dict):
        return ""
    reason = str(step_output.get("skipped_reason") or "")
    state = str(step_output.get("state") or "")
    status = str(step_output.get("status") or "")
    if reason or state == "skipped" or status in {"blocked", "skipped"}:
        return reason or status or state or "step_not_executed"
    return ""


def _finish_failure(dispatcher, specs: Dict[str, AgentSpec], actor_id: int,
                    subject_id: int, chain_id: str, report: Dict[str, Any],
                    failed_role: str, outcome, limits_override) -> Dict[str, Any]:
    """失败收口：不提交下游，不留半成品；配置为 handoff 时再分派接手角色。"""
    report["status"] = "failed"
    report["failed_role"] = failed_role
    report["error_code"] = outcome.error_code
    report["error_message"] = outcome.error_message
    spec = specs[failed_role]
    report["on_failure"] = spec.on_failure

    if spec.on_failure != "handoff" or not spec.handoff_to:
        report["handoff"] = None
        return report

    handoff_spec = load_spec(spec.handoff_to)
    outcome_handoff = _submit(
        dispatcher, handoff_spec, actor_id, subject_id,
        f"{chain_id}:handoff", {
            "handoff_from": failed_role,
            "failure": {"error_code": outcome.error_code,
                        "error_message": outcome.error_message,
                        "task_id": outcome.task_id},
            "topic": report.get("topic"),
            "group": report.get("group"),
        }, limits_override,
    )
    report["handoff"] = {
        "to": handoff_spec.role_id,
        "step": outcome_handoff.get("step"),
        "ok": outcome_handoff["ok"],
    }
    report["status"] = "handed_off" if outcome_handoff["ok"] else "failed"
    return report

# ---------------------------------------------------------------- 载荷裁剪

def _slim_research(research_output: Dict[str, Any]) -> Dict[str, Any]:
    ref = research_output.get("evidence_pack_ref") or {}
    slots = research_output.get("citation_slots") or []
    return {
        "counts": research_output.get("counts") or {},
        "citation_slots": [{"n": slot.get("n"), "kind": slot.get("kind"),
                            "ref_id": slot.get("ref_id")} for slot in slots],
        "gaps": research_output.get("gaps") or [],
        "excluded_sources": research_output.get("excluded_sources") or [],
        "claim_ledger_claims": len((research_output.get("claim_ledger") or {})
                                   .get("claims") or []),
        "evidence_version": research_output.get("evidence_version"),
        "evidence_pack_id": ref.get("pack_id"),
    }


def _slim_writing(writing_output: Dict[str, Any]) -> Dict[str, Any]:
    fixed = writing_output.get("fixed_evidence") or {}
    return {
        "article_chars": len(writing_output.get("article") or ""),
        "checkpoint_id": writing_output.get("checkpoint_id"),
        "validation_summary": writing_output.get("validation_summary"),
        "evidence_counts": writing_output.get("evidence_counts"),
        "claim_binding_summary": writing_output.get("claim_binding_summary"),
        "evidence_alignment": writing_output.get("evidence_alignment"),
        "evidence_version": writing_output.get("evidence_version"),
        "evidence_status": writing_output.get("evidence_status"),
        "evidence_ids": fixed.get("evidence_ids") or [],
        "chart_digest": fixed.get("chart_digest"),
        "evidence_gaps": writing_output.get("evidence_gaps") or [],
    }


def _evidence_report(research_output: Dict[str, Any], writing_output: Dict[str, Any],
                     verification_output: Dict[str, Any]) -> Dict[str, Any]:
    """研究/写作/核查三方证据版本对照；不一致不容静默通过。"""
    ref = research_output.get("evidence_pack_ref") or {}
    writing_fixed = writing_output.get("fixed_evidence") or {}
    identity = verification_output.get("evidence_identity") or {}
    research_version = research_output.get("evidence_version")
    writing_version = writing_output.get("evidence_version") or writing_fixed.get("evidence_version")
    verification_version = verification_output.get("evidence_version") \
        or identity.get("evidence_version")
    versions = {"research": research_version, "writing": writing_version,
                "verification": verification_version}
    fixed_mode = bool(ref)
    consistent = fixed_mode and bool(research_version) and \
        research_version == writing_version == verification_version
    return {
        "mode": "fixed_evidence" if fixed_mode else "legacy_retrieval",
        "pack_id": ref.get("pack_id"),
        "evidence_version": research_version,
        "chart_digest": (identity.get("chart_digest") or writing_fixed.get("chart_digest")
                         or ref.get("chart_digest")),
        "versions": versions,
        "evidence_ids_match": (not fixed_mode) or (
            sorted(writing_fixed.get("evidence_ids") or [])
            == sorted(identity.get("evidence_ids") or [])),
        "consistent": consistent,
        "capability_boundary": verification_output.get("capability_boundary"),
    }


def _records_for_binding(writing_output: Dict[str, Any]) -> List[Dict[str, Any]]:
    records = writing_output.get("evidence_records") or {}
    return list(records.get("kb_cards") or []) + list(records.get("web_materials") or [])
