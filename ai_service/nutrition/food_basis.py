# -*- coding: utf-8 -*-
"""食物口径证据包（T8 / 契约 C02）。

核心规则
--------
C02 最重要的一条：

> 默认保存**来源原义**：food_state、preparation_method、basis_mass_g、
> edible_basis、source_version、review_status。
> **来源未证明每 100g 可食部时不能强填该口径。**

也就是说：不知道就写 `unknown`，**不许猜**。

为什么这么严
------------
"米饭 100g" 是生米还是熟饭，热量差 2.5 倍以上。猜错的话：

- 用户不会发现（数字看着挺正常）
- 系统不会报错（计算过程没问题）
- 但所有基于它的营养汇总全错

这是最难发现的一类错误 —— 所以宁可标"未知"，也不能填一个看起来合理的值。

不许用通用倍数换算
------------------
我一开始提过"按生熟比 1:2.5 折算"。C02 明确否了：

> 必须从生食推算熟食时，需要适用于**具体食材与方法**的重量产率；
> 营养素计算还需相应保留因素...**不能使用全食物通用倍数**，
> 更不能把"热量差2.5倍以上"作为固定转换规则。

对：煮饭的产率取决于加多少水，炸鸡的产率取决于裹粉和油温。
一个固定倍数必然错。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------- 枚举值

STATE_UNKNOWN = "unknown"
STATE_RAW = "raw"
STATE_COOKED = "cooked"
STATE_PROCESSED = "processed"

VALID_STATES = {STATE_UNKNOWN, STATE_RAW, STATE_COOKED, STATE_PROCESSED}

REVIEW_PENDING = "pending"
REVIEW_CONFIRMED = "confirmed"
REVIEW_REJECTED = "rejected"

# numeric_use：这条记录的营养数值能不能直接用于精确计算
USE_BLOCKED = "blocked_pending_basis"   # 口径未知 → 不能出精确总量
USE_PARTIAL = "partial"                 # 部分字段可用，需说明缺失
USE_OK = "ok"                           # 口径已确认，可精确计算

# 换算方式
METHOD_NONE = "none"
METHOD_YIELD = "yield"                  # 用重量产率
METHOD_DIRECT = "direct"                # 直接取用对应状态的成分记录


class BasisError(ValueError):
    pass


@dataclass
class SourceBasis:
    """来源本身的口径。**只记录来源说了什么，不做推断。**"""
    state: str = STATE_UNKNOWN
    mass_g: Optional[float] = None          # 基准质量，通常是 100
    edible_basis: Optional[bool] = None     # 是否为"可食部"
    source_version: Optional[str] = None    # 来源版本（成分表版次、标签日期）

    def validate(self) -> None:
        if self.state not in VALID_STATES:
            raise BasisError(f"未知的 state: {self.state}")
        if self.mass_g is not None and self.mass_g <= 0:
            raise BasisError(f"mass_g 必须为正数，实际 {self.mass_g}")


@dataclass
class Conversion:
    """从来源状态推到目标状态的方式。

    `method=none` 表示不做换算 —— 这是默认值，也是最安全的。
    """
    method: str = METHOD_NONE
    yield_factor: Optional[float] = None
    retention_factors: Optional[Dict[str, float]] = None
    evidence: List[str] = field(default_factory=list)

    def validate(self) -> None:
        if self.method == METHOD_YIELD:
            if self.yield_factor is None:
                raise BasisError("method=yield 必须提供 yield_factor")
            if not (0 < self.yield_factor < 10):
                # 产率超出这个范围基本可以断定填错了（比如把 0.75 写成 75）
                raise BasisError(f"yield_factor 不合理: {self.yield_factor}")
            if not self.evidence:
                # 产率必须有依据 —— 不同食材/做法差别很大，不能凭经验
                raise BasisError("method=yield 必须提供 evidence（产率依据）")


@dataclass
class FoodBasis:
    """一条食物的口径证据包。对应 C02 给出的 JSON 结构。"""
    food_id: int
    source_basis: SourceBasis = field(default_factory=SourceBasis)
    conversion: Conversion = field(default_factory=Conversion)
    review_status: str = REVIEW_PENDING

    # ---------------- 判定 ----------------

    @property
    def numeric_use(self) -> str:
        """这条记录的营养数值能不能用于精确计算。

        **口径未知一律 blocked** —— 这是 C02 的核心要求：
        「不能输出看似完整的营养总量」。
        """
        if self.review_status != REVIEW_CONFIRMED:
            return USE_BLOCKED
        if self.source_basis.state == STATE_UNKNOWN:
            return USE_BLOCKED
        if self.source_basis.edible_basis is False:
            # 毛重口径不能直接和"每 100g 可食部"的数据混算
            return USE_PARTIAL
        if self.conversion.method == METHOD_YIELD and not self.conversion.evidence:
            return USE_PARTIAL
        return USE_OK

    def can_precise_sum(self) -> bool:
        """能否参与"总热量/总蛋白"这类精确汇总。"""
        return self.numeric_use == USE_OK

    def validate(self) -> None:
        self.source_basis.validate()
        self.conversion.validate()
        if self.review_status not in (REVIEW_PENDING, REVIEW_CONFIRMED, REVIEW_REJECTED):
            raise BasisError(f"未知的 review_status: {self.review_status}")
        # 已确认但状态未知 = 自相矛盾
        if self.review_status == REVIEW_CONFIRMED and self.source_basis.state == STATE_UNKNOWN:
            raise BasisError("review_status=confirmed 但 state=unknown，自相矛盾")

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["numeric_use"] = self.numeric_use
        return d


# ---------------------------------------------------------------- 工厂

def unknown_basis(food_id: int) -> FoodBasis:
    """口径未知的记录。**这是当前 1149 条食物的真实状态。**"""
    return FoodBasis(food_id=food_id)


def confirmed_raw(food_id: int, source_version: str, mass_g: float = 100.0) -> FoodBasis:
    """已确认是生重口径（比如直接取自成分表的生食条目）。"""
    return FoodBasis(
        food_id=food_id,
        source_basis=SourceBasis(state=STATE_RAW, mass_g=mass_g,
                                 edible_basis=True, source_version=source_version),
        conversion=Conversion(method=METHOD_DIRECT),
        review_status=REVIEW_CONFIRMED,
    )


def cooked_via_yield(food_id: int, yield_factor: float, evidence: List[str],
                     source_version: str) -> FoodBasis:
    """由生重推算熟重。**必须给产率依据**，否则 validate 会拒绝。"""
    return FoodBasis(
        food_id=food_id,
        source_basis=SourceBasis(state=STATE_COOKED, mass_g=100.0,
                                 edible_basis=True, source_version=source_version),
        conversion=Conversion(method=METHOD_YIELD, yield_factor=yield_factor,
                              evidence=list(evidence)),
        review_status=REVIEW_CONFIRMED,
    )


# ---------------------------------------------------------------- 汇总保护

@dataclass
class NutritionSum:
    """带"不完整"说明的营养汇总。

    C02 要求「返回待确认或部分统计，并说明缺失项，**不能输出看似完整的营养总量**」。
    所以这里不只是一个数字，还带着"有多少条没算进去"。
    """
    total: Dict[str, float] = field(default_factory=dict)
    included: int = 0
    excluded: int = 0
    excluded_reasons: List[str] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        return self.excluded == 0

    def describe(self) -> str:
        if self.is_complete:
            return f"完整统计（{self.included} 条）"
        return (f"部分统计：{self.included} 条已计入，{self.excluded} 条因口径未确认未计入"
                f"（{'；'.join(self.excluded_reasons[:3])}）")


def sum_nutrition(items: List[Dict[str, Any]]) -> NutritionSum:
    """按口径可用性汇总。

    `items` 每项形如 `{"basis": FoodBasis, "nutrients": {"calorie": 120, ...}}`。

    口径不可用的条目**不计入**，但要计数并说明原因 ——
    直接给一个少了若干条的"总热量"，比不给更危险。
    """
    out = NutritionSum()
    for item in items:
        basis: FoodBasis = item["basis"]
        if not basis.can_precise_sum():
            out.excluded += 1
            reason = (f"food {basis.food_id}: 口径 {basis.source_basis.state}"
                      f"/{basis.review_status}")
            if reason not in out.excluded_reasons:
                out.excluded_reasons.append(reason)
            continue
        out.included += 1
        for key, value in (item.get("nutrients") or {}).items():
            if value is None:
                continue
            out.total[key] = out.total.get(key, 0.0) + float(value)
    return out
