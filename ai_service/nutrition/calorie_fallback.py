# -*- coding: utf-8 -*-
"""降级热量统一解析（docs/333 CAL、docs/336）。

两套硬编码表（``constants/food_units.py`` 的 A 表与
``local_fallback_engine.py`` 的 B 表）有三个实锤问题：

1. 同名食物 A/B 数值不同（糙米 348 vs 111、豆浆 16 vs 31）；
2. 子串匹配：问「西瓜子」命中「西瓜」，577 → 30；
3. 未命中落默认值：番茄 20.6 → 150。

本模块的立场是**统一到可信值，或没有依据就不显示数值**：

- 不再维护任何热量常量；值只能来自传入的食物记录；
- 只做**精确名称/显式别名**匹配，绝不做子串匹配；
- 默认只接受 ``basis_review_status=confirmed`` 的记录；
- 生/熟/加工形态已知时必须一致；记录形态未知时也不猜；
- 同名多条且热量不一致 → ambiguous，不显示数值。

没有调用方时它也不会"看起来在工作"：返回结构里始终带 reason。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Iterable, List, Optional


@dataclass
class CalorieResolution:
    available: bool
    name: str
    kcal_per_100g: Optional[float]
    reason: str
    matched_food_id: Optional[int] = None
    matched_name: Optional[str] = None
    food_state: Optional[str] = None
    basis_review_status: Optional[str] = None
    source: str = "food_db"

    def to_dict(self) -> Dict:
        return asdict(self)


def normalize_name(name: Optional[str]) -> str:
    """只做空白与全角括号规整；不做去括号/去形态等会改变语义的处理。"""
    text = str(name or "").strip().replace("（", "(").replace("）", ")")
    return " ".join(text.split())


def _num(value) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _record_names(record: Dict) -> List[str]:
    names = [record.get("food_name"), record.get("name")]
    names.extend(record.get("aliases") or [])
    return [normalize_name(n) for n in names if normalize_name(n)]


def _basis_status(record: Dict) -> str:
    return str(record.get("basis_review_status") or record.get("basisReviewStatus")
               or "pending").strip().lower()


def _state(record: Dict) -> str:
    return str(record.get("food_state") or record.get("foodState") or "unknown").strip().lower()


def lookup_calorie(name: str, records: Iterable[Dict], *,
                   state: Optional[str] = None,
                   require_confirmed: bool = True) -> CalorieResolution:
    """精确名解析热量；不命中/未审核/形态不符时 available=False。"""
    target = normalize_name(name)
    if not target:
        return CalorieResolution(False, target, None, "empty_name")
    exact = [r for r in records if target in _record_names(r)]
    if not exact:
        return CalorieResolution(False, target, None, "not_found")
    if require_confirmed:
        exact = [r for r in exact if _basis_status(r) == "confirmed"]
        if not exact:
            return CalorieResolution(False, target, None, "basis_pending")
    if state:
        want = str(state).strip().lower()
        eligible = []
        for r in exact:
            got = _state(r)
            if got == want:
                eligible.append(r)
            elif got == "unknown":
                # 记录没写生熟时，不能拿它冒充"生/熟"答案
                continue
        if not eligible:
            return CalorieResolution(False, target, None, "state_mismatch")
        exact = eligible
    values = {(_num(r.get("calorie")) if _num(r.get("calorie")) is not None
               else _num(r.get("kcal_per_100g"))) for r in exact}
    values.discard(None)
    if not values:
        return CalorieResolution(False, target, None, "calorie_missing")
    if len(values) > 1:
        return CalorieResolution(False, target, None, "ambiguous")
    best = exact[0]
    kcal = next(iter(values))
    return CalorieResolution(
        True, target, round(float(kcal), 2), "ok",
        matched_food_id=best.get("food_id") or best.get("foodId"),
        matched_name=best.get("food_name") or best.get("name"),
        food_state=_state(best),
        basis_review_status=_basis_status(best),
    )

