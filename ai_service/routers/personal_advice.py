# -*- coding: utf-8 -*-
"""第二阶段：个人饮食建议入口（用户侧，真实 run，只读建议）。

与记录链的分工：本路由只负责"提出建议、查看候选、采纳（只落记忆候选）、
取消/恢复"；没有保存餐次或写入记忆事实的端点。鉴权与错误契约沿用记录链：
内部令牌 + actor 断言，``actor_id`` 只来自断言，请求体出现一律 400；
actor/subject 必须与创建时一致。
"""

from __future__ import annotations

import asyncio
import functools
from typing import Optional

from fastapi import APIRouter, Depends, Request

from agent.team.personal_advice_coordinator import (
    PersonalAdviceCoordinator, PersonalAdviceError,
)
from agent.team.workflow_catalog import WorkflowGateError
from agent.team.workflow_run_store import RunStoreError
from routers.team_tasks import (
    _actor_from_assertion, _assertion_error, _require_internal_token,
)
from utils.actor_assertion import ActorAssertionError
from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

logger = get_logger("personal_advice_api")

router = APIRouter()

_coordinator: Optional[PersonalAdviceCoordinator] = None


def get_personal_advice_coordinator() -> PersonalAdviceCoordinator:
    """懒加载单例：供 FastAPI Depends 与测试 dependency_overrides 使用。"""

    global _coordinator
    if _coordinator is None:
        _coordinator = PersonalAdviceCoordinator()
    return _coordinator


def _invalid(message: str, code: str = "ADVICE_REQUEST_INVALID"):
    return error_response(message, 400, code)


async def _run_sync(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(func, *args, **kwargs))


def _rejected(exc: Exception):
    if isinstance(exc, PersonalAdviceError):
        return error_response(exc.message, exc.status_code, exc.code)
    if isinstance(exc, WorkflowGateError):
        return error_response(exc.message, 403, exc.code)
    if isinstance(exc, RunStoreError):
        logger.exception("饮食建议任务持久化失败")
        return error_response("任务持久化失败", 500, exc.code)
    logger.exception("饮食建议任务执行失败")
    return error_response("饮食建议任务执行失败", 500, "ADVICE_RUN_FAILED")


async def _body(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return None, _invalid("请求体必须是合法 JSON")
    if not isinstance(body, dict):
        return None, _invalid("请求体必须是 JSON 对象")
    if "actor_id" in body or "actorId" in body:
        return None, error_response(
            "actor 由认证上下文提供，请求体不得包含 actor_id / actorId",
            400, "ACTOR_IN_REQUEST_BODY")
    return body, None


def _auth(request: Request):
    denied = _require_internal_token(request)
    if denied is not None:
        return None, denied
    try:
        return _actor_from_assertion(request), None
    except ActorAssertionError as exc:
        return None, _assertion_error(exc)


# ---------------- 发起 / 读取 ----------------

@router.post("/api/v1/team/personal/advice/runs")
async def start_advice_run(request: Request,
                           coordinator=Depends(get_personal_advice_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    body, error = await _body(request)
    if error is not None:
        return error
    message = str(body.get("message") or "").strip()
    if not message:
        return _invalid("message 不能为空", "MESSAGE_REQUIRED")
    goal = body.get("goal")
    if goal is not None and not isinstance(goal, str):
        return _invalid("goal 必须是字符串", "GOAL_INVALID")
    try:
        view = await _run_sync(
            coordinator.submit,
            message=message,
            goal=str(goal or "").strip(),
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            client_token=str(body.get("client_token") or "").strip() or None,
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.get("/api/v1/team/personal/advice/runs/latest")
async def latest_advice_run(request: Request,
                            coordinator=Depends(get_personal_advice_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(
            coordinator.latest,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.get("/api/v1/team/personal/advice/runs/{run_id}")
async def get_advice_run(run_id: str, request: Request,
                         coordinator=Depends(get_personal_advice_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(
            coordinator.get, run_id=run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.get("/api/v1/team/personal/advice/runs/{run_id}/steps/{step_id}/context")
async def get_advice_step_context(run_id: str, step_id: str, request: Request,
                                  coordinator=Depends(get_personal_advice_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(
            coordinator.step_context, run_id=run_id, step_id=step_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


# ---------------- 采纳（只落记忆候选）/ 取消 / 恢复 ----------------

@router.post("/api/v1/team/personal/advice/runs/{run_id}/adopt")
async def adopt_advice_run(run_id: str, request: Request,
                           coordinator=Depends(get_personal_advice_coordinator)):
    """用户采纳建议后的明确陈述只落记忆候选，不写记忆事实。"""
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    body, error = await _body(request)
    if error is not None:
        return error
    text = str(body.get("text") or "").strip()
    if not text:
        return _invalid("text 不能为空", "ADOPT_TEXT_REQUIRED")
    conversation_id = str(body.get("conversation_id") or "").strip()
    turn_seq = body.get("turn_seq")
    if turn_seq is not None and (isinstance(turn_seq, bool)
                                 or not isinstance(turn_seq, int)
                                 or turn_seq < 0):
        return _invalid("turn_seq 必须是非负整数", "TURN_SEQ_INVALID")
    try:
        view = await _run_sync(
            coordinator.adopt, run_id=run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            text=text, conversation_id=conversation_id, turn_seq=turn_seq,
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.post("/api/v1/team/personal/advice/runs/{run_id}/cancel")
async def cancel_advice_run(run_id: str, request: Request,
                            coordinator=Depends(get_personal_advice_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(
            coordinator.cancel, run_id=run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.post("/api/v1/team/personal/advice/runs/{run_id}/recover")
async def recover_advice_run(run_id: str, request: Request,
                             coordinator=Depends(get_personal_advice_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(
            coordinator.recover, run_id=run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)
