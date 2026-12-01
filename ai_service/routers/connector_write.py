# -*- coding: utf-8 -*-
"""写回确认端点（F-6 两段式写回流的第二段：用户确认 → 落库）。

流程全景
--------
第一段（提议）：聊天链路识别写回意图 → ``agent/write_intent`` 产出提议载荷 →
结果里带 ``write_proposal`` 字段 → 前端渲染"确认/忽略"卡片；
第二段（本文件）：用户点确认 → 前端经 Java 转本端点 → ``connectors.call(..., confirm=True)``
→ Java 内部写回端点落库（pending 状态）。

安全设计
--------
1. **user_id 由服务端注入，不接受载荷里的 user_id** —— 提议卡片在客户端手里，
   里面的 user_id 一律不可信；本端点用请求级的 user_id（Java 侧已做登录校验）。
2. **只接受 write 连接器**：read 连接器不需要确认语义，拒绝（防把只读工具
   也拖进确认流，混淆两类语义）。
3. **confirm=True 是代码里写死的**，不接受客户端传 confirm —— 确认动作本身就是
   到达本端点这一事实，无需客户端再表态。
4. 治理双闸门仍然有效：``CONNECTOR_WRITE_ENABLED`` 关闭时本端点整体拒绝
   （连接器自己的闸门），返回 503 语义的降级响应而非假装成功。
5. **同 token 只写一次**（WP-05）：提议卡生成时分配 ``client_token``，确认与
   重试都带同一个值。本端点对"已成功"的 token 直接回放结果、不再转发写请求；
   Java 写端也按 token 去重（覆盖"提交成功但响应超时"后重试的场景）。
   失败不缓存 —— 失败后必须允许用户重试。
5.1 **同 token 只回放同内容**（docs/198）：进程内缓存同时保存请求内容指纹；
   指纹不一致时返回 409 ``WRITE_CONFLICT``，绝不回放旧结果。Java 侧写端也做
   同样的比对（权威判定）；本层比对只是避免"改了内容却被本地缓存提前回放"。
6. **取消不经过本端点**：用户点"忽略"是前端本地状态，不发请求；因此
   "写回失败"（502）与"用户取消"（无请求）在链路上天然可区分。
7. **一次确认多条饮食明细**（docs/194）：``items`` 非空时按条校验（食物解析、
   份量、食物编号），**任何一条不通过就整批拒绝、一个请求都不发**——不会只写
   其中几条。全部通过后<b>一次</b>调用批量写端（``diet_add_batch``），写端把
   1 个餐次 + N 条明细放在同一数据库事务里，任一条失败整批回滚，重试沿用同一
   ``client_token``：首次成功回放结果，失败后可直接重试。
8. **操作人贯通（docs/214）**：确认请求必须带 ``actor_id``（发起人，由 Java
   从登录态解析），并原样透传给写端；写端在落库前复查该人此刻是否仍有权代表
   ``user_id`` 写。缺 ``actor_id`` 一律 400 ``WRITEBACK_ACTOR_REQUIRED``，
   不按 ``user_id`` 静默放行。授权失败是独立的 403/503 + 独立机器码，不能与
   409 内容冲突混用，也不能降级成 502。
"""

import hashlib
import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter

from fastapi.responses import JSONResponse

from connectors import call as _connector_call
from connectors import get as _connector_get
from connectors.client import ConnectorAuthDenied, ConnectorConflict
from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

router = APIRouter()

logger = get_logger("connector_write")

# ---- 确认幂等（进程内，TTL 24h）----
# 只缓存成功结果：失败必须可重试；缓存键带上 user_id 与连接器名，防止跨用户/
# 跨类型碰撞。单进程口径，与写端（Java）的 token 去重互补。
_IDEMPOTENCY_TTL_SEC = 24 * 3600
_IDEMPOTENCY_MAX = 2000
# 与写端幂等表 client_token 列宽一致。超长一律拒绝，不做截断：
# 截断会把"前 64 位相同的两个不同 token"折叠成同一个键（docs/195）。
_MAX_TOKEN_LEN = 64
# 值：(写入时间, 请求内容指纹, 首次成功结果)
_done_writes: "Dict[Tuple[int, str, str], Tuple[float, str, Dict[str, Any]]]" = {}
_done_lock = threading.Lock()


def _content_fingerprint(name: str, params: Dict[str, Any],
                         items: Optional[List[Dict[str, Any]]] = None) -> str:
    """请求内容指纹（docs/198）：与 token 一起决定"能否回放"。

    排除 ``client_token``（它是幂等键本身，不是内容）；批量明细只取会落库的
    (food_id, eat_weight)，店名/展示名等不影响写入的字段不参与，
    这样"同一份内容重试"始终得到同一摘要。
    """
    payload: Dict[str, Any] = {
        "connector": name,
        "params": {k: params[k] for k in sorted(params) if k != "client_token"},
    }
    if items is not None:
        payload["items"] = [
            {"food_id": it.get("food_id"), "eat_weight": it.get("eat_weight")}
            if isinstance(it, dict) else it
            for it in items
        ]
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                     default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _idempotency_key(user_id: int, name: str, params: Dict[str, Any]) -> Optional[Tuple[int, str, str]]:
    token = str(params.get("client_token") or "").strip()
    if not token:
        return None  # 旧客户端未带 token：不做幂等（保持既有行为）
    return (user_id, name, token)


def _lookup_done(key: Optional[Tuple[int, str, str]]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """命中返回 (内容指纹, 首次成功结果)；未命中/已过期返回 None。"""
    if key is None:
        return None
    with _done_lock:
        hit = _done_writes.get(key)
        if not hit:
            return None
        if time.time() - hit[0] > _IDEMPOTENCY_TTL_SEC:
            _done_writes.pop(key, None)
            return None
        return hit[1], hit[2]


def _remember_done(key: Optional[Tuple[int, str, str]], fingerprint: str,
                   out: Dict[str, Any]) -> None:
    if key is None:
        return
    with _done_lock:
        if len(_done_writes) >= _IDEMPOTENCY_MAX:
            now = time.time()
            for k in [k for k, (at, _, _) in _done_writes.items()
                      if now - at > _IDEMPOTENCY_TTL_SEC]:
                _done_writes.pop(k, None)
            if len(_done_writes) >= _IDEMPOTENCY_MAX:
                _done_writes.clear()  # 极端情况：宁可丢缓存也不无限涨
        _done_writes[key] = (time.time(), fingerprint, dict(out))


def _conflict_response(name: str) -> Any:
    """同 token 不同内容：明确冲突，不回放、不写入。"""
    logger.info("写回确认内容冲突（同 token 不同内容）: connector=%s", name)
    return error_response(
        message="这次提交的内容和上次不一致，未写入任何记录。请核对内容后重新发起提议。",
        code=409, detail="WRITE_CONFLICT")


def _actor_required_response() -> Any:
    """旧调用方未带 actor_id：拒绝而不是按 user_id 照写（fail-closed，docs/214）。"""
    return error_response(
        message="写回请求缺少操作人身份，未写入任何记录",
        code=400, detail="WRITEBACK_ACTOR_REQUIRED")


def _auth_denied_response(exc: ConnectorAuthDenied) -> Any:
    """写端授权复查失败：保留独立状态码/机器码，不降级成 502。"""
    logger.info("写回确认被写端授权复查拒绝: status=%s code=%s reason=%s",
                exc.status, exc.code, exc.reason)
    if exc.code == "WRITEBACK_AUTH_UNAVAILABLE":
        message = "授权状态暂时无法确认，未写入任何记录，请稍后重试"
    elif exc.code == "WRITEBACK_ACTOR_REQUIRED":
        message = "写回请求缺少操作人身份，未写入任何记录"
    else:
        message = "这次写回没有通过授权复查，未写入任何记录"
    content: Dict[str, Any] = {
        "success": False, "code": exc.status, "message": message, "detail": exc.code,
    }
    if exc.reason:
        content["reason"] = exc.reason
    return JSONResponse(status_code=exc.status, content=content)


def _write_enabled() -> bool:
    from config.settings import settings
    return bool(getattr(settings, "CONNECTOR_WRITE_ENABLED", False))


@router.post("/api/v1/connector/write/confirm")
async def confirm_write(data: dict):
    """确认一次写回提议。

    请求体：``{"user_id": 7, "actor_id": 7, "connector": "exercise_add",
    "params": {"exercise_type": "跑步", "duration_min": 30, "record_date": "..."}}``

    ``user_id`` 是数据归属人，``actor_id`` 是此刻发起写回的人；两者分开是为了
    让写端能复查"代管已解绑后，排队中的写回"（docs/214）。
    """
    if not isinstance(data, dict):
        return error_response(message="请求体必须是 JSON object", code=400,
                              detail="BAD_BODY")

    name = str(data.get("connector") or "").strip()
    if not name:
        return error_response(message="缺少 connector 参数", code=400,
                              detail="MISSING_CONNECTOR")

    spec = _connector_get(name)
    if spec is None:
        return error_response(message=f"未知连接器: {name}", code=400,
                              detail="UNKNOWN_CONNECTOR")
    if spec.access != "write":
        return error_response(
            message=f"连接器 {name} 不是写回类（access={spec.access}），无需确认",
            code=400, detail="NOT_WRITE_CONNECTOR")

    user_id = data.get("user_id")
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return error_response(message="缺少或非法的 user_id", code=400,
                              detail="BAD_USER_ID")
    if user_id <= 0:
        return error_response(message="user_id 必须为正整数", code=400,
                              detail="BAD_USER_ID")

    # 操作人（docs/214）：由 Java 从登录态派生，不接受客户端伪造；缺失即拒绝
    actor_id = data.get("actor_id")
    try:
        actor_id = int(actor_id)
    except (TypeError, ValueError):
        return _actor_required_response()
    if actor_id <= 0:
        return _actor_required_response()

    params = data.get("params")
    if not isinstance(params, dict):
        return error_response(message="缺少 params 对象", code=400,
                              detail="MISSING_PARAMS")
    # 防越权写：params 里的 user_id 一律剥掉，用请求级的（Java 已校验登录态）
    params = {k: v for k, v in params.items() if k != "user_id"}

    # 幂等令牌超长：明确 400，不截断、不转发（写端同样拒绝，见 docs/195）
    token = str(params.get("client_token") or "").strip()
    if len(token) > _MAX_TOKEN_LEN:
        return error_response(message="client_token 过长（上限 64 字符）", code=400,
                              detail="BAD_CLIENT_TOKEN")

    if not _write_enabled():
        logger.warning("写回确认被治理闸门拒绝：CONNECTOR_WRITE_ENABLED 未开启")
        return error_response(message="写回功能当前未开启", code=503,
                              detail="WRITE_DISABLED")

    items = data.get("items")
    if items is not None:
        if name != "diet_add":
            return error_response(message="只有饮食写回支持一次多条明细", code=400,
                                  detail="ITEMS_NOT_SUPPORTED")
        if not isinstance(items, list) or not items:
            return error_response(message="items 必须是非空数组", code=400,
                                  detail="BAD_ITEMS")
        return await _confirm_diet_batch(user_id=user_id, actor_id=actor_id,
                                         params=params, items=items)

    # 同步 HTTP 调用放线程池，避免阻塞事件循环（与 chat 链路一致）
    key = _idempotency_key(user_id, name, params)
    fingerprint = _content_fingerprint(name, params)
    replay = _lookup_done(key)
    if replay is not None:
        stored_fingerprint, out = replay
        if stored_fingerprint != fingerprint:
            # 同 token 不同内容：本地缓存不能替用户"回放上次的份量/餐次"
            return _conflict_response(name)
        logger.info("写回确认命中幂等回放: connector=%s user_id=%s", name, user_id)
        return success_response(data={**out, "deduplicated": True})

    from services.async_task_service import run_in_thread
    try:
        out = await run_in_thread(_connector_call, name, confirm=True,
                                  user_id=user_id, actor_id=actor_id, **params)
    except ConnectorAuthDenied as e:
        # 落库前授权复查失败（如排队期间解绑）：明确失败，不回放、不写
        return _auth_denied_response(e)
    except ConnectorConflict:
        # Java 写端判定同 token 不同内容：原样上报冲突，不降级成"可重试的失败"
        return _conflict_response(name)
    if out is None:
        # 失败不缓存：用户可原样重试；写端按同一 client_token 去重，不会写两条
        return error_response(
            message="写回失败（可重试；同一提议重复提交不会重复写入）",
            code=502, detail="WRITE_FAILED")
    if isinstance(out, dict):
        _remember_done(key, fingerprint, out)
    logger.info("写回确认完成: connector=%s user_id=%s", name, user_id)
    return success_response(data=out)


async def _confirm_diet_batch(*, user_id: int, actor_id: int, params: Dict[str, Any],
                              items: List[Any]) -> Dict[str, Any]:
    """一次确认多条饮食明细：全部校验通过后交给写端一个批量事务请求。"""
    from agent.write_intent import validate_diet_items

    key = _idempotency_key(user_id, "diet_add", params)
    # 指纹用"用户提交的原始明细"计算：重试时原始输入不变，才能命中回放；
    # 明细条数或任一条的份量变了，指纹就变，命中缓存也必须报冲突。
    fingerprint = _content_fingerprint("diet_add", params, items)
    replay = _lookup_done(key)
    if replay is not None:
        stored_fingerprint, out = replay
        if stored_fingerprint != fingerprint:
            return _conflict_response("diet_add")
        logger.info("饮食批量写回命中幂等回放: user_id=%s", user_id)
        return success_response(data={**out, "deduplicated": True})

    normalized, errors = validate_diet_items(items)
    if errors:
        # 一条不通过整批拒绝：此时一个写请求都没发，不存在"写了一半"
        logger.info("饮食批量写回被校验拦截: user_id=%s errors=%s", user_id, errors)
        return error_response(message="未写入任何记录：" + "；".join(errors),
                              code=400, detail="BATCH_BLOCKED")

    eat_date = params.get("eat_date")
    meal_type = params.get("meal_type")
    note = params.get("note")
    base_token = str(params.get("client_token") or "").strip()
    # 内层字段沿用 Java 端点口径（camelCase）；外层映射由连接器声明负责
    wire_items = [
        {"foodId": it["food_id"], "foodName": it["food_name"],
         "eatWeight": it["eat_weight"]}
        for it in normalized
    ]

    from services.async_task_service import run_in_thread
    try:
        out = await run_in_thread(
            _connector_call, "diet_add_batch", confirm=True, user_id=user_id,
            actor_id=actor_id, eat_date=eat_date, meal_type=meal_type, note=note,
            items=wire_items,
            **({"client_token": base_token} if base_token else {}))
    except ConnectorAuthDenied as e:
        return _auth_denied_response(e)
    except ConnectorConflict:
        return _conflict_response("diet_add")

    if not isinstance(out, dict):
        # 写端在同一事务里回滚：失败时一条都没留下，同一 token 可直接重试
        logger.warning("饮食批量写回失败（整批回滚）: user_id=%s items=%s",
                       user_id, len(normalized))
        return error_response(
            message="未写入任何记录：整批写入失败（已整体回滚），可用同一提议重试",
            code=502, detail="WRITE_FAILED")

    written_items = out.get("items") if isinstance(out.get("items"), list) else []
    merged: List[Dict[str, Any]] = []
    for idx, one in enumerate(normalized):
        row = dict(one)
        if idx < len(written_items) and isinstance(written_items[idx], dict):
            row["result"] = written_items[idx]
        merged.append(row)

    agg = {
        "eat_date": eat_date,
        "meal_type": meal_type,
        "meal_id": out.get("meal_id"),
        "total": len(normalized),
        "written": out.get("written", len(written_items)),
        "items": merged,
    }
    _remember_done(key, fingerprint, agg)
    # 审计：逐条记录最终克重与来源（estimated=按份量折算 / user=用户改过 /
    # stated=句中直接给了克重），回答里也原样带回，便于事后区分两类值。
    logger.info(
        "饮食批量写回完成: user_id=%s items=%s meal_id=%s sources=%s"
        % (user_id, len(normalized), out.get("meal_id"),
           [{"food": it.get("food_name"), "g": it.get("eat_weight"),
             "source": it.get("weight_source")} for it in normalized]))
    return success_response(data=agg)
