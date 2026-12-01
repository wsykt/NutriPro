import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, it, expect, vi } from 'vitest'
import AdminArticleManager from '@/views/admin/AdminArticleManager.vue'
import { api } from '@/api'
import { fetchFoodCatalog } from '@/api/demoFood'

vi.mock('@/api/demoFood', () => ({ fetchFoodCatalog: vi.fn(async () => ({ total: 1,
  items: [{ foodId: 4, foodName: '牛奶（生鲜）', foodCategory: '乳类' }] })) }))
beforeEach(() => vi.clearAllMocks())

vi.mock('@/api', () => ({ api: { article: {
  list: vi.fn(async () => [{ id: 74, title: '已发布文章', status: 'published' }]),
  candidates: vi.fn(async () => [{ id: 1, version: 0, status: 'pending_review', qualityScore: 80,
    originalJson: JSON.stringify({ content: '原始正文' }),
    candidateJson: JSON.stringify({ content: '<img src=x onerror=alert(1)>候选正文' }), reportJson: '{}' }]),
  reviewCandidate: vi.fn(async () => ({ id: 1, version: 1, status: 'rejected', reviewNote: '证据不足', reviewedBy: 'admin' })),
  candidateReviewLedger: vi.fn(async () => []),
  update: vi.fn(), stageCandidate: vi.fn(),
  candidateChart: vi.fn(async () => ({ charts: [], chartCount: 0 })), 
  generateCandidate: vi.fn(async () => ({ id: 2, status: 'pending_review', originalJson: '{}', candidateJson: '{}', reportJson: '{}' }))
} } }))

it('候选审核展示前后正文，不执行发布或渲染候选 HTML', async () => {
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  const button = wrapper.findAll('button').find(b => b.text() === '候选稿')!
  await button.trigger('click')
  await flushPromises()
  expect(api.article.candidates).toHaveBeenCalledWith(74)
  expect(wrapper.text()).toContain('原始正文')
  expect(wrapper.text()).toContain('候选正文')
  expect(wrapper.find('.candidate-compare img').exists()).toBe(false)
  await wrapper.get('textarea').setValue('证据不足')
  await wrapper.findAll('button').find(b => b.text() === '退回修改')!.trigger('click')
  await flushPromises()
  expect(api.article.reviewCandidate).toHaveBeenCalledWith(74, 1, { version: 0, accept: false, note: '证据不足' })
  expect(wrapper.text()).toContain('审核人：admin')
  expect(api.article.update).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('技术检查、AI 预审、具名专业审核分开展示，AI 材料不放行发布', async () => {
  vi.mocked(api.article.candidates).mockResolvedValueOnce([{
    id: 11, version: 1, status: 'pending_review', reviewStatus: 'pending',
    technicalStatus: 'passed', publishStatus: 'draft', qualityScore: 88,
    originalJson: '{}', candidateJson: '{}', reportJson: '{}'
  }] as any)
  vi.mocked(api.article.candidateReviewLedger).mockResolvedValueOnce([{
    id: 1, kind: 'ai_precheck', decision: null, reviewer: 'ai_precheck',
    reviewedAt: 1763100000000, payloadHash: 'abc123def456', note: '仅供人工参考'
  }] as any)
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  expect(wrapper.get('[data-test="audit-tech"]').text()).toContain('技术检查：通过')
  expect(wrapper.get('[data-test="audit-ai"]').text()).toContain('仅供人工参考，不构成审核')
  expect(wrapper.get('[data-test="audit-human"]').text()).toContain('待人工审核')
  expect(wrapper.get('[data-test="audit-ledger"]').text()).toContain('AI 预审（材料）')
  // AI 预审存在也不能出现发布入口
  expect(wrapper.findAll('button').some(b => b.text() === '发布上线')).toBe(false)
  wrapper.unmount()
})

it('单篇生成只传明确选中的记录ID，结果进入候选列表', async () => {
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  await wrapper.get('[aria-label="搜索图表食物"]').setValue('牛奶')
  await wrapper.get('.candidate-food-search').trigger('submit')
  await flushPromises()
  expect(fetchFoodCatalog).toHaveBeenCalled()
  await wrapper.findAll('button').find(b => b.text().startsWith('+ 牛奶'))!.trigger('click')
  expect(wrapper.text()).toContain('已选 1/12')
  await wrapper.findAll('button').find(b => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()
  // 第三个参数是前端生成的任务 ID（幂等键）：失败重试要用它才能复用产物
  expect(api.article.generateCandidate).toHaveBeenCalledWith(74, [4], expect.any(String))
  expect(wrapper.text()).toContain('候选 #2')
  expect(api.article.update).not.toHaveBeenCalled()
  expect(api.article.stageCandidate).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('已保存候选可直接查看医学句级报告，不触发新生成', async () => {
  vi.mocked(api.article.candidates).mockResolvedValueOnce([{ id: 5, status: 'pending_review',
    originalJson: '{}', candidateJson: '{}', reportJson: JSON.stringify({ aiValidation: {
      medical_interpretation_review: { configured: true, source_issues: [], reference_issues: [], findings: [
        { code: 'meal_split_arithmetic_mismatch', text: '需要复核的原句', reason: '分摊有误' }
      ] }
    } }) }] as any)
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('需要复核的原句')
  expect(wrapper.text()).toContain('餐次分摊算术不一致')
  expect(api.article.generateCandidate).not.toHaveBeenCalled()
  expect(api.article.update).not.toHaveBeenCalled()
  wrapper.unmount()
})


it.each([
  ['rejected', '未通过'],
  ['stale', '审核已失效'],
  ['pending', '待人工审核'],
  ['unexpected', '状态异常'],
])('新审核状态 %s 不被旧 reviewed 覆盖', async (reviewStatus, label) => {
  vi.mocked(api.article.candidates).mockResolvedValueOnce([{ id: 8, status: 'reviewed',
    technicalStatus: 'passed', publishStatus: 'draft', reviewStatus,
    originalJson: '{}', candidateJson: '{}', reportJson: '{}' }] as any)
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain(label)
  expect(wrapper.findAll('button').some(b => b.text() === '发布上线')).toBe(false)
  wrapper.unmount()
})

it.each([
  [{ status: 'reviewed' }, false],
  [{ status: 'reviewed', reviewStatus: 'approved', technicalStatus: 'not_run', publishStatus: 'draft' }, false],
  [{ status: 'reviewed', reviewStatus: 'approved', technicalStatus: 'passed', publishStatus: 'draft' }, true],
])('发布按钮只接受完整新状态 %#', async (states, visible) => {
  vi.mocked(api.article.candidates).mockResolvedValueOnce([{ id: 9, ...states,
    originalJson: '{}', candidateJson: '{}', reportJson: '{}' }] as any)
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  expect(wrapper.findAll('button').some(b => b.text() === '发布上线')).toBe(visible)
  wrapper.unmount()
})

it.each(['not_run', 'failed', null, 'passed'])('审核按钮与服务端技术准入一致：%s', async technicalStatus => {
  vi.mocked(api.article.candidates).mockResolvedValueOnce([{ id: 10, status: 'pending_review',
    reviewStatus: 'pending', technicalStatus, publishStatus: 'draft', qualityScore: 55,
    originalJson: '{}', candidateJson: '{}', reportJson: '{}' }] as any)
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  await wrapper.get('textarea').setValue('核查证据后记录意见')
  const approve = wrapper.findAll('button').find(b => b.text() === '审核通过（不发布）')!
  const reject = wrapper.findAll('button').find(b => b.text() === '退回修改')!
  expect((approve.element as HTMLButtonElement).disabled).toBe(technicalStatus !== 'passed')
  expect((reject.element as HTMLButtonElement).disabled).toBe(false)
  wrapper.unmount()
})
