# -*- coding: utf-8 -*-
"""Prompt 覆盖的受控写入：请求 → 人工批准 → 生效 → 回退。

背景
----
``POST /api/v1/generations/prompt-overrides`` 过去直接把请求体里的 ``text``
写进 ``prompts/overrides/{func_type}.{mode}.json`` 并 reload，属于"无审批直接
改线上提示词"的旁路：它不经过受控自优化的候选/评测/人工批准，也不写台账。
本模块把这条入口拆成可控的四步，并复用受控自优化**同一份台账目录**
（``optimization.ledger.Ledger``，由 ``SELF_OPT_DATA_DIR`` 控制）：

1. ``request_override`` ：只登记请求，返回 ``pending_approval``，**不写任何文件**；
2. ``evaluate_override``：独立结构评测（``eval/prompt_optimization``），产出基线/候选
                            在同一批开发集+保留集用例上的差异报告；不调用模型；
3. ``approve_override`` ：只有 ``human:<name>`` 能写批准记录（AI 调用直接 PermissionError）；
4. ``apply_override``   ：必须存在内容哈希一致的人工批准记录 **且** 一份通过的评测报告，
                            否则拒绝；通过后才写覆盖文件并 reload；
5. ``rollback_override``：``human:<name>`` + 原因，删除覆盖文件并留痕（回到代码基线）。

评测不是批准
------------
评测报告是**证据**，不是授权：``apply_override`` 里人工批准仍是第一道硬前置，
"AI 预检/评测通过"永远不会被当成人工批准（``ai_precheck_is_basis`` 恒为 False）。

结构保证（不依赖文档约定）：

- 本模块是唯一会调用 ``prompt_rollback.write_override`` 的地方；
- ``apply_override`` 没有 ``force / skip / auto`` 参数，函数体第一段就是批准校验；
- 请求正文单独存 ``prompt_override_requests/<request_id>.json`` 并校验哈希，
  批准后改正文会导致哈希不一致而拒绝生效（批准绑定的是具体内容，不是目标文件）；
- 批准与生效都是 append-only 台账记录，写 ``prompt_overrides.jsonl``。
"""

from __future__ import annotations

import hashlib
import os
from typing import Any, Dict, List, Mapping, Optional

from eval.prompt_optimization import evaluator as prompt_eval
from optimization.approval import actor_type
from optimization.ledger import Ledger, new_id, now_iso, sha256_file, sha256_json
from prompts.registry import normalize_mode

LEDGER_FILE = "prompt_overrides.jsonl"
REQUESTS_DIR = "prompt_override_requests"
EVAL_REPORTS_DIR = prompt_eval.REPORTS_DIR
EVAL_REPORTS_LEDGER = prompt_eval.REPORTS_LEDGER

STATUS_PENDING = "pending_approval"
STATUS_APPROVED = "approved"
STATUS_APPLIED = "applied"
STATUS_ROLLED_BACK = "rolled_back"


class PromptOverrideDenied(PermissionError):
    """缺少人工批准，或动作发起方不是 human。"""


class PromptOverrideRejected(ValueError):
    """请求参数非法，或请求内容在批准后被修改。"""


# ----------------------------------------------------------------------
# 请求载荷与哈希
# ----------------------------------------------------------------------
def _clean_target(func_type: Any, mode: Any) -> tuple:
    func_type = str(func_type or "").strip()
    mode = str(mode or "").strip()
    if not func_type or not mode:
        raise PromptOverrideRejected("func_type / mode 必填")
    if any(sep in func_type + mode for sep in ("/", "\\", "..")):
        raise PromptOverrideRejected("func_type / mode 非法（不允许路径分隔符或 '..'）")
    return func_type, normalize_mode(mode)


def build_payload(*, func_type: Any, mode: Any, text: Any,
                  version: Any = None, percent: Any = 0,
                  enabled: Any = True) -> Dict[str, Any]:
    """规范化一份覆盖内容；mode 与 registry 的别名归一保持一致。"""
    func_type, mode = _clean_target(func_type, mode)
    if not isinstance(text, str) or not text.strip():
        raise PromptOverrideRejected("text 必填且非空")
    return {
        "func_type": func_type,
        "mode": mode,
        "text": text,
        "version": (str(version).strip() or None) if version else None,
        "percent": int(percent or 0),
        "enabled": bool(enabled),
    }


def compute_content_hash(payload: Mapping[str, Any]) -> str:
    """内容哈希覆盖 func_type / mode / text / version / percent / enabled。"""
    body = {
        "func_type": str(payload.get("func_type") or ""),
        "mode": str(payload.get("mode") or ""),
        "text": payload.get("text") if isinstance(payload.get("text"), str) else "",
        "version": payload.get("version") or None,
        "percent": int(payload.get("percent") or 0),
        "enabled": bool(payload.get("enabled", True)),
    }
    return sha256_json(body)


# ----------------------------------------------------------------------
# 1) 登记请求（不写覆盖文件）
# ----------------------------------------------------------------------
def request_override(*, func_type: Any, mode: Any, text: Any,
                     version: Any = None, percent: Any = 0, enabled: Any = True,
                     requested_by: str = "unknown", reason: str = "",
                     ledger: Optional[Ledger] = None) -> Dict[str, Any]:
    ledger = ledger or Ledger()
    payload = build_payload(func_type=func_type, mode=mode, text=text,
                            version=version, percent=percent, enabled=enabled)
    reason = str(reason or "").strip()
    if not reason:
        raise PromptOverrideRejected("请求必须记录原因 reason")
    requested_by = str(requested_by or "").strip() or "unknown"

    request_id = new_id("pov")
    content_hash = compute_content_hash(payload)
    request = {
        "schema": "prompt-override-request-v1",
        "request_id": request_id,
        "status": STATUS_PENDING,
        "created_at": now_iso(),
        "requested_by": requested_by,
        "requested_by_type": actor_type(requested_by),
        "reason": reason,
        "content_hash": content_hash,
        "payload": payload,
    }
    ledger.write_json(f"{REQUESTS_DIR}/{request_id}.json", request)
    ledger.append(LEDGER_FILE, {
        "event": "requested",
        "request_id": request_id,
        "func_type": payload["func_type"],
        "mode": payload["mode"],
        "content_hash": content_hash,
        "version": payload["version"],
        "percent": payload["percent"],
        "enabled": payload["enabled"],
        "text_sha256": hashlib.sha256(payload["text"].encode("utf-8")).hexdigest(),
        "text_length": len(payload["text"]),
        "requested_by": requested_by,
        "requested_by_type": actor_type(requested_by),
        "reason": reason,
        "status": STATUS_PENDING,
    })
    return {
        "status": STATUS_PENDING,
        "request_id": request_id,
        "content_hash": content_hash,
        "target": f"{payload['func_type']}.{payload['mode']}",
    }


def load_request(*, request_id: str, ledger: Optional[Ledger] = None) -> Dict[str, Any]:
    """读取请求并校验内容哈希；被改动过一律拒绝。"""
    ledger = ledger or Ledger()
    request_id = str(request_id or "").strip()
    if (not request_id or "/" in request_id or "\\" in request_id
            or ".." in request_id):
        raise PromptOverrideRejected("request_id 非法")
    request = ledger.read_json(f"{REQUESTS_DIR}/{request_id}.json")
    if not isinstance(request, Mapping):
        raise PromptOverrideRejected(f"请求不存在: {request_id}")
    payload = request.get("payload")
    if not isinstance(payload, Mapping):
        raise PromptOverrideRejected(f"请求缺少 payload: {request_id}")
    try:
        actual = compute_content_hash(payload)
    except (TypeError, ValueError) as exc:
        raise PromptOverrideRejected(f"请求内容不可解析: {exc}") from exc
    if actual != request.get("content_hash"):
        raise PromptOverrideRejected(
            "请求内容在批准前被修改（content_hash 不一致），拒绝生效"
        )
    return dict(request)


# ----------------------------------------------------------------------
# 2) 独立评测（只产出证据，不产生批准）
# ----------------------------------------------------------------------
def _report_path(request_id: str) -> str:
    return f"{EVAL_REPORTS_DIR}/{request_id}.json"


def _failed_report(reason: str, *, request: Mapping[str, Any]) -> Dict[str, Any]:
    payload = request.get("payload") or {}
    return {
        "schema": prompt_eval.REPORT_SCHEMA,
        "evaluator": prompt_eval.EVALUATOR_NAME,
        "request_id": request.get("request_id"),
        "content_hash": request.get("content_hash"),
        "status": "fail",
        "reasons": [reason],
        "checks": {},
        "target": {"func_type": payload.get("func_type"), "mode": payload.get("mode")},
        "baseline": {},
        "candidate": {
            "version": hashlib.sha256(str(payload.get("text") or "").encode("utf-8")).hexdigest(),
            "sha256": hashlib.sha256(str(payload.get("text") or "").encode("utf-8")).hexdigest(),
        },
        "suite": {},
        "dev": {},
        "holdout": {},
        "cases": [],
        "generated_at": now_iso(),
    }


def evaluate_override(*, request_id: str, ledger: Optional[Ledger] = None) -> Dict[str, Any]:
    """对已登记请求跑一次独立结构评测，报告落台账（幂等：同内容不重复计算）。

    评测不调用模型、不读人工批准、不写覆盖文件；它只是把"改前改后同一批用例
    的差异"固定成可复现的证据。
    """
    ledger = ledger or Ledger()
    request = load_request(request_id=request_id, ledger=ledger)
    payload = request["payload"]
    candidate_text = str(payload["text"])

    try:
        report = prompt_eval.evaluate(
            func_type=payload["func_type"],
            mode=payload["mode"],
            candidate_text=candidate_text,
        )
    except prompt_eval.PromptEvalChanged as exc:
        report = _failed_report("EVAL_LOCK_CHANGED: %s" % exc, request=request)
    except prompt_eval.PromptNotEvaluable as exc:
        report = _failed_report("NOT_EVALUABLE: %s" % exc, request=request)

    report["request_id"] = request["request_id"]
    report["content_hash"] = request["content_hash"]
    report["requested_by"] = request.get("requested_by")

    existing = ledger.read_json(_report_path(request["request_id"]))
    if _same_evidence(existing, report):
        cached = dict(existing)
        cached["cached"] = True
        return cached

    ledger.write_json(_report_path(request["request_id"]), report)
    ledger.append(EVAL_REPORTS_LEDGER, {
        "event": "evaluated",
        "request_id": request["request_id"],
        "content_hash": request["content_hash"],
        "func_type": payload["func_type"],
        "mode": payload["mode"],
        "status": report.get("status"),
        "reasons": report.get("reasons") or [],
        "evaluator": report.get("evaluator"),
        "baseline_sha256": (report.get("baseline") or {}).get("sha256"),
        "candidate_sha256": (report.get("candidate") or {}).get("sha256"),
        "dev": report.get("dev") or {},
        "holdout": report.get("holdout") or {},
        "suite_hashes": {
            "dev_sha256": ((report.get("suite") or {}).get("dev") or {}).get("sha256"),
            "holdout_sha256": ((report.get("suite") or {}).get("holdout") or {}).get("sha256"),
            "thresholds_sha256": ((report.get("suite") or {}).get("thresholds") or {}).get("sha256"),
        },
        "evaluated_at": report.get("generated_at") or now_iso(),
    })
    result = dict(report)
    result["cached"] = False
    return result


def _same_evidence(existing: Any, fresh: Mapping[str, Any]) -> bool:
    """同一请求、同一候选、同一套用例与阈值 → 复用上次结论，不重复计算。"""
    if not isinstance(existing, Mapping):
        return False
    if existing.get("content_hash") != fresh.get("content_hash"):
        return False
    if (existing.get("candidate") or {}).get("sha256") != (fresh.get("candidate") or {}).get("sha256"):
        return False
    if existing.get("status") != fresh.get("status"):
        return False
    old_suite = existing.get("suite") or {}
    new_suite = fresh.get("suite") or {}
    for split in ("dev", "holdout", "thresholds"):
        if (old_suite.get(split) or {}).get("sha256") != (new_suite.get(split) or {}).get("sha256"):
            return False
    return True


def eval_evidence_for(ledger: Ledger, request: Mapping[str, Any]) -> Dict[str, Any]:
    """校验评测证据仍然有效；任何不一致都抛出，绝不放行。"""
    report = ledger.read_json(_report_path(str(request.get("request_id") or "")))
    if not isinstance(report, Mapping):
        raise PromptOverrideRejected(
            "EVAL_REQUIRED: 该 prompt 覆盖尚无独立评测报告；先跑 prompt-eval 再申请生效"
        )
    if report.get("content_hash") != request.get("content_hash"):
        raise PromptOverrideRejected(
            "EVAL_CONTENT_MISMATCH: 评测报告绑定的内容与请求不一致，证据失效"
        )
    payload = request.get("payload") or {}
    candidate_sha = hashlib.sha256(str(payload.get("text") or "").encode("utf-8")).hexdigest()
    if (report.get("candidate") or {}).get("sha256") != candidate_sha:
        raise PromptOverrideRejected(
            "EVAL_CONTENT_MISMATCH: 评测报告针对的候选文本与请求正文不一致"
        )
    if report.get("status") != "pass":
        raise PromptOverrideRejected(
            "EVAL_FAILED: 评测未通过（%s），拒绝版本切换"
            % "; ".join([str(r) for r in (report.get("reasons") or ["unknown"])])
        )
    try:
        lock = prompt_eval.verify_lock()
    except prompt_eval.PromptEvalChanged as exc:
        raise PromptOverrideRejected("EVAL_LOCK_CHANGED: %s" % exc) from exc
    suite = report.get("suite") or {}
    for split in ("dev", "holdout", "thresholds"):
        bound = (suite.get(split) or {}).get("sha256")
        if not bound or bound != lock.get("%s_sha256" % split):
            raise PromptOverrideRejected(
                "EVAL_SUITE_DRIFT: 评测所用的 %s 与当前锁定版本不一致，证据失效" % split
            )
    target = report.get("target") or {}
    try:
        current_baseline = prompt_eval.current_baseline(
            str(target.get("func_type") or payload.get("func_type")),
            str(target.get("mode") or payload.get("mode")),
        )
    except prompt_eval.PromptNotEvaluable as exc:
        raise PromptOverrideRejected("EVAL_BASELINE_MISSING: %s" % exc) from exc
    if prompt_eval.sha256_text(current_baseline) != (report.get("baseline") or {}).get("sha256"):
        raise PromptOverrideRejected(
            "EVAL_BASELINE_DRIFT: 评测后基线已变化，请在当前基线上重新评测"
        )
    return dict(report)


# ----------------------------------------------------------------------
# 3) 人工批准（AI 不可写）
# ----------------------------------------------------------------------
def approve_override(*, request_id: str, approver: str, reason: str,
                     ledger: Optional[Ledger] = None) -> Dict[str, Any]:
    ledger = ledger or Ledger()
    approver = str(approver or "").strip()
    if actor_type(approver) != "human":
        raise PromptOverrideDenied(
            "批准必须由人工执行（approver 形如 human:<name>）；AI 不能授权 prompt 覆盖"
        )
    reason = str(reason or "").strip()
    if not reason:
        raise PromptOverrideRejected("批准必须记录原因 reason")

    request = load_request(request_id=request_id, ledger=ledger)
    payload = request["payload"]
    return ledger.append(LEDGER_FILE, {
        "event": "approved",
        "approval_id": new_id("pova"),
        "request_id": request["request_id"],
        "content_hash": request["content_hash"],
        "func_type": payload["func_type"],
        "mode": payload["mode"],
        "approver": approver,
        "approver_type": "human",
        "reason": reason,
        "approved_at": now_iso(),
        # 明确写死：没有 AI 预审作为批准依据
        "ai_precheck_is_basis": False,
    })


def human_approval_for(ledger: Ledger, request: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    matches = [
        r for r in ledger.read(LEDGER_FILE)
        if r.get("event") == "approved"
        and r.get("request_id") == request.get("request_id")
        and r.get("content_hash") == request.get("content_hash")
        and r.get("approver_type") == "human"
        and actor_type(str(r.get("approver") or "")) == "human"
        and str(r.get("reason") or "").strip()
    ]
    return matches[-1] if matches else None


# ----------------------------------------------------------------------
# 4) 生效（唯一写覆盖文件的入口）
# ----------------------------------------------------------------------
def apply_override(*, request_id: str, applied_by: str, reason: str = "",
                   approval_id: Optional[str] = None,
                   ledger: Optional[Ledger] = None) -> Dict[str, Any]:
    ledger = ledger or Ledger()
    applied_by = str(applied_by or "").strip()
    request = load_request(request_id=request_id, ledger=ledger)

    # 硬前置：必须有人工批准，且绑定的是同一份内容
    approval = human_approval_for(ledger, request)
    if approval is None:
        raise PromptOverrideDenied(
            "APPROVAL_REQUIRED: 该 prompt 覆盖没有人工批准记录，拒绝写入；"
            "AI 自行调用不会生效"
        )
    if approval_id and str(approval_id).strip() != approval.get("approval_id"):
        raise PromptOverrideDenied(
            "APPROVAL_MISMATCH: approval_id 与台账中的批准记录不一致，拒绝生效"
        )
    # 一次批准只能用一次：否则"人工回退"之后，AI 可以用旧批准把改动重新应用回来
    approval_consumed = any(
        r.get("event") == "applied" and r.get("approval_id") == approval.get("approval_id")
        for r in ledger.read(LEDGER_FILE)
    )
    if approval_consumed:
        raise PromptOverrideDenied(
            "APPROVAL_CONSUMED: 该批准已被一次生效用掉；回退后要重新生效，必须重新人工批准"
        )
    if actor_type(applied_by) != "human":
        raise PromptOverrideDenied(
            "APPLY_ACTOR_NOT_HUMAN: 生效动作必须由 human:<name> 发起"
        )

    # 第二道硬前置：必须有通过的独立评测证据，且仍绑定当前内容/基线/用例版本。
    # 注意：评测通过只是必要条件，不能替代上面的批准（两者缺一不可）。
    eval_report = eval_evidence_for(ledger, request)

    from generations import prompt_rollback

    payload = request["payload"]
    path = prompt_rollback.override_path(payload["func_type"], payload["mode"])
    existed_before = bool(path and os.path.isfile(path))
    before_sha = sha256_file(path) if existed_before else None

    result = prompt_rollback.write_override(
        func_type=payload["func_type"],
        mode=payload["mode"],
        text=payload["text"],
        version=payload["version"],
        percent=payload["percent"],
        enabled=payload["enabled"],
    )
    ledger.append(LEDGER_FILE, {
        "event": "applied",
        "request_id": request["request_id"],
        "approval_id": approval["approval_id"],
        "content_hash": request["content_hash"],
        "func_type": payload["func_type"],
        "mode": payload["mode"],
        "applied_by": applied_by,
        "applied_by_type": "human",
        "reason": str(reason or "").strip(),
        "file": result.get("file"),
        "file_existed_before": existed_before,
        "file_sha256_before": before_sha,
        "overrides_loaded": result.get("overrides_loaded"),
        "eval_report_status": eval_report.get("status"),
        "eval_report_reasons": eval_report.get("reasons") or [],
        "eval_dev": eval_report.get("dev") or {},
        "eval_holdout": eval_report.get("holdout") or {},
        "eval_candidate_sha256": (eval_report.get("candidate") or {}).get("sha256"),
        "eval_baseline_sha256": (eval_report.get("baseline") or {}).get("sha256"),
    })
    return {
        "status": STATUS_APPLIED,
        "request_id": request["request_id"],
        "approval_id": approval["approval_id"],
        "approver": approval.get("approver"),
        "content_hash": request["content_hash"],
        "file": result.get("file"),
        "overrides_loaded": result.get("overrides_loaded"),
        "eval_report_status": eval_report.get("status"),
    }


# ----------------------------------------------------------------------
# 5) 回退（删除覆盖文件，回到代码基线）
# ----------------------------------------------------------------------
def rollback_override(*, func_type: Any, mode: Any, actor: str, reason: str,
                      ledger: Optional[Ledger] = None) -> Dict[str, Any]:
    ledger = ledger or Ledger()
    actor = str(actor or "").strip()
    if actor_type(actor) != "human":
        raise PromptOverrideDenied(
            "回退必须由人工执行（actor 形如 human:<name>）；AI 不能自行回退"
        )
    reason = str(reason or "").strip()
    if not reason:
        raise PromptOverrideRejected("回退必须记录原因 reason")

    func_type, normalized = _clean_target(func_type, mode)
    from generations import prompt_rollback

    path = prompt_rollback.override_path(func_type, normalized)
    existed_before = bool(path and os.path.isfile(path))
    before_sha = sha256_file(path) if existed_before else None

    result = prompt_rollback.remove_override(func_type=func_type, mode=normalized)
    previous_applied = [
        r for r in ledger.read(LEDGER_FILE)
        if r.get("event") == "applied"
        and r.get("func_type") == func_type
        and r.get("mode") == normalized
    ]
    ledger.append(LEDGER_FILE, {
        "event": "rolled_back",
        "func_type": func_type,
        "mode": normalized,
        "actor": actor,
        "actor_type": "human",
        "reason": reason,
        "file": result.get("file"),
        "file_existed_before": existed_before,
        "file_sha256_before": before_sha,
        "removed": result.get("removed"),
        "overrides_loaded": result.get("overrides_loaded"),
        "request_id": (previous_applied[-1].get("request_id") if previous_applied else None),
    })
    return {
        "status": STATUS_ROLLED_BACK,
        "file": result.get("file"),
        "removed": result.get("removed"),
        "overrides_loaded": result.get("overrides_loaded"),
    }


# ----------------------------------------------------------------------
# 查询
# ----------------------------------------------------------------------
def list_requests(*, ledger: Optional[Ledger] = None,
                  limit: int = 200) -> List[Dict[str, Any]]:
    """列出 prompt 覆盖请求及其状态（pending_approval / approved / applied）。"""
    ledger = ledger or Ledger()
    events = ledger.read(LEDGER_FILE)
    applied_ids = {r.get("request_id") for r in events if r.get("event") == "applied"}
    request_ids = [r.get("request_id") for r in events if r.get("event") == "requested"]
    items: List[Dict[str, Any]] = []
    for request_id in request_ids[-max(1, int(limit)):]:
        try:
            request = load_request(request_id=request_id, ledger=ledger)
        except PromptOverrideRejected:
            items.append({"request_id": request_id, "status": "invalid", "readable": False})
            continue
        payload = request["payload"]
        status = STATUS_PENDING
        if request_id in applied_ids:
            status = STATUS_APPLIED
        elif human_approval_for(ledger, request) is not None:
            status = STATUS_APPROVED
        report = ledger.read_json(_report_path(request_id))
        eval_status = report.get("status") if isinstance(report, Mapping) else None
        items.append({
            "request_id": request_id,
            "status": status,
            "func_type": payload["func_type"],
            "mode": payload["mode"],
            "version": payload["version"],
            "percent": payload["percent"],
            "enabled": payload["enabled"],
            "content_hash": request["content_hash"],
            "requested_by": request.get("requested_by"),
            "created_at": request.get("created_at"),
            "eval_status": eval_status,
            "eval_reasons": (report.get("reasons") or []) if isinstance(report, Mapping) else [],
            "readable": True,
        })
    return items
