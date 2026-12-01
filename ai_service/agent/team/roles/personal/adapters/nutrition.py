# -*- coding: utf-8 -*-
"""营养计算适配器（nutrition）。

复用落点（全部真实存在，本文件不含任何营养算法与参考值）：
- ``services.nutrition_calc.sum_nutrients_with_coverage`` 带覆盖率的汇总
- ``services.nutrition_calc.daily_limits``                 按性别/年龄取参考区间
- ``services.nutrition_calc.check_intake``                 逐项判定不足/达标/超标
- ``services.nutrition_calc.NUTRIENT_NAMES``               默认营养素字段表
- ``agent.data_tools.user_profile``                        档案里取性别/年龄兜底

口径：缺失营养素不进总量、不补 0（函数自带 ``rule`` 字段）。覆盖率不足时
仍输出数值，但把 ``complete=false`` 与缺口如实写进 ``missing``，不做"看起来
正常"的判定。

本适配器不发起模型调用、不写库。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, result_block, subject_id,
)

ROLE_ID = "nutrition"


def _coverage_missing(entry: Any) -> bool:
    """逐营养素覆盖条目：``missing`` 必须显式为 0 才算完整。"""

    if not isinstance(entry, dict):
        return True
    try:
        return int(entry.get("missing", 1)) > 0
    except (TypeError, ValueError):
        return True


def _run_from_snapshot(snapshot: Dict[str, Any],
                       inputs: Dict[str, Any]) -> Dict[str, Any]:
    """按 Java 已保存餐次的营养快照解释结果，不重算、不引入第二套口径。"""

    meal_id = snapshot.get("meal_id")
    if meal_id is None:
        raise ValueError("meal_snapshot 缺少 meal_id")
    nutrition = snapshot.get("nutrition") or {}
    totals = dict(nutrition.get("totals") or {})
    coverage = dict(nutrition.get("coverage") or {})
    nutrient_coverage = dict(coverage.get("nutrients") or {})
    calculation = dict(nutrition.get("calculation") or {})
    limitations = list(coverage.get("limitations") or [])
    items = list(snapshot.get("items") or [])

    missing: List[Dict[str, Any]] = [
        {"kind": "nutrient_coverage", "key": key,
         "reason": f"missing={entry.get('missing')}，本次记录内该项不完整"}
        for key, entry in nutrient_coverage.items() if _coverage_missing(entry)
    ]
    unresolved = int(coverage.get("items_unresolved") or 0)
    if unresolved:
        missing.append({"kind": "unresolved_items", "key": "items",
                        "reason": f"{unresolved} 条食物无法解析营养成分"})
    if not totals:
        missing.append({"kind": "nutrient_totals", "key": "totals",
                        "reason": "快照没有可用总量"})
    if not items:
        missing.append({"kind": "meal_items", "key": "items",
                        "reason": "餐次明细为空"})

    status = "complete" if totals and not missing else "partial"
    issues = [] if status == "complete" else [
        "部分营养素在本次记录中缺失或未知：总量只含已知值，不按完整解读"]
    headline = {key: totals.get(key) for key in
                ("calorie", "protein", "fat", "carb") if key in totals}

    output = {
        **result_block(status=status, missing=missing, issues=issues),
        "nutrient_sum": {
            "totals": totals,
            "coverage": coverage,
            "complete": status == "complete",
            "rule": "snapshot_authoritative",
        },
        "headline": headline,
        "reference_check": None,
        "limits": None,
        "profile_source": "not_used_for_meal_snapshot",
        "scope": "meal",
        "snapshot_ref": {
            "meal_id": meal_id,
            "eat_date": snapshot.get("eat_date"),
            "meal_type": snapshot.get("meal_type"),
            "revision": snapshot.get("revision"),
            "snapshot_digest": snapshot.get("snapshot_digest"),
            "item_count": len(items),
            "items": [
                {"item_id": item.get("item_id"), "food_id": item.get("food_id"),
                 "food_name": item.get("food_name"),
                 "eat_weight_g": item.get("eat_weight_g"),
                 "status": item.get("status")}
                for item in items if isinstance(item, dict)
            ],
        },
        "calculation": calculation,
        "limitations": limitations,
        "reference_scope": {
            "daily_comparison_performed": False,
            "complete_day_declared": False,
            "reason": "single_meal_not_daily_intake",
        },
        "non_additive_omitted": ["gi_value"],
        "rule": "snapshot_authoritative_missing_not_zero",
        "source": "java_meal_analysis",
    }
    notes = [
        "营养数值来自已保存餐次的 Java 快照，本角色只读不改、不重算第二套数值",
        "单餐结果不代表全天摄入；缺失营养素不补零",
    ]
    if inputs.get("snapshot_source_note"):
        notes.append(str(inputs["snapshot_source_note"]))
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    snapshot = inputs.get("meal_snapshot")
    if isinstance(snapshot, dict):
        return _run_from_snapshot(snapshot, inputs)

    from agent.data_tools import user_profile
    from services.nutrition_calc import (
        NUTRIENT_NAMES, check_intake, daily_limits, sum_nutrients_with_coverage,
    )

    items = inputs.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("nutrition 需要非空的 items（逐条为营养素字段字典）")

    uid = subject_id(inputs, ctx)
    scope = str(inputs.get("scope") or "recorded_subset")
    if scope not in ("meal", "day", "recorded_subset"):
        raise ValueError("scope 必须是 meal/day/recorded_subset")
    complete_day = inputs.get("complete_day") is True
    # GI is non-additive; sum only nutrient quantities for the consumed amounts.
    keys = [key for key in (inputs.get("keys") or NUTRIENT_NAMES.keys())
            if key in NUTRIENT_NAMES and key != "gi_value"]
    if not keys:
        raise ValueError("需要至少一个可加总的营养素字段（GI不能求和）")
    quantities = [{key: item.get(key) for key in keys} for item in items]
    nutrient_sum = sum_nutrients_with_coverage(quantities, keys=keys)
    limits: Dict[str, Any] | None = None
    reference_check: Dict[str, Any] | None = None
    missing: List[Dict[str, Any]] = []
    profile = None
    gender, age = str(inputs.get("gender") or ""), inputs.get("age")
    reason = ("single_meal_not_daily_intake" if scope == "meal" else
              "day_not_complete" if scope != "day" or not complete_day else
              "nutrient_data_incomplete" if not nutrient_sum.get("complete") else "eligible")
    if reason == "eligible":
        profile = user_profile(uid) if not gender or age is None else None
        gender = gender or str((profile or {}).get("gender") or "")
        age = age if age is not None else (profile or {}).get("age")
        if gender and age:
            limits = daily_limits(gender, int(age))
            reference_check = check_intake(nutrient_sum.get("totals") or {}, limits)
        else:
            reason = "profile_missing"
            missing.append({"kind": "reference_limits", "key": "gender/age", "reason": reason})

    coverage = nutrient_sum.get("coverage") or {}
    missing.extend({
        "kind": "nutrient_coverage", "key": key,
        "reason": f"missing={entry.get('missing')}",
    } for key, entry in coverage.items() if entry.get("missing"))

    status = "complete" if nutrient_sum.get("complete") else "partial"
    output = {
        **result_block(status=status, missing=missing,
                       issues=[] if nutrient_sum.get("complete")
                       else ["部分条目缺营养素字段：总量只含已知值，不能按整批完整解读"]),
        "nutrient_sum": nutrient_sum,
        "reference_check": reference_check,
        "limits": limits,
        "profile_source": "input" if inputs.get("gender") and inputs.get("age")
        else ("user_profile" if profile else "not_required_for_meal_or_subset"),
        "scope": scope,
        "reference_scope": {"daily_comparison_performed": reference_check is not None,
                            "complete_day_declared": complete_day, "reason": reason},
        "non_additive_omitted": ["gi_value"],
        "rule": "missing_not_counted_as_zero",
    }
    notes = ["nutrition 为确定性计算，无模型调用"]
    if reference_check is None:
        notes.append("未做全天达标判定：" + reason + "；一餐或部分记录不能代表全天。")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)
