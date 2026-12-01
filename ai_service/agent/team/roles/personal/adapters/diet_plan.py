# -*- coding: utf-8 -*-
"""食谱与配餐适配器（diet_plan）。

复用落点（真实存在）：
- ``agent.diet_plan.DietPlanAgent.generate``   方案生成 + 过敏/禁忌的确定性裁剪
- ``agent.data_tools.user_profile``            仅在缺 context 事实时回读档案
- ``agent.base.BaseAgent.add_disclaimer``      统一免责声明

事实交接：优先消费上游 ``context`` 的结构化输出（``subject_facts``：档案白名单
字段 + 已确认记忆），不再只靠 ``profile_digest`` 指纹；只有事实缺失时才回读一次
档案，避免下游与安全判定看到不一致的档案快照。

模型用量说明：``generate`` 内部走 ``BaseAgent.chat_json`` → 共享 LLM 路由，而该
路由不携带任务上下文（docs/265 M08），本次调用的 token 无法归到任务账本。适配器
如实记 ``model_usage.unattributed=true`` / ``tokens=0`` / ``calls=1``，并在 notes
里写明"这一次的花费没有被记账"，不把 0 当成免费。

已有回退行为照旧继承（模型返回空时 ``generate`` 用 DEFAULT_MEALS 兜底），适配器
不复制也不改写这套逻辑；输出里只标 ``source``，不声称方案一定来自模型。

本适配器不写库、不做任何持久化。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, result_block, subject_id,
)

ROLE_ID = "diet_plan"


def _digest(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _facts_profile(facts: Any) -> Dict[str, Any]:
    """从 context 的结构化事实里取档案值（白名单已在上游裁过）。"""

    if not isinstance(facts, dict):
        return {}
    profile = facts.get("profile")
    if not isinstance(profile, dict):
        return {}
    return {key: value for key, value in profile.items()
            if value not in (None, "", [], {})}


def _facts_missing(facts: Any) -> List[Dict[str, Any]]:
    if not isinstance(facts, dict):
        return []
    return [dict(item) for item in (facts.get("missing") or [])
            if isinstance(item, dict)]


def _facts_ref(facts: Any) -> Dict[str, Any]:
    """只留可审计摘要，避免把整份事实重复写进候选产物。"""

    if not isinstance(facts, dict):
        return {"used": False}
    fields = facts.get("fields") or {}
    return {
        "used": True,
        "subject_id": facts.get("subject_id"),
        "purpose": facts.get("purpose"),
        "digest": _digest(facts),
        "profile_read_ok": bool(facts.get("profile_read_ok")),
        "memory_read_ok": bool(facts.get("memory_read_ok")),
        "fields": {key: (item or {}).get("state")
                   for key, item in fields.items() if isinstance(item, dict)},
        "memory_count": len(facts.get("memory_facts") or []),
    }


# 本轮模型替身：服务端固定候选模板（不是模型输出，也不代表模型质量）。
# 候选刻意保留常见过敏原（牛奶/鸡蛋/豆制品），交给服务端安全规则判定，
# 避免在生成阶段静默替换或"看起来安全"。
_STUB_BASIS = "server_stub_fixture_per_portion_v1"
_REAL_BASIS = "agent.diet_plan.DietPlanAgent.generate"

_ALLERGY_KEYS = ("allergic_foods", "allergicFoods", "allergies")
_RESTRICTION_KEYS = ("dietary_restrictions", "dietaryRestrictions")
_STUB_MEALS = (
    ("早餐", [
        {"food": "全麦面包", "portion": "50克（1片）", "weight_g": 50,
         "nutrients": {"calorie": 123.0, "protein": 5.0,
                       "fat": 1.7, "carb": 23.0}},
        {"food": "鸡蛋", "portion": "1个（约50克）", "weight_g": 50,
         "nutrients": {"calorie": 72.0, "protein": 6.3,
                       "fat": 4.8, "carb": 0.6}},
        {"food": "牛奶", "portion": "250毫升", "weight_g": 250,
         "nutrients": {"calorie": 135.0, "protein": 7.5,
                       "fat": 7.5, "carb": 12.0}},
    ]),
    ("午餐", [
        {"food": "糙米饭", "portion": "150克", "weight_g": 150,
         "nutrients": {"calorie": 174.0, "protein": 3.9,
                       "fat": 1.2, "carb": 36.0}},
        {"food": "清蒸鸡胸肉", "portion": "120克", "weight_g": 120,
         "nutrients": {"calorie": 159.6, "protein": 26.6,
                       "fat": 5.8, "carb": 0.0}},
        {"food": "西兰花", "portion": "150克", "weight_g": 150,
         "nutrients": {"calorie": 51.0, "protein": 4.2,
                       "fat": 0.6, "carb": 10.2}},
    ]),
    ("晚餐", [
        {"food": "杂粮饭", "portion": "100克", "weight_g": 100,
         "nutrients": {"calorie": 120.0, "protein": 3.2,
                       "fat": 0.9, "carb": 25.0}},
        {"food": "豆腐", "portion": "150克", "weight_g": 150,
         "nutrients": {"calorie": 126.0, "protein": 12.2,
                       "fat": 7.4, "carb": 3.0}},
        {"food": "菠菜", "portion": "150克", "weight_g": 150,
         "nutrients": {"calorie": 34.5, "protein": 3.9,
                       "fat": 0.5, "carb": 5.7}},
    ]),
)


def _stub_candidates() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for meal, items in _STUB_MEALS:
        for item in items:
            out.append({
                "candidate_id": f"c{len(out) + 1}",
                "meal": meal,
                "food": item["food"],
                "portion": item["portion"],
                "weight_g": item["weight_g"],
                "nutrients": dict(item["nutrients"]),
                "basis": _STUB_BASIS,
            })
    return out


def _stub_run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None) -> Dict[str, Any]:
    """确定性候选（不调用模型、不做安全判定）。

    事实来自 context 步骤的结构化输出；缺了也不自行读档案，照实标 used=false，
    让上游/安全判定决定如何声明限制。
    """

    subject_id(inputs, ctx)  # 必须由分派凭据注入主体，缺失即失败
    goal = str(inputs.get("goal") or "").strip() or "均衡饮食"
    facts = inputs.get("subject_facts")
    candidates = _stub_candidates()
    output = {
        **result_block(
            status="complete",
            missing=_facts_missing(facts),
            issues=[],
            publication_allowed=False,
        ),
        "goal": goal,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "candidate_basis": _STUB_BASIS,
        "source": "model_stub:deterministic_v1",
        "subject_facts": _facts_ref(facts),
        "model_usage": {"tokens": 0, "calls": 0,
                        "unattributed": False, "stub": True},
        "self_reported_safety": None,
        "write_performed": False,
        "used_purpose": str(inputs.get("usage") or "diet_advice"),
    }
    notes = [
        "本轮为模型替身：calls=0、tokens=0，模型质量记 NOT_RUN",
        "候选未经服务端安全判定，不得直接当作可执行建议或写入记录",
        "未写库、未自动替换任何用户已选食物",
    ]
    if facts:
        notes.append("已消费 context 的结构化事实（档案+已确认记忆），不再只传指纹")
    else:
        notes.append("未收到 context 事实：候选生成不自行补读档案")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _profile_text(profile: Dict[str, Any], keys: tuple) -> str:
    """Java 档案字段名是 ``allergic_foods``；旧数据/测试里可能叫 ``allergies``。"""

    for key in keys:
        value = profile.get(key)
        if value not in (None, "", [], {}):
            return str(value).strip()
    return ""


def _field_filled(value: str) -> bool:
    """只有空串才算"没填"；"无/暂无/否"是明确回答，不算缺项。"""

    return bool(str(value or "").strip())


def _plan_candidates(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把模型的 ``daily_plan`` 展开成逐条候选。

    只透传模型确实给出的字段：没有 ``nutrients`` 就不构造，
    避免用份量臆造营养数据（服务端营养汇总会因此标为不完整）。
    """

    out: List[Dict[str, Any]] = []
    for meal, items in (plan.get("daily_plan") or {}).items():
        if not isinstance(items, list):
            continue
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            food = str(item.get("food") or "").strip()
            if not food:
                continue
            candidate: Dict[str, Any] = {
                "candidate_id": f"{meal}-{index + 1}",
                "meal": meal,
                "food": food,
                "portion": str(item.get("portion") or "").strip(),
                "basis": _REAL_BASIS,
            }
            weight = item.get("weight_g")
            if isinstance(weight, (int, float)) and not isinstance(weight, bool):
                candidate["weight_g"] = weight
            nutrients = item.get("nutrients")
            if isinstance(nutrients, dict) and nutrients:
                candidate["nutrients"] = dict(nutrients)
            out.append(candidate)
    return out


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    if inputs.get("model_stub") is True:
        return _stub_run(inputs, ctx)

    from agent.base import BaseAgent
    from agent.diet_plan import DietPlanAgent

    uid = subject_id(inputs, ctx)
    goal = str(inputs.get("goal") or "").strip()
    facts = inputs.get("subject_facts")
    profile = _facts_profile(facts)
    if not profile and not isinstance(facts, dict):
        # 只有"完全没收到 context 事实"时才回读档案（保持旧行为）；
        # 事实存在但档案读取失败时不得再读，否则与安全判定口径不一致。
        from agent.data_tools import user_profile
        profile = user_profile(uid)

    if not profile:
        # 没有档案就不知道过敏/禁忌，生成再"安全"的配餐也可能踩雷
        raise ValueError("user_profile 不可用：缺过敏/禁忌信息时不得生成配餐方案")

    # 缺项按字段逐条点名：只填了"饮食禁忌"不代表过敏信息也存在。
    missing: List[Dict[str, Any]] = _facts_missing(facts)
    if not missing:
        if not _field_filled(_profile_text(profile, _ALLERGY_KEYS)):
            missing.append({"kind": "profile", "key": "allergic_foods",
                            "reason": "empty_in_profile"})
        if not _field_filled(_profile_text(profile, _RESTRICTION_KEYS)):
            missing.append({"kind": "profile", "key": "dietary_restrictions",
                            "reason": "empty_in_profile"})

    plan = DietPlanAgent.generate(profile, goal)
    candidates = _plan_candidates(plan)
    disclaimer = BaseAgent.add_disclaimer("")

    output = {
        **result_block(
            status="complete",
            missing=missing,
            issues=[],
            publication_allowed=False,
        ),
        "goal": plan.get("goal"),
        "plan": plan,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "candidate_basis": _REAL_BASIS,
        "subject_facts": _facts_ref(facts),
        "avoided_foods": plan.get("avoided_foods") or [],
        "replaced_foods": plan.get("replaced_foods") or [],
        "disclaimer": disclaimer,
        "source": _REAL_BASIS,
        "model_usage": {"tokens": 0, "calls": 1, "unattributed": True},
        "used_purpose": str(inputs.get("usage") or "assist_explanation"),
        "write_performed": False,
    }
    notes = [
        "diet_plan 调用既有 generate，未做任何持久化",
        "这一次模型调用没有任务级 token 归因（共享路由不带任务上下文）",
    ]
    if plan.get("avoided_foods"):
        notes.append("已按过敏/禁忌剔除：" + "、".join(plan["avoided_foods"]))
    return envelope(ROLE_ID, output, tokens=0, calls=1, notes=notes)
