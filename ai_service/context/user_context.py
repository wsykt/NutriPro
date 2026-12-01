# -*- coding: utf-8 -*-
"""用户健康上下文自动推导（注入大模型，用户无需在问题中重复说明）。

本模块是 ``services.mode_router._compute_user_derived_context`` 的**收口版**：
把原本散落在 mode_router 里的 135 行内联推导抽出来，复用 ``context.profile``
与 ``context.health`` 已有的纯函数原语，消除重复数学、并补可观测字段。

设计纪律（与 P2-2 方案一致）
--------------------------
1. **输出逐字不变**：``derive_user_context`` 产出的文本必须与旧实现完全一致，由
   ``tests/unit/test_user_context.py`` 的 golden 比对钉死。任何改动若让文本变化，
   测试会立刻报警 —— 因为 prompt 里这段文字一变，回答分布就会漂。
2. **活动系数从运动推导**：旧实现用 ``recent_exercise`` 推活动系数，而
   ``context.health.derive_health`` 用的是 ``profile.activity_level`` 口径，
   两者不同。**绝不**复用 ``derive_health``，否则 prompt 输出会变。
3. **BMR/TDEE 复用但要精度**：``mifflin_st_jeor(rounded=False)`` 返回未取整的
   BMR —— 旧实现正是先算未取整 BMR 再乘系数得 TDEE、最后取整 BMR。
   若直接用默认（已取整）的 BMR 去乘系数，TDEE 会偶发差 1。因此这里显式传
   ``rounded=False`` 自行取整，既消除重复公式又保住逐字 parity。
   **性别认不出时不猜**：旧写法 ``5 if gender == "男" else -161`` 会把
   unknown / "male" / None 一律按女性公式算，系统性低估约 166 kcal/天。
   现统一为"认不出就不注入该项"。
4. **可观测**：推导出的 bmi/tdee/饮食条目数/运动次数写入 trace（ctx_derived_*），
   用 try/except 包裹，绝不阻断主流程。

P3 上下文可信度分层（docs/204）
------------------------------
``build_user_context_facts`` 把上面这些计算一次性产出为结构化事实，供
``context.trust.ContextEnvelope`` 分层使用；``derive_user_context`` 只是它的
**逐字渲染器**。这样"用户陈述 / 已确认记忆 / 系统推导 / 缺失"可以基于同一份
事实做冲突消解，而不会出现"文本里一套数、分层里另一套数"。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# 复用已落地的纯函数原语（BMI 数学与旧实现逐字一致，已验证）
from context.profile import compute_bmi
from context.health import bmi_band as _bmi_band_cn, mifflin_st_jeor
import logging

logger = logging.getLogger(__name__)

__all__ = [
    "UserContextFacts",
    "activity_factor_from_exercise",
    "build_user_context_facts",
    "derive_user_context",
    "render_user_context",
]


# 活动系数（Mifflin-St Jeor 的常用取值，按近 7 日运动强度分级）
_ACTIVITY_LEVELS: Tuple[Tuple[int, int, float, str], ...] = (
    # (最少次数, 最少分钟, 系数, 文案)  —— 从高到低匹配，先满足高阈值
    (5, 300, 1.725, "高强度运动（每周≥5次且≥300分钟）"),
    (3, 150, 1.55, "中度运动（每周3-4次，约150-299分钟）"),
    (1, 75, 1.375, "低强度运动（每周1-2次或不足150分钟）"),
    (1, 0, 1.2, "久坐为主（有零星运动记录）"),
)
_ACTIVITY_DEFAULT = (1.2, "久坐（基本无运动）")

# 运动数据的完整性状态（与 docs/198 的四态口径一致）
EXERCISE_RECORDS = "records"
EXERCISE_OBSERVED_ZERO = "observed_zero"
EXERCISE_NO_RECORDS = "no_records"
EXERCISE_NOT_COLLECTED = "not_collected"

DIET_RECORDS = "records"
DIET_NO_RECORDS = "no_records"


def activity_factor_from_exercise(recent_exercise: Any) -> Tuple[float, str]:
    """由近 7 日运动记录推导活动系数与文案。

    与 ``context.health.derive_health`` 的 ``profile.activity_level`` 口径不同，
    这里只看运动数据，保证 prompt 输出与旧实现一致。

    Args:
        recent_exercise: 运动汇总字典（可能为空 / 非 dict）。
    Returns:
        (活动系数, 活动水平文案)
    """
    if not isinstance(recent_exercise, dict):
        return _ACTIVITY_DEFAULT
    try:
        sessions = int(recent_exercise.get("total_sessions", 0) or 0)
        duration = int(recent_exercise.get("total_duration_min", 0) or 0)
    except (TypeError, ValueError):
        return _ACTIVITY_DEFAULT
    for min_sessions, min_duration, factor, level in _ACTIVITY_LEVELS:
        if sessions >= min_sessions and duration >= min_duration:
            return factor, level
    # 走到这里说明 sessions == 0（连最低阈值都没满足）—— 仍是默认久坐
    return _ACTIVITY_DEFAULT


@dataclass
class UserContextFacts:
    """一次上下文推导的结构化结果（文本渲染与可信度分层共用）。"""

    gender: Any = None
    age: Any = None
    height: Any = None
    weight: Any = None
    bmi: Optional[float] = None
    bmi_cn: Optional[str] = None
    activity_factor: float = _ACTIVITY_DEFAULT[0]
    activity_level: str = _ACTIVITY_DEFAULT[1]
    bmr: Optional[int] = None
    tdee: Optional[int] = None
    diet_lines: List[str] = field(default_factory=list)
    diet_text: str = ""
    diet_state: str = DIET_NO_RECORDS
    recent_exercise: Dict[str, Any] = field(default_factory=dict)
    exercise_state: str = EXERCISE_NOT_COLLECTED
    exercise_sessions: Optional[int] = None
    exercise_duration_min: Optional[int] = None
    exercise_calories: Optional[int] = None
    exercise_line: str = ""
    missing: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """写入 trace 的元信息（不记录健康正文）。"""
        return {
            "ctx_derived_bmi": round(self.bmi, 1) if isinstance(self.bmi, (int, float)) else "",
            "ctx_derived_tdee": self.tdee if self.tdee is not None else "",
            "ctx_derived_diet_items": len(self.diet_lines),
            "ctx_derived_exercise_sessions": (
                self.exercise_sessions if self.exercise_sessions is not None else ""),
            "ctx_derived_missing": ",".join(self.missing)[:200],
            "ctx_exercise_state": self.exercise_state,
            "ctx_diet_state": self.diet_state,
        }


def _exercise_state(recent_exercise: Any) -> str:
    """把运动汇总的形状转成四态（不把"没取到"写成"0 次"）。"""
    if not isinstance(recent_exercise, dict):
        return EXERCISE_NOT_COLLECTED
    if recent_exercise.get("note") is not None:
        return EXERCISE_NO_RECORDS
    has_observation = any(
        k in recent_exercise
        for k in ("total_sessions", "total_duration_min", "total_calories_burned"))
    if not has_observation:
        return EXERCISE_NOT_COLLECTED
    try:
        sessions = int(recent_exercise.get("total_sessions", 0) or 0)
    except (TypeError, ValueError):
        return EXERCISE_NOT_COLLECTED
    return EXERCISE_OBSERVED_ZERO if sessions == 0 else EXERCISE_RECORDS


def build_user_context_facts(**kwargs) -> UserContextFacts:
    """根据用户已设置的身高/体重/年龄/性别/今日饮食/近期运动，产出结构化事实。"""
    # ---------- 1) 合并画像（兼容 user_profile / health_snapshot.profile / today_body_metrics） ----------
    up = kwargs.get("user_profile", {}) or {}
    hs = kwargs.get("health_snapshot", {}) or {}
    profile = hs.get("profile", {}) if isinstance(hs, dict) else {}
    if not profile:
        profile = up
    metrics = hs.get("today_body_metrics", {}) if isinstance(hs, dict) else {}

    facts = UserContextFacts()
    facts.gender = profile.get("gender")
    facts.age = profile.get("age")
    facts.height = (profile.get("height_cm") or profile.get("height")
                    or metrics.get("height_cm"))
    facts.weight = (profile.get("weight_kg") or profile.get("weight")
                    or metrics.get("weight_kg"))
    bmi = profile.get("bmi") or metrics.get("bmi")

    # ---------- 2) BMI（复用 context.profile.compute_bmi，与旧内联逐字一致） ----------
    if not bmi and facts.height and facts.weight:
        bmi = compute_bmi(facts.height, facts.weight)
    if bmi:
        try:
            bmi = float(bmi)
        except (TypeError, ValueError):
            bmi = None
    facts.bmi = bmi
    facts.bmi_cn = _bmi_band_cn(bmi) if bmi else None

    # ---------- 3) 每日热量需求（Mifflin-St Jeor BMR × 活动系数） ----------
    recent_exercise = kwargs.get("recent_exercise") or hs.get("recent_exercise") or {}
    today_diet = kwargs.get("today_diet") or hs.get("today_diet")
    today_diet_total = kwargs.get("today_diet_total") or hs.get("today_diet_total") or {}

    activity_factor, activity_level = activity_factor_from_exercise(recent_exercise)
    facts.activity_factor = activity_factor
    facts.activity_level = activity_level

    bmr, tdee = None, None
    try:
        if facts.height and facts.weight and facts.age:
            h, w, a = float(facts.height), float(facts.weight), int(facts.age)
            # 取未取整 BMR：先乘活动系数得 TDEE，再自行取整 BMR（保逐字 parity）
            bmr_raw = mifflin_st_jeor(facts.gender, a, h, w, raw=True)
            if bmr_raw is not None:
                tdee = round(bmr_raw * activity_factor)
                bmr = round(bmr_raw)
    except (TypeError, ValueError):
        pass
    facts.bmr = bmr
    facts.tdee = tdee

    # ---------- 4) 今日饮食快照 ----------
    diet_lines = []
    if isinstance(today_diet, list) and today_diet:
        for meal in today_diet:
            if not isinstance(meal, dict):
                continue
            mt = meal.get("meal_type", "")
            foods = meal.get("foods") or []
            food_names = []
            for f in foods:
                if not isinstance(f, dict):
                    continue
                nm = f.get("food_name", "")
                w = f.get("eat_weight_g")
                food_names.append(f"{nm}{w if w is not None else ''}g".replace("gg", "g"))
            cal = meal.get("meal_calories_kcal")
            coverage = meal.get("coverage") if isinstance(meal.get("coverage"), dict) else {}
            suffix = ""
            if cal is not None:
                suffix = f"（约{cal}kcal"
                if coverage:
                    suffix += "，数据完整" if coverage.get("complete") is True else "，部分数据缺失"
                suffix += "）"
            diet_lines.append(
                f"{mt}：{'、'.join(food_names) if food_names else '（未记录明细）'}" + suffix
            )
    diet_total_present = False
    if today_diet_total and isinstance(today_diet_total, dict):
        tc = today_diet_total.get("total_calories_kcal")
        tp = today_diet_total.get("total_protein_g")
        tcar = today_diet_total.get("total_carb_g")
        tf = today_diet_total.get("total_fat_g")
        if tc is not None:
            diet_total_present = True
            unknown = "未知"
            line = (
                f"今日合计（服务端实算）：{tc}kcal ｜ 蛋白质{unknown if tp is None else tp}g ｜ "
                f"碳水{unknown if tcar is None else tcar}g ｜ 脂肪{unknown if tf is None else tf}g"
            )
            coverage = today_diet_total.get("coverage")
            if isinstance(coverage, dict) and coverage:
                line += " ｜ " + (
                    "数据完整" if coverage.get("complete") is True else "部分数据缺失（缺失项未补 0）"
                )
            calculation = today_diet_total.get("calculation")
            if isinstance(calculation, dict) and calculation.get("calc_version"):
                line += f" ｜ 计算版本{calculation['calc_version']}"
            diet_lines.append(line)
    facts.diet_lines = diet_lines
    facts.diet_text = "\n    ".join(diet_lines) if diet_lines else "今日暂无饮食记录"
    facts.diet_state = DIET_RECORDS if diet_lines else DIET_NO_RECORDS

    # ---------- 5) 近7日运动汇总 ----------
    facts.recent_exercise = recent_exercise if isinstance(recent_exercise, dict) else {}
    facts.exercise_state = _exercise_state(recent_exercise)
    if isinstance(recent_exercise, dict) and recent_exercise.get("note") is None:
        facts.exercise_sessions = recent_exercise.get("total_sessions", 0)
        facts.exercise_duration_min = recent_exercise.get("total_duration_min", 0)
        facts.exercise_calories = recent_exercise.get("total_calories_burned", 0)
        facts.exercise_line = (
            f"近7日运动：{facts.exercise_sessions}次，共"
            f"{facts.exercise_duration_min}分钟，约消耗"
            f"{facts.exercise_calories}kcal"
        )
    else:
        facts.exercise_line = "近7日运动：暂无运动记录"

    # ---------- 6) 缺失留痕（供分层显式表达，不用于补数） ----------
    if not facts.height:
        facts.missing.append("height_cm")
    if not facts.weight:
        facts.missing.append("weight_kg")
    if facts.age is None:
        facts.missing.append("age")
    if not facts.gender:
        facts.missing.append("gender")
    if facts.bmi is None:
        facts.missing.append("bmi")
    if facts.bmr is None:
        facts.missing.append("bmr")
    if facts.tdee is None:
        facts.missing.append("tdee")

    # ---------- 7) 可观测：模型读到了哪些推导上下文 ----------
    try:
        from observability import add_trace_fields
        add_trace_fields(**facts.to_dict())
    except Exception:
        logger.debug("上下文 trace 留痕失败（不影响主流程）")
        # 可观测绝不阻断主流程
        pass

    return facts


def render_user_context(facts: UserContextFacts) -> str:
    """把结构化事实渲染成**与旧实现逐字一致**的文本。"""
    gender_txt = facts.gender or "未知"
    age_txt = f"{facts.age}岁" if facts.age is not None else "未知"
    hw_txt = (f"身高{facts.height}cm，体重{facts.weight}kg"
              if facts.height and facts.weight else "身高/体重未记录")
    info = [f"基本信息：{gender_txt}，{age_txt}，{hw_txt}"]
    if facts.bmi:
        info.append(f"BMI={facts.bmi}（{facts.bmi_cn}）")
    if facts.tdee:
        info.append(
            f"每日热量需求：基础代谢BMR≈{facts.bmr}kcal，活动水平为「{facts.activity_level}」"
            f"（活动系数{facts.activity_factor}），每日维持热量≈{facts.tdee}kcal"
        )
    info.append(f"今日饮食：\n    {facts.diet_text}")
    info.append(facts.exercise_line)
    return "\n".join(info)


def derive_user_context(**kwargs) -> str:
    """根据用户已设置的身高/体重/年龄/性别/今日饮食/近期运动，自动推导并装配文本。

    返回一段可直接拼入 prompt 的自然语言文本。**输出必须与旧实现逐字一致**。
    """
    return render_user_context(build_user_context_facts(**kwargs))
