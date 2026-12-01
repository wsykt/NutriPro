/**
 * 文章 store：后端不可用时的演示数据兜底（2026-10-18）
 *
 * 背景：articleMock 里维护着整套演示文章，但 `fetchArticles` 在请求失败时
 * 直接把 `articles` 清空并报"无法连接后端服务"——也就是说**没起后端就完全看不到
 * 文章页**，演示数据等于白写。改造后：失败时回退 mock，并用 `usingMock` 标记，
 * 页面据此显示"仅用于界面预览"的提示。
 *
 * 三条不变量：
 * 1. 后端失败 → 有数据（30 篇）+ usingMock=true + 不显示错误；
 * 2. 后端正常 → 用后端数据 + usingMock=false（不得被 mock 覆盖）；
 * 3. 回退时筛选参数仍然生效（不能回退成"永远全部"）。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('@/api', () => ({
  api: {
    article: {
      list: vi.fn(),
      detail: vi.fn(),
      topicGroup: vi.fn(),
      search: vi.fn(),
      related: vi.fn()
    }
  }
}))

import { api } from '@/api'
import { useArticleStore } from '@/stores/article'

describe('文章 store · 演示数据兜底', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    vi.clearAllMocks()
  })

  it('后端失败 → 回退本地演示数据并标记 usingMock', async () => {
    ;(api.article.list as any).mockRejectedValue(new Error('offline'))

    const store = useArticleStore()
    await store.fetchArticles()

    expect(store.articles).toHaveLength(30)
    expect(store.usingMock).toBe(true)
    expect(store.error).toBe('')
    expect(store.loading).toBe(false)
  })

  it('后端正常 → 使用后端数据，不标记 mock', async () => {
    ;(api.article.list as any).mockResolvedValue([
      { id: 1, title: '后端文章', lengthType: 'short', category: '慢病管理', audience: '普通人群', summary: 's' }
    ])

    const store = useArticleStore()
    await store.fetchArticles()

    expect(store.articles).toHaveLength(1)
    expect(store.articles[0].title).toBe('后端文章')
    expect(store.usingMock).toBe(false)
  })

  it('回退时筛选参数仍然生效', async () => {
    ;(api.article.list as any).mockRejectedValue(new Error('offline'))

    const store = useArticleStore()
    await store.fetchArticles({ audience: '孕妇' })

    expect(store.articles).toHaveLength(3)
    expect(store.articles.every((a: any) => a.audience === '孕妇')).toBe(true)
  })

  it('成功后再失败不会残留 usingMock=false 的假象', async () => {
    const store = useArticleStore()
    ;(api.article.list as any).mockResolvedValue([{ id: 2, title: 'ok', lengthType: 'medium' }])
    await store.fetchArticles()
    expect(store.usingMock).toBe(false)

    localStorage.clear() // 清缓存，避免第二次请求直接命中缓存
    ;(api.article.list as any).mockRejectedValue(new Error('offline'))
    await store.fetchArticles()
    expect(store.usingMock).toBe(true)
  })

  it('404 → 不回退演示稿，显示可执行的中文说明', async () => {
    ;(api.article.list as any).mockRejectedValue({ response: { status: 404 } })

    const store = useArticleStore()
    await store.fetchArticles()

    expect(store.usingMock).toBe(false)
    expect(store.articles).toHaveLength(0)
    expect(store.error).toContain('不存在或已下线')
    expect(store.error).not.toMatch(/Request failed|status code/i)
  })

  it('500（后端不可用）→ 回退演示但标记 usingMock，页面才能挂横幅', async () => {
    ;(api.article.list as any).mockRejectedValue({ response: { status: 500 } })

    const store = useArticleStore()
    await store.fetchArticles()

    expect(store.usingMock).toBe(true)
    expect(store.articles.length).toBeGreaterThan(0)
  })

  it('切账号丢弃的请求 → 静默，不显示错误也不塞演示数据', async () => {
    ;(api.article.list as any).mockRejectedValue({ __stale: true })

    const store = useArticleStore()
    await store.fetchArticles()

    expect(store.usingMock).toBe(false)
    expect(store.error).toBe('')
  })
})
