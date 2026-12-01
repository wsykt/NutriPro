# -*- coding: utf-8 -*-
"""审核发布闸门：只核对"是否具备人工动作条件"，永不批准、永不发布。

覆盖四类目标
------------
1. ``prompt_override``：prompt 覆盖请求 —— 核对内容哈希、独立评测证据、人工批准；
2. ``optimization_candidate``：自优化候选 —— 核对评测报告、AI 预审、人工批准；
3. ``knowledge_file``：知识来源按文件审批 —— 只读 ``status`` / ``list_files``；
4. ``article``：文章发布 —— 唯一门禁在 Java ``ArticlePublishGate``，AI 服务侧
   不可调用，因此如实返回 blocked，不伪造通过。

明确不做的事
------------
- 不调用 ``approve_override`` / ``apply_override`` / ``kb_approval.decide`` /
  ``approval.approve`` / ``record_precheck``；
- 输出里的 ``publication_allowed`` 恒为 ``False``（适配器信封硬编码）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from agent.team.roles.governance.adapters import (
    blocked, data_dir_of, envelope, path_of,
)
from eval.self_optimization import evaluation as self_eval
from generations import prompt_control
from optimization import approval as opt_approval
from optimization.candidates import CandidateStore
from optimization.ledger import Ledger
from scripts import kb_approval

REPO_ROOT = Path(__file__).resolve().parents[6]
ARTICLE_GATE = "backend-health/src/main/java/com/health/util/ArticlePublishGate.java"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    ctx = ctx or {}
    kind = str(inputs.get("target_kind") or "").strip()
    if not kind:
        return blocked(
            "release_gate", {"target_kind": None},
            missing=["target_kind"],
            notes=["必须显式指定 target_kind，闸门不猜审什么。"],
        )
    ledger = Ledger(path_of(ctx, "self_opt_data_dir") or str(data_dir_of(ctx) / "self_optimization"))

    if kind == "prompt_override":
        return _prompt_override(inputs, ledger)
    if kind == "optimization_candidate":
        return _optimization_candidate(inputs, ledger)
    if kind == "knowledge_file":
        return _knowledge_file(inputs, ctx)
    if kind == "article":
        return _article(inputs)
    return blocked(
        "release_gate", {"target_kind": kind},
        missing=["target_kind"],
        notes=[f"未知 target_kind：{kind}"],
    )


# ---------------------------------------------------------------- 四类目标

def _prompt_override(inputs: Dict[str, Any], ledger: Ledger) -> Dict[str, Any]:
    request_id = str(inputs.get("request_id") or "").strip()
    if not request_id:
        return blocked("release_gate", {"target_kind": "prompt_override"},
                       missing=["request_id"])

    blocking: List[str] = []
    checks: List[Dict[str, Any]] = []
    try:
        request = prompt_control.load_request(request_id=request_id, ledger=ledger)
    except prompt_control.PromptOverrideRejected as exc:
        return blocked(
            "release_gate", {"target_kind": "prompt_override", "request_id": request_id},
            missing=["request_readable"], issues=[str(exc)],
            notes=["请求不存在或被改动过（内容哈希不一致），闸门拒绝继续。"],
        )

    evidence: Dict[str, Any] | None = None
    try:
        evidence = prompt_control.eval_evidence_for(ledger, request)
        checks.append({"name": "eval_evidence", "ok": True})
    except prompt_control.PromptOverrideRejected as exc:
        blocking.append(str(exc))
        checks.append({"name": "eval_evidence", "ok": False, "detail": str(exc)})

    approval = prompt_control.human_approval_for(ledger, request)
    checks.append({"name": "human_approval", "ok": approval is not None})
    if approval is None:
        blocking.append("HUMAN_APPROVAL_MISSING")

    applied = request.get("status") == "applied"
    output = {
        "target_kind": "prompt_override",
        "target": request_id,
        "request_status": request.get("status"),
        "already_applied": applied,
        "blocking": blocking,
        "checks": checks,
        "eval_report_present": evidence is not None,
        "approval_present": approval is not None,
        "ready_for_human_action": (not blocking) and not applied,
        "human_action_required": "由人工核对后执行批准/生效；Agent 不执行",
        "publication_allowed": False,
    }
    return envelope(
        "release_gate", output,
        status="complete" if not blocking else "blocked",
        evidence_refs=[str(ledger.data_dir)],
        missing=blocking,
        proposed_actions=_human_actions(output, "prompt_override", request_id),
        notes=["prompt 覆盖生效仍由 generations.prompt_control.apply_override 的人工流程执行。"],
    )


def _optimization_candidate(inputs: Dict[str, Any], ledger: Ledger) -> Dict[str, Any]:
    candidate_id = str(inputs.get("candidate_id") or "").strip()
    if not candidate_id:
        return blocked("release_gate", {"target_kind": "optimization_candidate"},
                       missing=["candidate_id"])

    blocking: List[str] = []
    checks: List[Dict[str, Any]] = []

    try:
        candidate = CandidateStore(ledger=ledger).load(candidate_id)
    except KeyError:
        return blocked(
            "release_gate",
            {"target_kind": "optimization_candidate", "candidate_id": candidate_id},
            missing=["candidate_exists"],
            notes=["候选不存在；不创建、不补记录。"],
        )
    except Exception as exc:  # noqa: BLE001 - 哈希不一致等拒绝原因要原样带出
        return blocked(
            "release_gate",
            {"target_kind": "optimization_candidate", "candidate_id": candidate_id},
            missing=["candidate_verified"], issues=[str(exc)],
        )

    try:
        self_eval.verify_lock()
        checks.append({"name": "eval_suite_lock", "ok": True})
    except Exception as exc:  # noqa: BLE001
        blocking.append(f"EVAL_LOCK_INVALID: {exc}")
        checks.append({"name": "eval_suite_lock", "ok": False, "detail": str(exc)})

    report = ledger.read_json(f"evaluations/{candidate_id}.json")
    checks.append({"name": "eval_report", "ok": isinstance(report, dict)})
    if not isinstance(report, dict):
        blocking.append("EVAL_REPORT_MISSING")
    else:
        if str(report.get("status")) != "pass":
            blocking.append(f"EVAL_NOT_PASS: status={report.get('status')}")
        if report.get("candidate_hash") != candidate.get("content_hash"):
            blocking.append("EVAL_CANDIDATE_MISMATCH")

    precheck = opt_approval.latest_precheck(ledger, candidate_id)
    checks.append({"name": "ai_precheck", "ok": precheck is not None})
    if precheck is None:
        blocking.append("PRECHECK_MISSING")
    elif str(precheck.get("verdict")) != "pass":
        blocking.append(f"PRECHECK_NOT_PASS: verdict={precheck.get('verdict')}")

    approval = opt_approval.human_approval_for(ledger, candidate)
    checks.append({"name": "human_approval", "ok": approval is not None})
    if approval is None:
        blocking.append("HUMAN_APPROVAL_MISSING")

    output = {
        "target_kind": "optimization_candidate",
        "target": candidate_id,
        "candidate_status": candidate.get("status"),
        "blocking": blocking,
        "checks": checks,
        "eval_status": None if not isinstance(report, dict) else report.get("status"),
        "precheck_verdict": None if precheck is None else precheck.get("verdict"),
        "approval_present": approval is not None,
        "ready_for_human_action": not blocking,
        "human_action_required": "由人工执行 optimization.approval.approve；Agent 不执行",
        "publication_allowed": False,
    }
    return envelope(
        "release_gate", output,
        status="complete" if not blocking else "blocked",
        evidence_refs=[str(ledger.data_dir)],
        missing=blocking,
        proposed_actions=_human_actions(output, "optimization_candidate", candidate_id),
    )


def _knowledge_file(inputs: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    registry = str(inputs.get("registry") or path_of(ctx, "kb_registry") or "").strip()
    if not registry:
        return blocked("release_gate", {"target_kind": "knowledge_file"},
                       missing=["registry"],
                       notes=["知识库审批需要 registry 路径；不从默认值猜生产库。"])
    if not Path(registry).exists():
        return blocked("release_gate", {"target_kind": "knowledge_file",
                                        "registry": registry},
                       missing=["registry_exists"])

    file_name = str(inputs.get("file_name") or "").strip()
    if not file_name:
        listing = kb_approval.list_files(registry)
        output = {
            "target_kind": "knowledge_file",
            "registry": registry,
            "files": listing.get("files") or [],
            "blocking": ["FILE_NAME_REQUIRED"],
            "ready_for_human_action": False,
            "human_action_required": "人工选定文件后按文件审批；Agent 不执行",
            "publication_allowed": False,
        }
        return blocked(
            "release_gate", output, missing=["file_name"],
            evidence_refs=[registry],
            notes=["已返回按文件汇总的审批状态，供人工选择；未写入任何审批。"],
        )

    try:
        status = kb_approval.status(registry, file_name)
    except SystemExit as exc:  # kb_approval 用 SystemExit 报匹配失败
        return blocked(
            "release_gate",
            {"target_kind": "knowledge_file", "registry": registry, "file_name": file_name},
            missing=["file_resolved"], issues=[str(exc)],
        )

    blocking: List[str] = []
    if int(status.get("chunks") or 0) == 0:
        blocking.append("FILE_HAS_NO_CHUNKS")
    if int(status.get("approved") or 0) < int(status.get("chunks") or 0):
        blocking.append("HUMAN_REVIEW_INCOMPLETE")
    if int(status.get("missing_locator") or 0) or int(status.get("missing_source_locator") or 0):
        blocking.append("LOCATOR_MISSING")

    output = {
        "target_kind": "knowledge_file",
        "registry": registry,
        "file_name": status.get("file"),
        "status": status,
        "blocking": blocking,
        "ready_for_human_action": not blocking,
        "human_action_required": "由真实审批人对该文件执行一次批准/驳回；Agent 不执行",
        "publication_allowed": False,
    }
    return envelope(
        "release_gate", output,
        status="complete" if not blocking else "blocked",
        evidence_refs=[registry],
        missing=blocking,
        proposed_actions=_human_actions(output, "knowledge_file", str(status.get("file"))),
        notes=["只读 kb_approval.status；未调用 decide，未写审计日志。"],
    )


def _article(inputs: Dict[str, Any]) -> Dict[str, Any]:
    article_id = inputs.get("article_id")
    gate_path = REPO_ROOT / ARTICLE_GATE
    output = {
        "target_kind": "article",
        "target": article_id,
        "blocking": ["ARTICLE_PUBLISH_GATE_NOT_CALLABLE_FROM_AI_SERVICE"],
        "checks": [{
            "name": "java_publish_gate",
            "ok": False,
            "detail": "发布门禁在 Java 侧；AI 服务不能替它判定通过",
            "path": ARTICLE_GATE,
        }],
        "ready_for_human_action": False,
        "human_action_required": "由后端发布门禁与人工确认执行；Agent 不执行",
        "publication_allowed": False,
    }
    return blocked(
        "release_gate", output,
        missing=["java_publish_gate"],
        evidence_refs=[str(gate_path)] if gate_path.exists() else [],
        notes=["文章发布门禁不在 AI 服务进程内，按 docs/265 的口径标为不可实现，不伪造结论。"],
    )


def _human_actions(output: Dict[str, Any], kind: str, target: Any) -> List[Dict[str, Any]]:
    if not output.get("ready_for_human_action"):
        return []
    return [{
        "actor": "human",
        "action": f"review_and_release_{kind}",
        "target": target,
        "note": "Agent 仅给出证据；批准与发布必须由人工执行。",
    }]
