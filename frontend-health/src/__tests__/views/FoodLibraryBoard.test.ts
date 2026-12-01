/**
 * 食物库看板：渲染与联动测试（2026-10-18）
 *
 * 这个组件背后是 `GET /api/ai/food/quality-audit`（AI 侧统一判据）。
 * 测试用一份小样本钉住三件事：
 * 1. 概览数字来自接口，不在前端重算；
 * 2. 分类条按条数比例渲染，可疑分类带红色徽标；
 * 3. 点分类 → 下方明细只剩该分类，再点一次取消筛选。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/api', () => ({
  api: { ai: { foodQualityAudit: vi.fn() } }
}))

import { api } from '@/api'
import FoodLibraryBoard from '@/views/dashboard/FoodLibraryBoard.vue'

const FIXTURE = {
  total: 120,
  generated_at: '2026-10-18T23:30:00',
  categories: [
    { category: '蔬菜', count: 80, avg_calorie: 40.2, avg_protein: 2.1, avg_fat: 0.4, avg_carb: 7.0, suspect: 2, missing: 0 },
    { category: '肉蛋类', count: 30, avg_calorie: 200.5, avg_protein: 18.0, avg_fat: 13.2, avg_carb: 3.1, suspect: 0, missing: 0 },
    { category: '水果', count: 10, avg_calorie: 55.0, avg_protein: 0.6, avg_fat: 0.2, avg_carb: 13.0, suspect: 1, missing: 0 }
  ],
  quality: {
    ok: 117,
    suspect: 3,
    missing: 0,
    suspect_rate: 0.025,
    suspects_truncated: false,
    suspects: [
      { name: '紫花桔梗', category: '水果', calorie: 94, atwater: 4.5, deviation: 0.95, reason: '热量与宏量对不上' },
      { name: '蕨麻', category: '蔬菜', calorie: 1492, atwater: 363, deviation: 0.76, reason: '热量与宏量对不上' },
      { name: '茼蒿子', category: '蔬菜', calorie: 1501, atwater: 383.5, deviation: 0.74, reason: '热量与宏量对不上' }
    ]
  }
}

function mountBoard() {
  return mount(FoodLibraryBoard)
}

describe('食物库看板', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.ai.foodQualityAudit as any).mockResolvedValue({
      success: true,
      code: 200,
      data: FIXTURE
    })
  })

  it('概览数字与分类条来自接口', async () => {
    const wrapper = mountBoard()
    await flushPromises()

    const kpis = wrapper.findAll('.kpi b').map(n => n.text())
    expect(kpis).toEqual(['120', '3', '3', '0'])

    const rows = wrapper.findAll('.cat-row')
    expect(rows).toHaveLength(3)
    expect(rows[0].text()).toContain('蔬菜')
    expect(rows[0].text()).toContain('80')
    expect(rows[0].text()).toContain('2 可疑')
    expect(rows[1].text()).toContain('自洽')

    // 80/80 → 100%；10/80 → 12.5%
    const bars = wrapper.findAll('.cat-bar i')
    expect(bars[0].attributes('style')).toContain('width: 100%')
    expect(bars[2].attributes('style')).toContain('width: 12.5%')
  })

  it('明细按偏差从大到小展示，偏差百分比正确', async () => {
    const wrapper = mountBoard()
    await flushPromises()

    const rows = wrapper.findAll('.sus-table tbody tr')
    expect(rows).toHaveLength(3)
    expect(rows[0].text()).toContain('紫花桔梗')
    expect(rows[0].text()).toContain('95%')
    expect(rows[0].text()).toContain('94')
    expect(rows[0].text()).toContain('4.5')
  })

  it('点分类 → 明细只剩该分类；再点一次取消', async () => {
    const wrapper = mountBoard()
    await flushPromises()

    // 蔬菜
    await wrapper.findAll('.cat-row')[0].trigger('click')
    expect(wrapper.findAll('.sus-table tbody tr')).toHaveLength(2)

    // 肉蛋类：没有可疑项 → 显示空态
    await wrapper.findAll('.cat-row')[1].trigger('click')
    expect(wrapper.findAll('.sus-table tbody tr')).toHaveLength(0)
    expect(wrapper.text()).toContain('该分类下没有可疑项')

    // 再点一次取消筛选
    await wrapper.findAll('.cat-row')[1].trigger('click')
    expect(wrapper.findAll('.sus-table tbody tr')).toHaveLength(3)
  })

  it('接口失败时给错误态与重试按钮', async () => {
    ;(api.ai.foodQualityAudit as any).mockRejectedValue(new Error('后端不可用'))

    const wrapper = mountBoard()
    await flushPromises()

    expect(wrapper.text()).toContain('库看板加载失败')
    expect(wrapper.text()).toContain('后端不可用')
    expect(wrapper.find('.fb-btn').exists()).toBe(true)
  })

  it('返回结构异常时按失败处理（不静默显示空看板）', async () => {
    ;(api.ai.foodQualityAudit as any).mockResolvedValue({ success: true, data: {} })

    const wrapper = mountBoard()
    await flushPromises()

    expect(wrapper.text()).toContain('库看板加载失败')
  })
})
