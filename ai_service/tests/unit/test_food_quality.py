# -*- coding: utf-8 -*-
"""食物数值体检测试（能量守恒双阈值）。

判据本身很简单，风险在**两个方向**：
  1. 漏掉脏数据（"牛奶 蛋白16.2g"继续被说给用户听）
  2. **误伤正常数据**（低热量蔬菜相对偏差天然大，一刀切会误杀大批）

所以每个正向断言都配反向断言。
"""

import os
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.food_quality import (  # noqa: E402
    ATWATER,
    MISSING,
    OK,
    SUSPECT,
    atwater_kcal,
    check_nutrition,
    demote_priority,
    is_trustworthy,
)


class TestAtwater:
    def test_coefficients(self):
        assert ATWATER == {"protein": 4.0, "carb": 4.0, "fat": 9.0}

    def test_reverse_calc(self):
        # 全脂牛奶真实值：3.2 蛋白 / 4.8 碳水 / 3.4 脂肪
        assert abs(atwater_kcal(3.2, 4.8, 3.4) - 62.6) < 0.1

    def test_none_treated_as_zero(self):
        assert atwater_kcal(None, None, None) == 0.0


class TestDirtyDataCaught:
    """正向：真实存在于 health.db 的脏数据必须被抓出来。"""

    def test_milk_wrong_protein(self):
        # 库里的"牛奶"：71.7 kcal / 蛋白 16.2 / 碳水 5.3 / 脂肪 3.6
        # 反算 118.4 kcal，差 65%
        r = check_nutrition(71.7, 16.2, 5.3, 3.6)
        assert r["verdict"] == SUSPECT
        assert r["deviation"] > 0.6

    def test_cabbage_wrong_protein(self):
        # 库里的"白菜"：35.7 kcal / 蛋白 7.3（真实≈1.5）
        assert check_nutrition(35.7, 7.3, 6.9, 0.4)["verdict"] == SUSPECT

    def test_wild_vegetable_impossible_calorie(self):
        # "茼蒿子"：1501 kcal/100g —— 比纯脂肪（900）还高，物理不可能
        assert check_nutrition(1501, 36.4, 39.9, 8.7)["verdict"] == SUSPECT

    def test_no_calorie_is_missing(self):
        assert check_nutrition(None, 1.0, 2.0, 0.1)["verdict"] == MISSING
        assert check_nutrition(0, 1.0, 2.0, 0.1)["verdict"] == MISSING


class TestCleanDataNotHurt:
    """反向：正常数据绝不能被误杀。"""

    def test_whole_milk(self):
        assert check_nutrition(61, 3.2, 4.8, 3.4)["verdict"] == OK

    def test_rice(self):
        # 米饭 116 kcal / 2.6 / 25.9 / 0.3 → 反算 116.7
        assert check_nutrition(116, 2.6, 25.9, 0.3)["verdict"] == OK

    def test_apple(self):
        assert check_nutrition(51.8, 0.3, 13.1, 0.2)["verdict"] == OK

    def test_chicken_breast(self):
        assert check_nutrition(133, 19.4, 2.5, 5.0)["verdict"] == OK

    def test_low_calorie_vegetable_not_hurt(self):
        """★ 最关键的反向断言：低热量蔬菜相对偏差天然大，但绝对偏差小。

        油麦菜 12 kcal，反算 16.4 → 相对差 37%（超阈值），绝对差仅 4.4。
        若只按相对偏差判，这一整类蔬菜都会被误杀。
        """
        r = check_nutrition(12, 1.1, 2.1, 0.4)
        assert r["verdict"] == OK
        assert r["deviation"] > 0.30          # 相对确实超阈值
        assert r["abs_deviation"] < 15        # 但绝对没超 → 不判脏

    def test_leafy_vegetable_small_abs_dev(self):
        # 荠菜 42.5 / 1.8 / 3.7 / 0.3 → 反算 25.0，绝对差 17.5… 这条偏大
        # 用更典型的：菠菜 24 / 2.6 / 2.8 / 0.3 → 反算 24.9
        assert check_nutrition(24, 2.6, 2.8, 0.3)["verdict"] == OK


class TestHelpers:
    def test_is_trustworthy(self):
        assert is_trustworthy(61, 3.2, 4.8, 3.4) is True
        assert is_trustworthy(71.7, 16.2, 5.3, 3.6) is False
        assert is_trustworthy(None) is False

    def test_demote_keeps_ordering(self):
        """降权后可疑条目必须排在可信条目之后，但自身相对顺序保留。"""
        assert demote_priority(10) < 0
        assert demote_priority(10) > demote_priority(5)
        assert demote_priority(None) < 0
        assert demote_priority("bad") < 0

    def test_reason_is_human_readable(self):
        r = check_nutrition(71.7, 16.2, 5.3, 3.6)
        assert "16.2" not in r["reason"]        # 不重复罗列原始值
        assert "118" in r["reason"]             # 给出反算值，便于人工核对
