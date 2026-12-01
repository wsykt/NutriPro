/**
 * 人体基础指标计算（BMI / BMR / 分级）—— 前端唯一事实源
 * ======================================================
 *
 * 为什么需要这个文件
 * ------------------
 * 改造前，同一套 Mifflin-St Jeor 公式在前端被写了两遍，且两遍**都不一样**：
 *
 * - ``HealthReport.vue``：``g === '女' ? ... - 161 : ... + 5``
 *   —— 除"女"以外的一切（含未知、``'Female'``、``null``）一律按**男性**算；
 * - ``MetricsHistory.vue``：``isFemale = gender.includes('女') || ...``
 *   —— 默认按**男性**算，且额外要求 age 有效。
 *
 * 两个页面因此会对同一个用户算出**差 166 kcal** 的 BMR；更糟的是后端
 * （``context.health.mifflin_st_jeor``）走的是"性别认不出就返回 None，不猜"，
 * 于是"前端报 1649、后端说算不出来"这种矛盾对话是可能发生的。
 *
 * 本文件把公式收敛成一份，并与后端 ``BMI_BANDS`` / ``mifflin_st_jeor``
 * 的阈值与判据逐字对齐（半开区间：<18.5 / <20 / <24 / <28 / ≥28）。
 *
 * 纪律
 * ----
 * **缺参数返回 null，不猜。** 性别认不出时返回 null 让 UI 显示 "-"，
 * 而不是默认按男/女出数——编造一个看似合理的数字比"这项没有"危险得多。
 */

export type Gender = 'male' | 'female'

/** BMI 分级：英文 id 与后端知识库档位 id 一致，中文标签用于展示 */
export interface BmiBand {
  id: 'very_low' | 'low' | 'normal' | 'high' | 'very_high'
  label: string
}

const _GENDER_ALIASES: Record<string, Gender> = {
  male: 'male', m: 'male', man: 'male',
  男: 'male', 男性: 'male', 男生: 'male', '1': 'male',
  female: 'female', f: 'female', woman: 'female',
  女: 'female', 女性: 'female', 女生: 'female', '0': 'female', '2': 'female',
}

/**
 * 性别归一为 ``'male'`` / ``'female'``；认不出返回 ``null``（不猜）。
 * 与后端 ``context.health.normalize_gender`` 同一张别名表。
 */
export function normalizeGender(gender: unknown): Gender | null {
  if (gender == null) return null
  const g = String(gender).trim().toLowerCase()
  if (!g) return null
  return _GENDER_ALIASES[g] ?? null
}

/** BMI = 体重(kg) / 身高(m)²；参数非法返回 null */
export function calcBmi(weightKg?: number | null, heightCm?: number | null): number | null {
  const w = Number(weightKg)
  const h = Number(heightCm)
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return null
  const hm = h / 100
  return Math.round((w / (hm * hm)) * 10) / 10
}

/**
 * BMI 分级（半开区间判据）。返回 ``(id, 中文标签)``，无法判定时为 ``(null, null)``。
 * 与后端 ``context.health.bmi_band_pair`` 同口径。
 */
export function bmiBandPair(bmi?: number | null): { id: BmiBand['id'] | null; label: string | null } {
  const v = Number(bmi)
  if (!Number.isFinite(v) || v <= 0) return { id: null, label: null }
  if (v < 18.5) return { id: 'very_low', label: '过低' }
  if (v < 20) return { id: 'low', label: '偏低' }
  if (v < 24) return { id: 'normal', label: '正常' }
  if (v < 28) return { id: 'high', label: '偏高' }
  return { id: 'very_high', label: '超高' }
}

/** BMI 中文分级标签 */
export function bmiBand(bmi?: number | null): string | null {
  return bmiBandPair(bmi).label
}

/**
 * 基础代谢率 BMR（Mifflin-St Jeor 公式），单位 kcal/天。
 *
 * 男：10×体重 + 6.25×身高 − 5×年龄 + 5
 * 女：10×体重 + 6.25×身高 − 5×年龄 − 161
 *
 * 参数不全或性别认不出时返回 ``null``（不猜）。
 */
export function calcBmr(
  weightKg?: number | null,
  heightCm?: number | null,
  age?: number | null,
  gender?: unknown,
): number | null {
  const w = Number(weightKg)
  const h = Number(heightCm)
  const a = Number(age)
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return null
  if (!Number.isFinite(a) || a <= 0) return null
  const g = normalizeGender(gender)
  if (g === null) return null
  const base = 10 * w + 6.25 * h - 5 * a
  return Math.round(g === 'male' ? base + 5 : base - 161)
}
