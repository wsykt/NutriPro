# -*- coding: utf-8 -*-
"""对话回答存档读取端点（07 §5 多分支回溯的读取侧）。

前端「对话回溯」面板经本端点拉取某会话的带标号回答树，并按 #编号 召回某条
历史回答（召回逻辑在 ``routers.chat._resolve_ref_message``）。

只读、零污染：不写任何库，仅查询 ``conversation/turn_store``。

归属校验（2026-10-17 补）：**网关转发时必须带 ``user_id``** —— 本端用
``ConversationStore.owner_of`` 比对会话归属，不匹配返回 403。此前的注释
声称"越权校验由 Java 网关统一做"，但网关侧对应的转发端点**从未落地**
（文档漂移，本轮已补 `AiConsultController.conversationTurns`）；只靠
"conversation_id 不透明"不是校验，是假设。
"""
from typing import Optional

from fastapi import APIRouter, Header, Query

from utils.log_config import get_logger
from utils.response_utils import error_response, success_response

router = APIRouter()


@router.get("/api/v1/conversation/turns")
def list_turns(
        conversation_id: str = Query(..., min_length=1, description="会话 id（前端从 done 事件拿到的 conversation_id）"),
        user_id: Optional[int] = Query(None, description="请求者用户 id（网关转发必带）"),
        anon_token: Optional[str] = Query(None, description="匿名会话凭证（与 conversation_id 分开下发）"),
        x_anon_token: Optional[str] = Header(None, alias="X-Anon-Token",
                                             description="匿名会话凭证（推荐放 header，避免进 URL 日志）")):
    """拉取某会话的全部带标号轮次 + 分叉点。

    返回结构：
    - ``turns``：按 seq 升序的轮次列表（含 role/content/capability/goal/parent_seq/branch_label）
    - ``branches``：分叉点映射 ``{parent_seq: [branch_label, ...]}``（仅含 ≥2 条支线的父）
    - ``count``：轮次总数

    归属：统一走 ``ConversationStore.authorize`` —— 登录会话比对 owner，
    匿名会话比对独立凭证。**缺凭证、无归属记录、查询异常一律拒绝**（fail closed）。
    """
    try:
        from conversation.store import store as _cs
        # header 优先：token 放 URL 会被访问日志、referer、浏览器历史记下来
        allowed, why = _cs.authorize(conversation_id, user_id,
                                     x_anon_token or anon_token)
        if not allowed:
            # 归属查询本身失败 → 500（故障不是"没有归属"）；其余 → 403
            code = 500 if "归属查询失败" in why else 403
            get_logger("conversation").warning(
                "拒绝访问会话 %s（%s）：%s", conversation_id, why, code)
            return error_response(message=why, code=code, detail="TURN_FORBIDDEN")

        from conversation.turn_store import store as _ts
        turns = _ts.list_all(conversation_id)
        branches = _ts.list_branches(conversation_id)
        return success_response(data={
            "turns": turns,
            "branches": branches,
            "count": len(turns),
        })
    except Exception as e:
        get_logger("conversation").warning("拉取对话存档失败: %s", e)
        return error_response(message="拉取对话存档失败", code=500, detail="TURN_LIST_ERROR")


@router.get("/api/v1/conversation/turn")
def get_turn(
    conversation_id: str = Query(..., min_length=1),
    seq: int = Query(..., gt=0, description="要召回的回答编号（#编号）"),
    user_id: Optional[int] = Query(None, description="请求者用户 id"),
    anon_token: Optional[str] = Query(None, description="匿名会话凭证"),
    x_anon_token: Optional[str] = Header(None, alias="X-Anon-Token"),
):
    """拉取单条回答（按 #编号）。

    授权与列表端点**共用同一个函数** —— 只保护"查看历史"却漏掉"单条召回"，
    等于留了个后门。
    """
    try:
        from conversation.store import store as _cs
        allowed, why = _cs.authorize(conversation_id, user_id,
                                     x_anon_token or anon_token)
        if not allowed:
            code = 500 if "归属查询失败" in why else 403
            return error_response(message=why, code=code, detail="TURN_FORBIDDEN")

        from conversation.turn_store import store as _ts
        turn = _ts.get(conversation_id, seq)
    except Exception as e:
        get_logger("conversation").warning("拉取单条回答失败: %s", e)
        return error_response(message="拉取单条回答失败", code=500, detail="TURN_GET_ERROR")
    if not turn:
        return error_response(message="未找到该编号的回答", code=404, detail="TURN_NOT_FOUND")
    return success_response(data=turn)
