import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import AdminKnowledgeManager from '@/views/admin/AdminKnowledgeManager.vue'
import { knowledgeReviewApi } from '@/api/knowledgeReview'
import { numericBasisRows, safeSourceUrl } from '@/utils/knowledgeReview'
vi.mock('@/api/knowledgeReview', () => ({ knowledgeReviewApi: { list: vi.fn(), detail: vi.fn() } }))
const entry = (id: string) => ({ id, title: id === 'salt' ? '食盐和钠' : '天然膳食纤维', text: '<img src=x onerror=alert(1)>候选正文', source_id: 'WHO:test',
  source_url: 'https://www.who.int/source', review_status: 'pending_review', kind: 'source_excerpt', content_hash: 'a'.repeat(64), batch: 'official',
  population_tags: ['成人'], numeric_basis: { operator: '<', value: 5, unit: 'g', period: '每日' }, source_quote: 'source text' })
const catalog = () => ({ items: [entry('salt'), entry('fibre')], page: 0, size: 12, total: 2, total_pages: 1, kinds: ['source_excerpt'],
  summary: { records: 8, sources: 2, statuses: { pending_review: 8 } }, scope: 'review_batch_files', live_index_checked: false, publication_available: false })
beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(knowledgeReviewApi.list).mockResolvedValue(catalog())
  vi.mocked(knowledgeReviewApi.detail).mockImplementation(async id => entry(id))
})
it('展示真实候选统计和来源详情，正文不作为HTML执行', async () => {
  const wrapper = mount(AdminKnowledgeManager)
  await flushPromises()
  expect(wrapper.get('.knowledge-summary').text()).toContain('8')
  await wrapper.findAll('.knowledge-entry')[0]!.trigger('click')
  await flushPromises()
  expect(wrapper.get('aside').text()).toContain('尚未完成医学审核')
  expect(wrapper.get('aside').text()).toContain('少于')
  expect(wrapper.get('aside a').attributes('rel')).toBe('noopener noreferrer')
  expect(wrapper.find('img').exists()).toBe(false)
  wrapper.unmount()
})
it('筛选和重置从第一页发起，保留用户可见的错误与重试', async () => {
  vi.mocked(knowledgeReviewApi.list).mockRejectedValueOnce(new Error('资料校验失败'))
  const wrapper = mount(AdminKnowledgeManager)
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('资料校验失败')
  expect(wrapper.get('.knowledge-summary').text()).toContain('—')
  await wrapper.findAll('button').find(b => b.text() === '重试')!.trigger('click')
  await flushPromises()
  await wrapper.get('input').setValue(' 钠 ')
  await wrapper.get('select').setValue('pending_review')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(knowledgeReviewApi.list).toHaveBeenLastCalledWith({ page: 0, size: 12, q: '钠', status: 'pending_review' })
  await wrapper.findAll('button').find(b => b.text() === '重置')!.trigger('click')
  await flushPromises()
  expect(knowledgeReviewApi.list).toHaveBeenLastCalledWith({ page: 0, size: 12, q: '', status: '' })
  wrapper.unmount()
})
it('切换详情后忽略迟到响应，防止显示错误来源', async () => {
  let resolveFirst!: (value: ReturnType<typeof entry>) => void
  vi.mocked(knowledgeReviewApi.detail).mockImplementationOnce(() => new Promise(resolve => { resolveFirst = resolve }))
  const wrapper = mount(AdminKnowledgeManager)
  await flushPromises()
  await wrapper.findAll('.knowledge-entry')[0]!.trigger('click')
  await wrapper.findAll('.knowledge-entry')[1]!.trigger('click')
  await flushPromises()
  resolveFirst(entry('salt'))
  await flushPromises()
  expect(wrapper.get('aside h4').text()).toBe('天然膳食纤维')
  wrapper.unmount()
})
it('不允许脚本或带凭据的来源链接，并保留数字比较条件', () => {
  expect(safeSourceUrl('javascript:alert(1)')).toBeUndefined()
  expect(safeSourceUrl('https://user:secret@example.org/')).toBeUndefined()
  expect(safeSourceUrl('https://www.who.int/source')).toBe('https://www.who.int/source')
  expect(numericBasisRows({ operator: '>=', value: 0, age_years_min_exclusive: 10 })).toEqual([
    { label: '比较条件', value: '至少' }, { label: '界限值', value: '0' }, { label: '年龄条件', value: '10岁以上（不含该年龄）' }
  ])
})
