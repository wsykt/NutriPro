"""docs/192：时间窗覆盖补齐 + 任意两区间对比的验收测试。

覆盖三类：
1. 新增说法能解析成正确区间（上周三 / 上上周 / 本月 / 上个月 / 今年 / 具体日期）；
2. 所有"不能猜"的分支都安全退回（歧义 / 跨年 / 未来 / 倒置 / 非法日期 / 超工具上限）；
3. 任意两区间对比：口径一致、缺数据一侧明确说明，绝不把"取不到"或"无记录"当成 0。
"""
from datetime import date

import pytest

from agent import data_tools

TODAY = date(2026, 11, 13)  # 周五；本周 11-09~11-13，上周 11-02~11-08


# ----------------------------------------------------------------------
# 1. 新增说法 → 正确区间
# ----------------------------------------------------------------------

NEW_WINDOW_CASES = [
    # (问句, 期望 start, 期望 end)
    ("上周三吃了什么", date(2026, 11, 4), date(2026, 11, 4)),
    ("上周日吃了什么", date(2026, 11, 8), date(2026, 11, 8)),
    ("上周五早餐吃了什么", date(2026, 11, 6), date(2026, 11, 6)),
    ("上上周三吃了什么", date(2026, 10, 28), date(2026, 10, 28)),
    ("上上周吃了什么", date(2026, 10, 26), date(2026, 11, 1)),
    ("上上个星期吃了什么", date(2026, 10, 26), date(2026, 11, 1)),
    ("上上个月吃了什么", date(2026, 9, 1), date(2026, 9, 30)),
    ("这个月吃了什么", date(2026, 11, 1), date(2026, 11, 13)),
    ("本月体重记录", date(2026, 11, 1), date(2026, 11, 13)),
    ("上个月吃了什么", date(2026, 10, 1), date(2026, 10, 31)),
    ("上月体重记录", date(2026, 10, 1), date(2026, 10, 31)),
    ("今年体重记录", date(2026, 1, 1), date(2026, 11, 13)),
    ("去年体重记录", date(2025, 1, 1), date(2025, 12, 31)),
    ("11月1日到11月7日吃了什么", date(2026, 11, 1), date(2026, 11, 7)),
    ("10月20日到26日吃了什么", date(2026, 10, 20), date(2026, 10, 26)),
    ("2025年11月1日到11月7日吃了什么", date(2025, 11, 1), date(2025, 11, 7)),
    ("去年11月1日到11月7日吃了什么", date(2025, 11, 1), date(2025, 11, 7)),
    ("今年5月吃了什么", date(2026, 5, 1), date(2026, 5, 31)),
    ("去年11月吃了什么", date(2025, 11, 1), date(2025, 11, 30)),
    ("这个月1号到7号吃了什么", date(2026, 11, 1), date(2026, 11, 7)),
    ("上个月20号到26号吃了什么", date(2026, 10, 20), date(2026, 10, 26)),
    ("上个月31号吃了什么", date(2026, 10, 31), date(2026, 10, 31)),
]


@pytest.mark.parametrize("message,start,end", NEW_WINDOW_CASES)
def test_new_time_window_resolves(message, start, end):
    win = data_tools.resolve_time_window(message, today=TODAY)
    assert win is not None, message
    assert win["start"] == start, message
    assert win["end"] == end, message
    assert win["days"] == (end - start).days + 1


# ----------------------------------------------------------------------
# 2. 安全退回：宁可普通问答，也不解析错
# ----------------------------------------------------------------------

SAFE_FALLBACK_CASES = [
    ("11月28日到3日吃了什么", "跨月需要推断，不猜"),
    ("2025年12月28日到2026年1月3日吃了什么", "跨年区间本轮不支持"),
    ("11月8日到11月1日吃了什么", "区间倒置"),
    ("12月20日到26日吃了什么", "未来日期"),
    ("2026年11月14日吃了什么", "未来单日"),
    ("这个月20号吃了什么", "本月未来日"),
    ("11月31日吃了什么", "非法日期"),
    ("2026年2月30日吃了什么", "非法日期"),
    ("上周三天吃了什么", "'周X+天'是含糊说法"),
    ("上个月同期吃了什么", "同期没有锚点"),
    ("去年同期吃了什么", "去年同期不支持"),
    ("去年这个时候吃了什么", "含糊指代"),
    ("5月吃了什么", "裸月份无法确定年份"),
    ("去年下半年吃了什么", "半年颗粒不降级成整年"),
    ("这个月初吃了什么", "月初颗粒不降级成整月"),
    ("上季度吃了什么", "季度不解析"),
    ("上周五次日吃了什么", "'周X+次日'是含糊说法"),
    ("去年11月到今年1月吃了什么", "月份级跨年区间不猜"),
    ("上个月到现在吃了什么", "开放区间不猜"),
    ("这个月和下个月的饮食", "混入未来月份，不能只答一半"),
]


@pytest.mark.parametrize("message,reason", SAFE_FALLBACK_CASES)
def test_ambiguous_window_returns_none(message, reason):
    assert data_tools.resolve_time_window(message, today=TODAY) is None, reason
    # 取数入口同样必须退回，而不是退到别的窗口
    assert data_tools.resolve_query(message, today=TODAY) is None, reason


def test_window_beyond_tool_cap_falls_back():
    # 去年饮食 = 365 天，超过 diet-recent 的 90 天上限：宁可退回，也不截断装成整年
    assert data_tools.resolve_time_window("去年饮食记录", today=TODAY)["days"] == 365
    assert data_tools.resolve_query("去年饮食记录", today=TODAY) is None
    # 今年运动 = 317 天 > exercise 的 180 天上限
    assert data_tools.resolve_query("今年运动了几次", today=TODAY) is None
    # 今年记录坚持 = 317 天 > adherence 的 90 天上限
    assert data_tools.resolve_query("今年记录坚持得怎么样", today=TODAY) is None
    # 体重趋势支持 365 天，去年整年可答
    q = data_tools.resolve_query("去年体重记录", today=TODAY)
    assert q is not None and q["window"]["days"] == 365
    # "近 N 天"同样不在解析层截断：N 超上限时 query 退回，窗口保持真实天数
    assert data_tools.resolve_time_window("最近120天吃了什么", today=TODAY)["days"] == 120
    assert data_tools.resolve_query("最近120天吃了什么", today=TODAY) is None


# ----------------------------------------------------------------------
# 3. 任意两区间对比
# ----------------------------------------------------------------------

COMPARE_CASES = [
    (
        "这周和上个月同期的饮食",
        (date(2026, 11, 9), date(2026, 11, 13)),
        (date(2026, 10, 9), date(2026, 10, 13)),
    ),
    (
        "最近7天和10月20日到26日的饮食对比",
        (date(2026, 11, 7), date(2026, 11, 13)),
        (date(2026, 10, 20), date(2026, 10, 26)),
    ),
    (
        "最近 7 天和 10 月 20 日到 26 日的饮食对比",  # 带空格的口语写法
        (date(2026, 11, 7), date(2026, 11, 13)),
        (date(2026, 10, 20), date(2026, 10, 26)),
    ),
    (
        "上周三和上周五的饮食",
        (date(2026, 11, 4), date(2026, 11, 4)),
        (date(2026, 11, 6), date(2026, 11, 6)),
    ),
    (
        "去年11月和今年11月的饮食对比",
        (date(2025, 11, 1), date(2025, 11, 30)),
        (date(2026, 11, 1), date(2026, 11, 13)),
    ),
]


@pytest.mark.parametrize("message,cur,prev", COMPARE_CASES)
def test_compare_windows_resolve(message, cur, prev):
    q = data_tools.resolve_query(message, today=TODAY)
    assert q is not None, message
    assert q["kind"] == "diet_compare", message
    assert q["window"]["start"] == cur[0]
    assert q["compare"]["current"]["start"] == cur[0]
    assert q["compare"]["current"]["end"] == cur[1]
    assert q["compare"]["previous"]["start"] == prev[0]
    assert q["compare"]["previous"]["end"] == prev[1]


@pytest.mark.parametrize("message,reason", [
    ("这周和最近7天的饮食对比", "重叠区间对比会误导"),
    ("上周和上周的饮食对比", "同一区间没有对比意义"),
    ("这周和12月20日到26日的饮食对比", "第二段是未来日期，不能换成别的窗口作答"),
    ("最近30天和上个月同期的饮食", "跨月的本期无法定义'同期'，不硬凑"),
])
def test_compare_conflicts_fall_back(message, reason):
    assert data_tools.resolve_query(message, today=TODAY) is None, reason


def test_single_window_compare_keeps_existing_path():
    # 只有一个时间指向 + 对比词 → 仍走既有"紧邻两期"逻辑，不产生 compare 双窗口
    q = data_tools.resolve_query("最近7天吃的和之前比有变化吗", today=TODAY)
    assert q is not None and q["kind"] == "diet_compare"
    assert "compare" not in q
    assert q["window"]["days"] == 7


def test_same_period_previous_month_clamps_month_end():
    # 本期 3 月整月（31 天）→ 上个月同期落到 2 月，31 号被月末截断成 28 号
    window = data_tools._window(date(2026, 3, 1), date(2026, 3, 31), "3 月")
    shifted = data_tools._prev_month_same_period(window)
    assert shifted["start"] == date(2026, 2, 1)
    assert shifted["end"] == date(2026, 2, 28)
    assert shifted["days"] == 28  # 天数差异保留真实值，不伪造成 31 天


# ----------------------------------------------------------------------
# 4. 取数与渲染：两侧独立取数、缺数据不填 0
# ----------------------------------------------------------------------

def _diet(recorded_days, kcal, meals):
    return {
        "days": 7,
        "since": "2026-11-07",
        "until": "2026-11-13",
        "meal_count": meals,
        "recorded_days": recorded_days,
        "meals": [{"meal_id": i, "eat_date": "2026-11-12", "meal_type": "午餐",
                   "kcal": 500} for i in range(meals)],
        "totals": {"kcal": kcal},
    }


def _patch_compare(monkeypatch, by_end):
    calls = []

    def _fake(uid, days=1, end_date=None):
        calls.append((days, end_date))
        value = by_end.get(end_date)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(data_tools, "diet_recent_range", _fake)
    # 双区间路径不得偷偷调用"相邻两期"工具
    monkeypatch.setattr(
        data_tools, "diet_compare",
        lambda *a, **k: pytest.fail("任意区间对比不应调用 diet_compare"),
    )
    return calls


def test_compare_context_uses_two_calls_and_shows_delta(monkeypatch):
    calls = _patch_compare(monkeypatch, {
        "2026-11-13": _diet(3, 4500, 3),
        "2026-10-13": _diet(5, 8500, 5),
    })
    ctx = data_tools.build_personal_data_context(
        1, "这周和上个月同期的饮食", today=TODAY)

    assert ctx is not None and ctx["kind"] == "diet_compare"
    assert calls == [(5, "2026-11-13"), (5, "2026-10-13")]
    assert "对比区间" in ctx["text"]
    assert "差值（本期−对比期）：-200 kcal/有记录日" in ctx["text"]
    assert ctx["degraded"] is False
    assert ctx["failed"] == []


def test_compare_one_side_empty_is_no_record_not_zero(monkeypatch):
    _patch_compare(monkeypatch, {
        "2026-11-13": _diet(3, 4500, 3),
        "2026-10-13": _diet(0, 0, 0),
    })
    ctx = data_tools.build_personal_data_context(
        1, "这周和上个月同期的饮食", today=TODAY)

    assert ctx["degraded"] is False
    assert "对比期没有任何饮食记录" in ctx["text"]
    assert "没记录≠没吃" in ctx["text"]
    assert "差值（本期−对比期）" not in ctx["text"]
    # 不能把空记录当成 0 kcal 参与比较
    assert "日均约 0" not in ctx["text"]


def test_compare_side_unavailable_is_not_no_record(monkeypatch):
    _patch_compare(monkeypatch, {
        "2026-11-13": _diet(3, 4500, 3),
        "2026-10-13": RuntimeError("timeout"),
    })
    ctx = data_tools.build_personal_data_context(
        1, "这周和上个月同期的饮食", today=TODAY)

    assert ctx["degraded"] is True
    assert ctx["failed"] == ["diet_compare"]
    assert "未能取到实时数据" in ctx["text"]
    assert "不等于没有记录" in ctx["text"]
    assert "无记录" not in ctx["text"]


def test_compare_both_unavailable_never_says_no_record(monkeypatch):
    _patch_compare(monkeypatch, {
        "2026-11-13": None,
        "2026-10-13": None,
    })
    ctx = data_tools.build_personal_data_context(
        1, "这周和上个月同期的饮食", today=TODAY)

    assert ctx["degraded"] is True
    assert "两个区间的实时数据都没取到" in ctx["text"]
    assert "无记录" not in ctx["text"]


def test_compare_missing_kcal_is_not_zero(monkeypatch):
    no_kcal = _diet(3, None, 3)
    no_kcal["totals"] = {}
    _patch_compare(monkeypatch, {
        "2026-11-13": no_kcal,
        "2026-10-13": _diet(5, 8500, 5),
    })
    ctx = data_tools.build_personal_data_context(
        1, "这周和上个月同期的饮食", today=TODAY)

    # 缺的是"总量"，不是"吃 0 kcal"：不做差值，也不写成 0
    assert "至少一侧缺日均" in ctx["text"]
    assert "日均约 0" not in ctx["text"]


def test_compare_different_lengths_uses_per_recorded_day(monkeypatch):
    _patch_compare(monkeypatch, {
        "2026-11-13": _diet(3, 4500, 3),
        "2026-10-31": _diet(20, 34000, 20),
    })
    ctx = data_tools.build_personal_data_context(
        1, "这周和10月1日到10月31日的饮食", today=TODAY)

    assert "天数不同（5 天 vs 31 天）" in ctx["text"]
    assert "只比'有记录日均'" in ctx["text"]
