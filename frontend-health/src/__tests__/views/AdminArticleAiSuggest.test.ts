import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, it, expect, vi } from 'vitest'
import AdminArticleManager from '@/views/admin/AdminArticleManager.vue'
import { api } from '@/api'

/**
 * 图表食物的 AI 推荐（docs/144 修订版）。
 *
 * 钉四件事：
 * 1. **推荐不自动选中** —— 结果只是候选，进图表必须人点
 * 2. **有多个变体时必须先选一条**，系统不替你决定生熟口径
 * 3. 口径不一致、理由被移除、未匹配名字都要如实显示
 * 4. 降级要说出来（规则推荐 vs 模型推荐可信度不同）
 */

vi.mock('@/api/demoFood', () => ({
  fetchCatalog: vi.fn(async () => ({ total: 0, items: [] })),
  fetchFoodCatalog: vi.fn(async () => ({ total: 0, items: [] })),
}))

vi.mock('@/api', () => ({
  api: {
    article: {
      list: vi.fn(async () => [{ id: 74, title: '膳食纤维怎么吃', status: 'published' }]),
      candidates: vi.fn(async () => []),
      reviewCandidate: vi.fn(),
      update: vi.fn(),
      stageCandidate: vi.fn(),
  candidateChart: vi.fn(async () => ({ charts: [], chartCount: 0 })), 
      publishCandidate: vi.fn(),
      generateCandidate: vi.fn(),
    },
    food: { chartSuggest: vi.fn() },
  },
}))

/** 黑豆有两条变体（生/熟），燕麦只有一条 —— 正好覆盖两种渲染分支 */
const SUGGEST = {
  items: [
    {
      foodId: null, foodName: '黑豆', foodCategory: '豆类', nutrients: null,
      conditions: [], reason: '豆类里纤维不错', reasonRemoved: false,
      matchType: 'exact', needsChoice: true, basisMismatch: false,
      variants: [
        { foodId: 338, foodName: '黑豆', conditions: [], basis: '每100克可食部',
          basisReviewStatus: null, sourceVersion: null,
          nutrients: { 膳食纤维: { value: 1.6, unit: 'g' } } },
        { foodId: 1108, foodName: '黑豆(生)', conditions: ['生'], basis: '每100克可食部',
          basisReviewStatus: null, sourceVersion: null,
          nutrients: { 膳食纤维: { value: 10, unit: 'g' } } },
      ],
    },
    {
      foodId: 1045, foodName: '燕麦片(干生纯燕麦)', foodCategory: '谷物',
      conditions: ['干生纯燕麦'], reason: '', reasonRemoved: true,
      matchType: 'contains', needsChoice: false, basisMismatch: false,
      variants: [
        { foodId: 1045, foodName: '燕麦片(干生纯燕麦)', conditions: ['干生纯燕麦'],
          basis: '每100克可食部', basisReviewStatus: null, sourceVersion: null,
          nutrients: { 膳食纤维: { value: 10, unit: 'g' } } },
      ],
    },
  ],
  unmatched: ['藜麦'],
  notes: ['有食物在库中存在多个变体（生/熟/加工等），已全部列出，需人工选择'],
  execution: { mode: 'normal', degraded: false, reason_code: '' },
}

async function openPanel() {
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  return wrapper
}

async function clickSuggest(wrapper: any) {
  await wrapper.findAll('button').find((b: any) => b.text() === 'AI 推荐几样')!.trigger('click')
  await flushPromises()
}

beforeEach(() => vi.clearAllMocks())

it('推荐结果只是候选，不会自动选中', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce(SUGGEST as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)

  expect(api.food.chartSuggest).toHaveBeenCalledWith('膳食纤维怎么吃', '', 8)
  expect(wrapper.text()).toContain('已选 0/12')
  wrapper.unmount()
})

it('多条变体：先列出来让人选，不默认选任何一条', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce(SUGGEST as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)

  // 两条变体都渲染出来，条件也显示
  const v1 = wrapper.find('[data-test="ai-variant-338"]')
  const v2 = wrapper.find('[data-test="ai-variant-1108"]')
  expect(v1.exists()).toBe(true)
  expect(v2.exists()).toBe(true)
  expect(v2.text()).toContain('生')

  // 没选之前"加入所选变体"是禁用的
  const addBtn = wrapper.find('[data-test="ai-add-0"]')
  expect(addBtn.attributes('disabled')).toBeDefined()

  // 也没有任何变体被默认勾选
  const radios = wrapper.findAll('input[type="radio"]')
  expect(radios.every((r: any) => !(r.element as HTMLInputElement).checked)).toBe(true)
  wrapper.unmount()
})

it('选中一条变体后才加进对比，加的是那一条', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce(SUGGEST as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)

  await wrapper.find('[data-test="ai-variant-1108"] input').setValue(true)
  await flushPromises()
  await wrapper.find('[data-test="ai-add-0"]').trigger('click')
  await flushPromises()

  // 加的是用户选的那条（生），不是数值更大的默认项
  expect(wrapper.text()).toContain('已选 1/12')
  expect(wrapper.text()).toContain('黑豆(生)')
  wrapper.unmount()
})

it('单一记录直接给加入按钮，带上营养摘要', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce(SUGGEST as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)

  const btn = wrapper.find('[data-test="ai-food-1045"]')
  expect(btn.exists()).toBe(true)
  expect(btn.text()).toContain('10g')

  await btn.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('已选 1/12')
  wrapper.unmount()
})

it('口径不一致、变体待选、理由被移除都要显示出来', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce(SUGGEST as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)

  expect(wrapper.text()).toContain('需选变体')
  expect(wrapper.find('[data-test="ai-notes"]').text()).toContain('多个变体')
  // 燕麦那条的理由被移除，要说明为什么，而不是静默空白
  expect(wrapper.text()).toContain('无法核验')
  wrapper.unmount()
})

it('并列候选报歧义，不替用户选一个', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce({
    items: [],
    unmatched: [],
    ambiguous: [{ name: '芝麻', candidates: ['芝麻油', '芝麻籽', '芝麻酱'] }],
    notes: ['「芝麻」有多个同样接近的候选，系统不替你选，请手动搜索'],
    execution: { mode: 'normal', degraded: false, reason_code: '' },
  } as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)

  const box = wrapper.find('[data-test="ai-ambiguous"]')
  expect(box.exists()).toBe(true)
  expect(box.text()).toContain('芝麻')
  expect(box.text()).toContain('不替你选')
  // 一个都没加进去
  expect(wrapper.text()).toContain('已选 0/12')
  wrapper.unmount()
})

it('未匹配的名字如实列出', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce(SUGGEST as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)
  expect(wrapper.text()).toContain('藜麦')
  expect(wrapper.text()).toContain('没找到')
  wrapper.unmount()
})

it('降级时明确标注是基础规则推荐', async () => {
  vi.mocked(api.food.chartSuggest).mockResolvedValueOnce({
    items: [{
      foodId: 1045, foodName: '燕麦片', foodCategory: '谷物', conditions: [],
      reason: '', reasonRemoved: false, matchType: 'contains',
      needsChoice: false, basisMismatch: false,
      variants: [{ foodId: 1045, foodName: '燕麦片', conditions: [], nutrients: {} }],
    }],
    unmatched: [],
    notes: [],
    execution: { mode: 'rule_fallback', degraded: true, reason_code: 'MODEL_UNAVAILABLE' },
  } as any)

  const wrapper = await openPanel()
  await clickSuggest(wrapper)
  expect(wrapper.text()).toContain('基础规则推荐')
  wrapper.unmount()
})

it('推荐接口失败时给出提示，不崩', async () => {
  vi.mocked(api.food.chartSuggest).mockRejectedValueOnce(new Error('推荐暂时不可用'))

  const wrapper = await openPanel()
  await clickSuggest(wrapper)
  expect(wrapper.text()).toContain('推荐暂时不可用')
  expect(wrapper.text()).toContain('已选 0/12')
  wrapper.unmount()
})
