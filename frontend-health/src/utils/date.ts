/**
 * 日期格式化工具（2026-10-17 从视图内联抽取）。
 *
 * 背景：`ArticleDetail.vue` 与 `FamilyRelation.vue` 各有一份 `formatDate`，
 * 语义不同（一个只要日期、一个要日期+时间且空值显示"刚刚"）——
 * 直接合并会改行为，所以按原语义抽成两个具名函数，各调用点行为逐字不变。
 * 边界（null / 非法日期 / 裸字符串）在此统一覆盖，视图里不再各自 try/catch。
 */

/**
 * 本地时区的 `YYYY-MM-DD`。
 *
 * **不要用 `new Date().toISOString().slice(0, 10)` 取"今天"**：`toISOString()`
 * 是 UTC，Asia/Shanghai 的 00:00–08:00 会落到 UTC 的前一天，导致"今天的饮食"
 * 显示成昨天（docs/201 D1）。这里按本地年月日拼，和后端 `LocalDate.now()` 一致。
 */
export function localDateString(d: Date = new Date()): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

/** 只要日期部分：`2026-10-17T09:30:00` → `2026-10-17`；空值 → `''`。
 *  行为与 ArticleDetail.vue 原内联实现逐字一致。 */
export function formatDateOnly(d: unknown): string {
  if (!d) return ''
  return String(d).replace(/T.*$/, '')
}

/** 中文日期+时间（月-日 时:分）：空值 → `刚刚`；非法日期 → 原样返回。
 *  行为与 FamilyRelation.vue 原内联实现逐字一致。 */
export function formatDateTimeCN(v: unknown): string {
  if (!v) return '刚刚'
  try {
    const d = new Date(v as string)
    if (Number.isNaN(d.getTime())) return String(v)
    return d.toLocaleString('zh-CN', {
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    })
  } catch {
    return String(v)
  }
}
