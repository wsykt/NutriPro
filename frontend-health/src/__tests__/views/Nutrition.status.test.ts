/**
 * 营养页状态渲染回归测试（2026-11-14）
 *
 * 钉住：数据不足不能被渲染成"合适/正常"，也不能因为 total=0 被判成"不足"。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia } from 'pinia'

vi.mock('@/api', () => ({
  api: {
    diet: {
      getByDate: vi.fn(),
      analyze: vi.fn()
    }
  }
}))

import { api } from '@/api'
import Nutrition from '@/views/dashboard/Nutrition.vue'

function analysis(overrides: any = {}) {
  return {
    total: { calorie: 1800, protein: 70, fat: 60, carb: 220, calcium: 800, folicAcid: 400, dietFiber: 25, dha: 200 },
    status: { protein: 'normal', fat: 'normal', carb: 'normal', calcium: 'normal', folicAcid: 'normal', dietFiber: 'normal', dha: 'normal' },
    recommendations: {
      proteinMin: 65, proteinMax: 80, fatMin: 52, fatMax: 65, carbMin: 195, carbMax: 260,
      calciumMin: 800, calciumMax: 1000, folicAcidMin: 400, folicAcidMax: 600,
      dietFiberMin: 25, dietFiberMax: 30, dhaMin: 200, dhaMax: 500
    },
    user: { bmr: 1500, recommendCalorieMin: 1800, recommendCalorieMax: 2250, weight: 65, crowdType: '普通人' },
    coverage: {
      items_total: 7,
      nutrients: {
        calorie: { known: true, missing: 0 },
        protein: { known: true, missing: 0 },
        calcium: { known: true, missing: 0 }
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

async function mountWith(data: any) {
  ;(api.diet.getByDate as any).mockResolvedValue({ success: true, data: [] })
  ;(api.diet.analyze as any).mockResolvedValue(data)
  const wrapper = mount(Nutrition, {
    global: {
      plugins: [createPinia()],
      stubs: { RouterLink: { template: '<a><slot /></a>' } }
    }
  })
  await flushPromises()
  return wrapper
}

describe('营养页 · 数据不足不能当成正常', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('partial 的蛋白质即使后端 status=normal，也显示数据不足', async () => {
    const w = await mountWith(analysis({
      coverage: { items_total: 7, nutrients: { calorie: { known: true, missing: 0 }, protein: { known: true, missing: 2 } } },
      intake_judgement: { complete: false, status_basis: { protein: 'partial', fat: 'complete', carb: 'complete', calcium: 'complete', folicAcid: 'complete', dietFiber: 'complete', dha: 'complete' } }
    }))
    const text = w.text()
    expect(text).toContain('数据不足')
    expect(text).toContain('2 项食物缺少蛋白质数据')
    const proteinRow = w.findAll('.np-leg').find(el => el.text().includes('蛋白质'))
    expect(proteinRow).toBeTruthy()
    expect(proteinRow!.text()).toContain('数据不足')
    expect(proteinRow!.text()).not.toContain('摄入合适')
  })

  it('当日无记录时热量显示数据不足，而不是摄入偏少', async () => {
    const w = await mountWith(analysis({
      total: { calorie: 0, protein: 0, fat: 0, carb: 0, calcium: 0, folicAcid: 0, dietFiber: 0, dha: 0 },
      status: {},
      coverage: { items_total: 0, nutrients: {} },
      intake_judgement: { complete: false, status_basis: { protein: 'no_records', fat: 'no_records', carb: 'no_records', calcium: 'no_records', folicAcid: 'no_records', dietFiber: 'no_records', dha: 'no_records' } }
    }))
    const text = w.text()
    expect(text).toContain('当日没有饮食记录')
    expect(text).not.toContain('摄入偏少')
    expect(text).not.toContain('基本合适')
  })

  it('数据完整且正常时仍显示摄入合适（没有把正常也改成数据不足）', async () => {
    const w = await mountWith(analysis())
    expect(w.text()).toContain('摄入合适')
    expect(w.text()).toContain('基本合适')
  })
})
