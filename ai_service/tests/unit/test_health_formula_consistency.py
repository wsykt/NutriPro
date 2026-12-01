# -*- coding: utf-8 -*-
"""健康公式一致性防回归：同一套 BMI/BMR 口径，全项目只允许有一份实现。

背景（本测试存在的理由）
------------------------
改造前，BMI 分级与 Mifflin-St Jeor 公式在仓库里散落了**五份**，且互不相等：

===================================  ==========  ==============================
站点                                  档位数      边界判据
===================================  ==========  ==============================
context/health.py::BMI_BANDS          4 档        ``v < upper``，标签 偏瘦/正常/超重/肥胖
context/user_context.py               5 档        ``v < upper``
services/nutrition_calc.py            5 档        ``v <= upper``  ← 边界差一档
services/mode_router.py               5 档        ``v < upper``（内联）
services/kb_dedup_service.py          5 档        ``v < upper``（内联）
===================================  ==========  ==============================

BMI 档位 id 是知识库**元数据硬过滤**的键：入库侧（mode_router）用它决定存哪一档，
检索侧（kb_dedup_service）用它决定去哪一档找。阈值一旦漂移，后果不是报错，
而是**存得进去却永远检索不到**——一条静默故障。

BMR 的性别判据同样有三种写法，其中 ``5 if gender == "男" else -161`` 会把
unknown / "male" / None 一律按女性公式算，系统性低估约 166 kcal/天。

本测试把"多份实现必须产出同一结果"钉死，任一侧再次内联出分歧会立刻报警。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from context.health import bmi_band, bmi_band_id, bmi_band_pair, mifflin_st_jeor
from services import nutrition_calc
from services.kb_dedup_service import KBDedupService
from services.mode_router import ModeRouter


# 覆盖每一档的内部值 + 全部边界点（含旧实现分歧点 24.0 / 28.0）
_BMI_SAMPLES = [
    15.0, 17.9, 18.4, 18.5, 19.0, 19.9, 20.0, 22.0, 23.9,
    24.0, 24.1, 26.0, 27.9, 28.0, 28.1, 35.0,
]

_EXPECTED = {
    15.0: ("very_low", "过低"),
    17.9: ("very_low", "过低"),
    18.4: ("very_low", "过低"),
    18.5: ("low", "偏低"),
    19.0: ("low", "偏低"),
    19.9: ("low", "偏低"),
    20.0: ("normal", "正常"),
    22.0: ("normal", "正常"),
    23.9: ("normal", "正常"),
    24.0: ("high", "偏高"),
    24.1: ("high", "偏高"),
    26.0: ("high", "偏高"),
    27.9: ("high", "偏高"),
    28.0: ("very_high", "超高"),
    28.1: ("very_high", "超高"),
    35.0: ("very_high", "超高"),
}


class TestBmiBandSingleSource:
    """BMI 分级：四个调用点必须给出同一个答案。"""

    @pytest.mark.parametrize("bmi", _BMI_SAMPLES)
    def test_pair_matches_expectation(self, bmi):
        assert bmi_band_pair(bmi) == _EXPECTED[bmi]

    @pytest.mark.parametrize("bmi", _EXPECTED)
    def test_nutrition_calc_delegates(self, bmi):
        """services.nutrition_calc.bmi_level 必须逐字对齐唯一事实源。"""
        assert nutrition_calc.bmi_level(bmi) == _EXPECTED[bmi][1]

    @pytest.mark.parametrize("bmi", _EXPECTED)
    def test_mode_router_uses_same_band(self, bmi):
        """入库侧：模板档位 id 必须与唯一事实源一致。"""
        router = ModeRouter.__new__(ModeRouter)
        _, _, _, bmi_id, bmi_cn = router._extract_crowd_and_goal(
            "diet_plan", user_profile={"bmi": bmi})
        assert (bmi_id, bmi_cn) == _EXPECTED[bmi]

    @pytest.mark.parametrize("bmi", _EXPECTED)
    def test_kb_dedup_uses_same_band(self, bmi):
        """检索侧：必须与入库侧同表，否则存得进、检索不到。"""
        svc = KBDedupService.__new__(KBDedupService)
        _, _, _, bmi_id, bmi_cn = svc._extract_crowd_and_goal(
            "diet_plan", user_profile={"bmi": bmi})
        assert (bmi_id, bmi_cn) == _EXPECTED[bmi]

    def test_missing_bmi_falls_back_to_normal(self):
        """拿不到 BMI 时两侧都退回 normal —— 既定兜底，且必须一致。"""
        router = ModeRouter.__new__(ModeRouter)
        svc = KBDedupService.__new__(KBDedupService)
        assert router._extract_crowd_and_goal("diet_plan", user_profile={})[3:] == ("normal", "正常")
        assert svc._extract_crowd_and_goal("diet_plan", user_profile={})[3:] == ("normal", "正常")

    def test_invalid_bmi_returns_none(self):
        assert bmi_band(None) is None
        assert bmi_band(0) is None
        assert bmi_band("abc") is None
        assert bmi_band_id(-5) is None


class TestBmrGenderCriteria:
    """BMR 性别判据：三种写法归一后必须表现一致，且未知性别不猜。"""

    def test_chinese_and_english_equivalent(self):
        assert mifflin_st_jeor("男", 30, 175, 70) == mifflin_st_jeor("male", 30, 175, 70)
        assert mifflin_st_jeor("女", 30, 165, 60) == mifflin_st_jeor("female", 30, 165, 60)
        assert mifflin_st_jeor("M", 30, 175, 70) == mifflin_st_jeor("m", 30, 175, 70)

    def test_extended_aliases(self):
        assert mifflin_st_jeor("男性", 30, 175, 70) == mifflin_st_jeor("男", 30, 175, 70)
        assert mifflin_st_jeor("女生", 30, 165, 60) == mifflin_st_jeor("女", 30, 165, 60)

    def test_unknown_gender_refuses_to_guess(self):
        """核心修复：unknown / None / '' 一律返回 None，绝不按女性或男性公式硬算。"""
        for bad in ("unknown", None, "", "保密", "其他"):
            assert mifflin_st_jeor(bad, 30, 175, 70) is None, bad

    def test_nutrition_calc_shares_criteria(self):
        """计算器侧与推导侧判据一致；区别只在契约（抛错 vs 返回 None）。"""
        assert nutrition_calc.calc_bmr(70, 175, 30, "男") == pytest.approx(
            10 * 70 + 6.25 * 175 - 5 * 30 + 5)
        with pytest.raises(ValueError):
            nutrition_calc.calc_bmr(70, 175, 30, "unknown")

    def test_raw_precision_for_tdee(self):
        """raw=True 返回未取整值，供先乘系数再取整（避免 TDEE 差 1）。"""
        raw = mifflin_st_jeor("女", 28, 162, 58, raw=True)
        assert raw == pytest.approx(10 * 58 + 6.25 * 162 - 5 * 28 - 161)
        assert mifflin_st_jeor("女", 28, 162, 58) == round(raw, 1)

    def test_incomplete_input_returns_none(self):
        assert mifflin_st_jeor("女", None, 162, 58) is None
        assert mifflin_st_jeor("女", 28, 0, 58) is None
        assert mifflin_st_jeor("女", 28, 162, 0) is None


# ======================================================================
# 第三轮：降级路径与计算器侧的残留副本（2026-10-17 C 线复检发现）
# ======================================================================

class TestFallbackAndCalcResidue:
    """复检发现的两处"同一口径第二份实现"，都是静默分歧源。

    1. ``local_fallback_engine._answer_bmi`` 自带一份 4 档 BMI_STANDARD
       （偏瘦/正常/超重/肥胖，区间 18.5-23.9）—— 用户走 AI 时说"偏高"、
       走本地降级时说"超重"，**同一个问题两种答案**。
    2. ``services/nutrition_calc`` 自带一份只有 4 档的 ACTIVITY_FACTORS
       （没有 very_active/1.9）—— 输入"极高"在这里直接 ValueError，
       在 ``context.health`` 却按 1.9 计算。
    """

    # 覆盖每个档位的内部值 + 全部边界点
    BMI_PROBES = (15.0, 17.0, 18.0, 18.4, 18.5, 19.0, 19.9, 20.0,
                  22.0, 23.9, 24.0, 25.0, 27.9, 28.0, 30.0, 35.0)

    def test_fallback_bmi_labels_match_source_of_truth(self):
        """降级答案里的档位标签必须与 context.health 完全一致。"""
        from local_fallback_engine import fallback_engine
        for weight, height in ((45, 170), (52, 170), (60, 170), (72, 170), (90, 170)):
            bmi = round(weight / ((height / 100) ** 2), 1)
            answer = fallback_engine._answer_bmi(
                {"profile": {"weight_kg": weight, "height_cm": height}})
            _, label = bmi_band_pair(bmi)
            assert label is not None
            assert f"属于{label}" in answer, (bmi, label, answer)

    def test_fallback_bmi_scale_string_is_generated_from_bands(self):
        """无快照时的"中国标准"说明也必须由同一份档位表生成，不再手写。"""
        from context.health import BMI_BAND_RANGES, BMI_BANDS
        from local_fallback_engine import fallback_engine
        answer = fallback_engine._answer_bmi(None)
        for _upper, band_id, label in BMI_BANDS:
            assert f"{BMI_BAND_RANGES[band_id]}{label}" in answer, (band_id, answer)
        # 旧的 4 档措辞不应再出现
        for stale in ("偏瘦", "超重", "肥胖"):
            assert stale not in answer, stale

    def test_calc_tdee_factors_match_source_of_truth(self):
        """calc_tdee 的每个档位系数必须等于 context.health 的值。"""
        from context.health import ACTIVITY_FACTORS
        from services.nutrition_calc import ACTIVITY_ALIASES
        for alias, key in ACTIVITY_ALIASES.items():
            assert key in ACTIVITY_FACTORS, (alias, key)
            assert nutrition_calc.calc_tdee(1000.0, alias) == pytest.approx(
                1000.0 * ACTIVITY_FACTORS[key]), alias

    def test_calc_tdee_covers_all_five_levels(self):
        """五档都必须可用（旧实现缺 very_active，"极高"会直接抛错）。"""
        for level in ("sedentary", "light", "moderate", "active", "very_active"):
            assert nutrition_calc.calc_tdee(1000.0, level) > 0, level
        for cn in ("久坐", "轻度", "中度", "高度", "极高"):
            assert nutrition_calc.calc_tdee(1000.0, cn) > 0, cn

    def test_calc_tdee_unknown_still_raises(self):
        """契约不变：无法识别的档位仍然抛 ValueError。"""
        with pytest.raises(ValueError):
            nutrition_calc.calc_tdee(1000.0, "extreme")
