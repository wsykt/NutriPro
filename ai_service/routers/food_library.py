# -*- coding: utf-8 -*-
"""食物库体检看板（只读 / 确定性 / 不调用大模型）。

给前端「食物库 · 库看板」提供两样东西：

1. **分类分布**：11 个业务分类各自的条数，以及平均热量/蛋白/脂肪/碳水；
2. **数据质量判定**：复用 ``agent.food_quality.check_nutrition`` 做能量守恒体检
   （Atwater 4/4/9 + 双阈值 + 酒精类目豁免），列出"标称热量与宏量对不上"的可疑项。

为什么必须复用 ``food_quality`` 而不在这里另写一套
--------------------------------------------------
AI 在回答用户时用的就是那套判据（可疑条目会被降权、不参与定量回答）。
如果看板另算一套阈值，就会出现"看板说这 14 条有问题、AI 却当它是好的"这种
自相矛盾——同类问题在 BMI 公式上踩过一次（5 份实现收敛成 1 份），不再重犯。

数据来源
--------
``agent.data_tools.foods()`` —— 走 Java 的 ``/api/internal/tools/foods``
（X-Internal-Token 校验），**不直接读 health.db 文件**。
"""
from datetime import datetime
from typing import Any, Dict, List

from fastapi import APIRouter

from agent import data_tools
from agent.food_quality import check_nutrition
from nutrition.calorie_fallback import lookup_calorie
from nutrition.portion_policy import portion_policy_snapshot
from utils.response_utils import success_response, error_response

router = APIRouter()

# 可疑项明细最多返回多少条（前端表格是"抽样展示"，不是全量导出）
_MAX_SUSPECTS = 80


def _num(v: Any) -> float:
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


@router.get("/api/v1/food/portion-policy")
async def portion_policy():
    """份量口径说明（只读）：没有登记默认时不给克重，不用全局兜底。"""
    return success_response(portion_policy_snapshot())


@router.get("/api/v1/food/calorie-lookup")
async def calorie_lookup(name: str, state: str = "", require_confirmed: bool = True):
    """精确名热量查询：不做子串匹配，未审核/形态不符返回 available=false。

    当前内部食物源尚未暴露 basis_review_status，因此默认全部按 pending 处理
    —— 宁可不显示数值，也不复用旧硬编码表。
    """
    records = data_tools.foods() or []
    result = lookup_calorie(name, records, state=state or None,
                            require_confirmed=require_confirmed)
    return success_response(result.to_dict())


@router.get("/api/v1/food/library-audit")
async def library_audit(limit_suspects: int = _MAX_SUSPECTS):
    """食物库分布 + 质量体检结果。"""
    foods = data_tools.foods()
    if not foods:
        # 拿不到数据源时**明确报错**，不要返回一个"0 条食物"的空看板
        return error_response(
            message="食物库数据源不可用（内部接口未返回数据）",
            code=503,
            detail="FOOD_SOURCE_UNAVAILABLE",
        )

    buckets: Dict[str, Dict[str, Any]] = {}
    suspects: List[Dict[str, Any]] = []
    ok = suspect = missing = 0

    for f in foods:
        name = str(f.get("food_name") or "").strip()
        category = str(f.get("food_category") or "未分类").strip() or "未分类"
        calorie = f.get("calorie")
        protein, carb, fat = f.get("protein"), f.get("carb"), f.get("fat")

        verdict = check_nutrition(calorie, protein, carb, fat, category=category)
        status = verdict.get("verdict")
        if status == "suspect":
            suspect += 1
        elif status == "missing":
            missing += 1
        else:
            ok += 1

        b = buckets.setdefault(category, {
            "category": category, "count": 0,
            "sum_calorie": 0.0, "sum_protein": 0.0, "sum_fat": 0.0, "sum_carb": 0.0,
            "suspect": 0, "missing": 0,
        })
        b["count"] += 1
        b["sum_calorie"] += _num(calorie)
        b["sum_protein"] += _num(protein)
        b["sum_fat"] += _num(fat)
        b["sum_carb"] += _num(carb)
        if status == "suspect":
            b["suspect"] += 1
        elif status == "missing":
            b["missing"] += 1

        if status == "suspect":
            suspects.append({
                "name": name,
                "category": category,
                "calorie": round(_num(calorie), 1),
                # 反算值单独给出，前端可直接做"标称 vs 反算"对照条
                "atwater": round(4 * _num(protein) + 4 * _num(carb) + 9 * _num(fat), 1),
                "deviation": round(float(verdict.get("deviation") or 0), 4),
                "abs_deviation": verdict.get("abs_deviation"),
                "reason": verdict.get("reason") or "",
            })

    categories = []
    for b in buckets.values():
        n = b["count"] or 1
        categories.append({
            "category": b["category"],
            "count": b["count"],
            "avg_calorie": round(b["sum_calorie"] / n, 1),
            "avg_protein": round(b["sum_protein"] / n, 1),
            "avg_fat": round(b["sum_fat"] / n, 1),
            "avg_carb": round(b["sum_carb"] / n, 1),
            "suspect": b["suspect"],
            "missing": b["missing"],
        })
    categories.sort(key=lambda x: (-x["count"], x["category"]))

    # 偏差最大的排前面：看板第一眼就该看到最离谱的
    suspects.sort(key=lambda x: (-x["deviation"], x["name"]))
    total = len(foods)

    return success_response({
        "total": total,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "categories": categories,
        "quality": {
            "ok": ok,
            "suspect": suspect,
            "missing": missing,
            "suspect_rate": round(suspect / total, 4) if total else 0.0,
            "suspects": suspects[:max(1, min(int(limit_suspects), _MAX_SUSPECTS))],
            "suspects_truncated": len(suspects) > limit_suspects,
        },
    })
