# -*- coding: utf-8 -*-
"""统一的主体事实加载（按用途给字段白名单）。

为什么要有这一层
----------------
不同链路对"用户是谁"的字段需求不同。此前各链路各读各的（context 读 5 个
档案字段、diet_safety 又各自读档案/记忆），同一份事实被多处读取、口径也容易
漂移。这里把"某用途能看哪些字段、能读哪些记忆类型"收敛成一张显式白名单：

- 白名单之外的字段一律不返回（不靠调用方自觉）；
- 档案与记忆分栏返回，来源在结构上就分得清，供下游标注"依据来自档案还是记忆"；
- 未知用途直接拒绝，避免新增链路时悄悄拿到全量档案。

本批只服务饮食建议链（``PURPOSE_DIET_ADVICE``）；其它链路仍走原有读法，不改。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

PURPOSE_DIET_ADVICE = "diet_advice"

# 用途 → 允许返回的档案字段（canonical key）。
PURPOSE_FIELD_WHITELIST: Dict[str, Tuple[str, ...]] = {
    PURPOSE_DIET_ADVICE: (
        "allergic_foods",
        "chronic_diseases",
        "dietary_restrictions",
        "crowd_type",
        "taste_preference",
    ),
}

# 用途 → 允许读取的已确认记忆类型（与 load_hard_constraints 同口径）。
PURPOSE_MEMORY_KINDS: Dict[str, Tuple[str, ...]] = {
    PURPOSE_DIET_ADVICE: ("constraint", "health"),
}

# 档案字段的历史别名（Java 字段名 / 旧数据 / 中文列名）。
_FIELD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "allergic_foods": ("allergic_foods", "allergicFoods", "allergies",
                       "allergy", "过敏食物"),
    "chronic_diseases": ("chronic_diseases", "chronicDiseases", "diseases",
                         "conditions", "慢病", "基础疾病"),
    "dietary_restrictions": ("dietary_restrictions", "dietaryRestrictions",
                             "饮食禁忌", "忌口"),
    "crowd_type": ("crowd_type", "人群标签"),
    "taste_preference": ("taste_preference", "口味偏好"),
}

_DECLARED_NONE = {"无", "暂无", "没有", "否", "none", "null", "no", "-", "—"}


class SubjectFactError(ValueError):
    """调用错误（未知用途等），不向用户暴露。"""


def _text(value: Any) -> str:
    return str(value or "").strip()


def _first_value(profile: Dict[str, Any], field: str) -> Any:
    for key in _FIELD_ALIASES.get(field, (field,)):
        value = profile.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _field_state(value: Any) -> str:
    if value in (None, "", [], {}):
        return "missing"
    if isinstance(value, str) and value.strip().lower() in _DECLARED_NONE:
        return "declared_none"
    if isinstance(value, (list, tuple)) and len(value) == 1:
        item = _text(value[0]).lower()
        if item in _DECLARED_NONE:
            return "declared_none"
    return "present"


def _memory_facts(uid: str, kinds: Tuple[str, ...], limit: int) -> List[Dict[str, Any]]:
    from memory import store as _store

    rows: List[dict] = []
    for kind in kinds:
        rows.extend(_store.memory_store.list(
            uid, kind=kind, status="active", limit=limit, strict=True,
            confirmation=_store.CONFIRM_CONFIRMED))
    out: List[Dict[str, Any]] = []
    for row in rows:
        out.append({
            "id": row.get("id"),
            "kind": row.get("kind"),
            "content": row.get("content"),
            "status": row.get("status"),
            "confirmation": row.get("confirmation"),
            "created_at": row.get("created_at"),
            "source": "memory",
        })
    return out


def load_subject_facts(subject_id: Any, purpose: str, *,
                       profile_reader=None,
                       memory_limit: int = 1000) -> Dict[str, Any]:
    """按用途加载主体事实（档案字段白名单 + 已确认记忆）。

    ``subject_id`` 必须是服务端确认过的主体（代管场景是代管关系里的被监护人），
    本函数不推断、不补全，也**不**回退到任何 demo 用户。
    """

    fields = PURPOSE_FIELD_WHITELIST.get(str(purpose or ""))
    if fields is None:
        raise SubjectFactError(f"未登记的用途：{purpose!r}")
    kinds = PURPOSE_MEMORY_KINDS.get(str(purpose), ())

    uid = "" if subject_id is None else str(subject_id).strip()
    if not uid or uid in ("0", "None", "none", "null", "anonymous"):
        raise SubjectFactError("subject_id 缺失：事实加载必须由服务端注入主体")

    profile_error = ""
    profile: Optional[Dict[str, Any]] = None
    try:
        if profile_reader is not None:
            profile = profile_reader(subject_id)
        else:
            from agent.data_tools import user_profile
            profile = user_profile(subject_id)
        if profile is not None and not isinstance(profile, dict):
            profile = None
            profile_error = "profile_not_dict"
    except Exception as exc:  # noqa: BLE001 - 读不到要如实标注，不能当作没有
        profile = None
        profile_error = f"{type(exc).__name__}: {str(exc)[:160]}"

    memory_error = ""
    memory_rows: List[Dict[str, Any]] = []
    try:
        memory_rows = _memory_facts(uid, kinds, max(1, int(memory_limit)))
    except Exception as exc:  # noqa: BLE001
        memory_error = f"{type(exc).__name__}: {str(exc)[:160]}"

    projection: Dict[str, Any] = {}
    field_states: Dict[str, Dict[str, Any]] = {}
    missing: List[Dict[str, Any]] = []
    labels = {"allergic_foods": "过敏食物",
              "chronic_diseases": "慢病/基础疾病",
              "dietary_restrictions": "饮食禁忌",
              "crowd_type": "人群标签",
              "taste_preference": "口味偏好"}
    for field in fields:
        value = _first_value(profile or {}, field)
        state = _field_state(value)
        projection[field] = value
        field_states[field] = {"value": value, "state": state,
                               "source": "profile"}
        if state == "missing":
            missing.append({
                "kind": "profile", "key": field, "label": labels.get(field, field),
                "reason": "empty_in_profile",
                "note": "未填写不等于没有，不能据此声称安全或个性化",
            })

    if memory_error:
        missing.append({
            "kind": "memory", "key": "confirmed_memory", "label": "已确认记忆",
            "reason": "memory_unavailable",
            "note": "记忆读取失败：不能假设没有长期约束",
        })

    profile_read_ok = profile is not None and not profile_error
    return {
        "subject_id": uid,
        "purpose": purpose,
        "read_ok": bool(profile_read_ok and not memory_error),
        "profile_read_ok": bool(profile_read_ok),
        "memory_read_ok": not memory_error,
        "error": profile_error or memory_error,
        "fields": field_states,
        "profile": projection if profile_read_ok else {},
        "memory_facts": memory_rows,
        "missing": missing,
        "sources": {
            "profile": "java:/api/internal/tools/user-profile",
            "memory": "memory.store.memory_store.list(confirmation=confirmed)",
        },
    }
