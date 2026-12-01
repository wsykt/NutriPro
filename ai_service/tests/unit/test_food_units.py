# -*- coding: utf-8 -*-
"""食物量词→克重映射回归（2026-10-16 对照生活常态校准后）。

门禁意义：
- 锁定 2026-10-16 修掉的不一致（瓶=500 / 罐=330，此前同为 330 是笔误）；
- 锁定新增常见果蔬/蛋白的"个"重与口语短语重量；
- 守住"任何值必须为正数且落在常识区间"的底线，避免某次手滑把整张表改崩。
"""

import pytest

from constants.food_units import (
    FOOD_DEFAULT_WEIGHT,
    ITEM_GRAM_PER_UNIT,
    MEASURE_WORDS_MAP,
    UNIT_TO_GRAMS,
    unit_to_grams,
)


class TestCalibrationConsistency:
    def test_bottle_can_no_longer_clash(self):
        """2026-10-16 修正：瓶(500, PET 瓶) 与 罐(330, 易拉罐) 必须不同。"""
        assert UNIT_TO_GRAMS["瓶"] == 500
        assert UNIT_TO_GRAMS["罐"] == 330
        assert UNIT_TO_GRAMS["瓶"] != UNIT_TO_GRAMS["罐"]

    def test_measure_and_unit_bottle_align(self):
        """MEASURE_WORDS_MAP 的 '一瓶' 必须与 UNIT_TO_GRAMS 的 '瓶' 一致。"""
        assert MEASURE_WORDS_MAP["一瓶"] == UNIT_TO_GRAMS["瓶"] == 500


class TestNewFoodsWired:
    # 口语高频、本轮新增的"个"重，必须同时进两张表且一致
    NEW_FOODS = {
        "西红柿": 200, "番茄": 200, "土豆": 150, "红薯": 200, "玉米": 200,
        "草莓": 20, "牛油果": 200, "火龙果": 300, "柚子": 500, "荔枝": 20,
        "鸡胸肉": 150, "鱼": 200,
    }

    @pytest.mark.parametrize("food,gram", NEW_FOODS.items())
    def test_item_gram_present(self, food, gram):
        assert ITEM_GRAM_PER_UNIT.get(food) == gram

    @pytest.mark.parametrize("food,gram", NEW_FOODS.items())
    def test_default_weight_present_or_item(self, food, gram):
        # 要么在默认重量表，要么在个重表（两者至少一处给出该食物重量）
        assert FOOD_DEFAULT_WEIGHT.get(food) == gram or ITEM_GRAM_PER_UNIT.get(food) == gram


class TestOralPhraseConversion:
    """口语短语经语音录入的重量回填必须落到合理克数（确定性）。

    走真实消费者 ``VoiceTextParseAgent._fill_weight_by_quantity``，
    覆盖 2026-10-16 修掉的"一根油条=1克"类事故与"一个苹果被算成 50g"类事故。
    """
    CASES = [
        ("我喝了一碗粥", "粥", 300),        # 专属短语优先
        ("我吃了一根油条", "油条", 60),      # 不再被 "一根":1 遮蔽
        ("我喝了一瓶水", "水", 500),
        ("我吃了一块豆腐", "豆腐", 400),
        ("我抓了一把坚果", "坚果", 30),
        ("我吃了一个西红柿", "西红柿", 200),
        ("我吃了一个牛油果", "牛油果", 200),
        ("我吃了一块鸡胸肉", "鸡胸肉", 150),
        ("我吃了一个苹果", "苹果", 200),     # 食物默认重量优先于通用"个=50"
        ("我吃了一个包子", "包子", 80),
        ("我吃了一碗米饭", "米饭", 200),
        ("我喝了半碗汤", "汤", 100),
    ]

    @pytest.mark.parametrize("text, food, expect", CASES)
    def test_fill_weight(self, text, food, expect):
        from agent.voice_text_parse import VoiceTextParseAgent
        out = VoiceTextParseAgent._fill_weight_by_quantity(text, [{"food_name": food}])
        assert out[0]["weight"] == expect

    def test_known_portions_are_independent_and_unknown_weight_is_manual(self):
        from agent.voice_text_parse import VoiceTextParseAgent
        items = VoiceTextParseAgent._fill_weight_by_quantity(
            "吃了一片面包、两个鸡蛋、一块贝果、120g芹菜",
            [{"food_name": name, "weight": 100} for name in ("面包", "鸡蛋", "贝果", "芹菜")],
        )
        # 一片面包：全麦面包 50g/包有 1片=50g / 25g 两口径，语音入口不替用户选，
        # 留空重量由用户在确认卡上填写（原先静默 40g，docs/330）。
        assert [(item["weight"], item["weight_source"]) for item in items] == [
            (None, "unspecified"), (100, "estimated"), (None, "unspecified"), (120, "stated")
        ]

    def test_offline_parser_keeps_existing_defaults(self):
        from local_fallback_engine import LocalFallbackEngine
        items = LocalFallbackEngine().fallback_voice_parse("喝了一小碗米饭、吃了一块贝果")["items"]
        assert [(item["food_name"], item["weight"]) for item in items] == [
            ("米饭", 120), ("贝果", None)
        ]


class TestSlicePortionNoGlobalFallback:
    """「片」不再有全局克重（docs/330）：按食物登记，未登记就是"需确认"。"""

    def test_slice_not_in_unit_table(self):
        assert "片" not in UNIT_TO_GRAMS

    def test_unit_to_grams_slice_needs_confirm(self):
        """全麦面包有 50g/25g 两口径 → 不折算，返回需确认。"""
        r = unit_to_grams("片", 2, "全麦面包")
        assert r["grams"] is None
        assert r["assumption"] == "PORTION_NEEDS_CONFIRM"

    def test_unit_to_grams_slice_unregistered_food(self):
        """未登记"片"的食物不得退回 15g。"""
        r = unit_to_grams("片", 1, "鸡蛋")
        assert r["grams"] is None
        assert r["assumption"] == "PORTION_NEEDS_CONFIRM"

    @pytest.mark.parametrize("text,food", [
        ("我吃了两片全麦面包", "全麦面包"),
        ("我吃了一片芝士", "芝士"),
    ])
    def test_voice_slice_leaves_weight_for_user(self, text, food):
        from agent.voice_text_parse import VoiceTextParseAgent
        out = VoiceTextParseAgent._fill_weight_by_quantity(text, [{"food_name": food}])
        assert out[0]["weight"] is None
        assert out[0]["weight_source"] == "unspecified"


class TestSanityBounds:
    def test_all_positive(self):
        for name, table in (("UNIT", UNIT_TO_GRAMS), ("ITEM", ITEM_GRAM_PER_UNIT),
                            ("MEASURE", MEASURE_WORDS_MAP), ("DEFAULT", FOOD_DEFAULT_WEIGHT)):
            for k, v in table.items():
                assert v > 0, f"{name}.{k} 必须为正，实际 {v}"

    def test_all_within_plausible_range(self):
        # 单次分量一般 < 3kg，超过多半是笔误（如把 3000 写进 西瓜）
        for name, table in (("UNIT", UNIT_TO_GRAMS), ("ITEM", ITEM_GRAM_PER_UNIT),
                            ("MEASURE", MEASURE_WORDS_MAP), ("DEFAULT", FOOD_DEFAULT_WEIGHT)):
            for k, v in table.items():
                assert v <= 3000, f"{name}.{k}={v} 超过常识上限 3000g，疑似笔误"
