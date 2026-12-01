# -*- coding: utf-8 -*-
"""健康上下文**推导**：从已有字段推出建议里真正要用的量。

为什么要有"推导"这一步
----------------------
上游给的原始档案里没有下面这些东西，但它们直接决定建议是否成立：

============================  ==========================================
推导项                         为什么必须有
============================  ==========================================
BMR（基础代谢率）              没有它就算不出"该吃多少"；上游算了但不一定下发
活动系数与目标热量              同样的身高体重，久坐与健身的目标差 500+ kcal
BMI 分级                       同样的 BMI，人群不同解读不同（孕妇不能按普通标准）
特殊人群标记                    决定要不要走人群禁忌与更保守的建议口径
============================  ==========================================

推导的纪律
----------
**缺参数就返回 None，不猜。** 用默认值硬凑（比如身高缺失时按 170 算）会产出
一个看起来合理、实际上与该用户无关的数字，而且没有任何迹象表明它是凑出来的。
宁可让下游看到"这项没有"，也不要给一个编造的数。

另外：**推导结果要标注来源**（``sources``）—— 是上游给的还是本地算的，
决定了出问题时该找谁。
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from local_fallback_engine import is_special_crowd

logger = logging.getLogger(__name__)

# 活动系数（Mifflin-St Jeor 的常用取值）
ACTIVITY_FACTORS: Dict[str, float] = {
    "久坐": 1.2, "sedentary": 1.2,
    "轻度": 1.375, "light": 1.375,
    "中度": 1.55, "moderate": 1.55,
    "高度": 1.725, "active": 1.725,
    "极高": 1.9, "very_active": 1.9,
}
DEFAULT_ACTIVITY = "轻度"

# ---------------------------------------------------------------------------
# BMI 分级 —— **唯一事实源**
# ---------------------------------------------------------------------------
# ⚠️ 这张表必须与知识库模板生成脚本
# ``scripts/archive/generate_kb_templates.py::BMI_RANGES`` 逐字保持一致。
#
# 为什么这件事值得单独写一段警告：BMI 档位 id 是知识库**元数据硬过滤**的键 ——
# ``mode_router._extract_crowd_and_goal`` 用它决定模板存到哪个档，
# ``kb_dedup_service._extract_crowd_and_goal`` 用它决定从哪个档里检索。
# 两处阈值一旦漂移（改造前正是 4 档 vs 5 档、`<=24` vs `<24` 并存），
# 后果不是报错，而是**存得进去却永远检索不到** —— 一条静默故障。
#
# 判据取"<上界"，即 24.0 属于"偏高"、28.0 属于"超高"（与 KB 的
# ``18.5-24`` / ``24-28`` 半开区间写法一致，也与前端 `bodyMetrics.ts` 对齐）。
BMI_BANDS: Tuple[Tuple[float, str, str], ...] = (
    (18.5, "very_low", "过低"),
    (20.0, "low", "偏低"),
    (24.0, "normal", "正常"),
    (28.0, "high", "偏高"),
    (float("inf"), "very_high", "超高"),
)

# 各档位的展示用区间串（与 BMI_BANDS 同一处维护，避免"分级在一处、区间写在另一处"）
BMI_BAND_RANGES: Dict[str, str] = {
    "very_low": "<18.5",
    "low": "18.5-19.9",
    "normal": "20-23.9",
    "high": "24-27.9",
    "very_high": "≥28",
}

# 这些人群不能套用成人 BMI 标准。
# 口径已收敛到 ``local_fallback_engine.SPECIAL_CROWDS``（短名），
# 判定统一走 ``is_special_crowd``（先归一再比对），此处不再维护第二份词表。

# ---------------------------------------------------------------------------
# 性别归一化 —— **唯一事实源**
# ---------------------------------------------------------------------------
# 改造前存在三种互不一致的判据：
#   1. ``context.health.mifflin_st_jeor``：白名单判定，未知性别返回 None（不猜）；
#   2. ``context.user_context``：``5 if gender == "男" else -161`` ——
#      除"男"以外的**一切**（含 unknown / None / "male"）都按女性公式算；
#   3. ``services.nutrition_calc.calc_bmr``：另一份只认 男/male/m 的白名单。
# 第 2 种会把未知性别用户的 BMR 系统性低估约 166 kcal（5 − (−161)），
# 进而让每日目标热量偏低。统一为"认得出就归一，认不出返回 None 不猜"。
_GENDER_ALIASES: Dict[str, str] = {
    "male": "male", "m": "male", "男": "male", "男性": "male", "男生": "male",
    "1": "male", "man": "male",
    "female": "female", "f": "female", "女": "female", "女性": "female",
    "女生": "female", "0": "female", "2": "female", "woman": "female",
}


def normalize_gender(gender: Any) -> Optional[str]:
    """性别归一为 ``"male"`` / ``"female"``；认不出返回 ``None``（不猜）。

    返回 Optional 而不是抛异常，是为了让两类调用方各取所需：
    推导层（``derive_health``）拿到 None 就跳过该项；计算器
    （``nutrition_calc.calc_bmr``）拿到 None 再按自己的契约抛 ValueError。
    """
    if gender is None:
        return None
    g = str(gender).strip().lower()
    if not g:
        return None
    return _GENDER_ALIASES.get(g)


@dataclass
class HealthDerivation:
    """推导结果（值 + 来源 + 缺什么）。"""

    values: Dict[str, Any] = field(default_factory=dict)
    sources: Dict[str, str] = field(default_factory=dict)   # 字段 → "upstream"/"derived"
    missing: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ctx_health_derived": ",".join(sorted(self.values))[:200],
            "ctx_health_missing": ",".join(self.missing)[:200],
        }


def mifflin_st_jeor(gender: Any, age: Any, height_cm: Any, weight_kg: Any,
                    raw: bool = False) -> Optional[float]:
    """Mifflin-St Jeor 公式算 BMR（kcal/天）。参数不全时返回 None。

    男：10×体重 + 6.25×身高 − 5×年龄 + 5
    女：10×体重 + 6.25×身高 − 5×年龄 − 161

    Args:
        raw: 返回未取整的原值。默认 ``False``（保留 1 位小数，既有行为）；
            传 ``True`` 供调用方先乘活动系数算 TDEE 再自行取整 ——
            避免"拿一个已舍入的 BMR 再去乘系数"引入的 ±1 误差。

    性别未知时返回 ``None``——**不猜**。历史上出现过"非男即女"的写法，
    会把未知性别用户一律按女性公式算，系统性低估约 166 kcal/天。
    """
    try:
        a = float(age)
        h = float(height_cm)
        w = float(weight_kg)
    except (TypeError, ValueError):
        return None
    if min(a, h, w) <= 0:
        return None
    g = normalize_gender(gender)
    if g is None:
        return None      # 性别未知不猜
    base = 10 * w + 6.25 * h - 5 * a
    base = base + 5 if g == "male" else base - 161
    return base if raw else round(base, 1)


def bmi_band_pair(bmi: Any) -> Tuple[Optional[str], Optional[str]]:
    """BMI 分级，返回 ``(band_id, 中文标签)``；无法判定时返回 ``(None, None)``。

    这是全项目 BMI 分级的唯一实现，其余模块一律委托到此处。
    """
    try:
        v = float(bmi)
    except (TypeError, ValueError):
        return (None, None)
    if v <= 0:
        return (None, None)
    for upper, band_id, label in BMI_BANDS:
        if v < upper:
            return (band_id, label)
    return (None, None)


def bmi_band(bmi: Any) -> Optional[str]:
    """BMI 中文分级标签（``过低/偏低/正常/偏高/超高``）。"""
    return bmi_band_pair(bmi)[1]


def bmi_band_id(bmi: Any) -> Optional[str]:
    """BMI 分级英文 id（``very_low/low/normal/high/very_high``），与知识库档位 id 一致。"""
    return bmi_band_pair(bmi)[0]


def derive_health(profile: Optional[Dict[str, Any]]) -> HealthDerivation:
    """从档案推导 BMR / 目标热量 / BMI 分级 / 特殊人群标记。"""
    out = HealthDerivation()
    p = profile or {}
    if not isinstance(p, dict):
        return out

    crowd = str(p.get("crowd_type") or "").strip()
    gender = p.get("gender")
    age, height, weight = p.get("age"), p.get("height_cm"), p.get("weight_kg")
    bmi = p.get("bmi")
    bmr = p.get("bmr")

    if bmr not in (None, "", 0):
        out.values["bmr"] = bmr
        out.sources["bmr"] = "upstream"
    else:
        computed = mifflin_st_jeor(gender, age, height, weight)
        if computed is not None:
            out.values["bmr"] = computed
            out.sources["bmr"] = "derived"
        else:
            out.missing.append("bmr")

    activity = str(p.get("activity_level") or DEFAULT_ACTIVITY).strip()
    factor = ACTIVITY_FACTORS.get(activity, ACTIVITY_FACTORS[DEFAULT_ACTIVITY])
    if "bmr" in out.values:
        try:
            out.values["target_kcal"] = round(float(out.values["bmr"]) * factor)
            out.sources["target_kcal"] = "derived"
            out.values["activity_level"] = activity
        except (TypeError, ValueError):
            out.missing.append("target_kcal")

    band = bmi_band(bmi)
    if band:
        out.values["bmi_band"] = band
        out.sources["bmi_band"] = "derived"
    else:
        out.missing.append("bmi_band")

    # 特殊人群：不套成人 BMI 标准，且必须走人群禁忌
    if crowd and is_special_crowd(crowd):
        out.values["special_crowd"] = crowd
        out.sources["special_crowd"] = "derived"

    return out


def render_health_block(derivation: HealthDerivation) -> str:
    """把推导结果渲染成可注入文本。无内容时返回空串。"""
    d = derivation
    lines: List[str] = []
    if "bmr" in d.values:
        tag = "上游" if d.sources.get("bmr") == "upstream" else "推算"
        lines.append(f"基础代谢：{d.values['bmr']} kcal（{tag}）")
    if "target_kcal" in d.values:
        lines.append(f"每日目标热量：约 {d.values['target_kcal']} kcal"
                     f"（活动水平：{d.values.get('activity_level', DEFAULT_ACTIVITY)}）")
    if "bmi_band" in d.values:
        lines.append(f"BMI 分级：{d.values['bmi_band']}")
    if "special_crowd" in d.values:
        lines.append(f"特殊人群：{d.values['special_crowd']}"
                     f"（不适用成人 BMI 分级，需按人群标准单独判断）")
    if not lines:
        return ""
    return "【健康推导】\n" + "\n".join(lines)
