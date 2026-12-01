# -*- coding: utf-8 -*-
"""生成物回滚门 API（P3-P0）。

提供两类能力：
1. 内容层：生成物创建/查询/列表/召回/替换 —— 对应"已发出的提醒/任务卡错了可撤回"；
2. Prompt 层：覆盖请求（停在待批准）+ 凭人工批准生效 + 删除回退（免发版）—— 对应
   "模板改坏了立即回到基线"，但**写入必须先有 human 批准记录**（见
   ``generations/prompt_control.py``）。

两类都归到一个 router，因为本质是同一件事：**让 AI 的产出可控、可撤**。

⚠️ 路由顺序纪律：静态路径（如 ``/prompt-overrides``）必须声明在
动态路径（如 ``/{generation_id}``）**之前**，否则 ``/prompt-overrides``
会被 ``{generation_id}`` 抢先匹配（FastAPI 按注册顺序匹配）。
"""

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from generations import prompt_control, prompt_rollback
from generations.store import generation_store
from utils.response_utils import error_response, success_response

router = APIRouter()


# ============================================================
# 生成物：创建 / 列表（静态路径在前，避免被 {generation_id} 抢占）
# ============================================================

@router.post("/api/v1/generations")
async def create_generation(data: dict = Body(default={})):
    """记录一条 AI 生成物（主动式提醒、任务卡等）。

    请求体::

        {
          "type": "proactive_notification" | "task_card" | "chat" | ...,
          "content": "生成的具体内容",
          "user_id": 12,                  # 可选
          "version": "v2",                # 可选，缺省按内容哈希
          "prompt_version": "hxxxx",       # 可选，产出它的 prompt 版本
          "meta": {"route": "C", "trace_id": "abc"}  # 可选
        }
    """
    gen_type = str(data.get("type", "")).strip()
    content = data.get("content")
    if not gen_type:
        return error_response(message="type 必填", code=400, detail="MISSING_TYPE")
    if not isinstance(content, str) or not content.strip():
        return error_response(message="content 必填且非空", code=400, detail="MISSING_CONTENT")
    try:
        rec = generation_store.record(
            gen_type=gen_type,
            content=content,
            user_id=data.get("user_id"),
            version=data.get("version"),
            prompt_version=data.get("prompt_version"),
            meta=data.get("meta"),
        )
    except ValueError as e:
        return error_response(message=str(e), code=400, detail="INVALID_INPUT")
    return success_response(
        data={"generation_id": rec["generation_id"], "status": rec["status"]})


@router.get("/api/v1/generations")
async def list_generations(user_id: str = None, status: str = None,
                           type: str = None, limit: int = 200):
    """列出生成物。不传 user_id 则返回全部（按 status/type 过滤）。"""
    limit = max(1, min(int(limit), 1000))
    # 查询参数 user_id 为字符串，保持原值传入（与记录时一致即可比对）
    uid = user_id if user_id not in (None, "") else None
    items = generation_store.list_for_user(
        user_id=uid, status=status, gen_type=type, limit=limit)
    return success_response(data={"items": items, "count": len(items)})


# ============================================================
# Prompt 层：请求/批准生效/删除回退 —— 静态路径，声明在 {generation_id} 之前
# ============================================================

@router.post("/api/v1/generations/prompt-overrides")
async def create_prompt_override(data: dict = Body(default={})):
    """登记 prompt 覆盖请求，或凭人工批准记录生效（不再是无审批直写）。

    两种用法：

    1. 提交请求 —— 只登记，停在待批准，**不写任何覆盖文件**::

        {"func_type": "qa", "mode": "cloud", "text": "...",
         "version": "v2", "percent": 10, "enabled": true,
         "requested_by": "ai:optimizer", "reason": "为什么要改"}

       返回 202 + ``status=pending_approval``。人工批准只能走
       ``scripts/self_optimization.py prompt-approve``（不经 HTTP、必须是 human）。

    2. 应用已批准请求 —— 必须同时给出 ``request_id`` 与 ``approval_id``::

        {"request_id": "pov-...", "approval_id": "pova-...",
         "applied_by": "human:alice"}

       台账里没有对应的人工批准记录一律 403，且不写覆盖文件；
       批准之外还必须有通过的独立评测报告（``prompt-eval``），
       缺评测或评测未通过一律 400，同样不写覆盖文件。
    """
    request_id = str(data.get("request_id") or "").strip()
    approval_id = str(data.get("approval_id") or "").strip()
    if request_id or approval_id:
        if not (request_id and approval_id):
            return error_response(
                message="应用覆盖必须同时提供 request_id 与 approval_id",
                code=400, detail="APPROVAL_REQUIRED")
        try:
            result = prompt_control.apply_override(
                request_id=request_id,
                approval_id=approval_id,
                applied_by=str(data.get("applied_by") or ""),
                reason=str(data.get("reason") or ""),
            )
        except prompt_control.PromptOverrideDenied as e:
            return error_response(message=str(e), code=403, detail="APPROVAL_REQUIRED")
        except prompt_control.PromptOverrideRejected as e:
            return error_response(message=str(e), code=400, detail="INVALID_INPUT")
        return success_response(data=result)

    func_type = str(data.get("func_type", "")).strip()
    mode = str(data.get("mode", "")).strip()
    if not func_type or not mode:
        return error_response(message="func_type / mode 必填",
                              code=400, detail="MISSING_FIELD")
    try:
        percent = int(data.get("percent", 0) or 0)
    except (TypeError, ValueError):
        return error_response(message="percent 必须是整数",
                              code=400, detail="INVALID_INPUT")
    try:
        result = prompt_control.request_override(
            func_type=func_type, mode=mode, text=data.get("text"),
            version=data.get("version"),
            percent=percent,
            enabled=bool(data.get("enabled", True)),
            requested_by=str(data.get("requested_by") or "unknown"),
            reason=str(data.get("reason") or ""),
        )
    except prompt_control.PromptOverrideRejected as e:
        return error_response(message=str(e), code=400, detail="INVALID_INPUT")
    return JSONResponse(status_code=202, content={
        "success": True,
        "code": 202,
        "message": "已登记，等待人工批准后生效（未写入覆盖文件）",
        "data": result,
    })


@router.get("/api/v1/generations/prompt-overrides")
async def list_prompt_overrides():
    """列出当前生效的覆盖文件，以及仍停在待批准的请求。"""
    return success_response(data={
        "items": prompt_rollback.list_overrides(),
        "pending": prompt_control.list_requests(),
    })


@router.delete("/api/v1/generations/prompt-overrides/{func_type}/{mode}")
async def delete_prompt_override(func_type: str, mode: str,
                                 actor: str = "", reason: str = ""):
    """删除覆盖文件 = 立即回滚到代码基线（受控流程的回退环节）。

    必须带 ``?actor=human:<name>&reason=<原因>``；缺任一项或 ``ai:*`` 一律 403。
    回退记录写入与受控自优化同一份台账（``prompt_overrides.jsonl``）。
    """
    try:
        result = prompt_control.rollback_override(
            func_type=func_type, mode=mode, actor=actor, reason=reason)
    except prompt_control.PromptOverrideDenied as e:
        return error_response(message=str(e), code=403, detail="HUMAN_ACTOR_REQUIRED")
    except prompt_control.PromptOverrideRejected as e:
        return error_response(message=str(e), code=400, detail="INVALID_INPUT")
    return success_response(data=result)


# ============================================================
# 生成物：按 id 查询 / 召回 / 替换（动态路径，声明在静态路径之后）
# ============================================================

@router.get("/api/v1/generations/{generation_id}")
async def get_generation(generation_id: str):
    rec = generation_store.get(generation_id)
    if rec is None:
        return error_response(message="生成物不存在", code=404, detail="NOT_FOUND")
    return success_response(data=rec)


@router.post("/api/v1/generations/{generation_id}/recall")
async def recall_generation(generation_id: str, data: dict = Body(default={})):
    """撤回一条生成物。请求体可选 {"user_id": 12, "reason": "误触达"}。"""
    try:
        rec = generation_store.recall(
            generation_id=generation_id,
            user_id=data.get("user_id"),
            reason=str(data.get("reason", "") or ""),
        )
    except KeyError as e:
        return error_response(message=str(e), code=404, detail="NOT_FOUND")
    except PermissionError as e:
        return error_response(message=str(e), code=403, detail="FORBIDDEN")
    return success_response(
        data={"generation_id": rec["generation_id"], "status": rec["status"]})


@router.post("/api/v1/generations/{generation_id}/replace")
async def replace_generation(generation_id: str, data: dict = Body(default={})):
    """发出更正版：旧记录标 replaced，新记录 active。请求体必填 {"content": "..."}。"""
    new_content = data.get("content")
    if not isinstance(new_content, str) or not new_content.strip():
        return error_response(message="content 必填且非空", code=400, detail="MISSING_CONTENT")
    try:
        new_rec = generation_store.replace(
            generation_id=generation_id,
            new_content=new_content,
            user_id=data.get("user_id"),
            version=data.get("version"),
            prompt_version=data.get("prompt_version"),
            meta=data.get("meta"),
        )
    except KeyError as e:
        return error_response(message=str(e), code=404, detail="NOT_FOUND")
    except ValueError as e:
        return error_response(message=str(e), code=400, detail="INVALID_STATE")
    except PermissionError as e:
        return error_response(message=str(e), code=403, detail="FORBIDDEN")
    return success_response(data={
        "generation_id": new_rec["generation_id"],
        "replaces": generation_id,
        "status": new_rec["status"],
    })
