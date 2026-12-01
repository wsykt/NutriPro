# -*- coding: utf-8 -*-
"""数据工具层（兼容 facade，2026-10-17 连接器协议化后保留）。

**新代码请直接用 ``connectors`` 包**（``from connectors import call``）。
本文件保留是为不动两类既有消费方：
1. 代码调用点：``agent/nlu_parser``、``agent/orchestrator``、``proactive/engine``；
2. 既有测试：``tests/unit/test_data_tools.py`` 等 5 个文件 monkeypatch 的是
   本模块的函数名（``agent.data_tools.diet_recent``）。

实现已全部下沉到 ``connectors``：端点路径 / 参数映射 / schema 声明以
``connectors/builtins.py`` 的唯一一份 ``ConnectorSpec`` 为准，本文件只做签名转发。
改造前"路径在函数体、schema 在 TOOL_SPECS、参数映射在第三处"的三处漂移风险
随之消除。

历史背景（P1 工具回拉）与设计纪律见 ``connectors`` 包文档串。
"""

import logging
import os
import re
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from connectors import call as _connector_call
from connectors import call_tool as _connector_call_tool
from connectors import tool_schemas as _connector_tool_schemas
from connectors.client import ConnectorError

logger = logging.getLogger(__name__)

# 历史别名（外部若 import DataToolError 仍可用）
DataToolError = ConnectorError


# ----------------------------------------------------------------------
# 工具函数（签名与改造前逐字一致；实现转发到连接器）
# ----------------------------------------------------------------------

def user_profile(user_id: Any) -> Optional[Dict[str, Any]]:
    """完整用户档案（含快照里没有的过敏/忌口/口味字段）。"""
    return _connector_call("user_profile", user_id=user_id)


def diet_recent(user_id: Any, days: int = 7) -> Optional[Dict[str, Any]]:
    """近 N 天饮食记录：逐餐 + 逐食物明细 + 营养汇总。"""
    return _connector_call("diet_recent", user_id=user_id, days=days)


def exercise_recent(user_id: Any, days: int = 30) -> Optional[Dict[str, Any]]:
    """近 N 天运动记录（含 approved 汇总）。"""
    return _connector_call("exercise_recent", user_id=user_id, days=days)


def body_trend(user_id: Any, days: int = 90) -> Optional[Dict[str, Any]]:
    """近 N 天身体指标趋势（体重/BMI/BMR + 首末对比）。"""
    return _connector_call("body_trend", user_id=user_id, days=days)


def recipe_search(q: str, limit: int = 5) -> Optional[Dict[str, Any]]:
    """食谱库检索（名称/标签）。"""
    return _connector_call("recipe_search", q=q, limit=limit)


def foods() -> Optional[List[Dict[str, Any]]]:
    """食物成分全量（参考数据；nlu_parser 解析缓存的数据源）。"""
    data = _connector_call("foods")
    if isinstance(data, dict):
        return data.get("foods")
    return None


# ----------------------------------------------------------------------
# 区间/指定日期取数（WP-04）
#
# 改造前所有读工具都只能"从今天往回数 N 天"：问"昨天吃了什么"只能拉 7 天
# 再自己筛，问"上周运动几次"根本表达不出来。这里给三个既有读工具加
# end_date 透传，另补两个只读工具（历史对比 / 依从性）。
# ----------------------------------------------------------------------

def diet_recent_range(user_id: Any, days: int = 1,
                      end_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """按 [end_date-(days-1), end_date] 取饮食；end_date 缺省=今天。"""
    kwargs: Dict[str, Any] = {"user_id": user_id, "days": days}
    if end_date:
        kwargs["end_date"] = end_date
    return _connector_call("diet_recent", **kwargs)


def exercise_recent_range(user_id: Any, days: int = 7,
                          end_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """按区间取运动记录；end_date 缺省=今天。"""
    kwargs: Dict[str, Any] = {"user_id": user_id, "days": days}
    if end_date:
        kwargs["end_date"] = end_date
    return _connector_call("exercise_recent", **kwargs)


def body_trend_range(user_id: Any, days: int = 30,
                     end_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """按区间取身体指标序列；end_date 缺省=今天。"""
    kwargs: Dict[str, Any] = {"user_id": user_id, "days": days}
    if end_date:
        kwargs["end_date"] = end_date
    return _connector_call("body_trend", **kwargs)


def diet_compare(user_id: Any, days: int = 7,
                 compare_days: Optional[int] = None,
                 end_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """本期 vs 上期的饮食对比（P2 只读工具）。"""
    kwargs: Dict[str, Any] = {"user_id": user_id, "days": days}
    if compare_days:
        kwargs["compare_days"] = compare_days
    if end_date:
        kwargs["end_date"] = end_date
    return _connector_call("diet_compare", **kwargs)


def adherence_stats(user_id: Any, days: int = 30,
                    exercise_target_per_week: int = 5,
                    end_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """近 N 天记录依从性（P2 只读工具）。"""
    kwargs: Dict[str, Any] = {"user_id": user_id, "days": days,
                              "exercise_target_per_week": exercise_target_per_week}
    if end_date:
        kwargs["end_date"] = end_date
    return _connector_call("adherence_stats", **kwargs)


# ----------------------------------------------------------------------
# 工具目录（由连接器声明推导，不再手写第二份）
# ----------------------------------------------------------------------

def tool_schemas() -> List[Dict[str, Any]]:
    """导出 function-calling 形态的工具描述（不含实现）。

    只含 **read** 连接器：本 facade 是"AI 按需拉数据"的读工具目录。
    写回连接器（exercise_add 等）不在此暴露——它走"AI 提议→用户确认→
    写回"两段式流（治理闸门见 connectors.client.call），而不是裸工具目录。
    """
    return _connector_tool_schemas(access="read")


# 兼容旧引用：TOOL_SPECS / _TOOL_MAP（历史名称，值为推导结果）
TOOL_SPECS: List[Dict[str, Any]] = [
    {**schema, "fn": None} for schema in tool_schemas()
]

_TOOL_MAP: Dict[str, Callable[..., Any]] = {
    "get_user_profile": user_profile,
    "get_diet_recent": diet_recent,
    "get_exercise_recent": exercise_recent,
    "get_body_trend": body_trend,
    "search_recipes": recipe_search,
    "get_foods": foods,
    # P2 只读工具扩展（WP-04）
    "get_diet_compare": diet_compare,
    "get_adherence_stats": adherence_stats,
}


def call_tool(name: str, **kwargs) -> Optional[Any]:
    """按名调用数据工具（未知工具返回 None，不抛错）。

    相比改造前多一层保护：必填参数缺失时记 warning 返回 None，
    不再让缺失的 kwargs 直接把 TypeError 抛给调用方。
    """
    return _connector_call_tool(name, **kwargs)


# ======================================================================
# 个人数据即时取数问答（WP-04）
#
# 解决的问题：chat 主链路只看 health_snapshot（只含**今天**的饮食/画像），
# 用户问"我昨天吃了什么""这周运动了几次""我最近记录坚持得怎么样"时，
# 模型没有事实可依，只能编或答"看不到"。
#
# 做法：
#   1. 先从问句里识别【意图 + 时间窗】（resolve_query）；
#   2. 按需调用只读连接器取数（build_personal_data_context）；
#   3. 纯取数问句直接给**确定性事实回答**（answer_personal_data），
#      不让模型复述数字——数字来自哪个工具、哪一天必须可核对；
#   4. 取数失败一律降级到快照并标注"数据可能不完整"，
#      且**不得**把失败说成"无记录"（两者语义完全不同）。
#
# 开关：环境变量 PERSONAL_DATA_QA_ENABLED=false 可整体关闭该阶段。
# 放在 data_tools 而非 config/settings：settings.py 不在本工作包文件范围内。
# ======================================================================

_KIND_LABEL = {
    "diet": "饮食",
    "diet_compare": "饮食对比",
    "exercise": "运动",
    "body": "体重/身体指标",
    "adherence": "记录依从性",
}

_ENV_FLAG = "PERSONAL_DATA_QA_ENABLED"

_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    "十四": 14, "十五": 15, "二十": 20, "三十": 30,
}

_DIET_RE = re.compile(
    r"吃(?:了|过|的(?!什么|啥))|喝(?:了|过)|饮食记录|饮食|摄入|用餐记录|吃了什么|吃什么了"
    r"|早餐吃(?:了|的)|午餐|晚餐|加餐|夜宵|零食"
)
_EXERCISE_RE = re.compile(
    r"运动(?:了|过|记录|情况|几次|多久)|锻炼(?:了|过|记录|情况|几次|多久)"
    r"|跑步(?:了|过)|健身(?:了|过)|训练(?:了|过)|打卡(?:了|过)"
)
_BODY_RE = re.compile(r"体重|称重|BMI|bmi|身体指标|体脂|腰围")
_ADHERENCE_RE = re.compile(
    r"依从|坚持得|坚持情况|记录情况|记录习惯|打卡情况"
    r"|有没有(?:记录|打卡)|断档|漏记|缺记录|记录得怎么样"
)
_COMPARE_RE = re.compile(r"对比|相比|比上周|比上个月|比之前|变化|趋势|增减|升降")

# 出现这些词说明用户在要"建议/评价/方案"，不是单纯取数：
# 数据照样注入上下文，但不走确定性回答（避免把"吃什么好"答成记录清单）。
_ADVICE_RE = re.compile(
    r"建议|怎么|如何|该吃|应该|推荐|计划|方案|食谱|搭配|改善|分析|评价"
    r"|健康吗|好不好|行不行|能不能|要不要|为什么|注意|指导"
)


def _personal_data_enabled() -> bool:
    raw = os.environ.get(_ENV_FLAG, "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _to_int(token: str) -> Optional[int]:
    token = (token or "").strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    return _CN_NUM.get(token)


def _day_str(d: date) -> str:
    return d.strftime("%Y-%m-%d")


def _md_str(d: date) -> str:
    return d.strftime("%m-%d")


def _window(start: date, end: date, label: str) -> Dict[str, Any]:
    return {
        "start": start,
        "end": end,
        "days": (end - start).days + 1,
        "label": label,
    }


# ---- 时间窗解析（规则式；识别不到一律 None，交回普通问答）----
#
# 纪律：歧义 / 跨年区间 / 未来日期 / 区间倒置 **一律返回 None，不猜**。
# 猜错一个窗口比不取数更糟——用户会拿到"另一段时间"的数字却以为是问的那段。
# 歧义的典型例子："上周三天"（哪三天？）、"上个月同期"（没有锚点）、
# "去年这个时候"、"11月28日到3日"（要跨月推断？）。
_WEEKDAY_CN = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

# 具体日期区间：[2026年|去年|今年]11月1日到[11月]7日
_DATE_RANGE_RE = re.compile(
    r"(?:(\d{4})\s*年\s*|(去年)\s*|(今年)\s*)?"
    r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?\s*"
    r"(?:到|至|~|～|—|－|-)\s*"
    r"(?:(\d{4})\s*年\s*|(去年)\s*|(今年)\s*)?"
    r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]?"
    r"(?![点分时个次人天])"
)
# 具体单日：[2026年|去年|今年]11月5日
_DATE_SINGLE_RE = re.compile(
    r"(?:(\d{4})\s*年\s*|(去年)\s*|(今年)\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"
)
# 带年份限定的整月：今年5月 / 去年11月 / 2025年3月（"5月"裸说法不支持：可能指明年）
_YEAR_MONTH_RE = re.compile(r"(?:(\d{4})\s*年\s*|(去年)\s*|(今年)\s*)(\d{1,2})\s*月")
# 月内指定日：这个月1号到7号 / 上个月20号
_MONTH_DAY_RANGE_RE = re.compile(
    r"(这个月|本月|上个月|上月)\s*(\d{1,2})\s*[日号]\s*"
    r"(?:到|至|~|～|—|－|-)\s*(\d{1,2})\s*[日号]"
)
_MONTH_DAY_SINGLE_RE = re.compile(r"(这个月|本月|上个月|上月)\s*(\d{1,2})\s*[日号]")
# 更粗的时间颗粒（半年/季度/旬/月初月末）：本轮不解析，且必须拦住
# ——否则"去年下半年"会被"去年"截成整年、"这个月初"会被截成整月，都是答错。
_ROUGH_SCOPE_RE = re.compile(
    r"半年|季度|[上下]旬|月初|月底|月末|年末|年底|年初|年中")


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month_last(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


def _shift_month(year: int, month: int, back: int) -> Tuple[int, int]:
    month -= back
    while month <= 0:
        month += 12
        year -= 1
    return year, month


def _year_from_groups(num_token: Optional[str], last_token: Optional[str],
                      this_token: Optional[str], base: date) -> Optional[int]:
    """年份前缀 → 年份；没写年份返回 None（由调用方决定是否可推断）。"""
    if num_token:
        return int(num_token)
    if last_token:
        return base.year - 1
    if this_token:
        return base.year
    return None


def _resolve_date_range(text: str, base: date) -> Optional[Dict[str, Any]]:
    m = _DATE_RANGE_RE.search(text)
    if not m:
        return None
    y1 = _year_from_groups(m.group(1), m.group(2), m.group(3), base)
    y2 = _year_from_groups(m.group(6), m.group(7), m.group(8), base)
    m1, d1 = int(m.group(4)), int(m.group(5))
    m2 = int(m.group(9)) if m.group(9) else m1
    d2 = int(m.group(10))
    if y1 is None:
        y1 = y2 if y2 is not None else base.year
    if y2 is None:
        y2 = y1
    start = _safe_date(y1, m1, d1)
    end = _safe_date(y2, m2, d2)
    if start is None or end is None:
        return None            # 非法日期（2月30日 / 13月）
    if start > end:
        return None            # 区间倒置，或需要跨年/跨月推断 → 不猜
    if start.year != end.year:
        return None            # 跨年区间：本轮不支持，安全退回
    if end > base:
        return None            # 未来日期（可能是去年，不猜）
    return _window(start, end, f"{_day_str(start)}~{_day_str(end)}")


def _resolve_single_date(text: str, base: date) -> Optional[Dict[str, Any]]:
    m = _DATE_SINGLE_RE.search(text)
    if not m:
        return None
    y = _year_from_groups(m.group(1), m.group(2), m.group(3), base)
    if y is None:
        y = base.year
    d = _safe_date(y, int(m.group(4)), int(m.group(5)))
    if d is None or d > base:
        return None            # 非法日期 / 未来日期 → 不猜
    return _window(d, d, f"{_day_str(d)}")


def _resolve_year_month(text: str, base: date) -> Optional[Dict[str, Any]]:
    m = _YEAR_MONTH_RE.search(text)
    if not m:
        return None
    y = _year_from_groups(m.group(1), m.group(2), m.group(3), base)
    if y is None:
        y = base.year
    month = int(m.group(4))
    start = _safe_date(y, month, 1)
    if start is None:
        return None
    end = _month_last(y, month)
    if start > base:
        return None            # 未来月份
    if end > base:
        if (y, month) != (base.year, base.month):
            return None
        end = base             # 本月 = 月初到今天
    return _window(start, end, f"{y}年{month}月（{_md_str(start)}~{_md_str(end)}）")


def _resolve_month_day(text: str, base: date) -> Optional[Dict[str, Any]]:
    m = _MONTH_DAY_RANGE_RE.search(text)
    if m:
        y, month = _month_of_prefix(m.group(1), base)
        start = _safe_date(y, month, int(m.group(2)))
        end = _safe_date(y, month, int(m.group(3)))
        if start is None or end is None or start > end:
            return None
        if end > base:
            return None        # 未来日期（含"这个月 20 号"而今天才 13 号）
        return _window(start, end, f"{m.group(1)}{m.group(2)}号~{m.group(3)}号"
                                    f"（{_md_str(start)}~{_md_str(end)}）")
    m = _MONTH_DAY_SINGLE_RE.search(text)
    if m:
        y, month = _month_of_prefix(m.group(1), base)
        d = _safe_date(y, month, int(m.group(2)))
        if d is None or d > base:
            return None
        return _window(d, d, f"{m.group(1)}{m.group(2)}号（{_day_str(d)}）")
    return None


def _month_of_prefix(prefix: str, base: date) -> Tuple[int, int]:
    if prefix in ("上个月", "上月"):
        return _shift_month(base.year, base.month, 1)
    return base.year, base.month


def resolve_time_window(message: str, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """从问句里识别时间窗；识别不到返回 None。

    只做"有没有明确时间指向"的判断，不做模糊推断——问句里没有时间词时
    宁可交回普通问答（带快照），也不猜一个窗口去取数。
    """
    text = (message or "").strip()
    if not text:
        return None
    base = today or date.today()

    # 含糊说法不猜："上个月同期"要锚点、"去年这个时候"没有边界
    if "同期" in text or "时候" in text:
        return None
    # 更粗的颗粒（半年/季度/旬/月初）不降级成整月/整年去答
    if _ROUGH_SCOPE_RE.search(text):
        return None
    # 未来/未定义口径（下周、下个月、明年）一律不取数；与已支持口径混写时
    # 也不能只答其中一半（"这个月和下个月" 不等于 "这个月"）。
    if re.search(r"下个?(?:星期|周)|下个?月|明年", text):
        return None
    # "上周三天""上周五次日""上周三点"这类不是"周几"——宁可退回
    if re.search(r"上(?:上)?个?(?:星期|周)[一二三四五六日天]\s*(?:天|次日|第二天|之后|以后|后)", text):
        return None
    # 月份级的两段相接（"去年11月到今年1月""上个月到现在"）无法确定边界：
    # 日期区间只认带"日/号"的写法，这里不降级成其中一个月的窗口去答。
    if re.search(r"(?:上上?个?月|本月|这个月|去年|今年|\d{4}\s*年|\d{1,2}\s*月)\s*"
                 r"(?:到|至|~|～|—|－|-)\s*(?:现在|今天|目前|如今)", text):
        return None
    if re.search(r"(?:去年|今年|\d{4}\s*年)?\s*\d{1,2}\s*月\s*(?:到|至|~|～|—|－|-)\s*"
                 r"(?:去年|今年|\d{4}\s*年)?\s*\d{1,2}\s*月(?![日号\d])", text):
        return None

    # ---- 单日（顺序敏感：大前天 → 前天 → 昨天 → 今天）----
    for word, offset, name in (
        ("大前天", 3, "大前天"),
        ("前天", 2, "前天"),
        ("昨天", 1, "昨天"),
        ("昨日", 1, "昨天"),
        ("今天", 0, "今天"),
        ("今日", 0, "今天"),
    ):
        if word in text:
            d = base - timedelta(days=offset)
            return _window(d, d, f"{name}（{_day_str(d)}）")

    # ---- 具体日期（区间优先于单日；识别失败即退回，不再往下猜）----
    win = _resolve_date_range(text, base)
    if win is not None:
        return win
    if _DATE_RANGE_RE.search(text):
        return None
    win = _resolve_single_date(text, base)
    if win is not None:
        return win
    if _DATE_SINGLE_RE.search(text):
        return None
    win = _resolve_year_month(text, base)
    if win is not None:
        return win
    if _YEAR_MONTH_RE.search(text):
        return None
    win = _resolve_month_day(text, base)
    if win is not None:
        return win
    if _MONTH_DAY_RANGE_RE.search(text) or _MONTH_DAY_SINGLE_RE.search(text):
        return None

    # ---- 上周三 / 上上周三（周几；先于"上周"整周匹配）----
    m = re.search(r"上(?:(上)个?)?(?:星期|周)([一二三四五六日天])(?![天日号次点])", text)
    if m:
        weeks = 2 if m.group(1) else 1
        monday = base - timedelta(days=base.weekday()) - timedelta(weeks=weeks)
        d = monday + timedelta(days=_WEEKDAY_CN[m.group(2)])
        name = ("上上周" if weeks == 2 else "上周") + m.group(2)
        return _window(d, d, f"{name}（{_day_str(d)}）")

    # ---- 上上个月（先于"上个月"，否则会被截成上个月）----
    if re.search(r"上上(?:个)?月", text):
        y, month = _shift_month(base.year, base.month, 2)
        start, end = date(y, month, 1), _month_last(y, month)
        return _window(start, end, f"上上个月（{_md_str(start)}~{_md_str(end)}）")

    # ---- 自然周（先于"一周"泛匹配，避免"这一周"被当成 7 天）----
    if any(w in text for w in ("上上周", "上上个星期")):
        this_monday = base - timedelta(days=base.weekday())
        start = this_monday - timedelta(days=14)
        end = start + timedelta(days=6)
        return _window(start, end, f"上上周（{_md_str(start)}~{_md_str(end)}）")
    if any(w in text for w in ("上周", "上个星期", "上一周")):
        this_monday = base - timedelta(days=base.weekday())
        start = this_monday - timedelta(days=7)
        end = start + timedelta(days=6)
        return _window(start, end, f"上周（{_md_str(start)}~{_md_str(end)}）")
    if any(w in text for w in ("本周", "这周", "这一周", "这个星期")):
        start = base - timedelta(days=base.weekday())
        return _window(start, base, f"本周（{_md_str(start)}~{_md_str(base)}）")

    # ---- 自然月 / 自然年 ----
    if "这个月" in text or "本月" in text:
        start = date(base.year, base.month, 1)
        return _window(start, base, f"本月（{_md_str(start)}~{_md_str(base)}）")
    if "上个月" in text or "上月" in text:
        y, month = _shift_month(base.year, base.month, 1)
        start, end = date(y, month, 1), _month_last(y, month)
        return _window(start, end, f"上个月（{_md_str(start)}~{_md_str(end)}）")
    if "今年" in text or "本年" in text:
        start = date(base.year, 1, 1)
        return _window(start, base, f"今年（{_day_str(start)}~{_day_str(base)}）")
    if "去年" in text:
        start, end = date(base.year - 1, 1, 1), date(base.year - 1, 12, 31)
        return _window(start, end, f"去年（{_day_str(start)}~{_day_str(end)}）")

    # ---- "N 天前"（单日）----
    m = re.search(r"([0-9]{1,3}|[一二两三四五六七八九十]{1,2})\s*天前", text)
    if m:
        offset = _to_int(m.group(1))
        if offset is not None and offset > 0:
            d = base - timedelta(days=offset)
            return _window(d, d, f"{offset} 天前（{_day_str(d)}）")

    # ---- 固定口径（"上个月"已改为自然月，见上）----
    for words, days in (
        (("最近三个月", "近三个月", "过去三个月"), 90),
        (("最近一个月", "近一个月", "过去一个月"), 30),
        (("最近半个月", "近半个月", "过去半个月"), 15),
        (("最近一周", "近一周", "过去一周"), 7),
    ):
        if any(w in text for w in words):
            start = base - timedelta(days=days - 1)
            return _window(start, base, f"近 {days} 天（{_md_str(start)}~{_md_str(base)}）")

    # ---- 近 N 天 / N 天内 ----
    m = re.search(r"(?:最近|近|过去)\s*([0-9]{1,3}|[一二两三四五六七八九十]{1,2})\s*[天日]", text)
    if not m:
        m = re.search(r"([0-9]{1,3}|[一二两三四五六七八九十]{1,2})\s*[天日]内", text)
    if m:
        days = _to_int(m.group(1))
        if days and days > 0:
            # 不在解析层截断：超工具上限由 resolve_query 按 kind 拒绝，
            # 否则"近 120 天"会被悄悄答成 90 天，数字对不上用户问的区间。
            start = base - timedelta(days=days - 1)
            return _window(start, base, f"近 {days} 天（{_md_str(start)}~{_md_str(base)}）")

    return None


# ---- 任意两区间对比（WP-04 补齐：原来只能"本期 vs 紧邻上期"）----
# 识别"两个时间指向"即可对比：先按连接词切分，两侧各自解析；两侧都成立且
# 不重叠才用。只解析出单侧、另一侧明显是日期却没解析成功 → 退回普通问答，
# 避免"用户问 A 比 B，系统答 A 比上一期"这种答非所问。
_COMPARE_CONNECTORS = ("相比", "对比", "和", "与", "跟", "比")
_PERIOD_LITERAL_RE = re.compile(
    r"同期|上上个?(?:星期|周)|下个?(?:星期|周)|这个月|本月|上上?个月|下个?月|上月|今年|明年|去年|\d{1,2}\s*月"
)


def _mentions_period_literal(text: str) -> bool:
    """该片段是否明显"提到了某个时间段"（即使解析失败）。"""
    return bool(_PERIOD_LITERAL_RE.search(text or ""))


def _is_prev_month_sync(text: str) -> bool:
    return bool(re.search(r"(?:上个月|上月)\s*(?:的)?\s*同期", text or ""))


def _prev_month_same_period(window: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """"上个月同期"：本期窗口整体落在同一个月时，平移到上个月的同号数区间。

    跨月的本期无法定义"同期"（如近 30 天跨两个月），返回 None 由调用方退回。
    月末截断（31 号 → 2 月只有 28 天）时保留截断后的真实区间，天数差异在
    渲染时明说，不做等长伪造。
    """
    start, end = window["start"], window["end"]
    if start.month != end.month or start.year != end.year:
        return None
    y, month = _shift_month(start.year, start.month, 1)
    last = _month_last(y, month)
    s = _safe_date(y, month, min(start.day, last.day))
    e = _safe_date(y, month, min(end.day, last.day))
    if s is None or e is None or s > e:
        return None
    return _window(s, e, f"上个月同期（{_day_str(s)}~{_day_str(e)}）")


def _windows_comparable(current: Dict[str, Any],
                        previous: Dict[str, Any]) -> bool:
    if not current or not previous:
        return False
    if current["start"] == previous["start"] and current["end"] == previous["end"]:
        return False           # 同一区间和自己比没有意义
    if current["start"] <= previous["end"] and previous["start"] <= current["end"]:
        return False           # 重叠区间对比会得出误导性差值
    return True


def _resolve_compare_windows(message: str, base: date
                             ) -> Tuple[Optional[Dict[str, Any]], bool]:
    """识别任意两个可对比的区间；返回 (pair, conflict)。

    conflict=True 表示"用户明显给了两个时间段，但不能安全对比"——调用方必须
    退回普通问答，而不是拿其中一个窗口去答。
    """
    text = (message or "")
    for conn in _COMPARE_CONNECTORS:
        idx = text.find(conn)
        while idx >= 0:
            left, right = text[:idx], text[idx + len(conn):]
            if left.strip() and right.strip():
                lw = resolve_time_window(left, today=base)
                rw = resolve_time_window(right, today=base)
                if rw is None and _is_prev_month_sync(right) and lw:
                    rw = _prev_month_same_period(lw)
                if lw is None and _is_prev_month_sync(left) and rw:
                    lw = _prev_month_same_period(rw)
                if lw and rw:
                    if _windows_comparable(lw, rw):
                        return {"current": lw, "previous": rw}, False
                    return None, True
                if (lw and _mentions_period_literal(right)) or \
                        (rw and _mentions_period_literal(left)):
                    return None, True
            idx = text.find(conn, idx + len(conn))
    return None, False


_KIND_MAX_DAYS = {
    "diet": 90,
    "diet_compare": 90,
    "exercise": 180,
    "body": 365,
    "adherence": 90,
}


def resolve_query(message: str, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """识别"个人数据取数"问句：返回 {kinds, kind, window, pure_lookup[, compare]}。

    返回 None 表示这不是取数问句（或没有可用的时间窗），调用方应走原链路。
    """
    text = (message or "").strip()
    if not text:
        return None
    base = today or date.today()

    kinds: List[str] = []
    if _ADHERENCE_RE.search(text):
        kinds.append("adherence")
    if _BODY_RE.search(text):
        kinds.append("body")
    if _EXERCISE_RE.search(text):
        kinds.append("exercise")
    if _DIET_RE.search(text):
        kinds.append("diet")
    if not kinds:
        return None

    compare: Optional[Dict[str, Any]] = None
    if kinds == ["diet"]:
        # 饮食 + 两个时间段 → 任意区间对比；单段时间 + 对比词 → 既有"紧邻两期"
        compare, conflict = _resolve_compare_windows(text, base)
        if conflict:
            return None
        if compare:
            kinds = ["diet_compare"]
        elif _COMPARE_RE.search(text):
            kinds = ["diet_compare"]

    window = compare["current"] if compare else resolve_time_window(text, today=base)
    if window is None:
        if "body" in kinds:
            # 体重趋势没有时间词也能答：默认近 90 天
            window = _window(base - timedelta(days=89), base, "近 90 天（默认）")
        elif "adherence" in kinds:
            window = _window(base - timedelta(days=29), base, "近 30 天（默认）")
        else:
            return None

    # 工具上限：窗口比工具能取到的还长时必须退回——截断后答复会对不上用户问的区间
    for kind in kinds:
        limit = _KIND_MAX_DAYS.get(kind)
        if limit and window["days"] > limit:
            return None
    if compare:
        for side in (compare["current"], compare["previous"]):
            if side["days"] > _KIND_MAX_DAYS["diet_compare"]:
                return None

    kind = kinds[0] if len(kinds) == 1 else "mixed"
    result: Dict[str, Any] = {
        "kinds": kinds,
        "kind": kind,
        "window": window,
        "pure_lookup": not _ADVICE_RE.search(text),
    }
    if compare:
        result["compare"] = compare
    return result


def _num(value: Any, digits: int = 1) -> str:
    if value is None:
        return "—"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{f:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


_MEAL_ORDER = {
    "breakfast": 0, "早餐": 0,
    "lunch": 1, "午餐": 1,
    "dinner": 2, "晚餐": 2,
    "snack": 3, "加餐": 3, "夜宵": 3, "零食": 3,
}


def _meal_rank(meal: Dict[str, Any]) -> Tuple[int, str]:
    return (_MEAL_ORDER.get(str(meal.get("meal_type") or ""), 9),
            str(meal.get("eat_date") or ""))


def _items_text(meal: Dict[str, Any]) -> str:
    parts = []
    for item in meal.get("items") or []:
        name = item.get("food_name") or "未命名食物"
        weight = item.get("eat_weight_g")
        parts.append(f"{name}{_num(weight, 0)}g" if weight is not None else str(name))
    return "、".join(parts) if parts else "（无食物明细）"


def _coverage_text(coverage: Any) -> str:
    """把覆盖率翻成一句人能读懂的话；缺失时明确说"部分数据缺失"。"""
    if not isinstance(coverage, dict) or not coverage:
        return ""
    total = coverage.get("items_total")
    counted = coverage.get("items_counted")
    unresolved = coverage.get("items_unresolved") or 0
    state = coverage.get("state")
    # 无记录不是"覆盖完整"：没有可判断的摄入，必须单独说明。
    if state == "no_records" or total == 0:
        return "今日无饮食记录，未做摄入判断"
    complete = state == "complete" or (state is None and coverage.get("complete") is True)
    if complete:
        return f"数据完整（{counted}/{total} 项可计）"
    return (
        f"部分数据缺失（{counted}/{total} 项可计，{unresolved} 项缺少可用营养数据）"
    )


def _calc_version_text(calculation: Any) -> str:
    if not isinstance(calculation, dict):
        return ""
    version = calculation.get("calc_version")
    if not version:
        return ""
    parts = [f"计算版本 {version}"]
    if calculation.get("rules_version"):
        parts.append(f"规则 {calculation['rules_version']}")
    if calculation.get("unit_policy_version"):
        parts.append(f"单位口径 {calculation['unit_policy_version']}")
    if calculation.get("state_policy_version"):
        parts.append(f"状态口径 {calculation['state_policy_version']}")
    return "，".join(parts)


def render_diet_day(diet: Optional[Dict[str, Any]], label: str) -> str:
    meals = (diet or {}).get("meals") or []
    if not meals:
        return f"无记录：{label}没有任何饮食记录。"
    lines = [f"{label}共 {len(meals)} 餐："]
    for meal in sorted(meals, key=_meal_rank):
        coverage = _coverage_text(meal.get("coverage"))
        suffix = f"，{coverage}" if coverage else ""
        lines.append(
            f"- {meal.get('meal_type') or '未分类'}：{_items_text(meal)}"
            f"（约 {_num(meal.get('kcal'))} kcal{suffix}）"
        )
    totals = (diet or {}).get("totals") or {}
    lines.append(
        f"合计：约 {_num(totals.get('kcal'))} kcal，蛋白质 {_num(totals.get('protein_g'))} g，"
        f"脂肪 {_num(totals.get('fat_g'))} g，碳水 {_num(totals.get('carb_g'))} g。"
    )
    coverage = _coverage_text((diet or {}).get("coverage") or totals.get("coverage"))
    version = _calc_version_text((diet or {}).get("calculation") or totals.get("calculation"))
    if coverage:
        lines.append(f"数据完整性：{coverage}。")
    if version:
        lines.append(f"口径：{version}。")
    if coverage and "部分数据缺失" in coverage:
        lines.append(
            "说明：以上是按服务端实算结果给出的已知小计，缺失项没有用估算值填充；"
            "涉及达标/超标的判断需要等数据补齐后再下结论。回答时必须如实说明“部分数据缺失”。"
        )
    else:
        lines.append("说明：以上数字均为本次服务端实算并已落库的结果，回答时请直接引用，不要改用估算值。")
    return "\n".join(lines)


def render_diet_range(diet: Optional[Dict[str, Any]], label: str) -> str:
    meals = (diet or {}).get("meals") or []
    if not meals:
        return f"无记录：{label}没有任何饮食记录。"
    by_day: Dict[str, List[Dict[str, Any]]] = {}
    for meal in meals:
        by_day.setdefault(str(meal.get("eat_date") or "未知日期"), []).append(meal)
    days = (diet or {}).get("days")
    lines = [f"{label}共 {days} 天，其中 {len(by_day)} 天有记录、合计 {len(meals)} 餐："]
    for day in sorted(by_day, reverse=True):
        day_meals = by_day[day]
        kcal = sum(float(m.get("kcal") or 0) for m in day_meals)
        protein = sum(float(m.get("protein_g") or 0) for m in day_meals)
        fat = sum(float(m.get("fat_g") or 0) for m in day_meals)
        carb = sum(float(m.get("carb_g") or 0) for m in day_meals)
        lines.append(
            f"- {day}：{len(day_meals)} 餐，约 {_num(kcal)} kcal"
            f"（蛋白 {_num(protein)} / 脂肪 {_num(fat)} / 碳水 {_num(carb)} g）"
        )
    totals = (diet or {}).get("totals") or {}
    avg = None
    if by_day:
        avg = float(totals.get("kcal") or 0) / len(by_day)
    lines.append(
        f"合计：约 {_num(totals.get('kcal'))} kcal；有记录日均约 {_num(avg)} kcal。"
    )
    # 部分记录 ≠ 整段记录：剩余天数没记录，不能推断成没吃/0 摄入。
    if isinstance(days, int) and days > len(by_day):
        lines.append(
            f"说明：其余 {days - len(by_day)} 天没有记录，只能说明未记录，"
            "不能推断为没吃或 0 摄入。"
        )
    return "\n".join(lines)


def render_diet_compare(data: Optional[Dict[str, Any]], label: str) -> str:
    if not data:
        return ""
    cur = data.get("current") or {}
    prev = data.get("previous") or {}
    if not cur.get("meal_count") and not prev.get("meal_count"):
        return f"无记录：{label}本期与上期都没有饮食记录，无法对比。"
    delta = data.get("delta") or {}
    lines = [
        f"{label}本期（{cur.get('since')}~{cur.get('until')}）"
        f" vs 上期（{prev.get('since')}~{prev.get('until')}）：",
        f"- 有记录天数：{cur.get('recorded_days')} 天 vs {prev.get('recorded_days')} 天"
        f"（差 {_num(delta.get('recorded_days'), 0)} 天）",
        f"- 有记录日均热量：{_num(cur.get('avg_kcal_per_recorded_day'))} kcal"
        f" vs {_num(prev.get('avg_kcal_per_recorded_day'))} kcal",
    ]
    d = delta.get("avg_kcal_per_recorded_day")
    if d is None:
        lines.append("- 差值：有一期无记录，暂无法比较")
    else:
        sign = "+" if float(d) > 0 else ""
        lines.append(f"- 差值：{sign}{_num(d)} kcal/有记录日")
    # 缺记录的一侧要指名道姓，不能留一个"—"让读者当成 0
    if not cur.get("meal_count"):
        lines.append("- 本期没有任何饮食记录，无法比较日均热量（没记录≠没吃）。")
    elif not prev.get("meal_count"):
        lines.append("- 上期没有任何饮食记录，无法比较日均热量（没记录≠没吃）。")
    return "\n".join(lines)


def _window_meta(window: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "start": _day_str(window["start"]),
        "end": _day_str(window["end"]),
        "days": window["days"],
        "label": window["label"],
    }


def _period_from_diet(diet: Optional[Dict[str, Any]],
                      window: Dict[str, Any]) -> Dict[str, Any]:
    """把 diet-recent 的返回折算成"对比一期"的口径（与 Java diet-compare 一致）。"""
    meals = (diet or {}).get("meals") or []
    recorded = (diet or {}).get("recorded_days")
    if recorded is None:
        recorded = len({str(m.get("eat_date")) for m in meals if m.get("eat_date")})
    totals = (diet or {}).get("totals") or {}
    avg = None
    try:
        # 总量缺失时不能按 0 算——那会把"没取到热量"伪装成"吃了 0 kcal"
        if recorded and totals.get("kcal") is not None:
            avg = round(float(totals["kcal"]) / int(recorded), 1)
    except (TypeError, ValueError):
        avg = None
    return {
        "since": _day_str(window["start"]),
        "until": _day_str(window["end"]),
        "days": window["days"],
        "label": window["label"],
        "meal_count": len(meals),
        "recorded_days": int(recorded),
        "avg_kcal_per_recorded_day": avg,
        "totals": totals,
    }


def _fetch_compare_pair(user_id: Any, compare: Dict[str, Any]
                        ) -> Tuple[Dict[str, Any], List[str]]:
    """任意两区间对比取数：两侧分别取，一侧失败不影响另一侧。

    两侧都走 diet-recent（同一个聚合口径），所以"有记录日均"与 Java 的
    diet-compare 一致；失败侧记入 unavailable，渲染时明说"取不到"，
    **不填 0**。
    """
    periods: Dict[str, Dict[str, Any]] = {}
    unavailable: List[str] = []
    for side in ("current", "previous"):
        w = compare[side]
        try:
            result = diet_recent_range(user_id, days=w["days"],
                                       end_date=_day_str(w["end"]))
        except Exception as exc:  # 连接器层已吞异常，这里再兜一层
            logger.warning("区间对比取数异常 side=%s: %s", side, exc)
            result = None
        if result is None:
            unavailable.append(side)
        else:
            periods[side] = _period_from_diet(result, w)

    cur, prev = periods.get("current"), periods.get("previous")
    delta: Dict[str, Any] = {"avg_kcal_per_recorded_day": None, "recorded_days": None}
    if cur and prev:
        delta["recorded_days"] = cur["recorded_days"] - prev["recorded_days"]
        if (cur["avg_kcal_per_recorded_day"] is not None
                and prev["avg_kcal_per_recorded_day"] is not None):
            delta["avg_kcal_per_recorded_day"] = round(
                cur["avg_kcal_per_recorded_day"] - prev["avg_kcal_per_recorded_day"], 1)
    return {
        "mode": "explicit",
        "current": cur,
        "previous": prev,
        "current_window": _window_meta(compare["current"]),
        "previous_window": _window_meta(compare["previous"]),
        "unavailable": unavailable,
        "delta": delta,
    }, unavailable


def _compare_side_line(name: str, window: Dict[str, Any],
                       period: Optional[Dict[str, Any]], unavailable: bool) -> str:
    label = window.get("label") or ""
    if unavailable:
        return f"- {name}（{label}）：⚠️ 本次未能取到实时数据，无法确认（不等于没有记录）。"
    if period is None:
        return f"- {name}（{label}）：⚠️ 无数据，无法确认。"
    span = f"{period.get('since')}~{period.get('until')}，{period.get('days')} 天"
    if not period.get("recorded_days"):
        return f"- {name}（{span}）：没有任何饮食记录。"
    return (f"- {name}（{span}）：{period.get('recorded_days')} 天有记录，"
            f"{period.get('meal_count')} 餐，有记录日均约 "
            f"{_num(period.get('avg_kcal_per_recorded_day'))} kcal。")


def render_diet_compare_windows(data: Optional[Dict[str, Any]]) -> str:
    """任意两区间对比的确定性文本。

    口径：只比"有记录日均"，不拿总量比长短窗；缺数据的一侧明确写
    "取不到"或"没有任何记录"，两种语义严格区分，都不当成 0。
    """
    if not data:
        return ""
    cur = data.get("current")
    prev = data.get("previous")
    unavailable = set(data.get("unavailable") or [])
    cw = data.get("current_window") or {}
    pw = data.get("previous_window") or {}
    head = (f"对比区间：本期（{cw.get('label')}）"
            f" vs 对比期（{pw.get('label')}）。")
    if cur is None and prev is None:
        return head + "\n⚠️ 两个区间的实时数据都没取到，无法确认（这不等于没有记录）。"
    if cur is not None and prev is not None \
            and not cur.get("recorded_days") and not prev.get("recorded_days"):
        return "\n".join([head, "无记录：两个区间都没有任何饮食记录，无法对比。"])

    lines = [
        head,
        _compare_side_line("本期", cw, cur, "current" in unavailable),
        _compare_side_line("对比期", pw, prev, "previous" in unavailable),
    ]
    if cur is not None and prev is not None:
        if not cur.get("recorded_days"):
            lines.append("- 本期没有任何饮食记录，无法比较日均热量（没记录≠没吃）。")
        elif not prev.get("recorded_days"):
            lines.append("- 对比期没有任何饮食记录，无法比较日均热量（没记录≠没吃）。")
        else:
            d = (data.get("delta") or {}).get("avg_kcal_per_recorded_day")
            if d is None:
                lines.append("- 差值：至少一侧缺日均，暂无法比较。")
            else:
                sign = "+" if float(d) > 0 else ""
                lines.append(f"- 差值（本期−对比期）：{sign}{_num(d)} kcal/有记录日。")
            if int(cur.get("days") or 0) != int(prev.get("days") or 0):
                lines.append(
                    f"- 口径说明：两个区间天数不同（{cur.get('days')} 天 vs "
                    f"{prev.get('days')} 天），因此只比'有记录日均'，不比总量。")
    else:
        lines.append("- 一侧取不到实时数据，因此不做差值比较（缺数据不等于 0）。")
    lines.append("说明：日均按有记录日计算；没记录≠没吃。")
    return "\n".join(lines)


_STATUS_LABEL = {"approved": "已通过", "pending": "待审核", "rejected": "已驳回"}


def render_exercise(data: Optional[Dict[str, Any]], label: str) -> str:
    records = (data or {}).get("records") or []
    if not records:
        return f"无记录：{label}没有运动记录。"
    lines = [f"{label}共 {len(records)} 次运动记录："]
    for r in records[:10]:
        status = _STATUS_LABEL.get(str(r.get("status") or ""), str(r.get("status") or "—"))
        lines.append(
            f"- {r.get('record_date')} {r.get('exercise_type') or '运动'}："
            f"{_num(r.get('duration_min'), 0)} 分钟，"
            f"消耗约 {_num(r.get('calories_burned'))} kcal（{status}）"
        )
    if len(records) > 10:
        lines.append(f"- 其余 {len(records) - 10} 次略")
    summary = (data or {}).get("summary") or {}
    lines.append(
        f"合计：{summary.get('sessions')} 次，其中已通过 {summary.get('approved_sessions')} 次、"
        f"{summary.get('approved_duration_min')} 分钟、约 "
        f"{_num(summary.get('approved_calories_burned'))} kcal。"
    )
    return "\n".join(lines)


def render_body(data: Optional[Dict[str, Any]], label: str) -> str:
    series = (data or {}).get("series") or []
    if not series:
        return f"无记录：{label}没有体重/身体指标记录。"
    summary = (data or {}).get("summary") or {}
    lines = [f"{label}共 {len(series)} 条身体指标记录："]
    latest = series[0]
    lines.append(
        f"- 最新（{latest.get('date')}）：体重 {_num(latest.get('weight_kg'))} kg，"
        f"BMI {_num(latest.get('bmi'))}，BMR {_num(latest.get('bmr'), 0)} kcal"
    )
    delta = summary.get("delta_weight_kg")
    if delta is not None:
        sign = "+" if float(delta) > 0 else ""
        lines.append(
            f"- 区间变化：{_num(summary.get('first_weight_kg'))} kg → "
            f"{_num(summary.get('last_weight_kg'))} kg（{sign}{_num(delta)} kg）"
        )
    return "\n".join(lines)


def render_adherence(data: Optional[Dict[str, Any]], label: str) -> str:
    if not data:
        return ""
    diet = data.get("diet") or {}
    exercise = data.get("exercise") or {}
    lines = [f"{label}记录依从性（{data.get('since')}~{data.get('until')}）："]
    lines.append(
        f"- 饮食：{diet.get('recorded_days')} 天有记录（覆盖率 "
        f"{_num(float(diet.get('coverage') or 0) * 100, 0)}%），"
        f"当前连续 {diet.get('current_streak_days')} 天，"
        f"日均约 {_num(diet.get('avg_kcal_per_recorded_day'))} kcal"
    )
    met = "已达标" if exercise.get("met_target") else "未达标"
    lines.append(
        f"- 运动：{exercise.get('recorded_days')} 天有记录"
        f"（目标 {exercise.get('target_days')} 天，{met}），"
        f"已通过 {exercise.get('approved_sessions')} 次，"
        f"当前连续 {exercise.get('current_streak_days')} 天"
    )
    missing = data.get("missing_recent_days") or []
    if missing:
        lines.append(f"- 最近 7 天无任何记录的日期：{'、'.join(missing)}")
    lines.append("说明：没记录不等于没吃/没运动，覆盖率只反映记录行为。")
    return "\n".join(lines)


def _render_section(kind: str, payload: Optional[Dict[str, Any]], label: str) -> str:
    if kind == "diet":
        # 单日给逐餐明细，多日给按天汇总（逐餐列 7 天会淹没重点）
        if int((payload or {}).get("days") or 1) > 1:
            return render_diet_range(payload, label)
        return render_diet_day(payload, label)
    if kind == "diet_compare":
        if (payload or {}).get("mode") == "explicit":
            return render_diet_compare_windows(payload)
        return render_diet_compare(payload, label)
    if kind == "exercise":
        return render_exercise(payload, label)
    if kind == "body":
        return render_body(payload, label)
    if kind == "adherence":
        return render_adherence(payload, label)
    return ""


def _snapshot_fallback(kinds: List[str], snapshot: Optional[Dict[str, Any]]) -> str:
    """实时取数失败时的快照兜底（快照只有今天的数据，说清边界）。"""
    snap = snapshot or {}
    lines = []
    if "diet" in kinds or "diet_compare" in kinds:
        total = snap.get("today_diet_total") or snap.get("todayDietTotal") or {}
        kcal = total.get("kcal") if isinstance(total, dict) else None
        if kcal is not None:
            lines.append(f"- 快照中的今日摄入：约 {_num(kcal)} kcal。")
        else:
            lines.append("- 快照只含今日饮食，且今日暂无合计。")
    if "exercise" in kinds:
        lines.append("- 快照只含今日运动数据。")
    if "body" in kinds or "adherence" in kinds:
        lines.append("- 快照不含历史序列/依从性统计。")
    return "\n".join(lines)


def _fetch_personal_data(user_id: Any, kinds: List[str], window: Dict[str, Any]
                         ) -> Tuple[Dict[str, Any], List[str]]:
    """按意图取数。返回 (data, failed)；fetch 失败记入 failed，不抛错。"""
    days = window["days"]
    end_date = _day_str(window["end"])
    data: Dict[str, Any] = {}
    failed: List[str] = []

    def _take(kind: str, fn: Callable[[], Optional[Dict[str, Any]]]) -> None:
        if kind not in kinds:
            return
        try:
            result = fn()
        except Exception as exc:  # 连接器层已吞异常，这里再兜一层防御
            logger.warning("个人数据取数异常 kind=%s: %s", kind, exc)
            result = None
        if result is None:
            failed.append(kind)
        else:
            data[kind] = result

    _take("diet", lambda: diet_recent_range(user_id, days=days, end_date=end_date))
    _take("diet_compare", lambda: diet_compare(user_id, days=days, end_date=end_date))
    _take("exercise", lambda: exercise_recent_range(user_id, days=days, end_date=end_date))
    _take("body", lambda: body_trend_range(user_id, days=days, end_date=end_date))
    _take("adherence", lambda: adherence_stats(user_id, days=days, end_date=end_date))
    return data, failed


def build_personal_data_context(user_id: Any, message: str,
                                today: Optional[date] = None,
                                snapshot: Optional[Dict[str, Any]] = None
                                ) -> Optional[Dict[str, Any]]:
    """取数并渲染成可注入 prompt 的事实块；不是取数问句时返回 None。

    返回结构：
      {"kind", "kinds", "window", "text", "pure_lookup", "degraded",
       "failed": [...], "data": {...}[, "compare"]}
    """
    if not _personal_data_enabled():
        return None
    if user_id is None:
        return None
    query = resolve_query(message, today=today)
    if query is None:
        return None

    kinds = query["kinds"]
    window = query["window"]
    compare = query.get("compare")

    # 任意两区间对比：两侧分别取数（同一口径），失败侧单独标注
    if compare:
        payload, unavailable = _fetch_compare_pair(user_id, compare)
        parts = [render_diet_compare_windows(payload)]
        degraded = bool(unavailable)
        if degraded:
            snap_text = _snapshot_fallback(["diet_compare"], snapshot)
            if snap_text:
                parts.append("⚠️ 实时数据不完整，以下为快照信息（快照只覆盖今天）：")
                parts.append(snap_text)
        return {
            "kind": query["kind"],
            "kinds": kinds,
            "window": window,
            "text": "\n".join(p for p in parts if p),
            "pure_lookup": query["pure_lookup"],
            "degraded": degraded,
            "failed": ["diet_compare"] if degraded else [],
            "data": {"diet_compare": payload},
            "compare": compare,
        }

    data, failed = _fetch_personal_data(user_id, kinds, window)

    label = window["label"]
    parts = []
    for kind in kinds:
        if kind in data:
            parts.append(_render_section(kind, data[kind], label))
    degraded = bool(failed)
    if degraded:
        parts.append("⚠️ 实时数据暂不可用，以下为快照信息，数据可能不完整：")
        parts.append(_snapshot_fallback(failed, snapshot))
        # 成功的那部分照常给出，失败的部分明确说明未知
        for kind in failed:
            parts.append(f"- {_KIND_LABEL.get(kind, kind)}：本次未能取到实时记录，无法确认。")

    text = "\n".join(p for p in parts if p)
    return {
        "kind": query["kind"],
        "kinds": kinds,
        "window": window,
        "text": text,
        "pure_lookup": query["pure_lookup"],
        "degraded": degraded,
        "failed": failed,
        "data": data,
    }


def render_answer(ctx: Dict[str, Any]) -> str:
    """把 build_personal_data_context 的结果渲染成确定性回答文本。"""
    window = ctx["window"]
    title = f"**{_KIND_LABEL.get(ctx['kind'], '个人数据')}记录（{window['label']}，即时取数）**"
    response = f"{title}\n\n{ctx['text']}"
    if ctx.get("degraded"):
        response += "\n\n如果你刚记录过，可能还没同步；稍后再问我一次即可。"
    return response


def render_diet_evidence(ctx: Dict[str, Any]) -> str:
    """单日饮食问句的"实算数据卡"，用于回答末尾的确定性兜底（docs/209）。

    模型可能复述错数字、也可能忽略覆盖率。这张卡直接读本次取数/落库的
    总量、覆盖率与计算版本，由服务端拼出，保证回答里一定出现真实值；
    数据不完整时明确写"部分数据缺失"，且不把缺失项补 0。
    多日区间/取数降级时返回空串，避免用不完整数据下结论。
    """
    if not ctx or ctx.get("kind") != "diet" or ctx.get("degraded"):
        return ""
    if int((ctx.get("window") or {}).get("days") or 1) > 1:
        return ""
    payload = (ctx.get("data") or {}).get("diet") or {}
    if not isinstance(payload, dict):
        return ""
    totals = payload.get("totals") or {}
    kcal = totals.get("kcal")
    if kcal is None:
        kcal = totals.get("total_calories_kcal")
    if kcal is None:
        return ""
    protein = totals.get("protein_g")
    fat = totals.get("fat_g")
    carb = totals.get("carb_g")

    def _g(value: Any) -> str:
        return "未知" if value is None else f"{_num(value, 1)} g"

    lines = ["【本次实算数据（服务端）】"]
    lines.append(
        f"热量 {_num(kcal, 1)} kcal；蛋白 {_g(protein)}；脂肪 {_g(fat)}；碳水 {_g(carb)}。"
    )
    coverage = payload.get("coverage") or totals.get("coverage") or {}
    coverage_text = _coverage_text(coverage)
    if coverage_text:
        lines.append(f"数据完整性：{coverage_text}。")
        if "部分数据缺失" in coverage_text:
            lines.append("缺失项未用估算值补齐，涉及达标/超标的判断请等数据完整后再下结论。")
    calculation = payload.get("calculation") or totals.get("calculation") or {}
    version_text = _calc_version_text(calculation)
    if version_text:
        lines.append(f"口径：{version_text}。")
    lines.append("以上为已落库的实算结果，不是估算值。")
    return "\n".join(lines)


def answer_personal_data(user_id: Any, message: str,
                         today: Optional[date] = None,
                         snapshot: Optional[Dict[str, Any]] = None
                         ) -> Optional[Dict[str, Any]]:
    """纯取数问句的确定性回答；不满足条件时返回 None（交回普通问答）。

    为什么不让模型答：这类问句的正确答案是几个具体数字，"答对"与
    "听起来对"没有区别，只有工具直出的确定性文本才可核对。
    """
    ctx = build_personal_data_context(user_id, message, today=today, snapshot=snapshot)
    if ctx is None or not ctx["pure_lookup"]:
        return None
    return {**ctx, "response": render_answer(ctx)}
