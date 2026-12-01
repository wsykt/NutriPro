# -*- coding: utf-8 -*-
"""长期记忆 API（P2）。

端点
----
- GET    /api/v1/memory               列表（user_id 必填；kind/status 可选）
- GET    /api/v1/memory/stats         统计（静态路径声明在前，防 {memory_id} 抢注）
- GET    /api/v1/memory/candidates    待确认候选（P1：抽取只入候选，不入事实）
- POST   /api/v1/memory/candidates/{id}/confirm  确认（复用 POST /memory 的写入语义）
- POST   /api/v1/memory/candidates/{id}/reject   拒绝（保留审计，永不注入）
- POST   /api/v1/memory               手动添加（前端管理 / 测试 / 运营）
- PATCH  /api/v1/memory/{id}          更正内容/类型/有效期
- POST   /api/v1/memory/{id}/expire   失效（不再参与注入/硬约束推理）
- DELETE /api/v1/memory/{id}          硬删除（行被移除）
- POST   /api/v1/memory/{id}/retire   退休（兼容旧前端；等价于失效）

抽取不走 API：对话侧由 chat.py ``_ingest_memory`` 只抽取 pending 候选
（用户原话，不含引用历史/视觉描述），用户在本 API 确认后才成为记忆事实。
本 API 提供"看 / 改 / 删 / 失效"四件事 —— 读侧与写侧分离，避免误操作污染。
"""

from fastapi import APIRouter, Body

from memory import store as _store
from utils.response_utils import error_response, success_response

router = APIRouter()


def _write_memory(*, user_id: str, content: str, kind: str, source: str,
                  source_text: str, expires_at: str = "",
                  confidence: float = 0.8,
                  origin_conversation_id: str = "", origin_turn_seq=None,
                  origin_run_id: str = "", origin_trace_id: str = ""):
    """唯一写入入口：手动添加与候选确认共用（去重 / 冲突取代 / 审计语义一致）。"""
    return _store.memory_store.add(
        user_id=user_id, content=content, kind=kind, source=source,
        source_text=source_text, expires_at=expires_at,
        confidence=confidence,
        origin_conversation_id=origin_conversation_id,
        origin_turn_seq=origin_turn_seq, origin_run_id=origin_run_id,
        origin_trace_id=origin_trace_id)


@router.get("/api/v1/memory/stats")
async def memory_stats(user_id: str = ""):
    """记忆统计（total / active / by_kind）。user_id 可省略=全局。"""
    return success_response(
        data=_store.memory_store.stats(user_id.strip() or None))


@router.get("/api/v1/memory/candidates")
async def list_candidates(user_id: str = "", status: str = "pending",
                          limit: int = 50):
    """待确认候选列表（默认 pending）。候选不在 memories 表，天然不参与注入。"""
    uid = user_id.strip()
    if not uid:
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    if status not in _store.CANDIDATE_STATUSES:
        return error_response(message="status 非法", code=400,
                              detail="INVALID_STATUS")
    items = _store.memory_store.list_candidates(
        uid, status=status, limit=max(1, min(int(limit or 50), 200)))
    return success_response(data={"count": len(items), "candidates": items})


@router.post("/api/v1/memory/candidates/{candidate_id}/confirm")
async def confirm_candidate(candidate_id: str, data: dict = Body(default={})):
    """确认候选：按 ``POST /api/v1/memory`` 的写入语义落成一条已确认记忆。

    - ``content``/``kind`` 可选：用于前端「编辑后记住」；
    - 重复确认幂等：返回首次确认生成的同一条记忆；
    - 跨账号与不存在同构返回 404（不泄漏候选是否存在）。
    """
    user_id = str(data.get("user_id", "")).strip()
    if not user_id:
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    store = _store.memory_store
    cand = store.get_candidate(candidate_id, user_id)
    if not cand:
        return error_response(message="候选不存在", code=404,
                              detail="CANDIDATE_NOT_FOUND")
    if cand.get("status") == _store.CANDIDATE_CONFIRMED:
        rec = store.get(str(cand.get("resolved_memory_id") or ""))
        return success_response(data={
            "candidate": cand, "memory": rec, "idempotent": True})
    if cand.get("status") == _store.CANDIDATE_REJECTED:
        return error_response(message="候选已被拒绝，不能确认", code=409,
                              detail="CANDIDATE_ALREADY_REJECTED")

    content = str(data.get("content") or cand.get("content") or "").strip()
    kind = str(data.get("kind") or cand.get("kind") or "").strip()
    if not content or kind not in _store.KINDS:
        return error_response(message="content 与 kind 必填且 kind 合法",
                              code=400, detail="INVALID_CANDIDATE_FIELDS")
    rec = _write_memory(
        user_id=user_id, content=content, kind=kind,
        source=str(cand.get("source") or "candidate_confirm"),
        source_text=str(cand.get("source_text") or content),
        expires_at="",
        confidence=float(cand.get("confidence") or 0.8),
        origin_conversation_id=str(cand.get("origin_conversation_id") or ""),
        origin_turn_seq=cand.get("origin_turn_seq"),
        origin_run_id=str(cand.get("origin_run_id") or ""),
        origin_trace_id=str(cand.get("origin_trace_id") or ""))
    if not rec:
        # 已有同内容记忆（含历史 pending 行）：确认它并复用，保证确认幂等
        rec = store.find(user_id, kind, content)
        if rec and rec.get("confirmation") != _store.CONFIRM_CONFIRMED:
            rec = store.confirm(rec["id"], user_id=user_id,
                                reason="候选确认（复用已有记录）")
        if not rec:
            return error_response(message="未写入（重复或 kind 非法）",
                                  code=409, detail="DUPLICATE_OR_INVALID")
    cand = store.resolve_candidate(
        candidate_id, user_id, _store.CANDIDATE_CONFIRMED,
        memory_id=str(rec["id"]), reason="用户确认")
    return success_response(data={
        "candidate": cand, "memory": rec, "idempotent": False})


@router.post("/api/v1/memory/candidates/{candidate_id}/reject")
async def reject_candidate(candidate_id: str, data: dict = Body(default={})):
    """拒绝候选：只改候选状态并留审计，不产生任何记忆事实。"""
    user_id = str(data.get("user_id", "")).strip()
    if not user_id:
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    store = _store.memory_store
    cand = store.get_candidate(candidate_id, user_id)
    if not cand:
        return error_response(message="候选不存在", code=404,
                              detail="CANDIDATE_NOT_FOUND")
    if cand.get("status") == _store.CANDIDATE_CONFIRMED:
        return error_response(message="候选已确认，不能再拒绝", code=409,
                              detail="CANDIDATE_ALREADY_CONFIRMED")
    if cand.get("status") == _store.CANDIDATE_REJECTED:
        return success_response(data={"candidate": cand, "idempotent": True})
    cand = store.resolve_candidate(
        candidate_id, user_id, _store.CANDIDATE_REJECTED,
        reason=str(data.get("reason") or "用户忽略"))
    return success_response(data={"candidate": cand, "idempotent": False})


@router.get("/api/v1/memory")
async def list_memories(user_id: str = "", kind: str = "",
                        status: str = "active"):
    if not user_id.strip():
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    items = _store.memory_store.list(
        user_id.strip(), kind=kind.strip() or None,
        status=status or _store.STATUS_ACTIVE)
    return success_response(data={"count": len(items), "memories": items})


@router.post("/api/v1/memory")
async def add_memory(data: dict = Body(default={})):
    """手动添加一条记忆（source=manual）。重复/非法 kind → 409（幂等语义）。"""
    user_id = str(data.get("user_id", "")).strip()
    content = str(data.get("content", "")).strip()
    kind = str(data.get("kind", _store.KIND_PREFERENCE)).strip()
    if not user_id or not content:
        return error_response(message="user_id 与 content 必填", code=400,
                              detail="MISSING_FIELDS")
    rec = _write_memory(
        user_id=user_id, content=content, kind=kind,
        source=str(data.get("source", "manual")),
        source_text=str(data.get("source_text") or "用户手动添加"),
        expires_at=str(data.get("expires_at") or ""))
    if not rec:
        return error_response(message="未写入（重复或 kind 非法）",
                              code=409, detail="DUPLICATE_OR_INVALID")
    return success_response(data=rec)


@router.patch("/api/v1/memory/{memory_id}")
async def update_memory(memory_id: str, data: dict = Body(default={})):
    """更正一条记忆；更正即视为用户重新确认，状态回到 active。"""
    user_id = str(data.get("user_id", "")).strip()
    if not user_id:
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    kwargs = {"user_id": user_id}
    if "content" in data:
        kwargs["content"] = data.get("content")
    if "kind" in data:
        kwargs["kind"] = data.get("kind")
    if "expires_at" in data:
        kwargs["expires_at"] = data.get("expires_at") or None
    if len(kwargs) == 1:
        return error_response(message="content/kind/expires_at 至少提供一项",
                              code=400, detail="NOTHING_TO_UPDATE")
    rec = _store.memory_store.update(memory_id, **kwargs)
    if not rec:
        return error_response(message="记忆不存在、归属不符或内容重复",
                              code=404, detail="NOT_FOUND_OR_DUPLICATE")
    return success_response(data=rec)


@router.post("/api/v1/memory/{memory_id}/expire")
async def expire_memory(memory_id: str, data: dict = Body(default={})):
    """让记忆失效：不再注入、不再参与硬约束推理，但保留审计记录。"""
    user_id = str(data.get("user_id", "")).strip()
    if not user_id:
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    ok = _store.memory_store.expire(
        memory_id, reason=str(data.get("reason", "")), user_id=user_id)
    if not ok:
        return error_response(message="记忆不存在或归属不符", code=404,
                              detail="NOT_FOUND")
    return success_response(data={"id": memory_id,
                                  "status": _store.STATUS_EXPIRED})


@router.delete("/api/v1/memory/{memory_id}")
async def delete_memory(memory_id: str, user_id: str = ""):
    """硬删除一条记忆；删除后列表、注入、硬约束都不再可见。"""
    if not user_id.strip():
        return error_response(message="user_id 必填", code=400,
                              detail="MISSING_USER_ID")
    ok = _store.memory_store.delete(memory_id, user_id=user_id.strip())
    if not ok:
        return error_response(message="记忆不存在或归属不符", code=404,
                              detail="NOT_FOUND")
    return success_response(data={"id": memory_id, "deleted": True})


@router.post("/api/v1/memory/{memory_id}/retire")
async def retire_memory(memory_id: str, data: dict = Body(default={})):
    """退休一条记忆（兼容旧前端；与 expire 一样立即退出推理）。"""
    user_id = str(data.get("user_id", "")).strip()
    ok = _store.memory_store.retire(memory_id, user_id=user_id or None)
    if not ok:
        return error_response(message="记忆不存在或已退休", code=404,
                              detail="NOT_FOUND")
    return success_response(data={"id": memory_id,
                                  "status": _store.STATUS_RETIRED})
