# -*- coding: utf-8 -*-
"""反馈采集（数据飞轮入口）。

本层不做任何"智能"处理，只做一件事：**把用户的判断可靠地记下来，
并绑定到产生该回答的那条链路（trace_id）**。

为什么归因选项比"点踩"按钮重要
------------------------------
只统计"点踩率"只能告诉你"变差了"，不能告诉你"哪里差了"。
六个归因选项各自指向一个**具体的排查动作**：

============  ==============================  ==========================
选项          指向的问题域                    下一步动作
============  ==============================  ==========================
accuracy      答得不对 / 不准确               查检索召回与事实校验日志
relevance     不相关 / 答非所问               查路由是否选错 agent
vague         太笼统 / 没用                   查 prompt 版本与上下文深度
blocked       被拦掉了 / 提示安全             查护栏裁决（是否误拦）
slow          太慢                            查延迟分位与降级率
other         其他                            人工抽检
============  ==============================  ==========================

这使反馈从"情绪表达"变成"可执行信号"。
"""

from fastapi import APIRouter

from feedback.store import VALID_RATINGS, VALID_REASONS, feedback_store
from utils.response_utils import success_response, error_response

router = APIRouter()


@router.post("/api/v1/feedback")
async def submit_feedback(data: dict):
    """提交一条回答反馈。

    请求体::

        {
          "trace_id": "abc123...",     # 必填 —— 没有它反馈无法归因
          "rating": "up" | "down",
          "reason": "accuracy|relevance|vague|blocked|slow|other",   # 点踩时建议填
          "comment": "可选补充说明",
          "user_id": 12,
          "answer_len": 812,
          "question": "用户原问题（可选，带它才回流飞轮样本库）",
          "answer": "AI 回答原文（可选，带它才回流飞轮样本库）"
        }

    注：``question`` / ``answer`` 可选。带上的 👍 答案会过护栏闸门后入飞轮
    good 池（成为后续相似问题的 few-shot 参考），👎 答案入 bad 池（供分析）。
    不传则不回流，反馈本身照常保存。
    """
    rating = str(data.get("rating", "")).strip().lower()
    if rating not in VALID_RATINGS:
        return error_response(message=f"rating 必须为 {VALID_RATINGS} 之一",
                              code=400, detail="INVALID_RATING")

    trace_id = (data.get("trace_id") or "").strip() or None
    if not trace_id:
        # 明确拒绝而不是静默接受：没有 trace_id 的反馈无法归因，
        # 接受它会制造一堆"看起来有数据、实际用不了"的噪声。
        return error_response(message="缺少 trace_id，反馈无法归因到具体链路",
                              code=400, detail="MISSING_TRACE_ID")

    reason = str(data.get("reason", "")).strip().lower()
    if reason and reason not in VALID_REASONS:
        return error_response(message=f"reason 必须为 {VALID_REASONS} 之一或留空",
                              code=400, detail="INVALID_REASON")

    try:
        record = feedback_store.add(
            rating=rating,
            trace_id=trace_id,
            user_id=data.get("user_id"),
            reason=reason,
            comment=str(data.get("comment", "") or ""),
            answer_len=int(data.get("answer_len") or 0),
        )
    except ValueError as e:
        return error_response(message=str(e), code=400, detail="INVALID_RATING")

    # 数据飞轮一级燃料：把带问答文本的反馈回流进样本库（👍 入 good 池、👎 入 bad 池）。
    # 前端未传 question/answer 时静默跳过（不影响反馈本身）。任何异常已在内部吞掉。
    question = str(data.get("question") or "").strip()
    answer = str(data.get("answer") or "").strip()
    if question and answer:
        feedback_store.reflux_to_flywheel(
            question=question, answer=answer, rating=rating,
            trace_id=trace_id,
            func_type=record.get("func_type") or "",
            reason=reason,
            prompt_version=record.get("prompt_version") or "",
            route=record.get("route") or "",
        )

    return success_response(data={
        "id": record.get("id"),
        # 是否成功归因（关联到 trace 维度）。前端可据此提示用户补充说明。
        "attributed": bool(record.get("enriched")),
        "route": record.get("route"),
        "prompt_version": record.get("prompt_version"),
    })


@router.get("/api/v1/feedback/stats")
async def feedback_stats(days: int = 30):
    """反馈统计：满意度、归因覆盖率、按原因与按 prompt 版本的下钻。"""
    days = max(1, min(int(days), 365))
    return success_response(data=feedback_store.stats(since_days=days))


@router.get("/api/v1/feedback/badcases")
async def list_badcases(limit: int = 200):
    """badcase 池（点踩且已归因），供人工标注后进入评测集。"""
    limit = max(1, min(int(limit), 1000))
    items = feedback_store.badcases(limit=limit)
    return success_response(data={"items": items, "count": len(items)})


@router.get("/api/v1/feedback/recent")
async def list_recent(limit: int = 50, rating: str = ""):
    limit = max(1, min(int(limit), 500))
    return success_response(data={"items": feedback_store.recent(limit=limit, rating=rating)})
