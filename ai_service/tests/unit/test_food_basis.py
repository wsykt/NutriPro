# -*- coding: utf-8 -*-
"""食物口径证据包（T8 / 契约 C02）。

核心是**不许猜**：

- 不知道生熟就写 unknown，不许填一个"看起来合理"的值
- 不许用通用倍数换算（煮饭产率取决于加水量，炸鸡取决于裹粉和油温）
- 口径未知的记录不进精确汇总，但要**说明少了多少条**

最后一条最容易被忽略：直接给一个少了若干条的"总热量"，
比不给更危险 —— 用户会以为这就是全部。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from nutrition.food_basis import (  # noqa: E402
    BasisError,
    Conversion,
    FoodBasis,
    SourceBasis,
    USE_BLOCKED,
    USE_OK,
    USE_PARTIAL,
    confirmed_raw,
    cooked_via_yield,
    sum_nutrition,
    unknown_basis,
)


class TestUnknown:
    def test_unknown_is_blocked(self):
        """当前 1149 条食物的真实状态 —— 口径未知。"""
        b = unknown_basis(1)
        assert b.numeric_use == USE_BLOCKED
        assert b.can_precise_sum() is False

    def test_unknown_not_confirmed(self):
        assert unknown_basis(1).review_status == "pending"


class TestConfirmed:
    def test_confirmed_raw_is_usable(self):
        b = confirmed_raw(101, "中国食物成分表 第6版")
        assert b.numeric_use == USE_OK
        assert b.can_precise_sum() is True

    def test_confirmed_but_unknown_state_rejected(self):
        """已确认但状态未知 = 自相矛盾，不能放过。"""
        b = FoodBasis(food_id=1, review_status="confirmed")
        with pytest.raises(BasisError, match="自相矛盾"):
            b.validate()

    def test_edible_basis_false_is_partial(self):
        """毛重口径不能直接和"每 100g 可食部"的数据混算。"""
        b = FoodBasis(
            food_id=1,
            source_basis=SourceBasis(state="raw", mass_g=100, edible_basis=False,
                                     source_version="v1"),
            review_status="confirmed",
        )
        assert b.numeric_use == USE_PARTIAL


class TestConversion:
    def test_yield_requires_evidence(self):
        """产率必须有依据 —— 不同食材做法差别很大，不能凭经验。"""
        with pytest.raises(BasisError, match="evidence"):
            cooked_via_yield(1, 2.3, [], "v1").validate()

    def test_yield_requires_factor(self):
        c = Conversion(method="yield", evidence=["某文献"])
        with pytest.raises(BasisError, match="yield_factor"):
            c.validate()

    def test_absurd_yield_rejected(self):
        """把 0.75 写成 75 这种错误要拦住。"""
        with pytest.raises(BasisError, match="不合理"):
            Conversion(method="yield", yield_factor=75, evidence=["x"]).validate()

    def test_valid_yield_passes(self):
        b = cooked_via_yield(1, 2.3, ["《中国食物成分表》米饭产率条目"], "v6")
        b.validate()
        assert b.numeric_use == USE_OK


class TestSum:
    def _item(self, basis, calorie):
        return {"basis": basis, "nutrients": {"calorie": calorie}}

    def test_all_confirmed_is_complete(self):
        items = [self._item(confirmed_raw(1, "v1"), 100),
                 self._item(confirmed_raw(2, "v1"), 200)]
        s = sum_nutrition(items)
        assert s.total["calorie"] == 300
        assert s.is_complete
        assert s.included == 2

    def test_unknown_excluded_but_counted(self):
        """**核心**：口径未知的不计入，但要说明少了多少条。"""
        items = [self._item(confirmed_raw(1, "v1"), 100),
                 self._item(unknown_basis(2), 500)]
        s = sum_nutrition(items)
        assert s.total["calorie"] == 100, "未知口径的那条不能算进去"
        assert s.excluded == 1
        assert not s.is_complete
        assert "1 条" in s.describe()

    def test_describe_never_claims_complete_when_partial(self):
        items = [self._item(unknown_basis(1), 100)]
        s = sum_nutrition(items)
        assert "部分统计" in s.describe()
        assert "完整" not in s.describe()

    def test_none_values_skipped(self):
        items = [{"basis": confirmed_raw(1, "v1"), "nutrients": {"calorie": 100, "protein": None}}]
        s = sum_nutrition(items)
        assert "protein" not in s.total

    def test_empty_input(self):
        s = sum_nutrition([])
        assert s.is_complete
        assert s.total == {}


class TestSerialization:
    def test_to_dict_includes_computed_use(self):
        d = unknown_basis(1).to_dict()
        assert d["food_id"] == 1
        assert d["numeric_use"] == USE_BLOCKED
        assert d["source_basis"]["state"] == "unknown"
        assert d["conversion"]["method"] == "none"
