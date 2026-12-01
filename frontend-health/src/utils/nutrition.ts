/**
 * 营养数值口径工具 —— 前端唯一事实源。
 *
 * 为什么需要这个文件
 * ------------------------------------------------------------------
 * 前端有 4 处各自手写"每 100 克值 × 克数 / 100"的折算，另有 1 处自己写
 * Atwater 系数（蛋白×4、脂肪×9、碳水×4）：
 *
 *   · FeatureHub.vue         `const factor = eatWeight / 100`
 *   · FoodInput.vue          `item.protein * item.eatWeight / 100`
 *   · AdminFlowDemo.vue      `(kcal * w) / 100`
 *   · FoodAdd.vue            `(Number(form.protein) || 0) * 4`
 *
 * 两个隐患：
 *   1. 口径靠**注释约定**（"后端 item 的 calorie 均为每 100 克值"）。
 *      一旦后端改成返回实际值，这 4 处会同时算错，而且不会有任何报错。
 *   2. Atwater 系数在后端 `agent/food_quality.py` 也有一份（用于判定脏数据），
 *      两边不同步就会出现"后端说这条数据脏、前端照样显示"。
 *
 * 所以把两件事收口到这里，并配上与后端同口径的常量。
 */

/** Atwater 系数（kcal/g）—— 与后端 `agent/food_quality.py::ATWATER` 逐字一致 */
export const ATWATER = { protein: 4, carb: 4, fat: 9 } as const

/**
 * 把「每 100 克」的营养值折算成实际克数对应的值。
 *
 * 后端 food/diet 接口返回的 calorie/protein/carb/fat 均为每 100 克含量，
 * 必须按 `eatWeight` 折算才是用户实际摄入量。
 */
export function scalePer100g(
  per100g: number | null | undefined,
  grams: number | null | undefined,
): number {
  const v = Number(per100g)
  const g = Number(grams)
  if (!Number.isFinite(v) || !Number.isFinite(g) || g <= 0) return 0
  return (v * g) / 100
}

/** Atwater 反算热量（kcal）：蛋白/碳水 4、脂肪 9 */
export function atwaterKcal(
  protein: number | null | undefined,
  carb: number | null | undefined,
  fat: number | null | undefined,
): number {
  const n = (x: number | null | undefined) => {
    const v = Number(x)
    return Number.isFinite(v) ? v : 0
  }
  return n(protein) * ATWATER.protein + n(carb) * ATWATER.carb + n(fat) * ATWATER.fat
}

/** 单个营养素的热量贡献（用于"三大营养素供能占比"展示） */
export function macroKcal(
  grams: number | null | undefined,
  nutrient: keyof typeof ATWATER,
): number {
  const v = Number(grams)
  if (!Number.isFinite(v)) return 0
  return v * ATWATER[nutrient]
}
