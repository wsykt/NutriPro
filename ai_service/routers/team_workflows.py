# -*- coding: utf-8 -*-
"""知衡工作流入口：管理侧提交/复核/恢复，用户侧只读。

能力范围分开
------------
- 用户入口：``GET catalog`` / ``GET runs/{id}``。没有提交、没有复核、没有恢复。
- 管理入口：``POST admin/runs``、``GET admin/runs/{id}``、
  ``POST admin/runs/{id}/review``、``POST admin/runs/{id}/recover``。

两类入口都要求内部令牌 + actor 断言；actor/subject 只来自断言，请求体里的
``actor_id`` 一律拒绝。管理身份另由 ``NUTRIPRO_WORKFLOW_ADMIN_ACTORS`` 控制，
未配置时管理入口整体关闭（``ADMIN_ENTRY_DISABLED``）。

读取他人 run 与"不存在"逐字节同构：都返回 404 ``RUN_NOT_FOUND``，且不回填
run_id/任何内容。
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request

from agent.team.contracts import BudgetExhausted
from agent.team.coordinator import (
    ArticleCoordinator,
    CoordinatorError,
    build_article_coordinator,
)
from agent.team.workflow_catalog import SCOPE_ADMIN, SCOPE_USER
from agent.team.workflow_plan import PlanError
from agent.team.workflow_run_store import RunStoreError
from routers.team_tasks import (
    _actor_from_assertion,
    _assertion_error,
    _require_internal_token,
)
from utils.actor_assertion import ActorAssertionError
from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

logger = get_logger("team_workflow_api")

router = APIRouter()

_PLAN_GATE_CODES = {
    "WORKFLOW_DISABLED", "WORKFLOW_NOT_ALLOWED", "WORKFLOW_ENTRY_FORBIDDEN",
}
_PLAN_FORBIDDEN_CODES = {
    "ROLE_NOT_ENABLED", "TEAM_DISABLED",
}

_coordinator: Optional[ArticleCoordinator] = None


def get_article_coordinator() -> ArticleCoordinator:
    """懒加载单例：供 FastAPI Depends 与测试 dependency_overrides 使用。"""

    global _coordinator
    if _coordinator is None:
        _coordinator = build_article_coordinator()
    return _coordinator


# ---------------- 公共 ----------------

def _invalid(message: str, detail: str = "WORKFLOW_REQUEST_INVALID"):
    return error_response(message, 400, detail)


def _plan_error(exc: PlanError):
    if exc.code in _PLAN_GATE_CODES or exc.code in _PLAN_FORBIDDEN_CODES:
        return error_response(exc.message, 403, exc.code)
    return error_response(exc.message, 400, exc.code)


def _coordinator_error(exc: CoordinatorError):
    return error_response(exc.message, exc.http_status, exc.code)


def _subject_from_body(body: Dict[str, Any], assertion_subject: int,
                       assertion_mismatch: str, mismatch_code: str):
    """subject 只能等于断言里的 subject；返回 ``(subject_id, error)``。"""

    raw = body.get("subject_id")
    if raw is None:
        return assertion_subject, None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None, _invalid("subject_id 必须是正整数")
    if raw != assertion_subject:
        return None, error_response(assertion_mismatch, 401, mismatch_code)
    return raw, None


async def _run_sync(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(func, *args, **kwargs))


# ---------------- 用户入口（只读） ----------------

@router.get("/api/v1/team/workflows/catalog")
async def get_workflow_catalog(request: Request,
                               coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)
    return success_response(data=coordinator.catalog.describe())


@router.get("/api/v1/team/workflows/runs/{run_id}")
async def get_workflow_run(run_id: str, request: Request,
                           coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)

    try:
        view = await _run_sync(
            coordinator.status, run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            scope=SCOPE_USER,
        )
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("工作流查询失败 run=%s", run_id)
        return error_response("工作流查询失败", 500, "WORKFLOW_QUERY_FAILED")
    return success_response(data=view)


@router.get("/api/v1/team/workflows/runs/{run_id}/steps/{step_id}/context")
async def get_workflow_step_context(run_id: str, step_id: str, request: Request,
                                    coordinator=Depends(get_article_coordinator)):
    """单个步骤的真实上下文（只读）。

    与 ``runs/{run_id}`` 同一套内部鉴权；越权、run 不存在、step 不存在
    都走同一个 404 RUN_NOT_FOUND，不新增可枚举的差异。
    """

    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)

    try:
        view = await _run_sync(
            coordinator.step_context, run_id, step_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            scope=SCOPE_USER,
        )
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("工作流步骤上下文查询失败 run=%s step=%s", run_id, step_id)
        return error_response("工作流步骤上下文查询失败", 500, "WORKFLOW_QUERY_FAILED")
    return success_response(data=view)


# ---------------- 管理入口 ----------------
@router.post("/api/v1/team/workflows/admin/runs")
async def submit_workflow_run(request: Request,
                              coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _invalid("请求体必须是合法 JSON")
    if not isinstance(body, dict):
        return _invalid("请求体必须是 JSON 对象")
    if "actor_id" in body or "actorId" in body:
        return error_response(
            "actor 由认证上下文提供，请求体不得包含 actor_id / actorId",
            400, "ACTOR_IN_REQUEST_BODY")
    if "visible_refs" in body or "evidence_visibility" in body:
        # 证据可见集只能由服务端决定，不接受调用方自报。
        return error_response("证据可见集由服务端决定，请求体不得指定", 400,
                              "VISIBILITY_IN_REQUEST_BODY")

    plan = body.get("plan")
    if not isinstance(plan, dict):
        return _invalid("plan 必须是 JSON 对象", "PLAN_SCHEMA_INVALID")

    subject_id, subject_error = _subject_from_body(
        body, int(assertion["subject_id"]), "actor 断言与请求主体不一致",
        "ACTOR_ASSERTION_MISMATCH")
    if subject_error is not None:
        return subject_error

    client_token = body.get("client_token")
    if client_token is not None:
        if not isinstance(client_token, str) or not 1 <= len(client_token.strip()) <= 128:
            return _invalid("client_token 长度必须在 1..128 之间")
        client_token = client_token.strip()

    try:
        view = await _run_sync(
            coordinator.submit, plan,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(subject_id),
            entry=SCOPE_ADMIN,
            client_token=client_token,
        )
    except PlanError as exc:
        return _plan_error(exc)
    except BudgetExhausted as exc:
        return error_response(str(exc), 429, exc.code)
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except RunStoreError as exc:  # 兜底：协调器应已包装
        return error_response("工作流状态保存失败", 503, exc.code)
    except Exception:  # noqa: BLE001
        logger.exception("工作流提交失败")
        return error_response("工作流执行失败", 500, "WORKFLOW_RUN_FAILED")
    return success_response(data=view)


@router.get("/api/v1/team/workflows/admin/runs/{run_id}")
async def get_workflow_run_admin(run_id: str, request: Request,
                                 coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)
    try:
        view = await _run_sync(
            coordinator.status, run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            scope=SCOPE_ADMIN,
        )
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("工作流管理查询失败 run=%s", run_id)
        return error_response("工作流查询失败", 500, "WORKFLOW_QUERY_FAILED")
    return success_response(data=view)


@router.post("/api/v1/team/workflows/admin/runs/{run_id}/review")
async def review_workflow_run(run_id: str, request: Request,
                              coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _invalid("请求体必须是合法 JSON")
    if not isinstance(body, dict):
        return _invalid("请求体必须是 JSON 对象")
    if "actor_id" in body or "actorId" in body:
        return error_response(
            "actor 由认证上下文提供，请求体不得包含 actor_id / actorId",
            400, "ACTOR_IN_REQUEST_BODY")
    if any(key in body for key in ("professional_reviewer", "professionalReviewer",
                                   "signature", "clinical_signature")):
        return error_response(
            "本轮不接收专业审核人签字字段；没有真实具名专业审核人时保持待专业审核",
            400, "PROFESSIONAL_REVIEW_NOT_SUPPORTED")
    decision = body.get("decision")
    note = body.get("note") if "note" in body else body.get("reason", "")
    note = note or ""
    if not isinstance(decision, str) or not isinstance(note, str):
        return _invalid("decision / note 必须是字符串", "RUN_REVIEW_INVALID")

    try:
        view = await _run_sync(
            coordinator.confirm, run_id,
            actor_id=int(assertion["actor_id"]),
            decision=decision, note=note,
            subject_id=int(assertion["subject_id"]),
        )
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("工作流复核失败 run=%s", run_id)
        return error_response("工作流复核失败", 500, "WORKFLOW_REVIEW_FAILED")
    return success_response(data=view)


@router.get("/api/v1/team/workflows/admin/runs/{run_id}/review-packet")
async def get_claim_review_packet(run_id: str, request: Request,
                                  coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)
    try:
        view = await _run_sync(
            coordinator.claim_review_packet, run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("逐论断审核视图失败 run=%s", run_id)
        return error_response("逐论断审核视图失败", 500, "CLAIM_PACKET_FAILED")
    return success_response(data=view)


@router.post("/api/v1/team/workflows/admin/runs/{run_id}/claims/{claim_id}/review")
async def review_workflow_claim(run_id: str, claim_id: str, request: Request,
                                coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _invalid("请求体必须是合法 JSON")
    if not isinstance(body, dict):
        return _invalid("请求体必须是 JSON 对象")
    if "actor_id" in body or "actorId" in body:
        return error_response(
            "actor 由认证上下文提供，请求体不得包含 actor_id / actorId",
            400, "ACTOR_IN_REQUEST_BODY")
    if any(key in body for key in ("professional_reviewer", "professionalReviewer",
                                   "signature", "clinical_signature")):
        return error_response(
            "逐论断采用/驳回不是专业审核签字",
            400, "PROFESSIONAL_REVIEW_NOT_SUPPORTED")
    decision = body.get("decision")
    reason = body.get("reason", "")
    if not isinstance(decision, str) or not isinstance(reason, str):
        return _invalid("decision / reason 必须是字符串", "CLAIM_REVIEW_INVALID")
    try:
        view = await _run_sync(
            coordinator.record_claim_review, run_id, claim_id,
            actor_id=int(assertion["actor_id"]),
            decision=decision, reason=reason,
            subject_id=int(assertion["subject_id"]),
        )
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("逐论断审核失败 run=%s claim=%s", run_id, claim_id)
        return error_response("逐论断审核失败", 500, "CLAIM_REVIEW_FAILED")
    return success_response(data=view)


@router.post("/api/v1/team/workflows/admin/runs/{run_id}/recover")
async def recover_workflow_run(run_id: str, request: Request,
                               coordinator=Depends(get_article_coordinator)):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied
    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)
    try:
        view = await _run_sync(
            coordinator.recover, run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except PlanError as exc:
        return _plan_error(exc)
    except CoordinatorError as exc:
        return _coordinator_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("工作流恢复失败 run=%s", run_id)
        return error_response("工作流恢复失败", 500, "WORKFLOW_RECOVER_FAILED")
    return success_response(data=view)
