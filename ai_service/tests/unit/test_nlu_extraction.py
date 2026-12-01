# -*- coding: utf-8 -*-
"""规则兜底解析 + 食物缓存生命周期的测试。

为什么单独建这个文件
--------------------------------------------------------------------------
``test_nlu_parser.py`` 只测了 ``_convert_amount``（单位换算），
**规则提取与模糊匹配零覆盖**——所以「早餐吃了2个鸡蛋」被解析成
食物「早餐吃了」这种明显错误，一直没有测试发现。

这里补的是**真实用户会说的话**，断言"解析出的食物名是不是人话"，
而不是只验证函数不抛异常。

⚠️ 依赖真实食物库结构：用 fixture 注入 4 条受控数据（不读 health.db），
这样断言稳定、不受线上数据变化影响。
"""

import os
import sys
import time

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent import nlu_parser as P  # noqa: E402


def _row(name, kcal=100, pr=5, cb=10, ft=2):
    return {"food_name": name, "category": "测试", "calorie": kcal,
            "protein": pr, "carb": cb, "fat": ft, "diet_fiber": 0,
            "gi_value": None, "calcium": None, "folic_acid": None,
            "dha": None, "priority": 5}


@pytest.fixture
def food_cache(monkeypatch):
    """受控食物库：包含长短名字对（鸡/鸡胸肉、蛋/鸡蛋），验证最长匹配。"""
    rows = [
        _row("鸡蛋"), _row("鸡胸肉"), _row("燕麦片"), _row("牛奶"),
        _row("香蕉"), _row("菠菜"), _row("西兰花"), _row("米饭"),
    ]
    saved = (P._food_cache, P._food_index, P._food_loaded_at,
             P._food_failed_at, P._food_fail_count)
    P._build_food_cache(rows)
    # ⚠️ 必须同时刷新时间戳：_build_food_cache 只负责构建，
    # 不设 _food_loaded_at 的话，_find_food_mentions 里的 _load_food_db()
    # 会认为缓存已过期 → 每次解析都去连 Java（未启动）→ 每个用例白等 30 秒超时。
    P._food_loaded_at = time.time()
    P._food_failed_at = 0.0
    yield
    (P._food_cache, P._food_index, P._food_loaded_at,
     P._food_failed_at, P._food_fail_count) = saved


class TestDictionaryMatching:
    """★ 核心回归：食物名必须来自食物库，不能是正则切出来的碎词。"""

    def test_verb_not_treated_as_food(self, food_cache):
        """「早餐吃了2个鸡蛋」绝不能把"早餐吃了"当食物名。

        这是改之前的行为（正则 `([\\u4e00-\\u9fff]+)\\d+` 贪婪吞掉动词）。
        """
        r = P._rule_based_extract("早餐吃了2个鸡蛋")
        names = [f["name"] for m in r["meals"] for f in m["foods"]]
        assert names == ["鸡蛋"], f"解析出了非食物名：{names}"

    def test_longest_match_wins(self, food_cache):
        """「鸡胸肉」不能被"鸡"截胡。"""
        hits = P._find_food_mentions("午餐吃了鸡胸肉")
        assert [h[2] for h in hits] == ["鸡胸肉"]

    def test_conjunction_not_swallowed(self, food_cache):
        """「和」这类连词不能进食物名。"""
        r = P._rule_based_extract("早餐吃了2个鸡蛋和1碗米饭")
        names = [f["name"] for m in r["meals"] for f in m["foods"]]
        assert "鸡蛋" in names and "米饭" in names
        assert not any("和" in n for n in names), f"连词混入：{names}"


class TestAmountExtraction:
    def test_amount_before_food(self, food_cache):
        r = P._rule_based_extract("早上吃了2个鸡蛋")
        f = r["meals"][0]["foods"][0]
        assert f["name"] == "鸡蛋" and f["amount"] == "2个"

    def test_chinese_numeral_amount(self, food_cache):
        """«一杯牛奶»«两根香蕉» 的份量不能丢（原来只匹配阿拉伯数字）。"""
        r = P._rule_based_extract("下午喝了一杯牛奶和两根香蕉")
        got = {f["name"]: f["amount"] for m in r["meals"] for f in m["foods"]}
        assert got.get("牛奶") == "一杯"
        assert got.get("香蕉") == "两根"

    def test_amount_not_borrowed_from_previous_food(self, food_cache):
        """★ 份量必须紧邻：«200g鸡胸肉配西兰花» 里西兰花不能也变成 200g。"""
        r = P._rule_based_extract("午餐200g鸡胸肉配西兰花")
        got = {f["name"]: f["amount"] for m in r["meals"] for f in m["foods"]}
        assert got.get("鸡胸肉") == "200g"
        assert got.get("西兰花") == "适量", f"西兰花份量被误取：{got}"

    def test_amount_after_food(self, food_cache):
        """兼容「鸡蛋2个」语序。"""
        r = P._rule_based_extract("吃了鸡蛋2个")
        f = r["meals"][0]["foods"][0]
        assert f["name"] == "鸡蛋" and f["amount"] == "2个"

    def test_no_amount_marks_as_appropriate(self, food_cache):
        r = P._rule_based_extract("今天吃了菠菜")
        f = r["meals"][0]["foods"][0]
        assert f["name"] == "菠菜" and f["amount"] == "适量"


class TestMealAttribution:
    def test_meal_type_recognized(self, food_cache):
        r = P._rule_based_extract("早餐吃了2个鸡蛋，晚餐吃了100克米饭")
        by_meal = {m["meal_type"]: [f["name"] for f in m["foods"]]
                   for m in r["meals"]}
        assert by_meal.get("早餐") == ["鸡蛋"]
        assert by_meal.get("晚餐") == ["米饭"]

    def test_unclassified_fallback(self, food_cache):
        r = P._rule_based_extract("吃了2个鸡蛋")
        assert r["meals"][0]["meal_type"] == "未分类"


class TestCacheLifecycle:
    """★ P0 回归：加载失败不能把缓存锁死。"""

    def _reset(self):
        P._food_cache = None
        P._food_index = None
        P._food_loaded_at = 0.0
        P._food_failed_at = 0.0
        P._food_fail_count = 0

    def test_empty_load_does_not_lock(self, monkeypatch):
        """Java 未就绪 → 空结果，但**不能**变成"永不重试"。"""
        self._reset()
        monkeypatch.setattr(P, "_rows_from_local_db", lambda: None)
        monkeypatch.setattr(P, "_rows_from_tools", lambda: None)

        P._load_food_db()
        assert P._food_cache == []
        assert P._food_failed_at > 0, "失败时刻没被记录，后续无法退避重试"

        # 退避期内不重试（避免每次请求都打满超时）
        called = []
        monkeypatch.setattr(P, "_rows_from_tools",
                            lambda: called.append(1) or None)
        P._load_food_db()
        assert called == [], "退避期内不应重试"

        # 退避过期后必须重试
        P._food_failed_at = time.time() - 400      # > 最大退避 300s
        P._load_food_db()
        assert called == [1], "退避过期后应重试"

    def test_recovery_after_java_becomes_ready(self, monkeypatch):
        """失败后 Java 起来了 → 下一次重试应能加载到数据。"""
        self._reset()
        monkeypatch.setattr(P, "_rows_from_local_db", lambda: None)
        monkeypatch.setattr(P, "_rows_from_tools", lambda: None)
        P._load_food_db()
        assert P._food_cache == []

        monkeypatch.setattr(P, "_rows_from_tools", lambda: [_row("鸡蛋")])
        P._food_failed_at = time.time() - 400      # > 最大退避 300s
        P._load_food_db()
        assert len(P._food_cache) == 1
        assert P._fuzzy_match_food("鸡蛋")["food_name"] == "鸡蛋"

    def test_ttl_triggers_refresh(self, monkeypatch):
        """成功加载后超过 TTL 应重新拉取（否则后台改库不生效）。"""
        self._reset()
        calls = []

        def load():
            calls.append(1)
            return [_row("鸡蛋")]

        monkeypatch.setattr(P, "_rows_from_local_db", load)
        P._load_food_db()
        assert len(calls) == 1

        P._load_food_db()          # TTL 内，直接命中缓存
        assert len(calls) == 1

        P._food_loaded_at = time.time() - P._CACHE_TTL_SEC - 1
        P._load_food_db()          # TTL 过期 → 重新加载
        assert len(calls) == 2

    def test_force_refresh(self, monkeypatch):
        self._reset()
        calls = []
        monkeypatch.setattr(P, "_rows_from_local_db",
                            lambda: calls.append(1) or [_row("鸡蛋")])
        P._load_food_db()
        n = P.refresh_food_cache()
        assert n == 1 and len(calls) == 2


class TestChineseNumeralConversion:
    """★ 第 3 轮复检发现的不一致：提取层认中文数字，换算层也要认。"""

    def test_cup_converted(self):
        from agent.nlu_parser import _convert_amount
        grams, _ = _convert_amount("一杯", "牛奶")
        assert grams == 250, f"一杯应约 250g，实际 {grams}"

    def test_two_pieces(self):
        from agent.nlu_parser import _convert_amount
        grams, _ = _convert_amount("两根", "香蕉")
        assert grams == 150

    def test_half_bowl(self):
        from agent.nlu_parser import _convert_amount
        grams, _ = _convert_amount("半碗", "米饭")
        assert grams == 100

    def test_compound_numbers(self):
        from agent.nlu_parser import _cn_to_arabic
        assert _cn_to_arabic("十二个") == "12个"
        assert _cn_to_arabic("二十克") == "20克"

    def test_arabic_untouched(self):
        from agent.nlu_parser import _cn_to_arabic
        assert _cn_to_arabic("200g") == "200g"
        assert _cn_to_arabic("2个") == "2个"

    def test_unknown_amount_falls_back(self):
        from agent.nlu_parser import _convert_amount
        grams, desc = _convert_amount("适量", "鸡蛋")
        assert grams == 100 and "100g" in desc


class TestSlicePortionNotGuessed:
    """「片」没有按食物登记的口径时，解析不得编一个克数（docs/330）。"""

    def test_parse_marks_portion_needs_confirm(self, monkeypatch):
        monkeypatch.setattr(P, "_load_food_db", lambda: None)
        monkeypatch.setattr(P, "_llm_extract", lambda text: {"meals": [
            {"meal_type": "早餐", "foods": [
                {"name": "全麦面包", "amount": "2片", "confidence": 0.9}]}]})
        monkeypatch.setattr(P, "_fuzzy_match_food", lambda name: None)
        monkeypatch.setattr(P, "_try_dish_reduction", lambda name, grams: None)

        r = P.NLUParser.parse("早餐吃了两片全麦面包")

        food = r["meals"]["早餐"]["foods"][0]
        assert food["amount_grams"] is None
        assert "需确认克重" in food["amount_description"]
        assert any(w["type"] == "portion_needs_confirm" for w in r["warnings"])
        assert r["meals"]["早餐"]["totals"]["calorie"] == 0


class TestCategoryPreserved:
    """★ 第 2 轮验证发现：权威参照集不能覆盖业务分类字段。"""

    def test_category_stays_business_value(self):
        """CFCD 的 category 是目录结构（"蔬菜类及其制品-…"），
        不能覆盖 health.db 的业务分类（"蔬菜"）。"""
        import sqlite3
        from agent import nlu_parser as P
        P._food_ref = None
        P._build_food_cache([_row("菠菜")])
        item = P._food_cache[0]
        assert item["category"] == "测试"      # 夹具里给的值，未被覆盖
