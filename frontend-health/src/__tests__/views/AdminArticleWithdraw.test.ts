import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AdminArticleManager from '@/views/admin/AdminArticleManager.vue'
import { api } from '@/api'

/**
 * 管理端撤回（下线）入口。
 *
 * 盯三件事：
 *   1. 撤回入口只出现在"当前公开"的文章上（非公开文章没有公开面可撤）；
 *   2. 原因必填，且请求带上当前版本做 CAS；
 *   3. 操作成功后列表立即刷新，状态徽标变成"已下线"，撤回入口消失。
 */

let articleRows: any[] = []

const list = vi.fn(async (..._args: any[]) => articleRows)
const withdrawPublication = vi.fn(async (id: number, _payload?: any) => {
  articleRows = articleRows.map(a => a.id === id ? { ...a, status: 'withdrawn', contentRevision: 4 } : a)
  return { id, status: 'withdrawn', contentRevision: 4 }
})
const candidates = vi.fn(async (..._args: any[]): Promise<any[]> => [])
const publications = vi.fn(async (..._args: any[]): Promise<any[]> => [])

vi.mock('@/api/demoFood', () => ({ fetchFoodCatalog: vi.fn(async () => ({ total: 0, items: [] })) }))
// 注意：vi.mock 会被提升到文件顶部，工厂里只能惰性引用外部 mock（调用时才解析），
// 否则会在 const 初始化前触发 TDZ。
vi.mock('@/api', () => ({
  api: {
    article: {
      list: (...args: any[]) => list(...args),
      withdrawPublication: (...args: any[]) => (withdrawPublication as any)(...args),
      candidates: (...args: any[]) => candidates(...args),
      candidateReviewLedger: vi.fn(async () => []),
      publications: (...args: any[]) => publications(...args),
      candidateChart: vi.fn(async () => ({ charts: [], chartCount: 0 }))
    }
  }
}))

function publishedArticle(overrides: Record<string, any> = {}) {
  return {
    id: 74, title: '已发布文章', status: 'published', contentRevision: 3,
    category: '营养知识', audience: '普通人群', ...overrides
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('alert', vi.fn())
  articleRows = [publishedArticle()]
  candidates.mockResolvedValue([])
  publications.mockResolvedValue([])
})

describe('撤回入口', () => {
  it('已发布文章可撤回：原因必填，提交后列表立即刷新', async () => {
    const wrapper = mount(AdminArticleManager)
    await flushPromises()

    const withdrawBtn = wrapper.findAll('button').find(b => b.text() === '撤回')!
    expect(withdrawBtn).toBeTruthy()
    await withdrawBtn.trigger('click')

    expect(wrapper.text()).toContain('撤回文牍')
    const confirm = wrapper.findAll('button').find(b => b.text() === '确认撤回')!
    expect((confirm.element as HTMLButtonElement).disabled).toBe(true)

    await wrapper.get('[aria-label="撤回原因"]').setValue('证据过期，需重新核对')
    expect((confirm.element as HTMLButtonElement).disabled).toBe(false)
    await confirm.trigger('click')
    await flushPromises()

    expect(withdrawPublication).toHaveBeenCalledWith(74, {
      expectedArticleRevision: 3,
      reason: '证据过期，需重新核对',
      idempotencyKey: expect.stringMatching(/^wd-74-/)
    })
    expect(list).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('已下线')
    expect(wrapper.findAll('button').some(b => b.text() === '撤回')).toBe(false)
    wrapper.unmount()
  })

  it('非公开文章没有撤回入口', async () => {
    articleRows = [publishedArticle({ status: 'pending_review' })]
    const wrapper = mount(AdminArticleManager)
    await flushPromises()

    expect(wrapper.findAll('button').some(b => b.text() === '撤回')).toBe(false)
    wrapper.unmount()
  })
})

describe('候选正常终态', () => {
  it.each([
    ['withdrawn', '已撤回下线'],
    ['superseded', '已被新版本取代']
  ])('publishStatus=%s 不再显示"状态异常"', async (publishStatus, label) => {
    candidates.mockResolvedValueOnce([{
      id: 1, status: 'reviewed', technicalStatus: 'passed', publishStatus,
      originalJson: '{}', candidateJson: '{}', reportJson: '{}'
    }])
    const wrapper = mount(AdminArticleManager)
    await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(label)
    expect(wrapper.text()).not.toContain('状态异常')
    wrapper.unmount()
  })
})

describe('发布历史', () => {
  it('WITHDRAW 事件显示为"撤回下线"，且已下线文章不再提供回滚入口', async () => {
    articleRows = [publishedArticle({ status: 'withdrawn' })]
    publications.mockResolvedValueOnce([
      { id: 1, eventType: 'PUBLISH', fromRevision: 1, toRevision: 2, publisherId: 'admin', publishedAt: 1 },
      { id: 2, eventType: 'WITHDRAW', fromRevision: 2, toRevision: 3, publisherId: 'admin', publishedAt: 2, rollbackReason: '证据过期' }
    ])
    const wrapper = mount(AdminArticleManager)
    await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '候选稿')!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('撤回下线')
    expect(wrapper.text()).toContain('原因：证据过期')
    expect(wrapper.findAll('button').some(b => b.text() === '回滚到此版本之前')).toBe(false)
    wrapper.unmount()
  })
})
