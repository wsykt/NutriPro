# -*- coding: utf-8 -*-
"""受认证的团队任务提交/查询入口（内部接口，仅 Java 调用）。

信任边界
--------
1. ``X-Internal-Token`` **无条件**校验：不依赖 ``settings.require_internal_token``
   （后者在开发环境默认关闭），配置为空直接 503，绝不"空转放行"；
2. ``X-Actor-Assertion`` 是 Java 用 JWT principal 生成的短时签名断言，
   actor 只从断言里取 —— 请求体里的 ``actor_id`` / ``actorId`` 一律拒绝；
3. ``subject_id`` 可指定（代管场景），但必须与断言里的 subject 一致，
   真正的权限判定仍在 ``TeamDispatcher`` 内的 ``AccessGate`` 完成；
4. ``account_group`` 由服务端按 actor 派生，避免跨家庭刷预算；
5. 状态查询不区分"不存在"与"无权访问"，404 且不回填任何任务内容。
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import json
import threading
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from agent.team.contracts import (
    ERR_AUTH_CHECK_UNAVAILABLE,
    ERR_SUBJECT_NOT_RELATED,
    ERR_UNAUTHORIZED,
    AccessAction,
    AccessDenialReason,
    AccessDenied,
    BudgetExhausted,
    TaskRequest,
)
from agent.team.dispatch import TaskNotFound
from agent.team.idempotency import IdempotencyBusy, IdempotencyConflict
from config.settings import settings
from services.generation_tasks import TASK_TYPE_TEAM_CHAIN
from utils.actor_assertion import (
    ACTOR_ASSERTION_EXPIRED,
    ACTOR_ASSERTION_INVALID,
    ACTOR_ASSERTION_MISMATCH,
    ACTOR_ASSERTION_MISSING,
    ActorAssertionError,
    verify_actor_assertion,
)
from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

logger = get_logger("team_task_api")

router = APIRouter()

# 状态查询只回这些字段：不返回 budget / trace_id / result / owner_*，
# 结果内容需要另走受控端点（本轮不做）。
_TASK_FIELDS = (
    "task_id", "status", "sub_status", "stage", "attempt", "action",
    "retryable", "replayed", "recovered", "error_code", "error_message",
    "created_at", "started_at", "finished_at", "queue_ms", "exec_ms",
)

_ASSERTION_MESSAGES = {
    ACTOR_ASSERTION_MISSING: "缺少 actor 断言",
    ACTOR_ASSERTION_INVALID: "actor 断言无效",
    ACTOR_ASSERTION_EXPIRED: "actor 断言已过期",
    ACTOR_ASSERTION_MISMATCH: "actor 断言与请求主体不一致",
}

# ---------------- 分派器单例 ----------------

_dispatcher_lock = threading.Lock()
_dispatcher: Any = None


def get_team_dispatcher():
    """懒加载单例：供 FastAPI Depends 与测试 dependency_overrides 使用。"""
    global _dispatcher
    if _dispatcher is None:
        with _dispatcher_lock:
            if _dispatcher is None:
                from agent.team.dispatch import build_dispatcher
                _dispatcher = build_dispatcher()
    return _dispatcher


# ---------------- 鉴权 ----------------

def _require_internal_token(request: Request) -> Optional[JSONResponse]:
    """校验内部令牌。**无条件**校验，不受开发模式开关影响。"""
    expected = str(getattr(settings, "INTERNAL_API_TOKEN", "") or "")
    if not expected.strip():
        return error_response("内部调用鉴权未配置", 503,
                              "INTERNAL_AUTH_NOT_CONFIGURED")
    provided = request.headers.get("X-Internal-Token", "")
    if not provided or not hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")):
        return error_response("内部调用令牌缺失或无效", 401, "INTERNAL_TOKEN_INVALID")
    return None


def _actor_from_assertion(request: Request) -> Dict[str, Any]:
    """校验 ``X-Actor-Assertion``，返回 payload；失败抛 ``ActorAssertionError``。"""
    raw = request.headers.get("X-Actor-Assertion", "")
    return verify_actor_assertion(raw, str(getattr(settings, "INTERNAL_API_TOKEN", "") or ""))


def _assertion_error(exc: ActorAssertionError) -> JSONResponse:
    code = exc.code if exc.code in _ASSERTION_MESSAGES else ACTOR_ASSERTION_INVALID
    return error_response(_ASSERTION_MESSAGES[code], 401, code)


# ---------------- 入参解析 ----------------

def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _canonical_json(data: Dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _auto_client_token(subject_id: int, task_type: str,
                       payload: Dict[str, Any]) -> str:
    """无 client_token 时按内容指纹派生。

    让"同内容重复提交"复用同一任务（含代管场景），又不会跨内容误复用。
    """
    canonical = _canonical_json({
        "subject_id": subject_id,
        "task_type": task_type,
        "payload": payload,
    })
    return "auto:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _invalid(message: str) -> JSONResponse:
    return error_response(message, 400, "TEAM_TASK_INVALID")


# ---------------- 提交 ----------------

@router.post("/api/v1/team/tasks")
async def submit_team_task(
    request: Request,
    dispatcher=Depends(get_team_dispatcher),
):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied

    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 解析失败按入参非法处理
        return _invalid("请求体必须是合法 JSON")
    if not isinstance(body, dict):
        return _invalid("请求体必须是 JSON 对象")

    if "actor_id" in body or "actorId" in body:
        return error_response(
            "actor 由认证上下文提供，请求体不得包含 actor_id / actorId",
            400, "ACTOR_IN_REQUEST_BODY")

    actor_id = int(assertion["actor_id"])
    assertion_subject = int(assertion["subject_id"])

    raw_subject = body.get("subject_id")
    if raw_subject is None:
        subject_id = assertion_subject
    else:
        subject_id = _positive_int(raw_subject)
        if subject_id is None:
            return _invalid("subject_id 必须是正整数")
        if subject_id != assertion_subject:
            return error_response(
                _ASSERTION_MESSAGES[ACTOR_ASSERTION_MISMATCH], 401,
                ACTOR_ASSERTION_MISMATCH)

    task_type = body.get("task_type")
    if task_type is None or task_type == "":
        task_type = TASK_TYPE_TEAM_CHAIN
    if not isinstance(task_type, str) or task_type != TASK_TYPE_TEAM_CHAIN:
        return _invalid("task_type 只支持 team_chain_v1")

    payload = body.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return _invalid("payload 必须是 JSON 对象")

    # trace_id 是请求元数据，不是任务内容：先剥离再算内容指纹，
    # 否则同一内容每次带不同 trace_id 都会被当成新任务、重复扣预算。
    trace_from_payload = payload.pop("trace_id", None)

    client_token = body.get("client_token")
    if client_token is None:
        client_token = _auto_client_token(subject_id, task_type, payload)
    else:
        if not isinstance(client_token, str):
            return _invalid("client_token 必须是字符串")
        client_token = client_token.strip()
        if not 1 <= len(client_token) <= 128:
            return _invalid("client_token 长度必须在 1..128 之间")

    # account_group 由服务端派生：不信任 body，避免跨家庭刷预算。
    account_group = f"family-{actor_id}"

    trace_id = str(trace_from_payload).strip() if trace_from_payload else ""
    if not trace_id:
        trace_id = (request.headers.get("X-Trace-Id")
                    or request.headers.get("X-Trace-ID") or "")

    task_request = TaskRequest(
        actor_id=actor_id,
        subject_id=subject_id,
        action=AccessAction.WRITE,
        task_type=TASK_TYPE_TEAM_CHAIN,
        payload=payload,
        limits=None,
        account_group=account_group,
        trace_id=trace_id,
        client_token=client_token,
    )

    loop = asyncio.get_running_loop()
    try:
        outcome = await loop.run_in_executor(
            None, functools.partial(dispatcher.submit, task_request))
    except AccessDenied as exc:
        if exc.reason == AccessDenialReason.UNAUTHENTICATED:
            return error_response(str(exc), 401, exc.code or ERR_UNAUTHORIZED)
        if exc.reason == AccessDenialReason.LOOKUP_UNAVAILABLE:
            return error_response(str(exc), 503,
                                  exc.code or ERR_AUTH_CHECK_UNAVAILABLE)
        return error_response(str(exc), 403, exc.code or ERR_SUBJECT_NOT_RELATED)
    except BudgetExhausted as exc:
        return error_response(str(exc), 429, exc.code)
    except (IdempotencyConflict, IdempotencyBusy) as exc:
        return error_response(str(exc), 409, exc.code)
    except TaskNotFound:
        return error_response("任务不存在或无权访问", 404, "TASK_NOT_FOUND")
    except Exception:  # noqa: BLE001 - 未知失败要留堆栈，但不把细节回给调用方
        logger.exception("团队任务执行失败 actor=%s subject=%s",
                         actor_id, subject_id)
        return error_response("团队任务执行失败", 500, "TEAM_TASK_FAILED")

    data = outcome.to_dict()
    # 结果内容不在提交响应里返回（避免一次调用带出全部产物）。
    data.pop("result", None)
    return success_response(data=data)


# ---------------- 查询 ----------------

def _project_task(task: Dict[str, Any]) -> Dict[str, Any]:
    """按白名单投影任务视图，防御性剥离台账内部字段。"""
    return {key: task[key] for key in _TASK_FIELDS if key in task}


@router.get("/api/v1/team/tasks/{task_id}")
async def get_team_task(
    task_id: str,
    request: Request,
    dispatcher=Depends(get_team_dispatcher),
):
    denied = _require_internal_token(request)
    if denied is not None:
        return denied

    try:
        assertion = _actor_from_assertion(request)
    except ActorAssertionError as exc:
        return _assertion_error(exc)

    actor_id = int(assertion["actor_id"])
    loop = asyncio.get_running_loop()
    try:
        view = await loop.run_in_executor(
            None, functools.partial(dispatcher.status, task_id, actor_id))
    except Exception:  # noqa: BLE001
        logger.exception("团队任务查询失败 task=%s actor=%s", task_id, actor_id)
        return error_response("团队任务查询失败", 500, "TEAM_TASK_FAILED")

    if not isinstance(view, dict) or not view.get("found"):
        return error_response("任务不存在或无权访问", 404, "TASK_NOT_FOUND")

    return success_response(data=_project_task(view.get("task") or {}))
