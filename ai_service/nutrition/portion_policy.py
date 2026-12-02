# -*- coding: utf-8 -*-
"""份量口径（docs/330、docs/333 CAL）。

一条原则：**没有登记依据就不替用户猜克重**。
- 克/毫升等标量单位：按用户填写值；
- 杯 / 勺 / 片等体积/形状单位：必须命中该食物的登记默认，否则要求用户填克重；
- 未登记单位：一律要求用户填克重；
- weight_source 只描述"这个克重从哪来"，不由单位反推。

本模块不读写数据库，也不含任何"片=15g"之类的全局兜底。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Optional

# 可直接按 1:1 解释为克的单位（毫升不能直接当克，避免密度换算错误）
GRAM_UNITS = {"g", "gram", "grams", "克"}

# 这些单位只有在食物自身登记了默认份量时才可用；否则必须由用户填克重。
NON_SCALAR_UNITS = {
    "杯": "cup",
    "勺": "spoon",
    "汤匙": "tablespoon",
    "茶匙": "teaspoon",
    "片": "slice",
    "个": "piece",
    "碗": "bowl",
    "份": "serving",
}

WEIGHT_SOURCE_LABELS = {
    "stated": "用户填写",
    "user": "用户填写",
    "estimated": "估算（需确认）",
    "food_default": "食物登记默认",
    "unspecified": "未说明（需确认）",
    "missing": "缺失（需填写）",
}


@dataclass
class PortionResolution:
    unit: str
    grams: Optional[float]
    weight_source: str
    available: bool
    reason: str
    needs_user_input: bool
    label: str

    def to_dict(self) -> Dict:
        return asdict(self)


def normalize_unit(unit: Optional[str]) -> str:
    return str(unit or "").strip().lower()


def resolve_portion(unit: Optional[str], weight: Optional[float] = None,
                    weight_source: Optional[str] = None,
                    food_default_grams: Optional[float] = None) -> PortionResolution:
    """把一次份量输入规整成可落库的克重。

    food_default_grams: 该食物登记的"1 个该单位 = 多少克"；没有就传 None。
    绝不对杯/勺/片套用全局默认。
    """
    u = normalize_unit(unit)
    src = str(weight_source or "").strip().lower()
    if not u:
        return PortionResolution("", None, src or "missing", False, "unit_missing", True, "缺失（需填写）")
    if u in GRAM_UNITS:
        if weight is not None and float(weight) > 0:
            return PortionResolution(u, float(weight), src or "stated", True, "ok", False,
                                     WEIGHT_SOURCE_LABELS.get(src or "stated", src or "用户填写"))
        return PortionResolution(u, None, src or "missing", False, "weight_missing", True, "缺失（需填写）")
    if u in NON_SCALAR_UNITS:
        if food_default_grams is not None and float(food_default_grams) > 0:
            g = float(food_default_grams) * (float(weight) if weight else 1.0)
            return PortionResolution(u, round(g, 2), "food_default", True, "ok", False,
                                     WEIGHT_SOURCE_LABELS["food_default"])
        return PortionResolution(u, None, src or "unspecified", False,
                                 "no_registered_default", True, "待确认（请填克重）")
    # 未登记单位
    return PortionResolution(u, None, src or "unspecified", False,
                             "unregistered_unit", True, "待确认（请填克重）")


def weight_source_label(weight_source: Optional[str]) -> str:
    v = str(weight_source or "").strip().lower()
    return WEIGHT_SOURCE_LABELS.get(v, v or "缺失（需填写）")


def portion_policy_snapshot() -> Dict:
    """给前端/管理端展示的稳定口径说明（不做任何用户数据推断）。"""
    return {
        "gram_units": sorted(GRAM_UNITS),
        "non_scalar_units": sorted(NON_SCALAR_UNITS),
        "rules": [
            "克/克重按用户填写值落库",
            "杯/勺/片等只在食物自身登记默认时换算，否则要求用户填克重",
            "未登记单位一律要求用户填克重",
            "禁止全局『片=15g』等兜底",
            "旧餐次不做回填或改写",
        ],
        "weight_source_labels": WEIGHT_SOURCE_LABELS,
    }
