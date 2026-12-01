/**
 * 营养状态判定回归测试（2026-11-14）
 *
 * 核心约束：判断依据不是 complete 时，一律 unknown；
 * 缺失值不能折算成 0 去判"不足"；unknown 必须带出缺什么。
 */
import { describe, it, expect } from 'vitest'
import {
  valueOf,
  hasDietRecords,
  statusBasisOf,
  nutrientStatusOf,
  nutrientJudgement,
  calorieBasisOf,
  calorieJudgement
} from '@/utils/nutritionStatus'

function makeAnalysis(overrides: any = {}) {
  return {
    total: { calorie: 1800, protein: 70, fat: 60, carb: 220, calcium: 800, folicAcid: 400, dietFiber: 25, dha: 200 },
    status: { protein: 'normal', fat: 'normal', carb: 'normal', calcium: 'normal', folicAcid: 'normal', dietFiber: 'normal', dha: 'normal' },
    recommendations: {
      proteinMin: 65, proteinMax: 80, fatMin: 52, fatMax: 65, carbMin: 195, carbMax: 260,
      calciumMin: 800, calciumMax: 1000, folicAcidMin: 400, folicAcidMax: 600,
      dietFiberMin: 25, dietFiberMax: 30, dhaMin: 200, dhaMax: 500
    },
    user: { bmr: 1500, recommendCalorieMin: 1800, recommendCalorieMax: 2250 },
    coverage: {
      items_total: 7,
      nutrients: {
        calorie: { known: true, missing: 0 },
        protein: { known: true, missing: 0 }
      }
    },
    intake_judgement: {
      complete: true,
      status_basis: {
        protein: 'complete', fat: 'complete', carb: 'complete', calcium: 'complete',
        folicAcid: 'complete', dietFiber: 'complete', dha: 'complete'
      }
    },
    warnings: { protein: '', calcium: '', folicAcid: '', dietFiber: '', dha: '' },
    ...overrides
  }
}

describe('nutritionStatus · 缺失与零值', () => {
  it('null / undefined / 空串 / NaN 返回 null，真实 0 保留 0', () => {
    expect(valueOf(null)).toBeNull()
    expect(valueOf(undefined)).toBeNull()
    expect(valueOf('')).toBeNull()
    expect(valueOf('abc')).toBeNull()
    expect(valueOf(0)).toBe(0)
  })

  it('coverage.items_total=0 视为当日没有饮食记录', () => {
    const a = makeAnalysis({ coverage: { items_total: 0, nutrients: {} } })
    expect(hasDietRecords(a)).toBe(false)
    expect(hasDietRecords(makeAnalysis())).toBe(true)
  })
})

describe('nutritionStatus · 单项判定', () => {
  it('依据 complete 时才采信后端的 normal', () => {
    const a = makeAnalysis()
    expect(statusBasisOf(a, 'protein')).toBe('complete')
    expect(nutrientStatusOf(a, 'protein')).toBe('normal')
  })

  it('partial 时即使后端返回 normal，也必须降级为 unknown 并说明缺几项', () => {
    const a = makeAnalysis({
      coverage: { items_total: 7, nutrients: { protein: { known: true, missing: 2 } } },
      intake_judgement: { complete: false, status_basis: { protein: 'partial' } }
    })
    const j = nutrientJudgement(a, 'protein')
    expect(j.status).toBe('unknown')
    expect(j.detail).toContain('2 项食物缺少蛋白质数据')
    expect(j.detail).toContain('不作达标判断')
  })

  it('no_data 时返回 unknown，并提示本日记录都没有该营养数据', () => {
    const a = makeAnalysis({
      total: { ...makeAnalysis().total, calcium: null },
      intake_judgement: { complete: false, status_basis: { calcium: 'no_data' } },
      coverage: { items_total: 7, nutrients: {} }
    })
    const j = nutrientJudgement(a, 'calcium')
    expect(j.status).toBe('unknown')
    expect(j.detail).toContain('都没有钙数据')
  })

  it('no_records 时返回 unknown，并明确"当日没有饮食记录"', () => {
    const a = makeAnalysis({
      total: { calorie: 0, protein: 0, fat: 0, carb: 0, calcium: 0, folicAcid: 0, dietFiber: 0, dha: 0 },
      status: { protein: 'low' },
      coverage: { items_total: 0, nutrients: {} },
      intake_judgement: { complete: false, status_basis: { protein: 'no_records', calcium: 'no_records' } }
    })
    const j = nutrientJudgement(a, 'protein')
    expect(j.status).toBe('unknown')
    expect(j.detail).toContain('当日没有饮食记录')
    // 关键：0 不能推出"不足"
    expect(j.status).not.toBe('low')
  })

  it('依据缺失但显式 status 为 unknown 时保持 unknown', () => {
    const a = makeAnalysis({ status: { protein: 'unknown' }, intake_judgement: { status_basis: { protein: 'complete' } } })
    expect(nutrientStatusOf(a, 'protein')).toBe('unknown')
  })
})

describe('nutritionStatus · 热量', () => {
  it('没有饮食记录时热量为 unknown，而不是"摄入偏少"', () => {
    const a = makeAnalysis({
      total: { calorie: 0 },
      coverage: { items_total: 0, nutrients: {} }
    })
    const j = calorieJudgement(a)
    expect(j.status).toBe('unknown')
    expect(j.basis).toBe('no_records')
    expect(j.detail).toContain('当日没有饮食记录')
  })

  it('热量覆盖不完整时返回 unknown，不用部分小计判超标/不足', () => {
    const a = makeAnalysis({
      coverage: { items_total: 7, nutrients: { calorie: { known: true, missing: 3 } } }
    })
    expect(calorieBasisOf(a)).toBe('partial')
    const j = calorieJudgement(a)
    expect(j.status).toBe('unknown')
    expect(j.detail).toContain('3 项食物缺少热量数据')
  })

  it('热量数据完整时才给出 low/normal/high', () => {
    expect(calorieJudgement(makeAnalysis()).status).toBe('normal')
    expect(calorieJudgement(makeAnalysis({ total: { calorie: 1000 } })).status).toBe('low')
    expect(calorieJudgement(makeAnalysis({ total: { calorie: 3000 } })).status).toBe('high')
  })

  it('缺 BMR / 推荐范围时不硬判', () => {
    const a = makeAnalysis({ user: {}, coverage: { items_total: 7, nutrients: { calorie: { known: true, missing: 0 } } } })
    const j = calorieJudgement(a)
    expect(j.status).toBe('unknown')
    expect(j.detail).toContain('BMR')
  })
})
