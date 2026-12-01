# -*- coding: utf-8 -*-
"""运动建议适配器（exercise）。

复用落点（真实存在）：
- ``agent.exercise_advice.ExerciseAdviceAgent.advise``  周计划生成 + 人群安全提示补齐 + 免责声明
- ``agent.data_tools.user_profile``                     年龄/性别/BMI/人群标签/慢病

模型用量说明同 diet_plan：``advise`` 内部走共享 LLM 路由，token 无法归到任务账本，
输出如实标 ``model_usage.unattributed=true``，不把 0 当免费。

安全边界由 ``services.safety_precautions.ensure_crowd_precautions`` 在
``advise`` 内部确定性补齐，适配器不重复实现，也不删除模型给的 precautions。

本适配器不写库。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, result_block, subject_id,
)

ROLE_ID = "exercise"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from agent.data_tools import user_profile
    from agent.exercise_advice import ExerciseAdviceAgent

    uid = subject_id(inputs, ctx)
    goal = str(inputs.get("goal") or "保持健康")
    preferences = str(inputs.get("preferences") or "")
    profile = user_profile(uid)
    if not profile:
        raise ValueError("user_profile 不可用：缺年龄/BMI/人群标签时不得生成运动建议")

    chronic = inputs.get("chronic_diseases")
    if chronic is None:
        chronic = profile.get("chronic_diseases") or profile.get("chronic_conditions") or []
    if isinstance(chronic, str):
        chronic = [item.strip() for item in chronic.split(",") if item.strip()]

    advice = ExerciseAdviceAgent.advise(
        profile, goal=goal, preferences=preferences, chronic_diseases=list(chronic),
    )

    missing: List[Dict[str, Any]] = []
    if not profile.get("bmi"):
        missing.append({"kind": "profile", "key": "bmi", "reason": "empty_in_profile",
                        "impact": "强度建议只能按人群标签给，不能按体重分层"})

    precautions = advice.get("precautions") or []
    if isinstance(precautions, str):
        precautions = [precautions]

    output = {
        **result_block(
            status="complete" if advice.get("weekly_schedule") else "partial",
            missing=missing,
            issues=[] if advice.get("weekly_schedule") else ["未拿到周计划，只有安全提示"],
            publication_allowed=False,
        ),
        "goal": goal,
        "preferences": preferences,
        "chronic_diseases": list(chronic),
        "weekly_schedule": advice.get("weekly_schedule"),
        "precautions": precautions,
        "advice": advice,
        "source": "agent.exercise_advice.ExerciseAdviceAgent.advise",
        "model_usage": {"tokens": 0, "calls": 1, "unattributed": True},
        "used_purpose": str(inputs.get("usage") or "assist_explanation"),
        "write_performed": False,
    }
    notes = [
        "exercise 调用既有 advise，未做任何持久化",
        "这一次模型调用没有任务级 token 归因（共享路由不带任务上下文）",
    ]
    if chronic:
        notes.append("已把慢病带入安全提示：" + "、".join(str(item) for item in chronic))
    return envelope(ROLE_ID, output, tokens=0, calls=1, notes=notes)
