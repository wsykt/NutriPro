# -*- coding: utf-8 -*-
"""多轮任务规划器（P3-P1）：把"一句话请求"变成可追踪、可修改、可撤回的任务卡。

职责边界（刻意保守，对齐路线图原理④「模型规划要克制」）
--------------------------------------------------------
任务意图是**可枚举**的（建卡 / 改卡 / 取消），按原理④「问题可枚举时，
规则更快、更稳、更便宜、更好调试」，这里**不调用大模型**做意图识别 ——
把"什么决定都交给模型"当成 AI 原生是误解；模型只在规则表达不了的
复合场景才值得引入，而本阶段没有这种场景（简单、确定、可单测优先）。

三条纪律
--------
1. **旁路不影响主链路**：plan 只负责出卡/改卡，对话回答仍走原管线；
   任何异常只记日志，绝不打断一次正常问答。
2. **生成物过回滚门**：任务卡每次变更都经 P3-P0（generations）留版本 ——
   建卡=record，改卡=replace（新版本 active、旧版本 replaced 并互相链接），
   卡片生成物因此可被召回/替换（主动式阶段的前置能力）。
3. **只填空白槽**：用回答回填日程时只填 content 为空的条目，
   绝不覆盖用户在后续轮次里明确修改过的内容。
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from generations.store import generation_store
from tasks.store import task_card_store

logger = logging.getLogger(__name__)

# 一周七天的规范键（周天 → 周日 归一）
WEEK_DAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

_DAY_TOKEN_RE = re.compile(r"(周[一二三四五六日天]|星期[一二三四五六日天]|礼拜[一二三四五六日天])")
_CHANGE_VERB_RE = re.compile(r"(换成|换|改成|改为|调整成|调整为|调整|替换成|替换为|替换)")
_PLAN_NOUN_RE = re.compile(r"(计划|方案|食谱|菜单|餐单|安排表)")
_CREATE_VERB_RE = re.compile(r"(订|制定|定做|安排|规划|生成|做一份|做一张|来一份|来一个|帮我做|帮我订|帮我安排)")
_SCOPE_RE = re.compile(r"(一周|本周|这周|下周|七天|7天|每天|每日|今周)")
_WEEK_SCOPE_RE = re.compile(r"(一周|本周|这周|下周|七天|7天|每周)")
_CANCEL_RE = re.compile(r"(取消|不做了|不整了|不用了|撤销|终止|停掉)")

_DIET_RE = re.compile(r"(饮食|食谱|餐|吃|膳食|营养|主食|菜)")
_EXERCISE_RE = re.compile(r"(运动|锻炼|健身|跑步|瑜伽|训练)")


def normalize_day(token: str) -> str:
    """把 周X / 星期X / 礼拜X / 周天 归一为「周X」。"""
    t = (token or "").strip()
    t = t.replace("星期", "周").replace("礼拜", "周")
    if t == "周天":
        t = "周日"
    return t


def detect_intent(message: str, has_active_task: bool = False) -> Optional[Dict[str, Any]]:
    """规则优先的任务意图识别。

    优先级：取消 > 修改 > 创建（取消/修改都要求存在活跃任务 ——
    "取消了"在没有任务时多半在说别的事，宁可不猜）。
    """
    text = (message or "").strip()
    if not text:
        return None

    # 1) 取消
    if has_active_task and _CANCEL_RE.search(text):
        return {"action": "cancel"}

    # 2) 修改：周几 + 变更动词（如"周二换蒸鱼"）
    if has_active_task:
        day_m = _DAY_TOKEN_RE.search(text)
        if day_m:
            tail = text[day_m.end():]
            verb_m = _CHANGE_VERB_RE.search(tail)
            if verb_m:
                new_content = tail[verb_m.end():].strip(" 。！？!?，,：:;；、")
                return {
                    "action": "modify",
                    "day": normalize_day(day_m.group(0)),
                    "new_content": new_content[:60],
                }

    # 3) 创建：计划名词 +（创建动词 或 时间范围）
    if _PLAN_NOUN_RE.search(text) and (_CREATE_VERB_RE.search(text) or _SCOPE_RE.search(text)):
        return {
            "action": "create",
            "task_type": _task_type_of(text),
            "title": _title_of(text),
            "week": bool(_WEEK_SCOPE_RE.search(text)),
        }
    return None


def _task_type_of(text: str) -> str:
    if _EXERCISE_RE.search(text):
        return "exercise_plan"
    if _DIET_RE.search(text):
        return "diet_plan"
    return "generic"


def _title_of(text: str) -> str:
    """从请求里剥掉敬语与动词前缀，得到可读标题（如"订本周降糖饮食计划"→"本周降糖饮食计划"）。"""
    t = re.sub(r"^\s*(请|帮我|麻烦|我想|我要|想要|给我|帮忙)+\s*", "", text)
    t = re.sub(r"^\s*(制定|订|定做|安排|规划|生成|做|来)+\s*(一份|一个|一张|个|张)?\s*", "", t)
    t = t.strip("。！？!?，,；;、 ")
    return (t or text)[:40]


def fill_items_from_answer(items: List[Dict[str, Any]],
                           answer: str) -> Tuple[List[Dict[str, Any]], bool]:
    """用本轮回答里出现的日程内容回填**空白槽位**（绝不覆盖已有内容）。"""
    if not items or not answer:
        return items, False
    lines = [ln.strip(" \t-•*#>") for ln in answer.splitlines()]
    lines = [ln for ln in lines if ln]
    new_items = [dict(it) for it in items]
    changed = False
    for it in new_items:
        if (it.get("content") or "").strip():
            continue
        day = it.get("key") or ""
        if not day:
            continue
        aliases = {day, day.replace("周", "星期"), day.replace("周", "礼拜")}
        for ln in lines:
            if any(a and a in ln for a in aliases):
                seg = re.split(r"[：:]\s*", ln, maxsplit=1)
                content = (seg[1] if len(seg) == 2 and seg[1].strip() else ln)
                it["content"] = content.strip()[:80]
                changed = True
                break
    return new_items, changed


def _sync_generation(card: Dict[str, Any]) -> Dict[str, Any]:
    """把任务卡当前版本同步到回滚门：旧版本 replace 成新版本，失败则新记录。"""
    payload = json.dumps({
        "task_id": card["task_id"],
        "conversation_id": card.get("conversation_id"),
        "type": card.get("type"),
        "title": card.get("title"),
        "status": card.get("status"),
        "version": card.get("version"),
        "items": card.get("items") or [],
        "note": card.get("note") or "",
    }, ensure_ascii=False)
    meta = {"task_id": card["task_id"], "conversation_id": card.get("conversation_id")}
    old_gen = card.get("generation_id")
    new_id = None
    if old_gen:
        try:
            # 旧版 → replaced（保留审计链），新版 active
            rec = generation_store.replace(old_gen, payload, meta=meta)
            new_id = rec["generation_id"]
        except Exception as e:
            logger.debug("任务卡 replace 失败（旧版或已撤），改记新版本: %s", e)
            # 旧版已被召回/不存在 → 等价于"回滚门已撤下旧版"，直接记新版本
            rec = generation_store.record("task_card", payload,
                                          user_id=card.get("user_id"), meta=meta)
            new_id = rec["generation_id"]
    else:
        rec = generation_store.record("task_card", payload,
                                      user_id=card.get("user_id"), meta=meta)
        new_id = rec["generation_id"]
    return task_card_store.set_generation_id(card["task_id"], new_id)


def _apply_create(user_id: Any, conversation_id: str,
                  intent: Dict[str, Any], answer: str) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    if intent.get("week"):
        items = [{"key": d, "content": "", "done": False} for d in WEEK_DAYS]
    # 用本轮回答预填日程（属于"建卡"这一件事，不另算一次修改、不顶版本号）
    if answer and items:
        items, _ = fill_items_from_answer(items, answer)
    card = task_card_store.create(
        conversation_id=conversation_id, user_id=user_id,
        task_type=intent["task_type"], title=intent["title"], items=items,
    )
    return _sync_generation(card)


def _apply_modify(active: Dict[str, Any], intent: Dict[str, Any]) -> Dict[str, Any]:
    day = intent["day"]
    new_content = intent.get("new_content") or ""
    items = [dict(it) for it in (active.get("items") or [])]
    hit = False
    for it in items:
        if it.get("key") == day:
            if new_content:
                it["content"] = new_content
            it["done"] = False
            hit = True
            break
    if not hit:
        # 卡上没有该日程槽（如非周计划卡）→ 追加一条
        items.append({"key": day, "content": new_content, "done": False})
    card = task_card_store.update(
        active["task_id"], items=items,
        note=f"{day}：{new_content}" if new_content else f"{day} 调整",
    )
    return _sync_generation(card)


def handle_turn(*, user_id: Any = None, conversation_id: str = "",
                message: str = "", answer: str = "") -> Optional[Dict[str, Any]]:
    """对话轮结束后的任务处理入口：返回最新任务卡（或 None）。

    绝不抛出 —— 任务功能是增益，不能打断问答主链路。
    """
    try:
        if not (message or "").strip():
            return None
        conv = (conversation_id or "").strip()
        if not conv:
            # 没有会话就没有"多轮"，无法追踪任务上下文
            return None
        active = task_card_store.active_for_conversation(conv)
        intent = detect_intent(message, has_active_task=active is not None)
        if not intent:
            return None
        action = intent["action"]
        if action == "cancel" and active:
            card = task_card_store.cancel(active["task_id"], note="用户取消")
            return _sync_generation(card)
        if action == "modify" and active:
            return _apply_modify(active, intent)
        if action == "create":
            return _apply_create(user_id, conv, intent, answer)
        return None
    except Exception as e:  # 任务功能绝不影响主链路
        logger.debug("任务卡处理跳过：%s", e)
        return None
