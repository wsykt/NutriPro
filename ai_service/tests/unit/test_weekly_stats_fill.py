# -*- coding: utf-8 -*-
"""周报补数防回归：weekly_stats 不能永远是空 map。

背景（本测试存在的理由）
------------------------
``/api/v1/report/weekly-summary`` 走的是 **agent 路径**而不是能力调度路径，
所以 ``_fill_missing_capability_data`` 根本不会被调用。而 Java 侧
（``AiContentService.generateWeeklyReport``）长期发一个**空 map`` 当
weekly_stats —— 结果是 AI 拿着"用户信息 + 空统计"生成周报，报告里的
数字全是编的，**接口照常返回 200**，没有任何一方报错。

这类故障的特征是"看起来成功了"：不报错、不降级、不空返回，只是内容是假的。
唯一能抓住它的就是把"必须补数"钉成断言。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

DIET_TOTALS = {"totals": {"kcal": 1800, "protein_g": 90, "fat_g": 60, "carb_g": 220}}
EXERCISE_SUMMARY = {"summary": {"approved_sessions": 4, "approved_duration_min": 180,
                                "approved_calories_burned": 1200}}
BODY_TREND = {"series": [{"date": "2026-10-15", "weight_kg": 70.0, "bmi": 23.5, "bmr": 1500}],
              "summary": {"points": 7, "first_weight_kg": 71.0, "last_weight_kg": 70.0,
                          "delta_weight_kg": -1.0}}


def _orch():
    from agent.orchestrator import AgentOrchestrator
    o = AgentOrchestrator()
    o._init_agent_registry()
    return o


def _patch_tools(monkeypatch):
    monkeypatch.setattr("agent.data_tools.diet_recent", lambda uid, days=7: DIET_TOTALS)
    monkeypatch.setattr("agent.data_tools.exercise_recent",
                        lambda uid, days=30: EXERCISE_SUMMARY)
    monkeypatch.setattr("agent.data_tools.body_trend", lambda uid, days=90: BODY_TREND)


class TestFillWeeklyStats:
    def test_empty_stats_gets_filled(self, monkeypatch):
        """空 weekly_stats 必须被补上三份汇总（键名与 Java 快照一致）。"""
        _patch_tools(monkeypatch)
        ws = _orch().fill_weekly_stats(7, {})
        assert ws["recent_exercise"]["total_calories_burned"] == 1200
        assert ws["recent_exercise"]["total_sessions"] == 4
        assert ws["today_diet_total"]["total_calories_kcal"] == 1800
        assert ws["body_metrics_trend"]["weight_change_kg"] == -1.0
        assert ws["body_metrics_trend"]["weight_trend"] == "下降"

    def test_existing_values_are_never_overwritten(self, monkeypatch):
        """只填空白：调用方已给的值一律不动。"""
        _patch_tools(monkeypatch)
        ws = {"recent_exercise": {"total_calories_burned": 999}}
        out = _orch().fill_weekly_stats(7, ws)
        assert out["recent_exercise"]["total_calories_burned"] == 999
        # 没给的键仍然补上
        assert out["today_diet_total"]["total_calories_kcal"] == 1800

    def test_tool_failure_degrades_to_empty(self, monkeypatch):
        """补数是增益：工具全挂也按缺数据继续，不抛异常。"""
        def boom(uid, days=7):
            raise RuntimeError("internal tool down")
        monkeypatch.setattr("agent.data_tools.diet_recent", boom)
        monkeypatch.setattr("agent.data_tools.exercise_recent", boom)
        monkeypatch.setattr("agent.data_tools.body_trend", boom)
        assert _orch().fill_weekly_stats(7, {}) == {}

    def test_non_dict_input_is_safe(self):
        """weekly_stats 不是 dict 时返回空 dict，不抛异常。"""
        assert _orch().fill_weekly_stats(7, None) == {}
        assert _orch().fill_weekly_stats(7, "oops") == {}

    def test_zero_calorie_diet_is_not_filled(self, monkeypatch):
        """今日摄入 0 不填——渲染成"今日合计 0.0kcal"会被误读成"没吃"。"""
        monkeypatch.setattr("agent.data_tools.diet_recent",
                            lambda uid, days=7: {"totals": {"kcal": 0}})
        ws = _orch().fill_weekly_stats(7, {})
        assert "today_diet_total" not in ws


class TestWeeklySummaryEndpoint:
    """端点必须把 user_id 交给 orchestrator（否则补数无从发生）。

    纪律：与仓库其余端点测试一致 —— 用「只挂 chat router」的最小 app，
    不挂 main.app。原因：main.app 上注册了 internal-auth 中间件
    （ENV_MODE=prod 时强制 X-Internal-Token），测试要配令牌才能过，
    而我们要测的业务逻辑与内部令牌无关；最小 app 天然绕开中间件。
    """

    @staticmethod
    def _client():
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routers import chat as chat_router
        app = FastAPI()
        app.include_router(chat_router.router)
        return TestClient(app)

    # 注意：用同步 def + TestClient（TestClient 内部自跑事件循环），
    # 不要加 @pytest.mark.asyncio —— 本项目未注册异步插件，
    # 加了反而 "async def functions are not natively supported" 直接失败。
    def test_endpoint_passes_user_id_and_fills(self, monkeypatch):
        from agent.orchestrator import AgentOrchestrator

        _patch_tools(monkeypatch)
        seen = {}

        def spy(self, agent_name, *args, **kwargs):
            seen["agent_name"] = agent_name
            seen["args"] = args
            seen["kwargs"] = kwargs
            return {"report_type": "weekly_health_report", "summary": "x"}

        monkeypatch.setattr(AgentOrchestrator, "process", spy)
        client = self._client()

        resp = client.post("/api/v1/report/weekly-summary", json={
            "user_profile": {"crowd_type": "普通人"},
            "weekly_stats": {},
            "user_id": 7
        })
        assert resp.status_code == 200, resp.text
        assert seen["agent_name"] == "weekly"
        # 关键断言：补数必须真的发生过
        stats = seen["args"][1]
        assert stats.get("recent_exercise", {}).get("total_calories_burned") == 1200
        assert seen["kwargs"].get("user_id") == 7

    def test_endpoint_without_user_id_still_works(self, monkeypatch):
        """没有 user_id 时降级为"不补数"（旧行为），不能因此 500。"""
        from agent.orchestrator import AgentOrchestrator

        seen = {}

        def spy(self, agent_name, *args, **kwargs):
            seen["args"] = args
            return {"report_type": "weekly_health_report", "summary": "x"}

        monkeypatch.setattr(AgentOrchestrator, "process", spy)
        client = self._client()
        resp = client.post("/api/v1/report/weekly-summary",
                           json={"user_profile": {"crowd_type": "普通人"}})
        assert resp.status_code == 200, resp.text
        assert seen["args"][1] == {}
