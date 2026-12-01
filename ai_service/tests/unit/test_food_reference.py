# -*- coding: utf-8 -*-
"""食物库**集成**行为测试：脏数据降权 + 参照集覆盖。

与 ``test_food_quality.py`` 的分工：
  * 那个测**判据**（纯函数）
  * 这个测**接线**（判据是否真的接进了匹配链路）

⚠️ ``nlu_parser`` 的食物缓存是**模块级单例**，测试会重建它——
必须保存/恢复，否则污染后续用例（本项目踩过单例被 patch 污染的坑）。
"""

import os
import sys
import time

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent import nlu_parser as P  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_cache(monkeypatch):
    """保护模块级单例，用完还原；并**隔离外部数据源**。

    2026-10-18 踩坑：后端（:8082）起来后 ``_rows_from_tools()`` 能返回真实
    食物，``_load_food_db()`` 于是用真实数据覆盖测试构造的 ``_food_cache``，
    用例从"通过"变成 ``'NoneType' object is not subscriptable`` ——
    测试结果取决于**机器上是否恰好起了服务**，这是最坏的一种不稳定。
    这里把工具端点钉成"不可用"，让用例只验证匹配逻辑。
    """
    saved = (P._food_cache, P._food_index, P._food_loaded_at)
    monkeypatch.setattr(P, "_rows_from_tools", lambda: None)
    yield
    P._food_cache, P._food_index, P._food_loaded_at = saved


def _row(name, cat, kcal, pr, cb, ft, priority=5, **extra):
    r = {"food_name": name, "category": cat, "calorie": kcal, "protein": pr,
         "carb": cb, "fat": ft, "diet_fiber": None, "gi_value": None,
         "calcium": None, "folic_acid": None, "dha": None, "priority": priority}
    r.update(extra)
    return r


def _build(*rows):
    P._build_food_cache(list(rows))
    # 标记"刚加载"：否则 _load_food_db 按 TTL 判定过期，会去重载真实数据，
    # 把这里构造的缓存冲掉（配合上面的 _rows_from_tools 隔离才彻底）。
    P._food_loaded_at = time.time()
    return {i["food_name"]: i for i in P._food_cache}


# ⚠️ 必须用参照集里**不存在**的食物名：否则会被中国食物成分表的权威值覆盖，
# 就测不到"降权"这件事了（这是接入 CFCD 后踩到的测试陷阱）。
# 干净条目的名字必须**包含**脏条目名，否则后续匹配阶段仍找不到它
_DIRTY = "测试菜xyz"
_CLEAN = "优质测试菜xyz"


class TestDirtyDataDemoted:
    def test_dirty_flagged_and_demoted(self):
        cache = _build(_row(_DIRTY, "蔬菜", 71.7, 16.2, 5.3, 3.6, priority=8))
        item = cache[_DIRTY]
        assert item["nutrition_suspect"] is True
        assert item["priority"] < 0          # 被降权

    def test_clean_not_flagged(self):
        cache = _build(_row(_CLEAN, "蔬菜", 61, 3.2, 4.8, 3.4, priority=8))
        assert cache[_CLEAN]["nutrition_suspect"] is False
        assert cache[_CLEAN]["priority"] == 8


class TestTrustworthyWins:
    """核心行为：库里同时有脏/净同名族时，必须选净的。"""

    def test_exact_hit_dirty_falls_through_to_clean_sibling(self):
        """查"牛奶"精确命中脏记录 → 必须继续找，选中"全脂牛奶"。

        这是本轮最关键的修复：改之前会直接返回那条蛋白 16.2g 的错记录。
        """
        _build(_row(_DIRTY, "蔬菜", 71.7, 16.2, 5.3, 3.6, priority=8),
               _row(_CLEAN, "蔬菜", 61, 3.2, 4.8, 3.4, priority=3))
        m = P._fuzzy_match_food(_DIRTY)
        assert m["food_name"] != _DIRTY       # 不能是那条脏的
        assert m["nutrition_suspect"] is False

    def test_only_dirty_candidate_still_returned(self):
        """反向：若**只有**脏候选，行为与改动前一致（不返回 None）。"""
        _build(_row(_DIRTY, "蔬菜", 103.5, 3, 5.8, 0.7))
        m = P._fuzzy_match_food(_DIRTY)
        assert m is not None and m["food_name"] == _DIRTY

    def test_clean_exact_hit_does_not_search_further(self):
        """反向：精确命中且可信时，不该跑去匹配别的。"""
        _build(_row("苹果", "水果", 51.8, 0.3, 13.1, 0.2, priority=9),
               _row("苹果汁", "水果", 46, 0.1, 11.3, 0.1, priority=7))
        assert P._fuzzy_match_food("苹果")["food_name"] == "苹果"


class TestReferenceOverlay:
    """参照集（data/food_reference.json）覆盖同名脏值。"""

    def test_reference_file_present(self):
        assert os.path.exists(P._FOOD_REF_PATH), "参照集缺失，先跑 export 脚本"
        ref = P._load_reference()
        assert len(ref) >= 100

    def test_spinach_corrected_by_reference(self):
        """菠菜：库里 168kcal（能量自洽但离谱）→ 权威值约 24~28kcal。

        接入 CFCD 后取《中国食物成分表》的 28kcal（"菠菜（鲜）"），
        比 health-main 清洗库的 23kcal 优先级更高。核心断言是**不再是 168**。
        """
        _build(_row("菠菜", "蔬菜", 168, 4.5, 40.1, 0.4))
        item = {i["food_name"]: i for i in P._food_cache}["菠菜"]
        assert item["calorie"] < 40, f"菠菜仍是脏值：{item['calorie']}"
        assert item.get("from_reference") is True
        assert item["nutrition_suspect"] is False

    def test_reference_marks_and_fills_gi(self):
        """参照集 GI 值齐全，应能补上原库缺失的 GI。"""
        name = next(iter(P._load_reference()))
        _build(_row(name, "蔬菜", 50, 2.0, 8.0, 0.3))
        item = P._food_cache[0]
        assert item.get("from_reference") is True
        assert item["gi_value"] is not None

    def test_unknown_food_untouched(self):
        """反向：不在参照集里的食物不应被改写。"""
        _build(_row("某种不存在的菜", "蔬菜", 30, 1.5, 5.0, 0.2))
        assert P._food_cache[0].get("from_reference") is None


class TestGracefulDegradation:
    def test_missing_reference_file_disables_feature(self, monkeypatch, tmp_path):
        """参照集缺失 = 功能关闭，但主链路照常工作（不抛异常）。"""
        from agent import food_reference as FR
        monkeypatch.setattr(FR, "CFCD_PATH", str(tmp_path / "no1.json"))
        monkeypatch.setattr(FR, "REF_PATH", str(tmp_path / "no2.json"))
        FR.reset()
        monkeypatch.setattr(P, "_food_ref", None)
        assert P._load_reference() == {}
        _build(_row("米饭", "主食", 116, 2.6, 25.9, 0.3))
        m = P._fuzzy_match_food("米饭")
        assert m is not None and m["calorie"] == 116.0
