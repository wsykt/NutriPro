/**
 * 营养摄入状态判定（2026-11-14）
 *
 * 后端从 docs/205 起在 `GET /api/diet/analyze` 返回：
 * - `status[key]`：low / high / normal / unknown
 * - `intake_judgement.status_basis[key]`：complete / partial / no_data / no_records
 * - `coverage.nutrients[key]`：known / missing 等覆盖信息
 *
 * 前端曾经只看 status，遇到 unknown 时落到 else 分支显示"合适"，
 * 等于把"数据不足"当成"正常"。这里把判定收口：
 * 1. 只要依据不是 complete，就一律视为 unknown，不采信后端的 low/high/normal；
 * 2. unknown 必须带出"缺什么"的说明；
 * 3. 缺失值不折算成 0，也不参与"不足/超标"的判断。
 */

export type NutrientStatus = 'low' | 'high' | 'normal' | 'unknown'
export type StatusBasis = 'complete' | 'partial' | 'no_data' | 'no_records' | 'unknown'

export const NUTRIENT_LABELS: Record<string, string> = {
  calorie: '热量',
  protein: '蛋白质',
  fat: '脂肪',
  carb: '碳水化合物',
  calcium: '钙',
  folicAcid: '叶酸',
  dietFiber: '膳食纤维',
  dha: 'DHA'
}

const BASIS_SET = new Set<StatusBasis>(['complete', 'partial', 'no_data', 'no_records'])

/** 把接口值转成数字；null / undefined / '' / NaN 一律返回 null（缺失≠0）。 */
export function valueOf(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

/** 后端是否明确返回了"这天有饮食记录"。 */
export function hasDietRecords(analysis: any): boolean {
  const total = valueOf(analysis?.coverage?.items_total)
  if (total != null) return total > 0
  const basisMap = analysis?.intake_judgement?.status_basis || analysis?.status_basis
  if (basisMap && typeof basisMap === 'object') {
    const values = Object.values(basisMap)
    if (values.length) return values.some(v => v !== 'no_records')
  }
  return Array.isArray(analysis?.meals) ? analysis.meals.length > 0 : false
}

/** 某一营养项的判断依据。 */
export function statusBasisOf(analysis: any, key: string): StatusBasis {
  const declared = analysis?.intake_judgement?.status_basis?.[key] ?? analysis?.status_basis?.[key]
  if (typeof declared === 'string' && BASIS_SET.has(declared as StatusBasis)) {
    return declared as StatusBasis
  }
  if (analysis?.coverage?.items_total != null && Number(analysis.coverage.items_total) === 0) {
    return 'no_records'
  }
  const value = valueOf(analysis?.total?.[key])
  if (value == null) return 'no_data'
  return 'unknown'
}

/** 判断依据对应的缺口说明（unknown 时必须能说清楚缺什么）。 */
export function basisDetail(analysis: any, key: string, basis: StatusBasis): string {
  const label = NUTRIENT_LABELS[key] || key
  const missing = valueOf(analysis?.coverage?.nutrients?.[key]?.missing)
  const records = valueOf(analysis?.coverage?.items_total)
  if (basis === 'no_records' || records === 0) {
    return '当日没有饮食记录，无法判断是否达标'
  }
  if (basis === 'no_data') {
    return `本日已记录的食物都没有${label}数据，无法判断是否达标`
  }
  if (basis === 'partial') {
    const gap = missing != null && missing > 0 ? `${missing} 项食物缺少${label}数据` : `部分食物缺少${label}数据`
    return `本日${gap}，已知小计仅供查看，不作达标判断`
  }
  return `缺少可用的${label}数据，无法判断是否达标`
}

/**
 * 单项营养状态。判断依据不完整时强制 unknown，
 * 避免把"只统计到一部分"或"整项缺失"渲染成达标/不足/超标。
 */
export function nutrientStatusOf(analysis: any, key: string): NutrientStatus {
  const basis = statusBasisOf(analysis, key)
  if (basis !== 'complete') return 'unknown'
  const declared = analysis?.status?.[key]
  if (declared === 'low' || declared === 'high' || declared === 'normal' || declared === 'unknown') {
    return declared
  }
  const value = valueOf(analysis?.total?.[key])
  if (value == null) return 'unknown'
  return statusFromRatio(ratioOf(analysis, key, value))
}

export interface NutrientJudgement {
  status: NutrientStatus
  basis: StatusBasis
  detail: string
}

/** 单项判定 + unknown 时的缺口说明（known 状态由页面补充具体建议）。 */
export function nutrientJudgement(analysis: any, key: string): NutrientJudgement {
  const basis = statusBasisOf(analysis, key)
  const status = nutrientStatusOf(analysis, key)
  return {
    status,
    basis,
    detail: status === 'unknown' ? basisDetail(analysis, key, basis) : ''
  }
}

/** 热量的判断依据。热量不在后端 status map 里，用 coverage 单独推断。 */
export function calorieBasisOf(analysis: any): StatusBasis {
  if (analysis?.coverage?.items_total != null && Number(analysis.coverage.items_total) === 0) {
    return 'no_records'
  }
  const coverage = analysis?.coverage?.nutrients?.calorie
  if (coverage) {
    if (coverage.known === false) return 'no_data'
    const missing = valueOf(coverage.missing)
    if (missing != null && missing > 0) return 'partial'
    return 'complete'
  }
  const value = valueOf(analysis?.total?.calorie)
  if (value == null) return hasDietRecords(analysis) ? 'no_data' : 'no_records'
  return 'unknown'
}

export interface CalorieJudgement {
  status: NutrientStatus
  basis: StatusBasis
  detail: string
  ratioPct: number | null
}

/** 热量判断：不完整时同样返回 unknown，并说明缺什么。 */
export function calorieJudgement(analysis: any): CalorieJudgement {
  const basis = calorieBasisOf(analysis)
  const value = valueOf(analysis?.total?.calorie)
  const ratioPct = calorieRatioPct(analysis, value)
  if (basis !== 'complete') {
    return { status: 'unknown', basis, detail: basisDetail(analysis, 'calorie', basis), ratioPct }
  }
  const min = calorieRange(analysis).min
  const max = calorieRange(analysis).max
  if (min == null || max == null || max <= 0) {
    return {
      status: 'unknown',
      basis: 'no_data',
      detail: '缺少 BMR 或推荐热量范围，无法判断摄入是否达标',
      ratioPct
    }
  }
  if (value == null) {
    return { status: 'unknown', basis: 'no_data', detail: basisDetail(analysis, 'calorie', 'no_data'), ratioPct }
  }
  const status = statusFromRatio(ratioPct)
  return { status, basis, detail: '', ratioPct }
}

export function statusLabel(status: NutrientStatus): string {
  switch (status) {
    case 'low': return '不足'
    case 'high': return '超标'
    case 'normal': return '达标'
    default: return '数据不足'
  }
}

/** 推荐热量区间；缺 BMR 时返回 null，不再用 0 兜底。 */
export function calorieRange(analysis: any): { min: number | null; max: number | null } {
  const bmr = valueOf(analysis?.user?.bmr)
  const min = valueOf(analysis?.user?.recommendCalorieMin) ?? (bmr != null ? bmr * 1.2 : null)
  const max = valueOf(analysis?.user?.recommendCalorieMax) ?? (bmr != null ? bmr * 1.5 : null)
  return { min, max }
}

function calorieRatioPct(analysis: any, value: number | null): number | null {
  if (value == null) return null
  const { min, max } = calorieRange(analysis)
  if (min == null || max == null) return null
  const mid = (min + max) / 2
  if (!Number.isFinite(mid) || mid <= 0) return null
  return Math.round((value / mid) * 100)
}

function ratioOf(analysis: any, key: string, value: number): number | null {
  const recs = analysis?.recommendations || {}
  const min = valueOf(recs[key + 'Min'])
  const max = valueOf(recs[key + 'Max'])
  if (min == null || max == null) return null
  const mid = (min + max) / 2
  if (!Number.isFinite(mid) || mid <= 0) return null
  return Math.max(0, Math.round((value / mid) * 100))
}

function statusFromRatio(ratioPct: number | null): NutrientStatus {
  if (ratioPct == null) return 'unknown'
  if (ratioPct < 80) return 'low'
  if (ratioPct > 120) return 'high'
  return 'normal'
}
