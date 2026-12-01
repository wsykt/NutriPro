# -*- coding: utf-8 -*-
"""食物营养成分的**可信度体检**（确定性、无模型、无网络）。

背景（2026-10-17 实测，详见 docs/05 K-2 线）
------------------------------------------------
``backend-health/data/health.db`` 的 ``food`` 表（1149 条、全部 approved）
是 AI 侧食物数值的**唯一线上来源**，但里面混着脏数据。最典型的一例：

    牛奶     71.7 kcal  蛋白 16.2  碳水 5.3  脂肪 3.6   ← 错
    全脂牛奶 61.0 kcal  蛋白  3.2  碳水 4.8  脂肪 3.4   ← 对（同一个库里！）

按 Atwater 系数反算，"牛奶"的宏量对应 118.4 kcal，与标称 71.7 差 65%。
这类错误**正在被 AI 直接说给用户听**——健康场景下，错误的蛋白/热量数值
比没有数值更危险。

判据为什么是"能量守恒"
------------------------------------------------
蛋白/碳水 4 kcal/g、脂肪 9 kcal/g 是营养学硬约束。一条记录若标称热量与
宏量反算值对不上，**必然**有一项是错的（不需要外部知识即可判定）。
这是唯一能在本机全自动执行的判据——我们没有权威成分表可以逐条比对。

⚠️ 双阈值（不要只用相对偏差）
------------------------------------------------
低热量食物（蔬菜）的**绝对**误差天然很小，但**相对**误差会被放大：
油麦菜 标称 12 kcal、反算 16.4 kcal —— 相对差 37%，但这其实是**合理数据**。
所以必须同时要求 ``绝对偏差 > ABS_TOL``，否则会误伤大批蔬菜。

阈值 30% / 15kcal 的取值依据：在 1149 条上扫描 4 组候选阈值，
命中 45→28 条，用 20 条已知正确的常见食物（米饭/苹果/鸡胸肉/全脂牛奶…）
做对照，**误伤 0**。（唯一被命中的"红薯"经核对本身就是错的：
碳水 11.3g 而真实值约 24.7g。）

策略是**降权 + 标记，不是删除**：删掉会让"白菜"这类**没有正确版本**的
食物彻底查不到（召回损失），而降权只是让可信版本优先——若只剩脏版本，
它仍然是唯一候选，行为与今天一致（不会更差）。
"""


from typing import Any, Dict, Optional, Tuple

# Atwater 系数（kcal/g）
ATWATER = {"protein": 4.0, "carb": 4.0, "fat": 9.0}

# 酒精热价：7.1 kcal/g（乙醇，代谢产能介于碳水与脂肪之间）。
# Atwater 4/4/9 **不含酒精**，所以酒类（黄酒 66kcal、料酒、啤酒）
# 的能量大头来自乙醇而非三大宏量，用三大宏量反算必然"差很多"。
# 这不是数据脏，是判据缺项（2026-10-18 复检 17 条剩余可疑时发现：
# 黄酒 66kcal 反算只有 14.4kcal，偏差 78%，被误判成脏数据）。
# 处置：这些类目不参与"能量不自洽"判定（宁漏不错），
# 由 crawler 的单字段值域与人工抽检兜底。
_ALCOHOL_CATEGORIES = ("酒", "调味料")

# 双阈值：必须**同时**满足才判为可疑
REL_TOL = 0.30      # 相对偏差
ABS_TOL = 15.0      # 绝对偏差（kcal/100g）

# 判定结论
OK = "ok"
SUSPECT = "suspect"
MISSING = "missing"      # 根本没有热量值，谈不上可信


def atwater_kcal(protein: Optional[float], carb: Optional[float],
                 fat: Optional[float]) -> float:
    """按 Atwater 系数反算热量（kcal/100g）。"""
    return ((_num(protein) * ATWATER["protein"])
            + (_num(carb) * ATWATER["carb"])
            + (_num(fat) * ATWATER["fat"]))


def check_nutrition(calorie: Optional[float], protein: Optional[float] = None,
                    carb: Optional[float] = None, fat: Optional[float] = None,
                    category: str = "") -> Dict[str, Any]:
    """体检一条食物记录；返回 ``{verdict, deviation, abs_deviation, reason}``。

    ``verdict`` 取值：
      - ``"ok"``      能量自洽，数值可用
      - ``"suspect"`` 能量与宏量对不上，**不要**把数值说给用户
      - ``"missing"`` 无热量值，同样不可用于定量

    ``category`` 为业务分类（可省略）。酒类/调味料类目含酒精，
    能量大头来自乙醇（7.1 kcal/g）而非三大宏量，反算必然偏低——
    这些类目不参与判定，直接返回 ``ok``（判据缺项，宁漏不错）。
    """
    if category and any(w in category for w in _ALCOHOL_CATEGORIES):
        return {"verdict": OK, "deviation": None, "abs_deviation": None,
                "reason": "含酒精类目不参与能量反算判定"}

    kcal = _num(calorie)
    if kcal <= 0:
        return {"verdict": MISSING, "deviation": None, "abs_deviation": None,
                "reason": "无热量值"}

    calc = atwater_kcal(protein, carb, fat)
    abs_dev = abs(calc - kcal)
    rel_dev = abs_dev / kcal

    if rel_dev > REL_TOL and abs_dev > ABS_TOL:
        return {
            "verdict": SUSPECT,
            "deviation": round(rel_dev, 4),
            "abs_deviation": round(abs_dev, 1),
            "reason": (f"热量与宏量对不上：标称 {kcal:g} kcal，"
                       f"按 4/4/9 反算 {calc:.1f} kcal（差 {abs_dev:.1f}，{rel_dev:.0%}）"),
        }
    return {"verdict": OK, "deviation": round(rel_dev, 4),
            "abs_deviation": round(abs_dev, 1), "reason": ""}


def is_trustworthy(calorie: Optional[float], protein: Optional[float] = None,
                   carb: Optional[float] = None,
                   fat: Optional[float] = None) -> bool:
    """快捷判定：数值能否用于定量回答。"""
    return check_nutrition(calorie, protein, carb, fat)["verdict"] == OK


def demote_priority(priority: Any, penalty: int = 1000) -> int:
    """给可疑条目降权用的 priority（仍保留原值可比较，只是排到可信条目之后）。"""
    try:
        return int(priority or 0) - penalty
    except (TypeError, ValueError):
        return -penalty


def _num(v) -> float:
    """宽松转 float：None / 空串 / 非数字都当 0。"""
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0
