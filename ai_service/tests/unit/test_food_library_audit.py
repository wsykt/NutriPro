# -*- coding: utf-8 -*-
"""食物库体检看板端点测试。

不变量：
1. 统计口径正确（条数、平均、可疑/缺失计数）；
2. **判据只有一份**：可疑项必须由 ``agent.food_quality.check_nutrition`` 判定，
   所以「双阈值」「酒精类目豁免」在这里都要成立（否则看板会与 AI 回答自相矛盾）；
3. 数据源不可用时返回 503，而不是一个 total=0 的假看板。
"""
import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from routers import food_library  # noqa: E402


def _client():
    app = FastAPI()
    app.include_router(food_library.router)
    return TestClient(app)


def _food(name, category, calorie, protein=0, carb=0, fat=0):
    return {
        "food_name": name, "food_category": category,
        "calorie": calorie, "protein": protein, "carb": carb, "fat": fat,
        "diet_fiber": 0, "gi_value": None,
    }


@pytest.fixture
def sample(monkeypatch):
    rows = [
        # 自洽：4*3.3 + 4*4.9 + 9*3.6 = 65.0
        _food("牛奶", "奶类", 65.0, 3.3, 4.9, 3.6),
        _food("苹果", "水果", 53.0, 0.2, 13.5, 0.2),
        # 可疑：反算 4*16.2 + 4*5.3 + 9*3.6 = 118.4，标称 71.7
        _food("牛奶(脏)", "奶类", 71.7, 16.2, 5.3, 3.6),
        # 酒精豁免：调味料，反算远低于标称，不应判可疑
        _food("黄酒", "调味料", 66.0, 1.6, 5.0, 0.0),
        # 缺热量
        _food("未知食物", "其他", None),
    ]
    monkeypatch.setattr(food_library.data_tools, "foods", lambda: rows)
    return _client()


def test_summary_and_categories(sample):
    r = sample.get("/api/v1/food/library-audit")
    assert r.status_code == 200
    payload = r.json()["data"]

    assert payload["total"] == 5
    # 分类按条数降序：奶类 2，其余各 1
    cats = payload["categories"]
    assert cats[0]["category"] == "奶类"
    assert cats[0]["count"] == 2
    assert cats[0]["avg_calorie"] == pytest.approx(68.35, abs=0.06)  # (65.0+71.7)/2


def test_quality_counts_and_alcohol_exemption(sample):
    payload = sample.get("/api/v1/food/library-audit").json()["data"]
    q = payload["quality"]

    assert q["suspect"] == 1, "只有「牛奶(脏)」应判可疑"
    assert q["missing"] == 1, "无热量值应计入 missing"
    assert q["ok"] == 3, "牛奶/苹果/黄酒（酒精豁免）应为 ok"
    assert q["suspect_rate"] == pytest.approx(0.2, abs=1e-6)

    s = q["suspects"][0]
    assert s["name"] == "牛奶(脏)"
    assert s["calorie"] == pytest.approx(71.7)
    assert s["atwater"] == pytest.approx(118.4, abs=0.1)
    assert s["deviation"] > 0.3


def test_category_suspect_counter(sample):
    payload = sample.get("/api/v1/food/library-audit").json()["data"]
    milk = next(c for c in payload["categories"] if c["category"] == "奶类")
    assert milk["suspect"] == 1
    other = next(c for c in payload["categories"] if c["category"] == "水果")
    assert other["suspect"] == 0


def test_suspects_sorted_by_deviation(sample):
    payload = sample.get("/api/v1/food/library-audit").json()["data"]
    devs = [s["deviation"] for s in payload["quality"]["suspects"]]
    assert devs == sorted(devs, reverse=True)


def test_source_unavailable_returns_503(monkeypatch):
    monkeypatch.setattr(food_library.data_tools, "foods", lambda: None)
    r = _client().get("/api/v1/food/library-audit")
    assert r.status_code == 503
    assert r.json()["detail"] == "FOOD_SOURCE_UNAVAILABLE"


def test_limit_suspects_is_capped(monkeypatch):
    rows = [_food("可疑%d" % i, "水果", 100 + i, 0, 0, 0) for i in range(5)]
    monkeypatch.setattr(food_library.data_tools, "foods", lambda: rows)
    r = _client().get("/api/v1/food/library-audit", params={"limit_suspects": 2})
    q = r.json()["data"]["quality"]
    assert len(q["suspects"]) == 2
    assert q["suspects_truncated"] is True
