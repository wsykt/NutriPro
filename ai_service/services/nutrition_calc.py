# -*- coding: utf-8 -*-
"""
完整营养素计算器（纯计算，无 I/O、不依赖 LLM、不连数据库）
=============================================================
食物数据库营养素字段固定为：
    热量(千卡 calorie)、蛋白质(g protein)、碳水(g carb)、脂肪(g fat)、
    膳食纤维(g diet_fiber)、GI值(gi_value)、钙(mg calcium)、
    叶酸(µg folic_acid)、DHA(mg dha)

提供能力：
    - calc_bmr / calc_bmi / bmi_level / calc_tdee
    - sum_nutrients / per_100g
    - daily_limits（参照《中国居民膳食指南2022》建议值）
    - check_intake（摄入达标/超标判定）

所有函数均为纯函数：只做数值计算，不读写文件、不访问网络。
"""

from __future__ import annotations
from typing import Dict, List, Union

# 营养素字段显示名（中文，用于判定结果展示）
NUTRIENT_NAMES: Dict[str, str] = {
    "calorie": "热量(千卡)",
    "protein": "蛋白质(g)",
    "carb": "碳水(g)",
    "fat": "脂肪(g)",
    "diet_fiber": "膳食纤维(g)",
    "gi_value": "GI值",
    "calcium": "钙(mg)",
    "folic_acid": "叶酸(µg)",
    "dha": "DHA(mg)",
}

# 活动系数（与体力活动水平对应）
# 活动水平别名 → 规范键。**系数值不在这里定义** —— 统一走
# context.health.ACTIVITY_FACTORS（唯一事实源，同时含中英文键与 5 档）。
# 曾经这里自带一份只有 4 档的 ACTIVITY_FACTORS，导致同一输入
# "极高/very_active" 在本模块直接 ValueError、在 context.health 却按 1.9 计算。
ACTIVITY_ALIASES: Dict[str, str] = {
    "sedentary": "sedentary", "久坐": "sedentary",
    "light": "light", "轻度": "light",
    "moderate": "moderate", "中度": "moderate",
    # 规范键沿用 Mifflin 惯例的 active（本模块历史上写作 intense，一并收敛）
    "active": "active", "intense": "active", "高强度": "active", "高度": "active",
    "heavy": "active", "high": "active",
    "very_active": "very_active", "极高": "very_active",
}


def _normalize_gender(gender: str) -> str:
    """性别归一化：male/female（或 男/女）

    判据已**下沉**到 ``context.health.normalize_gender``（全项目唯一事实源）。
    这里保留薄封装只为守住本模块的既有契约：认不出性别时**抛 ValueError**
    —— ``calc_bmr`` 的调用方依赖这个错误语义，不能悄悄改成返回 None。
    """
    from context.health import normalize_gender

    g = normalize_gender(gender)
    if g is None:
        raise ValueError(f"未知性别: {gender}，请使用 male/female 或 男/女")
    return g


def _validate_positive(value: Union[int, float], name: str) -> None:
    if value is None or value <= 0:
        raise ValueError(f"{name} 必须为正数，收到: {value!r}")


# ============================================================
# 一、基础代谢率 / BMI / 能量消耗
# ============================================================

def calc_bmr(weight_kg: float, height_cm: float, age: int, gender: str) -> float:
    """基础代谢率 BMR（Mifflin-St Jeor 公式）

    男：10×体重 + 6.25×身高 − 5×年龄 + 5
    女：10×体重 + 6.25×身高 − 5×年龄 − 161

    公式实现委托 ``context.health.mifflin_st_jeor``（唯一事实源），
    这里传 ``raw=True`` 以保留未取整精度（本模块的既有契约：
    返回的 BMR 不取整，由调用方决定展示精度）。
    """
    from context.health import mifflin_st_jeor

    _validate_positive(weight_kg, "weight_kg")
    _validate_positive(height_cm, "height_cm")
    if age is None or age <= 0:
        raise ValueError("age 必须为正数")
    bmr = mifflin_st_jeor(gender, age, height_cm, weight_kg, raw=True)
    if bmr is None:            # 性别认不出 —— 保留本模块"抛错"的契约
        _normalize_gender(gender)
        raise ValueError(f"无法计算 BMR：参数不合法（gender={gender!r}）")
    return bmr


def calc_bmi(weight_kg: float, height_cm: float) -> float:
    """体质指数 BMI = 体重(kg) / 身高(m)²"""
    _validate_positive(weight_kg, "weight_kg")
    _validate_positive(height_cm, "height_cm")
    return weight_kg / ((height_cm / 100.0) ** 2)


def bmi_level(bmi: float) -> str:
    """BMI 五档分级（阈值：<18.5 过低，<20 偏低，<24 正常，<28 偏高，≥28 超高）

    ⚠️ 本函数曾使用 ``<=24`` / ``<=28`` 的闭区间判据，与知识库入库侧
    （``mode_router._extract_crowd_and_goal``）的 ``<24`` / ``<28`` 不一致：
    BMI 恰好为 24.0 / 28.0 的用户，展示的分档与实际入库的档位 id 差一档。
    现统一委托 ``context.health.bmi_band``（半开区间，与 KB 一致）。
    """
    from context.health import bmi_band

    return bmi_band(bmi) or ""


def calc_tdee(bmr: float, activity_level: Union[str, float]) -> float:
    """每日总能量消耗 TDEE = BMR × 活动系数

    activity_level 接受档位名（sedentary 久坐 1.2 / light 轻度 1.375 /
    moderate 中度 1.55 / intense 高度 1.725 / very_active 极高 1.9，
    支持中文别名），也可直接传入数值系数。
    """
    from context.health import ACTIVITY_FACTORS
    if isinstance(activity_level, (int, float)) and not isinstance(activity_level, bool):
        factor = float(activity_level)
    else:
        key = ACTIVITY_ALIASES.get(str(activity_level).strip().lower())
        if key is None or key not in ACTIVITY_FACTORS:
            raise ValueError(
                f"未知活动水平: {activity_level}，可选: {sorted(ACTIVITY_FACTORS)}")
        factor = ACTIVITY_FACTORS[key]
    return bmr * factor


# ============================================================
# 二、多食物汇总 / 每100g折算
# ============================================================

def sum_nutrients(items: List[Dict]) -> Dict[str, float]:
    """汇总多食物营养素（**有损**快捷路径）

    items: [{字段名: 数值}, ...]，字段名与 food 表一致；
    缺失字段不会出现在结果里，None 值跳过。

    ⚠️ 这个函数只返回"已知值之和"，不告诉你缺了多少项。需要对外说明
    数据完整度时必须用 :func:`sum_nutrients_with_coverage`，否则调用方
    ``total.get(key, 0)`` 会把缺失静默当成 0。
    """
    total: Dict[str, float] = {}
    for item in items:
        if not item:
            continue
        for key, value in item.items():
            if value is None:
                continue
            total[key] = total.get(key, 0.0) + float(value)
    return total


def sum_nutrients_with_coverage(items: List[Dict],
                                keys: List[str] | None = None) -> Dict:
    """带覆盖率的营养素汇总（缺失项不进总量，也不补 0）

    返回::

        {
          "totals": {字段: 已知值合计},          # 只含真实存在的数值
          "coverage": {字段: {"known": n, "missing": n, "coverage": 0.x}},
          "items_total": n, "items_with_data": n,
          "complete": bool,
          "rule": "missing_not_counted_as_zero",
        }

    ``keys`` 不传时按实际出现过的字段统计；传入固定字段表可以暴露
    "整批都没有该营养素"的情况（此时 totals 里不会出现该字段，而不是 0）。
    """
    rows = [it for it in (items or []) if it]
    keys = list(keys or [])
    for item in rows:
        for key, value in item.items():
            if value is not None and key not in keys:
                keys.append(key)

    totals: Dict[str, float] = {}
    coverage: Dict[str, Dict] = {}
    for key in keys:
        known = 0
        for item in rows:
            value = item.get(key)
            if value is None:
                continue
            known += 1
            totals[key] = totals.get(key, 0.0) + float(value)
        missing = len(rows) - known
        coverage[key] = {
            "known": known,
            "missing": missing,
            "coverage": round(known / len(rows), 3) if rows else 0.0,
        }

    return {
        "totals": totals,
        "coverage": coverage,
        "items_total": len(rows),
        "items_with_data": len(rows),
        "complete": all(c["missing"] == 0 for c in coverage.values()),
        "rule": "missing_not_counted_as_zero",
    }


def per_100g(nutrients: Dict, weight_g: float) -> Dict[str, float]:
    """将某份食物的营养素折算为每 100g 含量

    注意：GI 值不随重量折算（GI 是食物固有属性，与摄入量无关），原样保留。
    """
    _validate_positive(weight_g, "weight_g")
    ratio = 100.0 / weight_g
    out: Dict[str, float] = {}
    for key, value in nutrients.items():
        if value is None:
            continue
        if key == "gi_value":
            out[key] = float(value)
        else:
            out[key] = float(value) * ratio
    return out


# ============================================================
# 三、每日参考摄入量 / 达标判定
# ============================================================

def daily_limits(gender: str, age: int) -> Dict[str, dict]:
    """每日参考摄入量（参照《中国居民膳食指南2022》），仅支持 18 岁及以上成人

    返回 {字段: {"min": ..., "max": ...}}：
    - calorie   : 各体力活动水平下的能量需要范围（千卡）
    - protein   : RNI 推荐摄入量（男 65g / 女 55g，18-49 岁轻体力）
    - carb/fat  : 按供能比 50-65% / 20-30% 由轻体力基准能量折算
    - diet_fiber: 25g（指南建议 25-30g，取下限）
    - calcium   : 18-49 岁 800mg，50 岁及以上 1000mg
    - folic_acid: 400µg DFE
    - dha       : 200mg（中国营养学会建议成人每日 200mg）
    """
    g = _normalize_gender(gender)
    if age <= 0:
        raise ValueError("age 必须为正数")
    if age < 18:
        raise ValueError("daily_limits 仅支持 18 岁及以上成人")

    if age <= 49:
        energy_base = 2250 if g == "male" else 1800   # 轻体力活动 EER
        energy_range = (1800, 3000) if g == "male" else (1500, 2400)
        calcium = 800
    elif age <= 64:
        energy_base = 2100 if g == "male" else 1750
        energy_range = (1700, 2800) if g == "male" else (1400, 2200)
        calcium = 1000
    else:
        energy_base = 2050 if g == "male" else 1700
        energy_range = (1600, 2400) if g == "male" else (1300, 2000)
        calcium = 1000

    # 供能比折算：碳水 50-65%（4kcal/g），脂肪 20-30%（9kcal/g）
    carb_lo = round(energy_base * 0.50 / 4)
    carb_hi = round(energy_base * 0.65 / 4)
    fat_lo = round(energy_base * 0.20 / 9)
    fat_hi = round(energy_base * 0.30 / 9)

    return {
        "calorie": {"min": energy_range[0], "max": energy_range[1]},
        "protein": {"min": 65 if g == "male" else 55},
        "carb": {"min": carb_lo, "max": carb_hi},
        "fat": {"min": fat_lo, "max": fat_hi},
        "diet_fiber": {"min": 25},
        "calcium": {"min": calcium},
        "folic_acid": {"min": 400},
        "dha": {"min": 200},
    }


def check_intake(nutrients: Dict, limits: Dict[str, dict]) -> Dict:
    """逐项判定摄入是否达标/超标

    返回 {"each": [{name, value, target, status}, ...]}：
    - status: "不足"（低于下限）/ "达标" / "超标"（高于上限）
    - 只判定 limits 中存在的字段（gi_value 等无参考值的字段跳过）
    """
    each = []
    for key, limit in limits.items():
        value = nutrients.get(key)
        if value is None:
            continue
        value = float(value)
        lo = limit.get("min")
        hi = limit.get("max")
        if lo is not None and value < lo:
            status = "不足"
        elif hi is not None and value > hi:
            status = "超标"
        else:
            status = "达标"
        each.append({
            "name": NUTRIENT_NAMES.get(key, key),
            "value": round(value, 2),
            "target": limit,
            "status": status,
        })
    return {"each": each}
