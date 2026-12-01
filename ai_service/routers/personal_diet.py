# -*- coding: utf-8 -*-
"""个人饮食多 Agent 入口（用户侧，真实 run）。

与文章工作流的区别只有两处，鉴权与错误契约完全一致：
- 入口作用域是 ``user``（饮食任务是用户自己的记录，不是管理动作）；
- 多一个"用户已在确认卡保存，回传 meal_id 续跑营养"的动作。

所有端点都要内部令牌 + actor 断言；``actor_id`` 只来自断言，请求体里出现
一律 400。actor/subject 必须与创建 run 时一致，切账号读不到上一账号任务。
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request

from agent.team.personal_coordinator import (
    PersonalDietCoordinator, PersonalDietError,
)
from agent.team.workflow_catalog import WorkflowGateError
from agent.team.workflow_run_store import RunStoreError
from routers.team_tasks import (
    _actor_from_assertion, _assertion_error, _require_internal_token,
)
from utils.actor_assertion import ActorAssertionError
from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

logger = get_logger("personal_diet_api")

router = APIRouter()

_coordinator: Optional[PersonalDietCoordinator] = None


def get_personal_diet_coordinator() -> PersonalDietCoordinator:
    """懒加载单例：供 FastAPI Depends 与测试 dependency_overrides 使用。"""

    global _coordinator
    if _coordinator is None:
        _coordinator = PersonalDietCoordinator()
    return _coordinator


def _invalid(message: str, code: str = "DIET_REQUEST_INVALID"):
    return error_response(message, 400, code)


async def _run_sync(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(func, *args, **kwargs))


def _rejected(exc: Exception):
    if isinstance(exc, PersonalDietError):
        return error_response(exc.message, exc.status_code, exc.code)
    if isinstance(exc, WorkflowGateError):
        return error_response(exc.message, 403, exc.code)
    if isinstance(exc, RunStoreError):
        logger.exception("饮食任务持久化失败")
        return error_response("任务持久化失败", 500, exc.code)
    logger.exception("饮食任务执行失败")
    return error_response("饮食任务执行失败", 500, "DIET_RUN_FAILED")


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

@router.post("/api/v1/team/personal/diet/runs")
async def start_diet_run(request: Request,
                         coordinator=Depends(get_personal_diet_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    body, error = await _body(request)
    if error is not None:
        return error
    message = str(body.get("message") or "").strip()
    if not message:
        return _invalid("message 不能为空", "MESSAGE_REQUIRED")
    try:
        view = await _run_sync(
            coordinator.submit,
            message=message,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            client_token=str(body.get("client_token") or "").strip() or None,
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.get("/api/v1/team/personal/diet/runs/latest")
async def latest_diet_run(request: Request,
                          coordinator=Depends(get_personal_diet_coordinator)):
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


@router.get("/api/v1/team/personal/diet/runs/by-meal/{meal_id}")
async def diet_run_by_meal(meal_id: str, request: Request,
                           coordinator=Depends(get_personal_diet_coordinator)):
    """从已保存餐次定位任务；不存在与越权同为 404，不泄露归属。"""

    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    if not str(meal_id or "").strip().isdigit() or int(meal_id) <= 0:
        return _invalid("meal_id 必须是正整数", "MEAL_REQUIRED")
    try:
        view = await _run_sync(
            coordinator.run_for_meal, meal_id=int(meal_id),
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.get("/api/v1/team/personal/diet/runs/{run_id}")
async def get_diet_run(run_id: str, request: Request,
                       coordinator=Depends(get_personal_diet_coordinator)):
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


@router.get("/api/v1/team/personal/diet/runs/{run_id}/steps/{step_id}/context")
async def get_diet_step_context(run_id: str, step_id: str, request: Request,
                                coordinator=Depends(get_personal_diet_coordinator)):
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


# ---------------- 确认保存后续跑 / 重试 / 取消 / 恢复 ----------------

@router.post("/api/v1/team/personal/diet/runs/{run_id}/meal")
async def attach_saved_meal(run_id: str, request: Request,
                            coordinator=Depends(get_personal_diet_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    body, error = await _body(request)
    if error is not None:
        return error
    meal_id = body.get("meal_id")
    if isinstance(meal_id, bool) or not isinstance(meal_id, int) or meal_id <= 0:
        return _invalid("meal_id 必须是正整数", "MEAL_REQUIRED")
    items = body.get("items")
    if items is not None and not isinstance(items, list):
        return _invalid("items 必须是数组", "ITEMS_INVALID")
    conversation_id = str(body.get("conversation_id") or "").strip()
    turn_seq = body.get("turn_seq")
    if turn_seq is not None and (isinstance(turn_seq, bool)
                                 or not isinstance(turn_seq, int)
                                 or turn_seq < 0):
        return _invalid("turn_seq 必须是非负整数", "TURN_SEQ_INVALID")
    try:
        view = await _run_sync(
            coordinator.confirm_meal, run_id=run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
            meal_id=int(meal_id),
            items=items,
            conversation_id=conversation_id,
            turn_seq=turn_seq,
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.post("/api/v1/team/personal/diet/runs/{run_id}/retry-nutrition")
async def retry_nutrition(run_id: str, request: Request,
                          coordinator=Depends(get_personal_diet_coordinator)):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(
            coordinator.retry_nutrition, run_id=run_id,
            actor_id=int(assertion["actor_id"]),
            subject_id=int(assertion["subject_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        return _rejected(exc)
    return success_response(data=view)


@router.post("/api/v1/team/personal/diet/runs/{run_id}/cancel")
async def cancel_diet_run(run_id: str, request: Request,
                          coordinator=Depends(get_personal_diet_coordinator)):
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


@router.post("/api/v1/team/personal/diet/runs/{run_id}/recover")
async def recover_diet_run(run_id: str, request: Request,
                           coordinator=Depends(get_personal_diet_coordinator)):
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
