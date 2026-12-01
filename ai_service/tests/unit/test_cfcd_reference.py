# -*- coding: utf-8 -*-
"""权威参照集（中国食物成分表）的匹配规则测试。

这里每条规则都对应一个**真实踩过的坑**，删掉任何一条都会把数值改得更错：

  * 括号里的"干/鲜/生/熟"是形态信息，丢了会让米饭(生)配到蒸米饭
  * 双向包含匹配会让"鸡肉"被"鸡肉松"吃掉
  * "脱水/干"品裸名会让鲜白菜拿到脱水值
  * 前缀必须限定为通用修饰，否则"核桃"配到"毛核桃"

跑测试前需要 ``data/cfcd_reference.json``（由 scripts/build_cfcd_reference.py 生成）。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent import food_reference as FR  # noqa: E402


@pytest.fixture(autouse=True)
def _reset():
    FR.reset()
    yield
    FR.reset()


def _has_cfcd():
    return os.path.exists(FR.CFCD_PATH)


needs_cfcd = pytest.mark.skipif(not _has_cfcd(), reason="缺少 cfcd_reference.json")


class TestLookupLevels:
    @needs_cfcd
    def test_exact(self):
        rec, how = FR.lookup("鸡蛋")
        assert how == "exact"
        assert rec is not None

    @needs_cfcd
    def test_prefix_modifier(self):
        """"牛奶" 应通过前缀修饰命中"纯牛奶"（全脂，不是脱脂）。"""
        rec, how = FR.lookup("牛奶")
        assert how == "prefix"
        assert rec["calorie"] > 50          # 全脂约 65，脱脂只有 34

    @needs_cfcd
    def test_unknown_name_returns_nothing(self):
        assert FR.lookup("这个食物肯定不存在xyz") == (None, "")


class TestFormWordsKept:
    """★ 坑 1：形态词括号不能随便去掉。"""

    @needs_cfcd
    def test_raw_rice_not_matched_to_cooked(self):
        """"米饭(生)"≈346kcal，绝不能配到"米饭（蒸）"116kcal。"""
        rec, how = FR.lookup("米饭(生)")
        # 要么不匹配，要么匹配到的也是生米（不能是 116 的蒸米饭）
        if rec is not None:
            assert rec["calorie"] > 200, f"生米被配到熟饭：{rec.get('cfcd_name')}"

    @needs_cfcd
    def test_dried_goji_not_matched_to_fresh(self):
        rec, _ = FR.lookup("枸杞(干)")
        if rec is not None:
            assert rec["calorie"] > 150, "干枸杞被配到鲜枸杞"

    def test_strip_parens_refuses_form_words(self):
        assert FR._strip_parens("菠菜(鲜)") is None
        assert FR._strip_parens("米饭(生)") is None
        assert FR._strip_parens("鸡枞(均值)") == "鸡枞"     # 均值不是形态


class TestNoReverseMatch:
    """★ 坑 2：只接受前缀修饰，不接受后缀追加。"""

    @needs_cfcd
    def test_chicken_not_matched_to_chicken_floss(self):
        """"鸡肉"≈140~170kcal，不能被"鸡肉松"440kcal 吃掉。"""
        rec, how = FR.lookup("鸡肉")
        if rec is not None:
            assert rec["calorie"] < 250, f"鸡肉被配到加工品：{rec.get('cfcd_name')}"

    def test_prefix_whitelist_excludes_species(self):
        """前缀白名单里不能有"毛""驴""牛""墨"这类会变成另一食材的字。"""
        assert "毛" not in FR._PREFIX_OK
        assert "驴" not in FR._PREFIX_OK
        assert "纯" in FR._PREFIX_OK
        assert "中华" in FR._PREFIX_OK


class TestProcessedNotBare:
    """★ 坑 3：加工/脱水品不能裸名进索引。"""

    @needs_cfcd
    def test_cabbage_is_fresh_not_dehydrated(self):
        """"白菜"应拿到鲜白菜（约 20kcal），不能是"白菜（脱水）"305kcal。"""
        rec, how = FR.lookup("白菜")
        if rec is not None:
            assert rec["calorie"] < 100, f"白菜被配到脱水品：{rec.get('cfcd_name')}"

    @needs_cfcd
    def test_fungus_keeps_form(self):
        """"木耳"鲜/干差异巨大（27 vs 265），带形态的应保留完整名。"""
        idx = FR.load()
        assert "木耳（干）" in idx or "木耳（水发）" in idx


class TestApply:
    def test_apply_fills_fields(self):
        item = {"food_name": "鸡蛋", "calorie": 227.5, "protein": 16.7}
        if _has_cfcd():
            assert FR.apply(item) is True
            assert item["calorie"] != 227.5
            assert item.get("reference_match")
        else:
            pytest.skip("缺少 cfcd_reference.json")

    def test_apply_leaves_unknown_untouched(self):
        item = {"food_name": "绝对不存在的食物zzz", "calorie": 123.0}
        assert FR.apply(item) is False
        assert item["calorie"] == 123.0

    def test_load_is_cached(self):
        a = FR.load()
        b = FR.load()
        assert a is b


class TestGracefulDegradation:
    def test_missing_files_yield_empty_index(self, monkeypatch, tmp_path):
        monkeypatch.setattr(FR, "CFCD_PATH", str(tmp_path / "no1.json"))
        monkeypatch.setattr(FR, "REF_PATH", str(tmp_path / "no2.json"))
        FR.reset()
        assert FR.load() == {}
        assert FR.lookup("鸡蛋") == (None, "")
        assert FR.apply({"food_name": "鸡蛋"}) is False


class TestPreferDefaultForm:
    """★ 检索后重排：用户问"鸡蛋"要答默认形态，不是"鸡蛋（藏鸡蛋）"。"""

    def _hit(self, collection, name, score=0.01):
        return {"_collection": collection, "content": f"{name}（测试类别）：每100克。",
                "score": score, "metadata": {}}

    def test_short_name_wins_within_group(self):
        from services.knowledge_router import _prefer_default_form
        pool = [self._hit("kb_food", "鸡蛋（藏鸡蛋）"),
                self._hit("kb_food", "鸡蛋")]
        _prefer_default_form(pool)
        assert pool[0]["content"].startswith("鸡蛋（测试")

    def test_different_foods_keep_score_order(self):
        """组间不能被打乱：不相关的食物不能被提到前面。"""
        from services.knowledge_router import _prefer_default_form
        pool = [self._hit("kb_food", "牛肉", score=0.9),
                self._hit("kb_food", "鸡蛋（藏鸡蛋）", score=0.1),
                self._hit("kb_food", "鸡蛋", score=0.05)]
        _prefer_default_form(pool)
        assert pool[0]["content"].startswith("牛肉")

    def test_non_food_collections_untouched(self):
        from services.knowledge_router import _prefer_default_form
        pool = [self._hit("kb_food", "鸡蛋（藏鸡蛋）"),
                self._hit("kb_literature", "循证证据：xxx"),
                self._hit("kb_food", "鸡蛋")]
        _prefer_default_form(pool)
        assert pool[0]["content"].startswith("鸡蛋（测试")
        assert pool[-1]["content"].startswith("循证证据")

    def test_single_item_noop(self):
        from services.knowledge_router import _prefer_default_form
        pool = [self._hit("kb_food", "鸡蛋")]
        _prefer_default_form(pool)
        assert len(pool) == 1

    def test_empty_noop(self):
        from services.knowledge_router import _prefer_default_form
        _prefer_default_form([])          # 不应抛异常
