# -*- coding: utf-8 -*-
"""长任务（文章母稿生成）的状态查询、取消与带 task_id 的执行入口。

对外契约（Java / 前端据此给不同动作）：

    POST /api/v1/articles/mother-draft/tasks
        body: {task_id?, topic, target_crowd|group, persona, keywords[], food_ids[]}
        header: X-Article-Id 可选（有则把任务绑定到该文章，供后续作用域查询）
        200 成功；409 TASK_ALREADY_RUNNING（同任务并发提交）
        409 TASK_INPUT_CONFLICT（同 task_id 换了输入 / 不属于同一文章）
        503 AI_QUEUE_TIMEOUT（排队超时）
        504 EXECUTION_TIMEOUT（执行超时）
        502 MODEL_FAILED / PIPELINE_ERROR（模型或流水线失败）
        409 CANCELLED（执行中被取消，结果已丢弃）

    GET  /api/v1/articles/mother-draft/tasks/{task_id}?include_result=true
        header: X-Article-Id 必填（任务归属的文章）
        200 任务视图（status/stage/action/retryable/error_code…），
            任务不存在或不属于该文章 404 TASK_NOT_FOUND（两者响应完全一致）。
            服务重启后仍可查，遗留任务已判终态。

    POST /api/v1/articles/mother-draft/tasks/{task_id}/cancel
        header: X-Article-Id 必填
        200 取消后的任务视图；已终态时原样返回（幂等，不报错）。

    归属说明
    --------
    task_id 由 Java 的 generationId 充当，而 generationId 可由调用方在管理员接口里
    指定。只靠全局 X-Internal-Token 无法回答"这条任务是不是这篇文章的"，所以
    查询/取消/列表都要求调用方带上 X-Article-Id，与任务行上的归属比对；
    不一致时按"不存在"响应，避免用 id 探测或枚举他人任务。
"""
from __future__ import annotations

import asyncio
import functools

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from services.generation_tasks import (
    ERR_ALREADY_RUNNING,
    ERR_CANCELLED,
    ERR_EXECUTION_TIMEOUT,
    ERR_INPUT_CONFLICT,
    ERR_MODEL_FAILED,
    ERR_NOT_FOUND,
    ERR_PIPELINE_ERROR,
    ERR_QUEUE_TIMEOUT,
    ERR_RESULT_MISSING,
    TaskAlreadyRunning,
    TaskCancelled,
    TaskExecutionTimeout,
    TaskInputConflict,
    TaskResultMissing,
    GenerationFailed,
    get_generation_task_service,
)
from services.async_task_service import TaskQueueFullError, TaskQueueTimeoutError
from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

logger = get_logger("generation_task_api")

router = APIRouter()

# 文章归属头：由 backend-health 注入。任务行上的 article_id 与它必须一致，
# 否则读/取消按"不存在"处理（见上方归属说明）。
ARTICLE_HEADER = "X-Article-Id"


def _article_scope(request: Request):
    """读取文章作用域；缺失或非法返回 None（由调用方决定是 400 还是忽略）。"""
    raw = (request.headers.get(ARTICLE_HEADER) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _scope_required() -> JSONResponse:
    return _error(400, "ARTICLE_SCOPE_REQUIRED",
                  "缺少合法的 X-Article-Id（任务所属文章）")


def _not_found() -> JSONResponse:
    """不存在与"不在本文章作用域"共用同一响应，且不回填 task_id。

    两者逐字节相同，调用方无法用响应差异探测任务是否存在。
    """
    return JSONResponse(status_code=404, content={
        "success": False,
        "code": 404,
        "message": "任务不存在或无权访问",
        "detail": ERR_NOT_FOUND,
    })


def _error(status_code: int, code: str, message: str, task_id: str = "",
           extra: dict | None = None) -> JSONResponse:
    content = {
        "success": False,
        "code": status_code,
        "message": message,
        "detail": code,
        "task_id": task_id,
    }
    if extra:
        content.update(extra)
    return JSONResponse(status_code=status_code, content=content)


def _run_args(data: dict) -> dict:
    return {
        "topic": (data.get("topic") or "").strip(),
        "group": (data.get("target_crowd") or data.get("group") or "普通人").strip(),
        "persona": (data.get("persona") or data.get("target_crowd") or "普通人").strip(),
        "keywords": data.get("keywords") or [],
        "food_ids": data.get("food_ids") or [],
    }


async def _run_mother_draft_task(task_id: str, args: dict,
                                 trace_id: str | None = None,
                                 article_id: int | None = None) -> dict:
    service = get_generation_task_service()
    loop = asyncio.get_running_loop()
    # 监督循环是阻塞的（等子进程），放到默认线程池，不占 LLM 并发槽位：
    # 并发上限由 generation_tasks 内部按 AI_TASK_QUEUE_TIMEOUT 单独准入。
    return await loop.run_in_executor(
        None,
        functools.partial(service.run_mother_draft, task_id,
                          trace_id=trace_id, article_id=article_id, **args),
    )


def _trace_task(service, task_id: str) -> None:
    """把任务视图写进本次请求 trace（task_id ↔ trace_id 双向可查）。

    失败也写：status/error_code 是"失败为什么"的直接答案，
    比只看一行日志可靠。
    """
    try:
        view = service.status(task_id) or {}
        from observability import add_trace_fields
        add_trace_fields(
            task_id=view.get("task_id"),
            task_status=view.get("status"),
            task_error_code=view.get("error_code"),
            queue_ms=view.get("queue_ms"),
            exec_ms=view.get("exec_ms"),
        )
    except Exception:  # pragma: no cover - 观测不得影响业务
        pass


def _trace_task_tokens(payload: dict) -> None:
    """把子进程回传的 tracker（实测 token）记到本次请求 trace。

    子进程是独立进程，不共享 trace context；不在这里补记，
    "这次生成花了多少"在 trace 里就永远是空的（只有日汇总）。
    失败任务可能没有 result.json —— 那部分 token 目前无法归因（已知缺口）。
    """
    tracker = (payload or {}).get("tracker") if isinstance(payload, dict) else None
    if not isinstance(tracker, dict):
        return
    try:
        from observability.trace import note_llm_usage
        local = int(tracker.get("local_total") or 0)
        cloud = int(tracker.get("cloud_total") or 0)
        if local:
            note_llm_usage(source="local", total=local, measured=True)
        if cloud:
            note_llm_usage(source="cloud", total=cloud, measured=True)
    except Exception:  # pragma: no cover - 观测不得影响业务
        pass


@router.post("/api/v1/articles/mother-draft/tasks")
async def submit_mother_draft_task(data: dict, request: Request):
    task_id = str(data.get("task_id") or data.get("generation_id") or "").strip()
    if not task_id:
        return _error(400, "TASK_ID_REQUIRED", "task_id 必填（Java 侧传 generationId）")
    args = _run_args(data)
    if not args["topic"]:
        return _error(400, "TOPIC_REQUIRED", "topic 必填", task_id)

    # 文章归属可选（老调用方没有）；有就落库，后续查询/取消按它校验。
    article_id = _article_scope(request)

    # 承接 Java 侧透传的 trace_id：任务底账与请求 trace 用同一个 ID 串起来
    trace_id = request.headers.get("X-Trace-ID") or request.headers.get("X-Trace-Id")
    service = get_generation_task_service()
    try:
        result = await _run_mother_draft_task(task_id, args, trace_id, article_id)
    except TaskAlreadyRunning as exc:
        return _error(409, ERR_ALREADY_RUNNING, str(exc), task_id,
                      {"status": exc.row.get("status")})
    except TaskInputConflict as exc:
        return _error(409, ERR_INPUT_CONFLICT, str(exc), task_id)
    except TaskCancelled as exc:
        return _error(409, ERR_CANCELLED, str(exc), task_id)
    except TaskExecutionTimeout as exc:
        return _error(504, ERR_EXECUTION_TIMEOUT, str(exc), task_id)
    except TaskResultMissing as exc:
        return _error(502, ERR_RESULT_MISSING, str(exc), task_id)
    except TaskQueueFullError as exc:
        return _error(503, "AI_QUEUE_FULL", str(exc), task_id)
    except TaskQueueTimeoutError as exc:
        return _error(503, ERR_QUEUE_TIMEOUT, str(exc), task_id)
    except GenerationFailed as exc:
        extra = {}
        for key in ("retrieval_report", "checkpoint_id", "error_type"):
            if exc.payload.get(key) is not None:
                extra[key] = exc.payload[key]
        return _error(502, exc.code, str(exc), task_id, extra)
    except Exception as exc:  # noqa: BLE001 - 业务失败要带可区分错误码
        logger.warning("母稿任务失败 task_id=%s: %s", task_id, exc)
        return _error(502, ERR_MODEL_FAILED, str(exc), task_id)
    finally:
        # 成功/失败/取消都以任务底账为准写 trace（不含堆栈，只留可归因字段）
        _trace_task(service, task_id)

    _trace_task_tokens(result.get("result") or {})
    return success_response(
        data=result.get("result") or {},
        task_id=task_id,
        status=result.get("status"),
        replayed=bool(result.get("replayed")),
        recovered=bool(result.get("recovered")),
    )


@router.get("/api/v1/articles/mother-draft/tasks")
async def list_mother_draft_tasks(request: Request, limit: int = 20):
    # 列表必须限定文章作用域：否则它会变成按 id 枚举全部任务的入口。
    article_id = _article_scope(request)
    if article_id is None:
        return _scope_required()
    service = get_generation_task_service()
    return success_response(
        data={"items": service.list_recent(limit, article_id)})


@router.get("/api/v1/articles/mother-draft/tasks/{task_id}")
async def get_mother_draft_task(task_id: str, request: Request,
                                include_result: bool = False):
    article_id = _article_scope(request)
    if article_id is None:
        return _scope_required()
    service = get_generation_task_service()
    view = service.status(task_id, include_result=include_result,
                          article_id=article_id)
    if not view:
        return _not_found()
    payload = dict(view)
    if include_result and view["status"] == "succeeded":
        row = service.store.get(task_id)
        from pathlib import Path
        from services.generation_tasks import _read_result

        result = _read_result(Path(row.get("result_path") or ""))
        if result is not None:
            payload["result"] = result
    return success_response(data=payload)


@router.post("/api/v1/articles/mother-draft/tasks/{task_id}/cancel")
async def cancel_mother_draft_task(task_id: str, request: Request):
    article_id = _article_scope(request)
    if article_id is None:
        return _scope_required()
    service = get_generation_task_service()
    # 先按作用域确认归属：不在本文章内的任务不能取消，也不能借 404 差异探测存在性。
    if service.status(task_id, article_id=article_id) is None:
        return _not_found()
    loop = asyncio.get_running_loop()
    row = await loop.run_in_executor(None, service.cancel, task_id)
    if not row:
        return _not_found()
    view = service.status(task_id, article_id=article_id) or {}
    return success_response(
        data=view,
        cancel_ignored=view.get("status") in ("succeeded", "failed", "cancelled", "interrupted"),
    )
