"""周报数据的覆盖范围统计（docs/213）。

为什么单独一层：周报最容易犯的错误是"用有记录的两天代表整周"，或者把
未记录日按 0 计入日均。本模块只做确定性统计，不调用模型：

* 固定窗口 ``[end_date-6, end_date]``（默认今天），逐日聚合；
* 「有记录」与「营养数据完整」分开：有记录不等于该营养素可判断；
* 未记录日不插值、不补 0，单独列在 ``unrecorded_dates``；
* 每个营养素的覆盖率落到周维度 ``known_days / recorded_days``；
* 数据不足（取数失败 / 无记录 / 有效天数不足）时明确标记，不返回"正常"。

模型只能读这里的事实块；模板计算与模型解释分开，计算版本随块带回。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from config.settings import Settings

logger = logging.getLogger(__name__)

WINDOW_DAYS = 7
# 少于该天数只描述已记录部分，不做整周摄入高低判断。
MIN_RECORDED_DAYS = int(getattr(Settings, "WEEKLY_REPORT_MIN_RECORDED_DAYS", 3))

NUTRIENT_KEYS = [
    "calorie", "protein", "fat", "carb",
    "dietFiber", "calcium", "dha", "folicAcid",
]
NUTRIENT_LABELS = {
    "calorie": "热量",
    "protein": "蛋白质",
    "fat": "脂肪",
    "carb": "碳水",
    "dietFiber": "膳食纤维",
    "calcium": "钙",
    "dha": "DHA",
    "folicAcid": "叶酸",
}
NUTRIENT_UNITS = {
    "calorie": "kcal", "calcium": "mg", "folicAcid": "µg", "dha": "mg",
}
# 餐明细里实际返回了数值的营养素（其余只有覆盖率，没有值）
VALUE_FIELDS = {
    "calorie": "kcal",
    "protein": "protein_g",
    "fat": "fat_g",
    "carb": "carb_g",
}


def _to_date(value: Any) -> Optional[date]:
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 1)


def _empty_nutrient_stats() -> Dict[str, Dict[str, Any]]:
    return {
        key: {
            "label": NUTRIENT_LABELS[key],
            "unit": NUTRIENT_UNITS.get(key, "g"),
            "known_days": 0,
            "partial_days": 0,
            "missing_days": 0,
            "coverage": None,
        }
        for key in NUTRIENT_KEYS
    }


def fetch_weekly_source(tools: Any, name: str, user_id: Any, days: int,
                        end_date: Optional[date] = None) -> tuple:
    """取数统一封装：返回 (data, error)。失败与"无记录"必须分开。"""
    fn = getattr(tools, f"{name}_range" if end_date else name, None)
    if fn is None:
        return None, "tool_missing"
    try:
        kwargs = {"days": days}
        if end_date:
            kwargs["end_date"] = end_date.isoformat()
        data = fn(user_id, **kwargs)
        if not isinstance(data, dict):
            return None, "invalid_response"
        if end_date:
            start = end_date - timedelta(days=days - 1)
            if _to_date(data.get("since")) != start or _to_date(data.get("until")) != end_date:
                return None, "window_mismatch"
        return data, None
    except Exception as exc:  # noqa: BLE001 - 外部工具失败要降级而不是打断周报
        logger.warning("weekly stats fetch %s failed: %s", name, exc)
        return None, str(exc) or type(exc).__name__


def _window(diet: Optional[Dict[str, Any]], end_date: Optional[date]) -> tuple:
    end = _to_date(diet.get("until")) if diet else None
    end = end or end_date or date.today()
    start = _to_date(diet.get("since")) if diet else None
    start = start or (end - timedelta(days=WINDOW_DAYS - 1))
    days = (end - start).days + 1
    return start, end, max(days, 1)


def _daily_from_meals(meals: List[Dict[str, Any]], start: date, end: date) -> Dict[str, Dict[str, Any]]:
    """按日聚合餐记录；缺失营养素保持缺失，不补 0。"""
    daily: Dict[str, Dict[str, Any]] = {}
    for meal in meals:
        day = _to_date(meal.get("eat_date"))
        if day is None or day < start or day > end:
            continue
        key = day.isoformat()
        bucket = daily.setdefault(key, {
            "date": key,
            "meals": 0,
            "items_total": 0,
            "nutrients": {
                k: {"known": 0, "missing": 0, "value": None, "known_subtotal": None}
                for k in NUTRIENT_KEYS
            },
        })
        bucket["meals"] += 1
        coverage = meal.get("coverage") or {}
        bucket["items_total"] += int(coverage.get("items_total") or 0)
        nutrients_cov = coverage.get("nutrients") or {}
        for nutrient in NUTRIENT_KEYS:
            cov = nutrients_cov.get(nutrient) or {}
            cell = bucket["nutrients"][nutrient]
            cell["known"] += int(cov.get("known") or 0)
            cell["missing"] += int(cov.get("missing") or 0)
            field = VALUE_FIELDS.get(nutrient)
            if field:
                value = _num(meal.get(field))
                if value is not None:
                    cell["known_subtotal"] = round((cell["known_subtotal"] or 0.0) + value, 2)

    for bucket in daily.values():
        for nutrient in NUTRIENT_KEYS:
            cell = bucket["nutrients"][nutrient]
            known, missing = cell["known"], cell["missing"]
            if known and not missing:
                cell["basis"] = "complete"
                cell["value"] = _round(cell["known_subtotal"])
            elif known and missing:
                cell["basis"] = "partial"
            elif missing:
                cell["basis"] = "missing"
            else:
                cell["basis"] = "no_items"
    return daily


def _nutrient_week_stats(daily: Dict[str, Dict[str, Any]], recorded_days: int) -> Dict[str, Dict[str, Any]]:
    stats = _empty_nutrient_stats()
    for nutrient in NUTRIENT_KEYS:
        known = sum(
            1 for d in daily.values()
            if d["nutrients"][nutrient].get("basis") == "complete"
        )
        partial = sum(
            1 for d in daily.values()
            if d["nutrients"][nutrient].get("basis") == "partial"
        )
        stats[nutrient]["known_days"] = known
        stats[nutrient]["partial_days"] = partial
        stats[nutrient]["missing_days"] = max(recorded_days - known, 0)
        stats[nutrient]["coverage"] = round(known / recorded_days, 3) if recorded_days else None
    return stats


def _scope_statement(
    start: date, end: date, window_days: int, recorded_days: Optional[int],
    calorie_known_days: int, data_quality: str,
) -> str:
    span = f"{start.isoformat()} 至 {end.isoformat()}"
    if data_quality == "fetch_failed":
        return (
            f"本周（{span}）饮食数据未成功获取，数据不足，无法判断摄入水平；"
            "未取到数据不等于没有记录。"
        )
    if data_quality == "unknown":
        return (
            f"本周（{span}）未取到可核对的记录覆盖范围，数据不足，"
            "不做整周摄入高低判断。"
        )
    if not recorded_days:
        return (
            f"本周（{span}）{window_days} 天均无饮食记录，数据不足，无法判断摄入水平；"
            "未记录不等于未进食。"
        )
    if recorded_days < window_days:
        return (
            f"本周（{span}）{window_days} 天中仅 {recorded_days} 天有饮食记录；"
            f"以下结论仅覆盖这 {recorded_days} 天，未记录日不代表未进食。"
        )
    if calorie_known_days < recorded_days:
        return (
            f"本周（{span}）{window_days} 天均有饮食记录，但热量数据仅 "
            f"{calorie_known_days} 天完整；数据不足，不对整周摄入高低下结论。"
        )
    return f"本周（{span}）{window_days} 天均有饮食记录，结论覆盖完整周期。"


def _limitations(recorded_days: Optional[int], window_days: int, nutrients: Dict[str, Dict[str, Any]]) -> List[str]:
    items: List[str] = []
    if recorded_days is None:
        items.append("本周记录覆盖范围未取到，结论不能外推到整周。")
    elif recorded_days == 0:
        items.append("本周没有饮食记录，未记录日未按 0 计入。")
    elif recorded_days < window_days:
        items.append(
            f"仅 {recorded_days}/{window_days} 天有记录，结论只覆盖已记录日；"
            "未记录日未插值、未补 0。"
        )
    missing = [
        f"{v['label']}（完整 {v['known_days']}/{recorded_days or 0} 天）"
        for v in nutrients.values()
        if v.get("coverage") is not None and v["coverage"] < 1
    ]
    if missing:
        items.append("以下营养素在部分已记录日缺失，已跳过其达标判断：" + "、".join(missing))
    return items


def build_weekly_stats(
    user_id: Any,
    tools: Any = None,
    end_date: Optional[date] = None,
    days: int = WINDOW_DAYS,
    *,
    timezone: Optional[str] = None,
    source_reader: Callable[..., tuple] = fetch_weekly_source,
) -> Dict[str, Any]:
    """构建周报事实块。纯统计，不调用模型；失败也不伪造数值。"""
    if tools is None:
        from agent import data_tools as tools  # 延迟导入，避免循环依赖

    diet, diet_error = source_reader(tools, "diet_recent", user_id, days, end_date)
    exercise, exercise_error = source_reader(tools, "exercise_recent", user_id, days, end_date)
    body, body_error = source_reader(tools, "body_trend", user_id, days, end_date)

    if end_date:
        start, end, window_days = end_date - timedelta(days=days - 1), end_date, days
    else:
        start, end, window_days = _window(diet, None)
    meals = diet.get("meals") if isinstance(diet, dict) else None
    recorded_days: Optional[int] = None
    daily: Dict[str, Dict[str, Any]] = {}
    data_quality = "unknown"

    if diet_error or diet is None:
        data_quality = "fetch_failed"
    elif isinstance(meals, list):
        daily = _daily_from_meals(meals, start, end)
        recorded_days = len(daily)
        data_quality = "no_records" if recorded_days == 0 else "partial"
    else:
        # 兼容只返回汇总、没有逐餐明细的数据源：不能凭空推断覆盖范围。
        recorded_days = diet.get("recorded_days") if isinstance(diet, dict) else None
        data_quality = "unknown"

    nutrients = _nutrient_week_stats(daily, recorded_days or 0)
    calorie_known_days = nutrients["calorie"]["known_days"]
    sufficient = bool(
        recorded_days is not None
        and recorded_days >= MIN_RECORDED_DAYS
        and calorie_known_days >= MIN_RECORDED_DAYS
    )
    if (recorded_days == window_days and data_quality == "partial"
            and all(nutrients[key]["known_days"] == window_days for key in VALUE_FIELDS)):
        data_quality = "complete"

    recorded_dates = sorted(daily.keys())
    all_dates = [(start + timedelta(days=i)).isoformat() for i in range(window_days)]
    unrecorded_dates = [d for d in all_dates if d not in daily]

    statement = _scope_statement(
        start, end, window_days, recorded_days, calorie_known_days, data_quality
    )
    scope = (
        "full_window" if recorded_days == window_days == calorie_known_days and sufficient
        else "recorded_days_only" if sufficient
        else "insufficient"
    )

    result: Dict[str, Any] = {
        "period": {
            "since": start.isoformat(),
            "until": end.isoformat(),
            "window_days": window_days,
            "timezone": timezone or getattr(Settings, "WEEKLY_REPORT_TIMEZONE", "Asia/Shanghai"),
        },
        "data_quality": data_quality,
        "data_sufficient": sufficient,
        "week_coverage": {
            "window_days": window_days,
            "recorded_days": recorded_days,
            "recorded_dates": recorded_dates,
            "unrecorded_dates": unrecorded_dates,
            "calorie_known_days": calorie_known_days,
            "minimum_recorded_days": MIN_RECORDED_DAYS,
            "coverage_ratio": round(recorded_days / window_days, 3) if recorded_days is not None else None,
            "scope": scope,
            "statement": statement,
            "nutrients": nutrients,
        },
        "limitations": _limitations(recorded_days, window_days, nutrients),
        "sources": [
            {"name": "diet_recent", "status": "error" if diet_error else "ok", "period": f"{start}~{end}"},
            {"name": "exercise_recent", "status": "error" if exercise_error else "ok", "period": f"{start}~{end}"},
            {"name": "body_trend", "status": "error" if body_error else "ok", "period": f"{start}~{end}"},
        ],
    }
    if exercise_error:
        result["limitations"].append("运动记录未成功获取，本期未汇总运动。")
    if body_error:
        result["limitations"].append("体征记录未成功获取，本期未汇总体征。")

    calc = (diet or {}).get("calculation") or {}
    result["calculation"] = {
        "calc_version": calc.get("calc_version") or "unknown",
        "rules_version": calc.get("rules_version"),
        "unit_policy_version": calc.get("unit_policy_version"),
        "state_policy_version": calc.get("state_policy_version"),
        "food_data_digest": calc.get("food_data_digest"),
        "source": "diet_recent" if diet else None,
    }

    if daily:
        avg: Dict[str, Optional[float]] = {}
        basis: Dict[str, int] = {}
        totals: Dict[str, Optional[float]] = {}
        for nutrient in NUTRIENT_KEYS:
            values = [
                d["nutrients"][nutrient]["value"]
                for d in daily.values()
                if d["nutrients"][nutrient].get("basis") == "complete"
                and d["nutrients"][nutrient].get("value") is not None
            ]
            avg[nutrient] = _round(sum(values) / len(values)) if values else None
            basis[nutrient] = len(values)
            if values and len(values) == (recorded_days or 0):
                totals[nutrient] = _round(sum(values))
            else:
                totals[nutrient] = None
        result["diet_week"] = {
            "recorded_days": recorded_days,
            "daily": [
                {
                    "date": d["date"],
                    "meals": d["meals"],
                    "items_total": d["items_total"],
                    **{
                        key: d["nutrients"][key].get("value")
                        for key in VALUE_FIELDS
                    },
                    "basis": {
                        key: d["nutrients"][key].get("basis")
                        for key in NUTRIENT_KEYS
                    },
                }
                for d in sorted(daily.values(), key=lambda x: x["date"])
            ],
            "avg_per_recorded_day": avg,
            "avg_basis_days": basis,
            "totals_if_complete": totals,
        }

    if isinstance(exercise, dict):
        records = exercise.get("records") or exercise.get("items") or []
        exercise_days = sorted({
            str(r.get("record_date"))[:10]
            for r in records if r.get("record_date")
        })
        summary = exercise.get("summary") or {}
        result["exercise_week"] = {
            "recorded_days": summary.get("recorded_days", len(exercise_days)),
            "days_with_records": exercise_days,
            "approved_sessions": summary.get("approved_sessions"),
            "approved_duration_min": summary.get("approved_duration_min"),
            "approved_calories_burned": summary.get("approved_calories_burned"),
            "note": "运动记录只描述已记录部分，未记录不代表没有运动。",
        }

    if isinstance(body, dict):
        series = body.get("series") or body.get("records") or []
        summary = body.get("summary") or {}
        result["body_week"] = {
            "points": len(series),
            "series": series[-7:] if isinstance(series, list) else [],
            "weight_delta_kg": summary.get("weight_delta_kg") or summary.get("delta_weight"),
            "note": "体重结论只基于打卡点，未打卡日不做插值。",
        }

    return result
