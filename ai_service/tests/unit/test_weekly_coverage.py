"""周报覆盖范围口径测试（docs/213）。

重点不是"周报文案好不好"，而是：
* 2/7 天有记录时不得出现"本周平均/整周偏低"的结论；
* 未记录日不插值、不补 0，且与"记录了但营养素缺失"分开；
* 营养覆盖率落到周维度（known_days / recorded_days）；
* 取数失败 ≠ 无记录；数据不足时默认表达"数据不足"。
"""

import os
import sys
from datetime import date

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.weekly_report import WeeklyReportSummaryAgent  # noqa: E402
from agent.weekly_stats import build_weekly_stats  # noqa: E402

END = date(2026, 11, 14)
NUTRIENTS = ["calorie", "protein", "fat", "carb", "dietFiber",
             "calcium", "dha", "folicAcid"]


def _coverage(complete=True, items_total=1):
    return {
        "items_total": items_total,
        "items_known": items_total if complete else 0,
        "items_approximate": 0,
        "nutrients": {
            key: {
                "known": items_total if complete else 0,
                "missing": 0 if complete else items_total,
                "approximate": 0,
                "coverage": 1.0 if complete else 0.0,
            }
            for key in NUTRIENTS
        },
    }


def _meal(day, *, kcal=500, protein=20, fat=10, carb=60,
          complete=True, missing=()):
    cov = _coverage(complete=complete)
    for key in missing:
        cov["nutrients"][key] = {"known": 0, "missing": 1,
                                 "approximate": 0, "coverage": 0.0}
    return {
        "meal_id": f"{day}-{kcal}",
        "eat_date": day,
        "meal_type": "午餐",
        "kcal": kcal,
        "protein_g": protein,
        "fat_g": fat,
        "carb_g": carb,
        "coverage": cov,
    }


class FakeTools:
    def __init__(self, meals=None, exercise=None, body=None, fail=False,
                 since="2026-11-08", until="2026-11-14"):
        self.meals = meals
        self.exercise = exercise
        self.body = body
        self.fail = fail
        self.since = since
        self.until = until

    def diet_recent(self, user_id, days=7):
        if self.fail:
            raise RuntimeError("java down")
        return {
            "since": self.since,
            "until": self.until,
            "recorded_days": len({m["eat_date"] for m in self.meals}),
            "meals": self.meals,
            "calculation": {"calc_version": "nutrition-v3",
                            "rules_version": "rules-v2"},
        }

    def exercise_recent(self, user_id, days=7):
        if self.fail:
            raise RuntimeError("java down")
        return self.exercise or {"records": [], "summary": {}}

    def body_trend(self, user_id, days=7):
        if self.fail:
            raise RuntimeError("java down")
        return self.body or {"series": [], "summary": {}}

    def diet_recent_range(self, user_id, days=7, end_date=None):
        return self.diet_recent(user_id, days=days)

    def exercise_recent_range(self, user_id, days=7, end_date=None):
        return {**self.exercise_recent(user_id, days=days),
                "since": self.since, "until": self.until}

    def body_trend_range(self, user_id, days=7, end_date=None):
        return {**self.body_trend(user_id, days=days),
                "since": self.since, "until": self.until}


def _two_days():
    return [
        _meal("2026-11-13"),
        _meal("2026-11-14", missing=("protein",)),
    ]


def test_two_recorded_days_only_scope_those_days():
    stats = build_weekly_stats("1", tools=FakeTools(_two_days()), end_date=END)
    cov = stats["week_coverage"]

    assert cov["window_days"] == 7
    assert cov["recorded_days"] == 2
    assert len(cov["unrecorded_dates"]) == 5
    assert "未记录日" in cov["statement"]
    assert "仅 2 天" in cov["statement"]
    assert cov["scope"] == "insufficient"
    assert stats["data_sufficient"] is False
    # 未记录日绝不按 0 出现在逐日数据里
    assert {d["date"] for d in stats["diet_week"]["daily"]} == {"2026-11-13", "2026-11-14"}


def test_week_level_nutrient_coverage_and_no_zero_fill():
    stats = build_weekly_stats("1", tools=FakeTools(_two_days()), end_date=END)
    nutrients = stats["week_coverage"]["nutrients"]

    assert nutrients["calorie"]["known_days"] == 2
    assert nutrients["calorie"]["coverage"] == 1
    # 第二天蛋白质缺失：周维度覆盖率 1/2，而不是把缺失日当 0 位参与判定
    assert nutrients["protein"]["known_days"] == 1
    assert nutrients["protein"]["partial_days"] == 0
    assert nutrients["protein"]["coverage"] == 0.5
    # 日均只基于完整天
    assert stats["diet_week"]["avg_basis_days"]["protein"] == 1
    assert stats["diet_week"]["avg_per_recorded_day"]["protein"] == 20.0
    assert stats["diet_week"]["totals_if_complete"]["protein"] is None


def test_fetch_failed_is_not_no_records():
    stats = build_weekly_stats("1", tools=FakeTools(fail=True), end_date=END)
    cov = stats["week_coverage"]
    assert stats["data_quality"] == "fetch_failed"
    assert cov["recorded_days"] is None
    assert cov["scope"] == "insufficient"
    assert "未成功获取" in cov["statement"]
    assert "均无饮食记录" not in cov["statement"]


def test_no_records_statement_is_insufficient_not_normal():
    stats = build_weekly_stats("1", tools=FakeTools([]), end_date=END)
    cov = stats["week_coverage"]
    assert stats["data_quality"] == "no_records"
    assert cov["recorded_days"] == 0
    assert "均无饮食记录" in cov["statement"]
    assert "数据不足" in cov["statement"]
    assert stats["data_sufficient"] is False


def test_full_window_and_complete_core_allows_conclusions():
    meals = [_meal(f"2026-11-{day:02d}") for day in range(8, 15)]
    stats = build_weekly_stats("1", tools=FakeTools(meals), end_date=END)
    cov = stats["week_coverage"]
    assert cov["recorded_days"] == 7
    assert cov["scope"] == "full_window"
    assert stats["data_sufficient"] is True
    assert cov["nutrients"]["calorie"]["coverage"] == 1
    assert stats["diet_week"]["avg_per_recorded_day"]["calorie"] == 500.0
    report = WeeklyReportSummaryAgent.summarize_facts(stats)
    assert "本期 7 天已记录的热量日均 500.0kcal" in report["highlights"]
    assert report["health_score"] is None


def test_cross_month_window_is_fixed_and_consistent():
    tools = FakeTools([_meal("2026-10-26"), _meal("2026-11-01")],
                      since="2026-10-26", until="2026-11-01")
    stats = build_weekly_stats("1", tools=tools, end_date=date(2026, 11, 1))
    cov = stats["week_coverage"]
    assert stats["period"]["since"] == "2026-10-26"
    assert stats["period"]["until"] == "2026-11-01"
    assert cov["recorded_days"] == 2
    assert len(cov["unrecorded_dates"]) == 5


def test_partial_report_never_concludes_whole_week(monkeypatch):
    stats = build_weekly_stats("1", tools=FakeTools(_two_days()), end_date=END)
    # 部分覆盖时不得调用模型
    def _boom(*args, **kwargs):
        raise AssertionError("partial coverage must not call model")
    monkeypatch.setattr(WeeklyReportSummaryAgent, "chat_json", _boom)

    report = WeeklyReportSummaryAgent.generate({}, stats)
    assert report["health_score"] is None
    assert "仅 2 天" in report["summary"]
    assert "数据不足" in report["summary"]
    assert "本周平均" not in report["summary"]
    assert "偏低" not in report["summary"]
    assert report["scope"] == "insufficient"
    assert report["coverage"]["recorded_days"] == 2


def test_full_window_with_missing_core_stays_deterministic(monkeypatch):
    meals = [_meal(f"2026-11-{day:02d}", missing=("protein",))
             for day in range(8, 15)]
    stats = build_weekly_stats("1", tools=FakeTools(meals), end_date=END)

    def _boom(*args, **kwargs):
        raise AssertionError("missing core nutrient must not call model")
    monkeypatch.setattr(WeeklyReportSummaryAgent, "chat_json", _boom)

    report = WeeklyReportSummaryAgent.generate({}, stats)
    assert report["health_score"] is None
    assert report["data_quality"] == "partial"
    assert "数据不足" in report["summary"]
    assert "蛋白" in report["summary"] or "蛋白质" in report["summary"]


def test_missing_coverage_defaults_to_insufficient():
    report = WeeklyReportSummaryAgent.generate({}, {})
    assert report["health_score"] is None
    assert "数据不足" in report["summary"]
    assert report["scope"] == "insufficient"


def test_three_days_with_complete_records_do_not_trigger_weekly_model(monkeypatch):
    def unexpected_model(*args, **kwargs):
        pytest.fail("a short window cannot trigger the weekly model")

    monkeypatch.setattr(WeeklyReportSummaryAgent, "get_kb_context", unexpected_model)
    meals = [_meal(f"2026-11-{day:02d}") for day in range(12, 15)]
    stats = build_weekly_stats("1", tools=FakeTools(meals, since="2026-11-12"),
                               end_date=END, days=3)
    report = WeeklyReportSummaryAgent.generate({}, stats)
    assert report["coverage"]["recorded_days"] == 3
    assert report["health_score"] is None
    assert "本周平均" not in report["summary"]
