# -*- coding: utf-8 -*-
"""P1 数据工具层测试：请求构造 / 响应协商 / 失败降级 / 工具目录。

全部 mock HTTP（monkeypatch requests.get），不依赖 Java 服务在线。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from config.settings import settings  # noqa: E402
from agent import data_tools  # noqa: E402


class FakeResp:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else str(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _capture(monkeypatch, resp=None, exc=None):
    calls = {}
    def fake_get(url, params=None, headers=None, timeout=None):
        calls["url"] = url
        calls["params"] = params
        calls["headers"] = headers or {}
        calls["timeout"] = timeout
        if exc is not None:
            raise exc
        return resp
    monkeypatch.setattr("requests.get", fake_get)
    return calls


def _ok_data(data):
    return FakeResp(200, {"ok": True, "data": data})


# ============================================================
# 基础行为
# ============================================================

def test_get_success_returns_data_with_auth_header(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", "tok-123")
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://127.0.0.1:8082")
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    calls = _capture(monkeypatch, resp=_ok_data({"user_id": 1}))
    out = data_tools.user_profile(1)
    assert out == {"user_id": 1}
    assert calls["url"] == "http://127.0.0.1:8082/api/internal/tools/user-profile"
    assert calls["params"] == {"userId": 1}
    assert calls["headers"]["X-Internal-Token"] == "tok-123"
    assert calls["timeout"] == settings.DATA_TOOLS_TIMEOUT


def test_trace_id_propagated(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    monkeypatch.setattr("observability.current_trace_id", lambda: "trace-abc")
    calls = _capture(monkeypatch, resp=_ok_data({}))
    data_tools.foods()
    assert calls["headers"].get("X-Trace-Id") == "trace-abc"


def test_disabled_switch_short_circuits(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", False)
    calls = _capture(monkeypatch, resp=_ok_data({}))
    assert data_tools.user_profile(1) is None
    assert calls == {}          # 开关关闭时一个请求都不发


def test_http_error_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    _capture(monkeypatch, resp=FakeResp(500, text="boom"))
    assert data_tools.user_profile(1) is None


def test_business_error_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    _capture(monkeypatch, resp=FakeResp(200, {"ok": False, "error": "nope"}))
    assert data_tools.diet_recent(1) is None


def test_network_exception_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    _capture(monkeypatch, exc=ConnectionError("refused"))
    assert data_tools.exercise_recent(1) is None


def test_bad_json_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    _capture(monkeypatch, resp=FakeResp(200, payload=None, text="not json"))
    assert data_tools.body_trend(1) is None


def test_empty_token_omits_header(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", "")
    calls = _capture(monkeypatch, resp=_ok_data({}))
    data_tools.user_profile(1)
    assert "X-Internal-Token" not in calls["headers"]


# ============================================================
# 工具 → 端点/参数映射
# ============================================================

def test_tool_paths_and_params(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    seen = []

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.append((url.split("/tools/")[-1], params))
        return _ok_data({})

    monkeypatch.setattr("requests.get", fake_get)
    data_tools.diet_recent(7, days=3)
    data_tools.exercise_recent(7)
    data_tools.body_trend(7, days=90)
    data_tools.recipe_search("番茄", limit=3)
    data_tools.foods()

    assert seen[0] == ("diet-recent", {"userId": 7, "days": 3})
    assert seen[1] == ("exercise-recent", {"userId": 7, "days": 30})
    assert seen[2] == ("body-trend", {"userId": 7, "days": 90})
    assert seen[3] == ("recipe-search", {"q": "番茄", "limit": 3})
    assert seen[4] == ("foods", {})


def test_foods_unwraps_list(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    _capture(monkeypatch, resp=_ok_data({"count": 2, "foods": [{"food_name": "米饭"}, {"food_name": "鸡蛋"}]}))
    out = data_tools.foods()
    assert isinstance(out, list) and len(out) == 2


# ============================================================
# 工具目录
# ============================================================

def test_tool_schemas_shape():
    schemas = data_tools.tool_schemas()
    names = [s["name"] for s in schemas]
    assert names == ["get_user_profile", "get_diet_recent", "get_exercise_recent",
                     "get_body_trend", "search_recipes", "get_foods",
                     # 多 Agent 饮食链路：单餐营养快照
                     "get_diet_meal_analysis",
                     # WP-04 只读工具扩展
                     "get_diet_compare", "get_adherence_stats"]
    for s in schemas:
        assert s["description"]
        assert s["parameters"]["type"] == "object"


def test_call_tool_by_name(monkeypatch):
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    _capture(monkeypatch, resp=_ok_data({"records": []}))
    out = data_tools.call_tool("get_exercise_recent", user_id=1)
    assert out == {"records": []}


def test_call_tool_unknown_returns_none():
    assert data_tools.call_tool("nope") is None


def test_render_diet_range_partial_days_not_zero():
    """部分天数有记录 ≠ 其余天没吃：必须显式声明未记录。"""
    diet = {
        "days": 7,
        "meals": [{"eat_date": "2026-11-13", "kcal": 500, "protein_g": 20,
                   "fat_g": 10, "carb_g": 60}],
        "totals": {"kcal": 500},
    }
    text = data_tools.render_diet_range(diet, "近7日")
    assert "其余 6 天没有记录" in text
    assert "不能推断为没吃" in text


def test_render_diet_range_full_coverage_has_no_gap_note():
    diet = {
        "days": 1,
        "meals": [{"eat_date": "2026-11-13", "kcal": 500}],
        "totals": {"kcal": 500},
    }
    text = data_tools.render_diet_range(diet, "今日")
    assert "没有记录" not in text
