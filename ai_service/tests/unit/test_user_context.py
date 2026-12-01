# -*- coding: utf-8 -*-
"""P2-2 parity 测试：context.user_context.derive_user_context 必须与旧实现逐字一致。

golden 文本由 ai_service/_gen_golden_tmp.py 用旧逻辑产出（已删除该脚本），
任何让输出变化的改动都会让本测试报警 —— 因为这段文字直接进 prompt，一变回答就漂。
"""

import os
import sys

# 让 ai_service 顶层的 context / services 包可被导入
_HERE = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
if _AI_ROOT not in sys.path:
    sys.path.insert(0, _AI_ROOT)

from context.user_context import derive_user_context, activity_factor_from_exercise


GOLDEN_FULL = (
    "基本信息：男，30岁，身高175cm，体重70kg\n"
    "BMI=22.9（正常）\n"
    "每日热量需求：基础代谢BMR≈1649kcal，活动水平为「中度运动（每周3-4次，约150-299分钟）」"
    "（活动系数1.55），每日维持热量≈2556kcal\n"
    "今日饮食：\n"
    "    午餐：米饭200g、鸡胸肉150g（约550kcal）\n"
    "    今日合计（服务端实算）：550kcal ｜ 蛋白质40g ｜ 碳水60g ｜ 脂肪12g\n"
    "近7日运动：3次，共200分钟，约消耗1200kcal"
)

GOLDEN_MINIMAL = (
    "基本信息：未知，未知，身高/体重未记录\n"
    "今日饮食：\n"
    "    今日暂无饮食记录\n"
    "近7日运动：0次，共0分钟，约消耗0kcal"
)

GOLDEN_BMI_UPSTREAM = (
    "基本信息：女，25岁，身高160cm，体重55kg\n"
    "BMI=21.5（正常）\n"
    "每日热量需求：基础代谢BMR≈1264kcal，活动水平为「久坐（基本无运动）」"
    "（活动系数1.2），每日维持热量≈1517kcal\n"
    "今日饮食：\n"
    "    今日暂无饮食记录\n"
    "近7日运动：0次，共0分钟，约消耗0kcal"
)


def _full_kw():
    return dict(
        health_snapshot={
            "profile": {"height_cm": 175, "weight_kg": 70, "age": 30, "gender": "男"},
            "recent_exercise": {"total_sessions": 3, "total_duration_min": 200, "total_calories_burned": 1200},
            "today_diet": [
                {"meal_type": "午餐", "foods": [{"food_name": "米饭", "eat_weight_g": 200},
                                               {"food_name": "鸡胸肉", "eat_weight_g": 150}],
                 "meal_calories_kcal": 550},
            ],
            "today_diet_total": {"total_calories_kcal": 550, "total_protein_g": 40, "total_carb_g": 60, "total_fat_g": 12},
        },
    )


def test_full_is_verbatim():
    assert derive_user_context(**_full_kw()) == GOLDEN_FULL


def test_minimal_is_verbatim():
    assert derive_user_context(health_snapshot={"profile": {}}) == GOLDEN_MINIMAL


def test_bmi_upstream_is_verbatim():
    assert derive_user_context(
        health_snapshot={"profile": {"height_cm": 160, "weight_kg": 55, "age": 25, "gender": "女", "bmi": 21.5}}
    ) == GOLDEN_BMI_UPSTREAM


def test_bmi_recomputed_matches_upstream_given():
    # 不给 bmi、只给身高体重时，本地算出的 bmi 应与上游给的 21.5 同档（正常）
    out = derive_user_context(
        health_snapshot={"profile": {"height_cm": 160, "weight_kg": 55, "age": 25, "gender": "女"}}
    )
    assert "BMI=21.5（正常）" in out


def test_activity_factor_levels():
    assert activity_factor_from_exercise({"total_sessions": 3, "total_duration_min": 200}) == (
        1.55, "中度运动（每周3-4次，约150-299分钟）")
    assert activity_factor_from_exercise({"total_sessions": 0}) == (
        1.2, "久坐（基本无运动）")
    assert activity_factor_from_exercise({"total_sessions": 5, "total_duration_min": 300}) == (
        1.725, "高强度运动（每周≥5次且≥300分钟）")
    assert activity_factor_from_exercise({"total_sessions": 1, "total_duration_min": 75}) == (
        1.375, "低强度运动（每周1-2次或不足150分钟）")
    assert activity_factor_from_exercise(None) == (1.2, "久坐（基本无运动）")
    assert activity_factor_from_exercise("garbage") == (1.2, "久坐（基本无运动）")


def test_compute_bmi_reused_not_from_profile_activity():
    # 关键不变量：活动系数只看运动，不取自 profile.activity_level
    # 即便 profile 里有 activity_level，也不应影响推导文本
    kw = _full_kw()
    kw["health_snapshot"]["profile"]["activity_level"] = "久坐"
    out = derive_user_context(**kw)
    assert "中度运动" in out  # 仍由 3 次/200 分钟推导，而非 profile 的"久坐"
