/**
 * 从"确认写回"的响应里取出刚写入的 meal_id（docs/209）。
 *
 * 这条链路有三层包装，任何一层变了都可能让记录卡拿不到 meal_id：
 * Python `{code,message,data:agg}` → Java `ApiResponse.success(pythonBody)`
 * → 前端响应拦截器返回 `body.data`。这里同时兼容"已拆一层/未拆一层"。
 */
export function extractConfirmedMealId(res: any): number | null {
  const data = res?.data ?? res
  const raw = data?.meal_id ?? data?.data?.meal_id
  const id = Number(raw)
  return Number.isFinite(id) && id > 0 ? id : null
}
