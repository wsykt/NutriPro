# -*- coding: utf-8 -*-
"""P0 连接器协议化测试：声明完整性 / 参数装配 / 治理闸门 / 兼容 facade。

分四层：
1. 注册表层（重名拒绝、未知查询、目录顺序）；
2. 参数装配层（公开名→线上名、默认值、必填缺失、多余参数）；
3. 运行时层（HTTP 成功/失败降级、开关短路、写回治理）；
4. 兼容层（data_tools facade 与旧行为逐项一致 + schema 不漂移）。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from config.settings import settings  # noqa: E402
from connectors import (  # noqa: E402
    ConnectorArgError,
    ConnectorError,
    ConnectorSpec,
    ParamSpec,
    build_wire_params,
    by_tool_name,
    call,
    call_tool,
    describe,
    get,
    names,
    register,
    tool_schemas,
    unregister,
)
from connectors import registry  # noqa: E402,F401  兼容旧引用路径


# ============================================================
# 1. 注册表层
# ============================================================

class TestRegistry:
    def test_builtins_registered_in_order(self):
        assert names() == ["user_profile", "diet_recent", "exercise_recent",
                           "body_trend", "recipe_search", "foods",
                           # 多 Agent 饮食链路：单餐营养快照（按 meal_id 精确回读）
                           "diet_meal_analysis",
                           # WP-04：P2 只读工具扩展
                           "diet_compare", "adherence_stats",
                           # WP-05：饮食写回
                           "exercise_add", "diet_add",
                           # docs/228：档案更正落库（对话明确陈述）
                           "profile_correction",
                           # docs/194：批量饮食写回（同一事务）
                           "diet_add_batch"]

    def test_duplicate_register_rejected(self):
        spec = ConnectorSpec(name="foods", tool_name="x", path="/x", description="x")
        with pytest.raises(ValueError):
            register(spec)

    def test_bad_access_level_rejected(self):
        spec = ConnectorSpec(name="zz", tool_name="x", path="/x",
                             description="x", access="admin")
        with pytest.raises(ValueError):
            register(spec)

    def test_relative_path_rejected(self):
        spec = ConnectorSpec(name="zz", tool_name="x", path="api/internal",
                             description="x")
        with pytest.raises(ValueError):
            register(spec)

    def test_by_tool_name_lookup(self):
        assert by_tool_name("get_diet_recent").name == "diet_recent"
        assert by_tool_name("nope") is None

    def test_read_write_path_separation(self):
        """读写分治不变量：read 全在 /tools/，write 全在 /tools-write/。

        两类端点的治理边界必须体现在 URL 前缀上（审计按前缀分流），
        任何一类漂到对方前缀都是架构性错误。
        """
        for spec in (get(n) for n in names()):
            if spec.access == "read":
                assert spec.path.startswith("/api/internal/tools/")
                assert spec.method == "GET"
            else:
                assert spec.access == "write"
                assert spec.path.startswith("/api/internal/tools-write/")
                assert spec.method == "POST"
            assert spec.description

    def test_write_connector_declared(self):
        spec = get("exercise_add")
        assert spec.access == "write" and spec.method == "POST"
        assert [p.public for p in spec.params] == \
            ["user_id", "actor_id", "exercise_type", "duration_min", "record_date",
             "note", "client_token"]

    def test_diet_write_connector_declared(self):
        """WP-05：饮食写回连接器与运动写回同治理。"""
        spec = get("diet_add")
        assert spec.access == "write" and spec.method == "POST"
        assert spec.path == "/api/internal/tools-write/diet-add"
        assert [p.public for p in spec.params] == \
            ["user_id", "actor_id", "eat_date", "meal_type", "food_name", "food_id",
             "eat_weight", "note", "client_token"]
        required = {p.public for p in spec.params if p.required}
        assert required == {"user_id", "actor_id", "meal_type", "food_name", "eat_weight"}


# ============================================================
# 2. 参数装配层
# ============================================================

class TestWireParams:
    def test_public_to_wire_rename(self):
        spec = get("diet_recent")
        wire = build_wire_params(spec, {"user_id": 7, "days": 3})
        assert wire == {"userId": 7, "days": 3}

    def test_defaults_applied_from_declaration(self):
        """默认值只存在于声明里：调用方不给 days 时按声明补。"""
        assert build_wire_params(get("exercise_recent"), {"user_id": 1}) == \
            {"userId": 1, "days": 30}
        assert build_wire_params(get("body_trend"), {"user_id": 1}) == \
            {"userId": 1, "days": 90}
        assert build_wire_params(get("recipe_search"), {"q": "番茄"}) == \
            {"q": "番茄", "limit": 5}

    def test_missing_required_raises(self):
        with pytest.raises(ConnectorArgError):
            build_wire_params(get("diet_recent"), {"days": 3})

    def test_extra_params_dropped(self):
        wire = build_wire_params(get("foods"), {"junk": 1})
        assert wire == {}


# ============================================================
# 3. 运行时层
# ============================================================

class _Resp:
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
        if exc is not None:
            raise exc
        return resp

    monkeypatch.setattr("requests.get", fake_get)
    return calls


class TestCallRuntime:
    def test_success_returns_data(self, monkeypatch):
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        calls = _capture(monkeypatch, resp=_Resp(200, {"ok": True, "data": {"a": 1}}))
        assert call("diet_recent", user_id=7) == {"a": 1}
        assert calls["url"].endswith("/api/internal/tools/diet-recent")
        assert calls["params"] == {"userId": 7, "days": 7}

    def test_missing_required_returns_none_not_typeerror(self, monkeypatch):
        """模型少给 user_id 的旧坑：旧 call_tool 会 TypeError 上抛。"""
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        _capture(monkeypatch, resp=_Resp(200, {"ok": True, "data": {}}))
        assert call("diet_recent") is None
        assert call_tool("get_diet_recent") is None

    def test_unknown_connector_returns_none(self):
        assert call("nope") is None
        assert call_tool("nope") is None

    def test_failure_paths_return_none(self, monkeypatch):
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        _capture(monkeypatch, resp=_Resp(500, text="boom"))
        assert call("foods") is None
        _capture(monkeypatch, resp=_Resp(200, {"ok": False}))
        assert call("foods") is None
        _capture(monkeypatch, exc=ConnectionError("refused"))
        assert call("foods") is None

    def test_disabled_switch_sends_nothing(self, monkeypatch):
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", False)
        calls = _capture(monkeypatch, resp=_Resp(200, {"ok": True, "data": {}}))
        assert call("foods") is None
        assert calls == {}

    def test_write_connector_gated_by_default(self, monkeypatch):
        """写回治理：默认拒绝；开开关 + confirm 才放行。"""
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", False)
        register(ConnectorSpec(
            name="fake_write", tool_name="fake_write", path="/api/internal/tools-write/fake",
            description="测试写回", access="write",
            params=(ParamSpec("v", "v", "string", required=True),)))
        try:
            _capture(monkeypatch, resp=_Resp(200, {"ok": True, "data": {"ok": 1}}))
            assert call("fake_write", v="x") is None            # 无开关无 confirm
            assert call("fake_write", v="x", confirm=True) is None  # 有 confirm 无开关
            monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", True)
            assert call("fake_write", v="x") is None            # 有开关无 confirm
            assert call("fake_write", v="x", confirm=True) == {"ok": 1}
        finally:
            unregister("fake_write")

    def test_real_write_connector_posts_json_body(self, monkeypatch):
        """真实写连接器 exercise_add：双条件放行后走 POST + JSON body。

        body 里必须是线上名（exerciseType/durationMin），公开名
        （exercise_type/duration_min）不出现在请求里——参数映射只在声明处发生。
        """
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", True)
        seen = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            seen["url"] = url
            seen["json"] = json
            return _Resp(200, {"ok": True, "data": {"id": 9, "status": "pending"}})

        monkeypatch.setattr("requests.post", fake_post)
        out = call("exercise_add", user_id=7, actor_id=7, exercise_type="跑步",
                   duration_min=30, confirm=True)
        assert out == {"id": 9, "status": "pending"}
        assert seen["url"].endswith("/api/internal/tools-write/exercise-add")
        assert seen["json"] == {"userId": 7, "actorId": 7, "exerciseType": "跑步",
                                "durationMin": 30}

    def test_real_write_connector_still_gated(self, monkeypatch):
        """治理不因"内置连接器"而豁免：开关一关照样拒绝。"""
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", False)
        calls = _capture(monkeypatch, resp=_Resp(200, {"ok": True, "data": {}}))
        assert call("exercise_add", user_id=7, actor_id=7, exercise_type="跑步",
                    duration_min=30, confirm=True) is None
        assert calls == {}   # 一个请求都不发


# ============================================================
# 4. 兼容 facade 层（旧行为逐项钉死）
# ============================================================

class TestDataToolsFacade:
    def test_facade_functions_unchanged(self, monkeypatch):
        from agent import data_tools
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        seen = []

        def fake_get(url, params=None, headers=None, timeout=None):
            seen.append((url.split("/tools/")[-1], params))
            return _Resp(200, {"ok": True, "data": {}})

        monkeypatch.setattr("requests.get", fake_get)
        data_tools.user_profile(1)
        data_tools.diet_recent(7, days=3)
        data_tools.exercise_recent(7)
        data_tools.body_trend(7, days=90)
        data_tools.recipe_search("番茄", limit=3)
        assert seen == [
            ("user-profile", {"userId": 1}),
            ("diet-recent", {"userId": 7, "days": 3}),
            ("exercise-recent", {"userId": 7, "days": 30}),
            ("body-trend", {"userId": 7, "days": 90}),
            ("recipe-search", {"q": "番茄", "limit": 3}),
        ]

    def test_foods_unwraps_list(self, monkeypatch):
        from agent import data_tools
        monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
        _capture(monkeypatch, resp=_Resp(200, {"ok": True,
                                               "data": {"foods": [{"food_name": "米饭"}]}}))
        out = data_tools.foods()
        assert isinstance(out, list) and out[0]["food_name"] == "米饭"

    def test_schema_not_drifted(self):
        """schema 由声明推导后必须与改造前手写版逐字一致（顺序/字段/描述）。

        读工具目录（tool_schemas(access="read")）必须与改造前逐字一致；
        写连接器只在全量目录里出现，不进读目录（见 test_write_not_in_read_catalog）。
        """
        schemas = tool_schemas(access="read")
        assert [s["name"] for s in schemas] == [
            "get_user_profile", "get_diet_recent", "get_exercise_recent",
            "get_body_trend", "search_recipes", "get_foods",
            # 多 Agent 饮食链路：单餐营养快照（GET 只读，无写字段）
            "get_diet_meal_analysis",
            # WP-04：P2 只读工具扩展（同为 read，不含任何写字段）
            "get_diet_compare", "get_adherence_stats"]
        by_name = {s["name"]: s for s in schemas}
        assert by_name["get_user_profile"]["parameters"]["properties"] == \
            {"user_id": {"type": "integer", "description": "用户 ID"}}
        assert by_name["get_user_profile"]["parameters"]["required"] == ["user_id"]
        assert by_name["get_diet_recent"]["parameters"]["properties"]["days"] == \
            {"type": "integer", "description": "天数，默认 7，上限 90"}
        assert by_name["search_recipes"]["parameters"]["required"] == ["q"]
        assert by_name["get_foods"]["parameters"] == \
            {"type": "object", "properties": {}, "required": []}
        # 写连接器 schema（全量目录）：运动必填三项；WP-05 增加幂等令牌
        # docs/214：actor_id 为系统注入的操作人，同样是写端必填
        w = {s["name"]: s for s in tool_schemas()}["add_exercise_record"]["parameters"]
        assert w["required"] == ["user_id", "actor_id", "exercise_type", "duration_min"]
        assert set(w["properties"]) == {"user_id", "actor_id", "exercise_type",
                                        "duration_min", "record_date", "note",
                                        "client_token"}

        # 饮食写回（WP-05）：food_id 选填（解析唯一时才有），幂等令牌选填
        d = {s["name"]: s for s in tool_schemas()}["add_diet_record"]["parameters"]
        assert d["required"] == ["user_id", "actor_id", "meal_type", "food_name",
                                 "eat_weight"]
        assert set(d["properties"]) == {"user_id", "actor_id", "eat_date", "meal_type",
                                        "food_name", "food_id", "eat_weight",
                                        "note", "client_token"}

    def test_write_not_in_read_catalog(self):
        """写连接器不进读目录：模型不能从裸工具目录发现写能力。"""
        read_names = [s["name"] for s in tool_schemas(access="read")]
        assert "add_exercise_record" not in read_names
        assert "add_diet_record" not in read_names
        all_names = [s["name"] for s in tool_schemas()]
        assert "add_exercise_record" in all_names
        assert "add_diet_record" in all_names

    def test_describe_lists_all(self):
        d = describe()
        # 6 个基础读 + 1 个单餐快照读 + 2 个新增只读（WP-04）
        # + 4 个写（WP-05 / docs/194 / docs/228）
        assert len(d) == 13
        assert all(set(x) >= {"name", "tool_name", "path", "access"} for x in d)
        assert sum(1 for x in d if x["access"] == "write") == 4
