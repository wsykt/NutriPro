# -*- coding: utf-8 -*-
"""WP-05 饮食写回 + 两段式确认（提议 → 确认 → 落库）测试。

核心不变量：
1. 第一段只产出提议，不落库；抽不到份量/食物不提议（宁可漏，不可编）；
2. 食物解析不唯一时带 candidates，且**不注入 food_id**——必须用户选；
   候选按相似度排序（完全同名 > 去括号同名 > 前缀 > 包含 > 别名，
   docs/194），但排序不改变"必须由用户选"的语义；
3. 一条消息多个食物 → 一个含多条明细的提议；任一条解析不到/有歧义，
   整批不可提交，反馈点名卡住的那一条（docs/194）；
4. 提议参数只含连接器声明字段，确认时按线上名转发；
5. 同一 client_token 重复确认只写一次；失败不缓存、可原地重试；
   批量确认是**一次**批量事务请求，任一条失败整批回滚（docs/194）。
"""

import os
import sys
from datetime import date

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent import write_intent  # noqa: E402
from agent.write_intent import detect_write_intent  # noqa: E402
from config.settings import settings  # noqa: E402

TODAY = date(2026, 10, 17)

CATALOG = [
    {"food_id": 1, "food_name": "米饭", "calorie": 116},
    {"food_id": 2, "food_name": "鸡蛋(煮)", "calorie": 144},
    {"food_id": 3, "food_name": "鸡蛋(炒)", "calorie": 199},
    {"food_id": 4, "food_name": "鸡胸肉", "calorie": 133},
    {"food_id": 5, "food_name": "牛奶", "calorie": 54},
    {"food_id": 6, "food_name": "香蕉", "calorie": 93},
    {"food_id": 100, "food_name": "全麦面包", "calorie": 246},
    {"food_id": 101, "food_name": "芝士", "calorie": 328},
]


@pytest.fixture(autouse=True)
def _stub_catalog(monkeypatch):
    """食物库解析是只读外部依赖：单测不联网，固定成 CATALOG。"""
    monkeypatch.setattr(write_intent, "_load_food_catalog",
                        lambda force=False: CATALOG)


def _d(msg):
    return detect_write_intent(msg, today=TODAY)


def _params(p):
    return {k: v for k, v in p["params"].items() if k != "client_token"}


def _item(p, idx=0):
    return p["items"][idx]


class TestDietProposal:
    def test_bowl_of_rice(self):
        p = _d("帮我记一下今天午餐吃了一碗米饭")
        assert p is not None
        assert p["connector"] == "diet_add"
        assert _params(p) == {"eat_date": "2026-10-17", "meal_type": "午餐"}
        assert len(p["items"]) == 1
        item = _item(p)
        assert item["food_name"] == "米饭"
        assert item["eat_weight"] == 200
        assert item["food_id"] == 1
        assert item["match"] == "exact"
        # 碗→克的折算是估算，必须带原始数量与依据，不能只给克数
        assert item["weight_source"] == "estimated"
        assert item["amount_text"] == "1碗"
        assert item["unit"] == "碗"
        assert item["weight_basis"] == "按 1碗≈200g 折算"
        assert p["summary"] == "午餐 · 今天：米饭 1碗≈200g（估算）（精确匹配）"
        assert "1 条饮食明细" in p["impact"]
        assert "估算克重已标注" in p["impact"]
        assert len(p["params"]["client_token"]) == 32

    def test_gram_amount_and_yesterday_dinner(self):
        p = _d("记一下昨天晚饭吃了200g鸡胸肉")
        assert p["params"]["eat_date"] == "2026-10-16"
        assert p["params"]["meal_type"] == "晚餐"
        assert _item(p)["eat_weight"] == 200
        assert _item(p)["food_id"] == 4

    def test_half_bowl(self):
        p = _d("记录一下早餐吃了半碗米饭")
        assert _item(p)["eat_weight"] == 100
        assert p["params"]["meal_type"] == "早餐"

    def test_item_unit_uses_food_override(self):
        """「两个鸡蛋」按 ITEM_GRAM_PER_UNIT 的 50g/个 换算。"""
        p = _d("帮我记一下早上吃了两个鸡蛋")
        assert _item(p)["eat_weight"] == 100

    def test_milliliter_approximation(self):
        p = _d("记一下早餐喝了200ml牛奶")
        assert _item(p)["eat_weight"] == 200
        assert _item(p)["food_id"] == 5

    def test_no_meal_word_defaults_to_unclassified(self):
        p = _d("帮我记一下吃了100克米饭")
        assert p["params"]["meal_type"] == "未分类"

    def test_ambiguous_food_requires_choice(self):
        """同名多条 → 只给候选，不注入 food_id（不替用户猜食物）。"""
        p = _d("帮我记一下午餐吃了两个鸡蛋")
        assert p is not None
        item = _item(p)
        assert "food_id" not in item
        assert {c["food_id"] for c in item["candidates"]} == {2, 3}
        assert "1 条食物待选择" in p["summary"]

    def test_params_only_declared_keys(self):
        from connectors import get
        declared = {q.public for q in get("diet_add").params}
        p = _d("帮我记一下午餐吃了一碗米饭")
        assert set(p["params"]) <= declared

    # ------------------------------------------------------------
    # docs/194：候选按相似度排序
    # ------------------------------------------------------------

    def test_candidates_sorted_by_similarity(self, monkeypatch):
        """前缀匹配排在包含匹配前面，即使库内顺序相反。"""
        catalog = [
            {"food_id": 12, "food_name": "酸牛奶", "calorie": 72},
            {"food_id": 13, "food_name": "纯牛奶", "calorie": 65},
            {"food_id": 11, "food_name": "牛奶巧克力", "calorie": 500},
        ]
        monkeypatch.setattr(write_intent, "_load_food_catalog",
                            lambda force=False: catalog)
        p = _d("记一下早餐喝了一盒牛奶")
        item = _item(p)
        assert [c["food_name"] for c in item["candidates"]] == [
            "牛奶巧克力", "酸牛奶", "纯牛奶"]

    def test_same_name_multiple_still_candidates(self, monkeypatch):
        """完全同名多条：排序后仍是候选，不自动选一条。"""
        catalog = [
            {"food_id": 21, "food_name": "米饭", "calorie": 116},
            {"food_id": 22, "food_name": "米饭", "calorie": 130},
            {"food_id": 23, "food_name": "蛋炒饭", "calorie": 180},
        ]
        monkeypatch.setattr(write_intent, "_load_food_catalog",
                            lambda force=False: catalog)
        p = _d("记一下午餐吃了200g米饭")
        item = _item(p)
        assert "food_id" not in item
        assert [c["food_id"] for c in item["candidates"]] == [21, 22]

    def test_alias_in_brackets_matches(self, monkeypatch):
        """别名来自食物名括号里的写法（「土豆(马铃薯)」的「马铃薯」）。"""
        catalog = [{"food_id": 31, "food_name": "土豆(马铃薯)", "calorie": 77}]
        monkeypatch.setattr(write_intent, "_load_food_catalog",
                            lambda force=False: catalog)
        p = _d("记一下午餐吃了一份马铃薯饼")
        item = _item(p)
        assert [c["food_id"] for c in item["candidates"]] == [31]

    # ------------------------------------------------------------
    # docs/194：一条消息多个食物
    # ------------------------------------------------------------

    def test_multi_food_single_proposal(self):
        p = _d("记一下早饭吃了两个鸡蛋和一杯牛奶")
        assert p is not None
        assert p["connector"] == "diet_add"
        assert len(p["items"]) == 2
        assert p["params"]["meal_type"] == "早餐"

        egg, milk = p["items"]
        assert egg["food_name"] == "鸡蛋" and egg["eat_weight"] == 100
        assert "food_id" not in egg
        assert {c["food_id"] for c in egg["candidates"]} == {2, 3}
        assert egg["weight_source"] == "estimated"
        assert egg["amount_text"] == "2个"
        assert milk["food_name"] == "牛奶" and milk["eat_weight"] is None
        assert milk["food_id"] == 5
        # 杯型不统一：不在后端静默拍 250ml，交给用户在卡上选
        assert milk["needs_portion_confirm"] is True
        assert [o["grams"] for o in milk["portion_options"]] == [150, 250, 350]

        # 反馈里能看出各条的份量与匹配情况（估算值带来源）
        assert "鸡蛋 2个≈100g（估算）（2 个候选待选）" in p["summary"]
        assert "牛奶 份量待确认（精确匹配）" in p["summary"]
        assert "1 条食物待选择" in p["summary"]
        assert "1 条份量待确认" in p["summary"]
        assert "2 条饮食明细" in p["impact"]

    def test_bread_piece_requires_portion_choice(self):
        """全麦面包 50g/包：1片=50g 或 25g 必须由用户选，不再兜底 15g。"""
        p = _d("记一下早餐吃了两片全麦面包")
        item = _item(p)
        assert item["food_name"] == "全麦面包"
        assert item["eat_weight"] is None
        assert item["needs_portion_confirm"] is True
        assert [o["grams"] for o in item["portion_options"]] == [100, 50]
        assert all(o["per_piece_grams"] in (50, 25)
                   for o in item["portion_options"])
        assert "一包 50g" in item["weight_basis"]
        assert "1片 = 50g" in item["weight_basis"]
        assert "1片 = 25g" in item["weight_basis"]
        assert "份量待确认" in p["summary"]

    def test_unregistered_slice_food_requires_weight(self):
        """未登记"片"口径的食物：不退回 15g，也不编口径选项，只要求填克重。"""
        p = _d("记一下早餐吃了两片芝士")
        item = _item(p)
        assert item["eat_weight"] is None
        assert item["needs_portion_confirm"] is True
        assert "portion_options" not in item
        assert "请填写克重" in item["weight_basis"]
        assert "份量待确认" in p["summary"]

    def test_egg_uses_single_common_spec(self):
        """鸡蛋有单一常见规格（50g/个），不弹选择，但仍标 estimated。"""
        p = _d("记一下早餐吃了两个鸡蛋")
        item = _item(p)
        assert item["eat_weight"] == 100
        assert not item.get("needs_portion_confirm")
        assert item["weight_source"] == "estimated"
        assert "1个≈50g" in item["weight_basis"]

    def test_one_unmatched_blocks_whole_batch(self):
        """任一条解析不到 → 整批不提交，并点名卡住的那一条。"""
        p = _d("记一下早餐吃了两个鸡蛋和一碗螺蛳粉")
        assert p is not None
        assert p["items"][1]["food_name"] == "螺蛳粉"
        assert p["items"][1]["match"] == "not_found"
        assert "food_id" not in p["items"][1]
        assert [b["food_name"] for b in p["blocked"]] == ["螺蛳粉"]
        assert "未找到" in p["summary"]
        assert "本次不会写入任何记录" in p["impact"]
        assert "第 2 条「螺蛳粉」" in p["impact"]

    def test_duplicate_food_in_one_message_recorded_once(self):
        p = _d("记一下早餐吃了两个鸡蛋，又吃了两个鸡蛋")
        assert len(p["items"]) == 1


# 切词用食物库：覆盖"收尾字不在旧白名单"的常见食物（docs/207）
SEG_CATALOG = [
    {"food_id": 41, "food_name": "馒头(均值)", "calorie": 223, "food_category": "主食"},
    {"food_id": 42, "food_name": "馒头(白面)", "calorie": 236, "food_category": "主食"},
    {"food_id": 43, "food_name": "橙子", "calorie": 48, "food_category": "水果"},
    {"food_id": 44, "food_name": "梨", "calorie": 51, "food_category": "水果"},
    {"food_id": 45, "food_name": "香蕉", "calorie": 93, "food_category": "水果"},
    {"food_id": 46, "food_name": "午餐肉", "calorie": 229, "food_category": "肉类"},
]


class TestDietSegmentation:
    """docs/201 D3 / docs/207：份量旁边的单位、数量、餐次、口语量词要能切干净。"""

    @pytest.fixture(autouse=True)
    def _catalog(self, monkeypatch):
        monkeypatch.setattr(write_intent, "_load_food_catalog",
                            lambda force=False: SEG_CATALOG)

    def test_daily_food_without_whitelisted_suffix_is_not_dropped(self):
        """「100克馒头」不再显示"无法记录"，而是给出候选让用户选。"""
        p = _d("帮我记一下早餐吃了100克馒头")
        item = _item(p)
        assert item["food_name"] == "馒头"
        assert item["eat_weight"] == 100
        assert "food_id" not in item
        assert {c["food_id"] for c in item["candidates"]} == {41, 42}
        assert not p.get("blocked")

    def test_colloquial_quantifier(self):
        """「一根香蕉」：口语量词本身不进食物名。"""
        p = _d("记一下下午吃了一根香蕉")
        item = _item(p)
        assert item["food_name"] == "香蕉"
        assert item["eat_weight"] == 75  # UNIT_TO_GRAMS["根"]
        assert item["food_id"] == 45

    def test_single_char_food_from_catalog(self):
        """「梨」单字名：库里有就能认，长度不再一刀切。"""
        p = _d("记一下上午吃了100克梨")
        assert _item(p)["food_name"] == "梨"
        assert _item(p)["food_id"] == 44

    def test_single_char_not_promoted_by_library_prefix(self, monkeypatch):
        """「水」不能因为库里有"水萝卜"就被前缀匹配记成食物（保持未识别）。"""
        monkeypatch.setattr(write_intent, "_load_food_catalog", lambda force=False: [
            {"food_id": 61, "food_name": "水萝卜", "calorie": 20,
             "food_category": "蔬菜"}])
        p = _d("记一下今天喝了两杯水")
        assert p["items"][0]["food_name"] == ""
        assert "两杯" in p["blocked"][0]["message"]

    def test_food_name_after_amount(self):
        p = _d("记一下午餐吃了100克橙子")
        assert _item(p)["food_name"] == "橙子"
        assert _item(p)["food_id"] == 43

    def test_food_name_before_amount(self):
        """「馒头100克」：食物名在份量前面也要能切。"""
        p = _d("帮我记一下吃了馒头100克")
        item = _item(p)
        assert item["food_name"] == "馒头"
        assert item["eat_weight"] == 100

    def test_food_name_before_amount_after_meal_word(self):
        p = _d("记录一下早餐吃了馒头100克")
        assert _item(p)["food_name"] == "馒头"

    def test_food_name_followed_by_meal_word(self):
        """食物名后直接粘餐次词（无标点）时从餐次词处截断。"""
        p = _d("记一下吃了100克馒头早餐")
        assert _item(p)["food_name"] == "馒头"

    def test_food_with_meal_char_inside_is_intact(self):
        """「午餐肉」本身含餐次字，不能被切坏。"""
        p = _d("记一下午餐吃了100克午餐肉")
        item = _item(p)
        assert item["food_name"] == "午餐肉"
        assert item["food_id"] == 46

    def test_food_missing_from_library_is_named_not_silent(self):
        """库里没有「包子」：点名"第 1 条「包子」找不到"，不许猜近似食物。"""
        p = _d("帮我记一下早餐吃了两个包子")
        assert p is not None
        assert p["items"][0]["food_name"] == "包子"
        assert p["items"][0]["match"] == "not_found"
        assert "food_id" not in p["items"][0]
        assert [b["food_name"] for b in p["blocked"]] == ["包子"]
        assert "第 1 条「包子」" in p["impact"]


class TestCandidateDisambiguation:
    """docs/201 D4 / docs/207：同名候选必须带出可区分信息，顺序稳定。"""

    RED_SWEET_POTATO = [
        {"food_id": 434, "food_name": "红薯", "calorie": 61, "food_category": "蔬菜"},
        {"food_id": 283, "food_name": "红薯", "calorie": 61, "food_category": "主食"},
    ]

    def _candidates(self, monkeypatch, catalog, message="记一下午餐吃了200g红薯"):
        monkeypatch.setattr(write_intent, "_load_food_catalog",
                            lambda force=False: catalog)
        p = _d(message)
        item = _item(p)
        assert "food_id" not in item
        return item["candidates"]

    def test_same_name_candidates_are_distinguishable(self, monkeypatch):
        cands = self._candidates(monkeypatch, self.RED_SWEET_POTATO)
        displays = [c["food_name"] for c in cands]
        assert len(set(displays)) == len(displays), displays
        assert [c["food_id"] for c in cands] == [283, 434]
        labels = " ".join(displays)
        assert "主食" in labels and "蔬菜" in labels
        assert "编号 283" in displays[0] and "编号 434" in displays[1]
        # 原始库名保留在 canonical_name，展示名不吞掉真实名称
        assert [c["canonical_name"] for c in cands] == ["红薯", "红薯"]

    def test_order_is_stable_regardless_of_catalog_order(self, monkeypatch):
        first = self._candidates(monkeypatch, self.RED_SWEET_POTATO)
        second = self._candidates(monkeypatch, list(reversed(self.RED_SWEET_POTATO)))
        assert [c["food_id"] for c in first] == [c["food_id"] for c in second]
        assert [c["food_name"] for c in first] == [c["food_name"] for c in second]

    def test_distinct_names_keep_plain_text(self, monkeypatch):
        """名称本身能区分的候选不加编号后缀，文案保持原样。"""
        catalog = [
            {"food_id": 2, "food_name": "鸡蛋(煮)", "calorie": 144},
            {"food_id": 3, "food_name": "鸡蛋(炒)", "calorie": 199},
        ]
        cands = self._candidates(monkeypatch, catalog,
                                 message="帮我记一下午餐吃了两个鸡蛋")
        assert [c["food_name"] for c in cands] == ["鸡蛋(煮)", "鸡蛋(炒)"]
        assert [c["label"] for c in cands] == ["鸡蛋(煮)", "鸡蛋(炒)"]
        assert [c["state"] for c in cands] == ["煮", "炒"]
        assert all(c["food_category"] is None for c in cands)


class TestDietNegative:
    def test_no_amount_not_proposed(self):
        assert _d("记一下午餐吃了米饭") is None

    def test_no_food_match_blocks_with_reason(self):
        """匹配不到不等于静默丢弃：给"无法记录"卡并点名食物。"""
        p = _d("帮我记一下午餐吃了200g龙须菜")
        assert p is not None
        assert p["blocked"][0]["food_name"] == "龙须菜"
        assert "龙须菜" in p["impact"]

    def test_question_not_proposed(self):
        assert _d("帮我记一下今天吃了200g米饭吗？") is None

    def test_drink_without_food_name_blocks_with_reason(self):
        p = _d("记一下今天喝了两杯水")
        assert p is not None
        assert p["items"][0]["food_name"] == ""
        assert "两杯" in p["blocked"][0]["message"]

    def test_exercise_still_wins(self):
        p = _d("帮我记一下今天跑步30分钟")
        assert p["connector"] == "exercise_add"


# ============================================================
# 第二段：提议 → 确认（同一 token 只写一次）
# ============================================================

class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import connector_write
    app = FastAPI()
    app.include_router(connector_write.router)
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", True)
    return TestClient(app)


def _confirm_body(p, user_id=7, actor_id=None):
    # docs/214：写回确认必须带操作人；默认与 subject 相同（本人操作）
    return {"user_id": user_id, "actor_id": user_id if actor_id is None else actor_id,
            "connector": p["connector"], "params": p["params"], "items": p["items"]}


class TestDietConfirm:
    def test_proposal_confirm_writes_once(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {
                "meal_id": 12, "total": 1, "written": 1,
                "items": [{"item_id": 13, "food_id": 1,
                           "food_name": "米饭", "eat_weight": 200}]}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("帮我记一下今天午餐吃了一碗米饭")
        body = _confirm_body(p)

        first = client.post("/api/v1/connector/write/confirm", json=body)
        assert first.status_code == 200, first.text
        data = first.json()["data"]
        assert data["written"] == 1
        assert data["meal_id"] == 12
        assert data["items"][0]["result"]["item_id"] == 13

        second = client.post("/api/v1/connector/write/confirm", json=body)
        assert second.status_code == 200
        assert second.json()["data"]["deduplicated"] is True
        assert calls["n"] == 1  # 同一 token 不会写第二条

    def test_selected_candidate_is_forwarded(self, client, monkeypatch):
        seen = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            seen["json"] = json
            return _Resp(200, {"ok": True, "data": {"meal_id": 20, "written": 1,
                                                    "items": [{"item_id": 21}]}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("帮我记一下午餐吃了两个鸡蛋")
        assert "food_id" not in _item(p)
        _item(p)["food_id"] = 3  # 模拟用户在候选里选定「鸡蛋(炒)」

        resp = client.post("/api/v1/connector/write/confirm", json=_confirm_body(p))
        assert resp.status_code == 200, resp.text
        line = seen["json"]["items"][0]
        assert line["foodId"] == 3
        assert line["eatWeight"] == 100
        assert seen["json"]["mealType"] == "午餐"

    def test_user_edited_weight_flows_through_and_keeps_source(self, client, monkeypatch):
        seen = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            seen["json"] = json
            return _Resp(200, {"ok": True, "data": {"meal_id": 22, "written": 1,
                                                    "items": [{"item_id": 23}]}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("帮我记一下早餐吃了两个鸡蛋")
        _item(p)["food_id"] = 2
        # 用户在卡上把估算的 100g 改成 120g
        _item(p)["eat_weight"] = 120
        _item(p)["weight_source"] = "user"

        resp = client.post("/api/v1/connector/write/confirm", json=_confirm_body(p))
        assert resp.status_code == 200, resp.text
        # 保存用的是最终确认值，不是最初的估算值
        assert seen["json"]["items"][0]["eatWeight"] == 120
        # 审计回执里能区分"用户改过"与"估算"
        assert resp.json()["data"]["items"][0]["weight_source"] == "user"
        assert resp.json()["data"]["items"][0]["eat_weight"] == 120

    def test_batch_writes_in_single_transaction_request(self, client, monkeypatch):
        bodies = []

        def fake_post(url, json=None, headers=None, timeout=None):
            bodies.append(json)
            return _Resp(200, {"ok": True, "data": {
                "meal_id": 30, "total": 2, "written": 2,
                "items": [{"item_id": 31, "food_id": 2, "food_name": "鸡蛋", "eat_weight": 100},
                          {"item_id": 32, "food_id": 5, "food_name": "牛奶", "eat_weight": 250}]}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("记一下早饭吃了两个鸡蛋和一杯牛奶")
        _item(p, 0)["food_id"] = 2  # 用户选定「鸡蛋(煮)」
        _item(p, 1)["eat_weight"] = 250  # 用户在卡上选了常规马克杯 250ml

        resp = client.post("/api/v1/connector/write/confirm", json=_confirm_body(p))
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["total"] == 2 and data["written"] == 2

        # 整批只发一次请求，同一令牌，明细随 body 一起走
        assert len(bodies) == 1
        body = bodies[0]
        assert body["clientToken"] == p["params"]["client_token"]
        assert body["actorId"] == 7  # 操作人贯通到写端
        assert body["userId"] == 7
        assert body["mealType"] == "早餐"
        assert body["eatDate"] == "2026-10-17"
        assert [i["foodId"] for i in body["items"]] == [2, 5]
        assert [i["eatWeight"] for i in body["items"]] == [100, 250]

    def test_batch_blocks_before_any_write(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("记一下早饭吃了两个鸡蛋和一杯牛奶")  # 鸡蛋未选候选
        resp = client.post("/api/v1/connector/write/confirm", json=_confirm_body(p))
        assert resp.status_code == 400
        body = resp.json()
        assert body["detail"] == "BATCH_BLOCKED"
        assert "第 1 条「鸡蛋」" in body["message"]
        assert calls["n"] == 0  # 一条都没写，不存在写一半

    def test_batch_names_unmatched_item(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("记一下早餐吃了两个鸡蛋和一碗螺蛳粉")
        _item(p, 0)["food_id"] = 2
        resp = client.post("/api/v1/connector/write/confirm", json=_confirm_body(p))
        assert resp.status_code == 400
        assert "第 2 条「螺蛳粉」" in resp.json()["message"]
        assert calls["n"] == 0

    def test_batch_replays_same_token(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {
                "meal_id": 40, "written": 2,
                "items": [{"item_id": 41}, {"item_id": 42}]}})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("记一下早饭吃了两个鸡蛋和一杯牛奶")
        _item(p, 0)["food_id"] = 2
        _item(p, 1)["eat_weight"] = 250  # 已选杯型，才允许整批确认
        body = _confirm_body(p)

        assert client.post("/api/v1/connector/write/confirm", json=body).status_code == 200
        second = client.post("/api/v1/connector/write/confirm", json=body)
        assert second.status_code == 200
        assert second.json()["data"]["deduplicated"] is True
        assert calls["n"] == 1  # 整批只写一次，重放不再发请求

    def test_batch_failure_reports_whole_rollback(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(500, {"ok": False, "error": "write failed"})

        monkeypatch.setattr("requests.post", fake_post)
        p = _d("记一下早饭吃了两个鸡蛋和一杯牛奶")
        _item(p, 0)["food_id"] = 2
        _item(p, 1)["eat_weight"] = 250
        resp = client.post("/api/v1/connector/write/confirm", json=_confirm_body(p))
        assert resp.status_code == 502
        msg = resp.json()["message"]
        assert "未写入任何记录" in msg
        assert "整体回滚" in msg
        assert calls["n"] == 1  # 一次批量请求，失败即整批回滚

    def test_items_rejected_for_non_diet_connector(self, client):
        resp = client.post("/api/v1/connector/write/confirm",
                           json={"user_id": 7, "actor_id": 7, "connector": "exercise_add",
                                 "params": {"exercise_type": "跑步"},
                                 "items": [{"food_name": "米饭", "eat_weight": 100}]})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "ITEMS_NOT_SUPPORTED"

    def test_actor_required_fail_closed(self, client, monkeypatch):
        """旧调用方不带 actor_id：拒绝（fail-closed），一个请求都不发。"""
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"meal_id": 1}})

        monkeypatch.setattr("requests.post", fake_post)
        body = _confirm_body(_d("帮我记一下今天午餐吃了一碗米饭"))
        body.pop("actor_id")

        resp = client.post("/api/v1/connector/write/confirm", json=body)
        assert resp.status_code == 400
        assert resp.json()["detail"] == "WRITEBACK_ACTOR_REQUIRED"
        assert calls["n"] == 0

    def test_writeback_denied_after_unbind_is_not_retryable(self, client, monkeypatch):
        """发起 → 解绑 → 写回：写端 403，原样上报，不降级成 502。"""
        def fake_post(url, json=None, headers=None, timeout=None):
            return _Resp(403, {"ok": False, "code": "WRITEBACK_NOT_AUTHORIZED",
                               "reason": "RELATION_REVOKED",
                               "error": "writeback not authorized: RELATION_REVOKED"})

        monkeypatch.setattr("requests.post", fake_post)
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_confirm_body(_d("帮我记一下今天午餐吃了一碗米饭")))

        assert resp.status_code == 403, resp.text
        body = resp.json()
        assert body["detail"] == "WRITEBACK_NOT_AUTHORIZED"
        assert body["reason"] == "RELATION_REVOKED"
        assert "未写入任何记录" in body["message"]

    def test_writeback_auth_unavailable_is_503(self, client, monkeypatch):
        """授权查询不可用：503 可重试，不能被当成 502/500。"""
        def fake_post(url, json=None, headers=None, timeout=None):
            return _Resp(503, {"ok": False, "code": "WRITEBACK_AUTH_UNAVAILABLE",
                               "error": "writeback not authorized: LOOKUP_UNAVAILABLE"})

        monkeypatch.setattr("requests.post", fake_post)
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_confirm_body(_d("帮我记一下今天午餐吃了一碗米饭")))

        assert resp.status_code == 503, resp.text
        assert resp.json()["detail"] == "WRITEBACK_AUTH_UNAVAILABLE"

    def test_legacy_single_params_still_supported(self, client, monkeypatch):
        """无 items 的旧提议形态仍可确认（ainative 旧入口/在途卡片）。"""
        def fake_post(url, json=None, headers=None, timeout=None):
            return _Resp(200, {"ok": True, "data": {"meal_id": 30}})

        monkeypatch.setattr("requests.post", fake_post)
        resp = client.post("/api/v1/connector/write/confirm",
                           json={"user_id": 7, "actor_id": 7, "connector": "diet_add",
                                 "params": {"eat_date": "2026-10-17",
                                            "meal_type": "午餐",
                                            "food_name": "米饭",
                                            "food_id": 1, "eat_weight": 200,
                                            "client_token": "legacy-token"}})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["meal_id"] == 30
