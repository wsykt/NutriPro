# -*- coding: utf-8 -*-
"""用户档案更正的持久化闭环（docs/228）。

问题
----
``context/trust.apply_user_corrections`` 只改本轮上下文里的值：用户说
"我体重改成 62"，这一轮按 62 回答，但下一轮请求带来的档案仍是旧值，
旧值重新进入 A 层 —— 用户每轮都要重说一遍。

边界
----
只把**用户本轮明确陈述**的低风险数值字段（体重/身高/年龄）写回档案：

* 会写：``我体重改成 62``、``我身高 178``、``我今年 31 岁``；
* 绝不写：模型从上下文推断的值、单位换算后的值（斤→kg、米→cm）、
  默认值、以及过敏原/疾病/忌口等高风险字段。

每条写入都带：用户原话（source_text）、产生它的会话与轮次
（conversation_id / turn_ref）、trace id 和操作人，后端在同一事务里
改档案并写 ``profile_correction_log``，旧值留痕、可追溯。

失败不阻断回答
--------------
这里是"锦上添花"的持久化：后端不可用、表缺失或返回错误时，
本模块只记录 trace 与日志并返回 ``status=failed``，本轮回答继续使用
已经在内存里生效的更正值。降级语义见 docs/228。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Iterable, List, Optional

from config.settings import settings

logger = logging.getLogger(__name__)

#: 对话里允许自动落库的字段白名单（必须与 Java 端
#: ``ProfileCorrectionService.WRITABLE_FIELDS`` 保持一致）。
WRITABLE_FIELDS = frozenset({"weight_kg", "height_cm", "age"})

#: 单次最多写回三条（三个白名单字段各一条）。
MAX_CORRECTIONS = len(WRITABLE_FIELDS)


def _trace_id() -> str:
    try:
        from observability.trace import current_trace_id

        return (current_trace_id() or "").strip()
    except Exception:  # pragma: no cover - 观测模块不可用时不应影响主链路
        return ""


def build_turn_ref(conversation_id: str = "", trace_id: str = "") -> str:
    """构造"更正在哪一轮产生"的标识：``conversation_id#trace_id``。"""
    conv = (conversation_id or "adhoc").strip()[:64]
    trace = (trace_id or _trace_id()).strip() or uuid.uuid4().hex[:16]
    return f"{conv}#{trace}"[:96]


def select_persistable(corrections: Optional[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """从 ``apply_user_corrections`` 的产物里挑出可以写库的更正。

    门一（来源）：必须是本轮用户消息，记忆/档案/推导一律不写；
    门二（事实性）：必须是对当前事实的陈述，过去/假设/目标/估算不写；
    门三（未加工）：必须未做单位换算，斤→kg、米→cm 属于模型加工，不写。
    另外字段必须在白名单内。任何一条不满足都不写。

    注意这里**不要求**出现"改"字：用户说"我体重 62kg"同样是对当前事实的
    明确陈述，与"我体重改成 62kg"等价 —— 否则首次填报永远落不了库。
    """
    selected: List[Dict[str, Any]] = []
    for item in corrections or []:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "").strip()
        if field not in WRITABLE_FIELDS:
            continue
        if item.get("source") != "user_message":
            continue
        if not item.get("persistable"):
            continue
        if item.get("converted"):
            # 单位换算后的值不落库：档案里存的是 kg/cm，用户说的是斤/米，
            # 换算属于模型加工，必须由用户确认后再写（docs/228）。
            continue
        if item.get("new") is None:
            continue
        selected.append({"field": field, "value": item.get("new")})
    return selected[:MAX_CORRECTIONS]


def _done(result: Dict[str, Any]) -> Dict[str, Any]:
    """统一写 trace 字段（观测不可用时静默跳过）。"""
    try:
        from observability.trace import add_trace_fields

        add_trace_fields(
            profile_correction_status=result.get("status"),
            profile_correction_written=result.get("written", 0),
            profile_correction_turn=result.get("turnRef"),
            profile_correction_degraded=result.get("degraded", False),
        )
    except Exception:  # pragma: no cover
        pass
    return result


def persist_user_corrections(
    user_id: Any,
    corrections: Optional[Iterable[Dict[str, Any]]],
    *,
    message: str,
    conversation_id: str = "",
    trace_id: str = "",
) -> Dict[str, Any]:
    """把可写的档案更正持久化；任何异常都降级为 ``status=failed``。

    返回的字典同时用于响应 ``_meta.profile_correction`` 与 trace，
    便于排查"这轮为什么写了 / 为什么没写"。
    """
    selected = select_persistable(corrections)
    turn_ref = build_turn_ref(conversation_id, trace_id)

    if not selected:
        return _done({
            "status": "skipped",
            "reason": "no_persistable_correction",
            "written": 0,
            "degraded": False,
            "turnRef": turn_ref,
        })

    if user_id in (None, "", 0, "0"):
        logger.warning("档案更正未落库：缺少有效 user_id（turn=%s）", turn_ref)
        return _done({
            "status": "skipped",
            "reason": "missing_user_id",
            "written": 0,
            "degraded": True,
            "turnRef": turn_ref,
        })

    source_text = (message or "").strip()
    if not source_text:
        # 没有原话就无法留痕，宁可本轮生效、不写库。
        logger.warning("档案更正未落库：缺少来源原话（turn=%s）", turn_ref)
        return _done({
            "status": "skipped",
            "reason": "missing_source_text",
            "written": 0,
            "degraded": True,
            "turnRef": turn_ref,
        })

    if not getattr(settings, "PROFILE_CORRECTION_WRITE_ENABLED", True):
        logger.info("档案更正写库开关关闭，本轮仅在上下文生效（turn=%s）", turn_ref)
        return _done({
            "status": "skipped",
            "reason": "write_disabled",
            "written": 0,
            "degraded": True,
            "turnRef": turn_ref,
        })

    trace = (trace_id or _trace_id()).strip()

    try:
        from connectors.client import invoke
        from connectors.registry import build_wire_params, get as get_connector

        payload: Dict[str, Any] = {
            "user_id": int(user_id),
            "actor_id": int(user_id),
            "corrections": selected,
            "source_text": source_text[:200],
            "conversation_id": (conversation_id or "")[:64],
            "turn_ref": turn_ref,
            "trace_id": trace[:64],
        }
        spec = get_connector("profile_correction")
        # 短超时：这是锦上添花的持久化，不能让后端不健康时把对话拖住 8 秒。
        data = invoke(spec, build_wire_params(spec, payload), timeout=2) or {}
    except Exception as exc:  # noqa: BLE001 - 持久化失败不得带崩本轮回答
        logger.warning("档案更正落库失败，降级为仅本轮生效（turn=%s）：%s", turn_ref, exc)
        return _done({
            "status": "failed",
            "reason": "profile_correction_write_failed",
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "written": 0,
            "degraded": True,
            "turnRef": turn_ref,
        })

    changed = data.get("changed") or []
    rejected = data.get("rejected") or []
    unchanged = data.get("unchanged") or []
    deduplicated = data.get("deduplicated") or []

    if changed:
        status = "written"
    elif rejected:
        # 请求到了后端但被白名单/范围挡下：事实没有写入，包装层不应假装成功。
        status = "rejected"
    else:
        status = "no_change"

    result = {
        "status": status,
        "written": len(changed),
        "changed": changed,
        "rejected": rejected,
        "unchanged": unchanged,
        "deduplicated": deduplicated,
        "degraded": False,
        "turnRef": turn_ref,
    }
    logger.info("档案更正落库: user=%s turn=%s status=%s written=%d rejected=%d",
                user_id, turn_ref, status, len(changed), len(rejected))
    return _done(result)
