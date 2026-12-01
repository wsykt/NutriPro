/**
 * Mock 科普文章数据契约测试（2026-10-18 演示数据扩充）
 *
 * 为什么要测 mock 数据本身：
 * 文章页的「三档篇幅」「人群筛选」「关键词搜索」都直接消费这份数据。数据一旦
 * 缺一条篇幅、人群标签写错一个字（如「老年人」写成「老人」），对应筛选项就会
 * 静默变成空列表——页面看起来"正常"，但演示时点进去什么都没有。
 *
 * 因此在数据层钉住四条不变量：
 * 1. 结构完整：10 主题 × 3 篇幅 = 30 条，且每个主题三档齐全；
 * 2. 人群标签必须落在 CROWD_TO_AUDIENCE 的取值集合内（否则"我的人群"筛选为空）；
 * 3. 三档正文都要非空，且 长 > 中 > 短（否则"切换篇幅"看起来没变化）；
 * 4. 后端不可用时，列表/详情能真正回退到这份数据，且筛选参数生效。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('@/api', () => ({
  api: {
    article: {
      list: vi.fn(),
      detail: vi.fn()
    }
  }
}))

import { api } from '@/api'
import {
  MOCK_ARTICLES,
  fetchArticles,
  fetchArticleDetail,
  fetchArticleDetailWithSource,
  fetchRelatedArticlesWithSource,
  canFallbackToDemo,
  parseSources,
  LEN_LABEL
} from '@/api/articleMock'
import { CROWD_TO_AUDIENCE } from '@/constants'

const ALLOWED_AUDIENCES = new Set(Object.values(CROWD_TO_AUDIENCE).flat())

describe('Mock 文章数据', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // 默认模拟"后端不可用"，强制走 mock 回退
    ;(api.article.list as any).mockRejectedValue(new Error('offline'))
    ;(api.article.detail as any).mockRejectedValue(new Error('offline'))
  })

  it('共 10 个主题、每主题 3 档篇幅，合计 30 条', () => {
    expect(MOCK_ARTICLES).toHaveLength(30)

    const byTopic = new Map<string, Set<string>>()
    for (const a of MOCK_ARTICLES) {
      if (!byTopic.has(a.topicGroupId)) byTopic.set(a.topicGroupId, new Set())
      byTopic.get(a.topicGroupId)!.add(a.lengthType)
    }
    expect(byTopic.size).toBe(10)
    for (const [topic, lens] of byTopic) {
      expect(lens, `${topic} 的三档篇幅必须齐全`).toEqual(new Set(['short', 'medium', 'long']))
    }
  })

  it('id 唯一，且标题带篇幅后缀', () => {
    const ids = MOCK_ARTICLES.map(a => a.id)
    expect(new Set(ids).size).toBe(ids.length)

    for (const a of MOCK_ARTICLES) {
      expect(a.title).toContain(LEN_LABEL[a.lengthType])
    }
  })

  it('人群标签全部落在 CROWD_TO_AUDIENCE 的取值内（否则"我的人群"筛选为空）', () => {
    const used = new Set(MOCK_ARTICLES.map(a => a.audience))
    for (const aud of used) {
      expect(ALLOWED_AUDIENCES.has(aud), `未知人群标签：${aud}`).toBe(true)
    }
    // 六种人群都必须有内容，演示时切任何一种都能看到文章
    for (const expected of ALLOWED_AUDIENCES) {
      expect(used.has(expected), `人群「${expected}」没有任何文章`).toBe(true)
    }
  })

  it('发布日期是 ISO 日期、icon 不是日期（历史参数错位 bug 回归）', () => {
    // 修复前：每篇多传一段摘要，导致第 4 段落进 date、date 落进 icon，
    // 文章详情页「发布日期」渲染成一整段综述文字（formatDateOnly 原样返回）。
    for (const a of MOCK_ARTICLES) {
      expect(a.createdAt, `id=${a.id} createdAt=${a.createdAt}`).toMatch(/^\d{4}-\d{2}-\d{2}$/)
      expect(a.icon, `id=${a.id} icon=${a.icon}`).toMatch(/^[a-z-]+$/)
    }
  })

  it('三档正文非空且字数递增（长 > 中 > 短）', () => {
    for (const a of MOCK_ARTICLES) {
      expect((a.contentShort || '').length).toBeGreaterThan(50)
      expect((a.contentMedium || '').length).toBeGreaterThan((a.contentShort || '').length)
      expect((a.contentLong || '').length).toBeGreaterThan((a.contentMedium || '').length)
      expect(a.wordCount).toBeGreaterThan(0)
    }
  })

  it('摘要三档齐全且互不为空', () => {
    for (const a of MOCK_ARTICLES) {
      expect((a.summaryShort || '').length).toBeGreaterThan(10)
      expect((a.summaryMedium || '').length).toBeGreaterThan((a.summaryShort || '').length)
      expect(
        (a.summaryLong || '').length,
        `id=${a.id} S=${(a.summaryShort || '').length} M=${(a.summaryMedium || '').length} L=${(a.summaryLong || '').length}`
      ).toBeGreaterThan((a.summaryMedium || '').length)
    }
  })

  it('后端不可用时列表回退 mock，并支持篇幅筛选', async () => {
    const all = await fetchArticles()
    expect(all).toHaveLength(30)

    const short = await fetchArticles({ lengthType: 'short' })
    expect(short).toHaveLength(10)
    expect(short.every(a => a.lengthType === 'short')).toBe(true)
  })

  it('按人群筛选只返回该人群文章', async () => {
    const list = await fetchArticles({ audience: '孕妇' })
    expect(list.length).toBe(3)
    expect(list.every(a => a.audience === '孕妇')).toBe(true)
  })

  it('关键词搜索命中标题与摘要', async () => {
    const byTitle = await fetchArticles({ keyword: '睡眠' })
    expect(byTitle.length).toBeGreaterThan(0)
    expect(byTitle.every(a =>
      a.title.includes('睡眠') || (a.summary || '').includes('睡眠') || a.topic.includes('睡眠')
    )).toBe(true)

    const none = await fetchArticles({ keyword: '不存在的关键词xyz' })
    expect(none).toHaveLength(0)
  })

  it('后端不可用时详情按 id 回退 mock', async () => {
    const one = await fetchArticleDetail(13)
    expect(one?.id).toBe(13)
    expect(one?.topicGroupId).toBe('tg-diabetes')

    expect(await fetchArticleDetail(99999)).toBeNull()
  })

  it('详情回退必须带 source=mock，真实接口成功时 source=api', async () => {
    const fallback = await fetchArticleDetailWithSource(13)
    expect(fallback.source).toBe('mock')
    expect(fallback.article?.id).toBe(13)

    ;(api.article.detail as any).mockResolvedValue({
      id: 7, title: '真实文章', topic: '真实主题', topicGroupId: 'tg-real',
      lengthType: 'medium', content: '真实正文', sourcesJson: '[]'
    })
    const real = await fetchArticleDetailWithSource(7)
    expect(real.source).toBe('api')
    expect(real.article?.title).toBe('真实文章')
  })

  it('相关阅读回退同样能区分来源', async () => {
    const mockRelated = await fetchRelatedArticlesWithSource('tg-diabetes', 13)
    expect(mockRelated.source).toBe('mock')
    expect(mockRelated.articles.every(a => a.topicGroupId === 'tg-diabetes')).toBe(true)
  })

  it('sourcesJson 可解析为参考文献数组', () => {
    const refs = parseSources(MOCK_ARTICLES[0].sourcesJson)
    expect(refs.length).toBeGreaterThan(0)
    expect(refs[0]).toContain('[1]')
    // 脏数据不抛异常
    expect(parseSources(undefined)).toEqual([])
    expect(parseSources('not-json')).toEqual([])
  })
})

/**
 * T15：只有"连不上后端"才允许演示稿兜底。
 *
 * 404 是"文章不存在"、403 是"没有权限"、5xx 是"服务异常"—— 都是服务端给出的
 * 明确结论。如果把演示稿顶上去，用户会看到一篇真实存在感很强的文章，而它其实
 * 与当前请求无关；这是把"不存在"说成"存在"。
 */
describe('演示兜底边界（T15）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('无响应（连接被拒/断网）→ 允许回退演示', () => {
    expect(canFallbackToDemo(new Error('Network Error'))).toBe(true)
    expect(canFallbackToDemo({ code: 'ECONNABORTED', message: 'timeout' })).toBe(true)
  })

  it('404 / 403 → 不允许回退演示；5xx 属于后端不可用，允许但必须挂横幅', () => {
    expect(canFallbackToDemo({ response: { status: 404 } })).toBe(false)
    expect(canFallbackToDemo({ response: { status: 403 } })).toBe(false)
    expect(canFallbackToDemo({ response: { status: 500 } })).toBe(true)
  })

  it('切账号丢弃的请求（__stale）→ 不回退，也不算失败', () => {
    expect(canFallbackToDemo({ __stale: true })).toBe(false)
  })

  it('404 时 fetchArticles 抛错而不是返回演示列表', async () => {
    ;(api.article.list as any).mockRejectedValue({ response: { status: 404 } })
    await expect(fetchArticles()).rejects.toBeTruthy()
  })

  it('404 时详情不拿 mock 顶替', async () => {
    ;(api.article.detail as any).mockRejectedValue({ response: { status: 404 } })
    await expect(fetchArticleDetailWithSource(13)).rejects.toBeTruthy()
  })

  it('后端返回空 → 就是没有这篇，不用同 id 演示稿顶替', async () => {
    ;(api.article.detail as any).mockResolvedValue(null)
    const r = await fetchArticleDetailWithSource(13)
    expect(r.article).toBeNull()
    expect(r.source).toBe('api')
  })

  it('后端文章缺 lengthType → 保留真实正文，不换成同 id 演示稿', async () => {
    ;(api.article.detail as any).mockResolvedValue({
      id: 13, title: '真实旧版文章', topic: '真实主题', content: '真实正文'
    })
    const r = await fetchArticleDetailWithSource(13)
    expect(r.source).toBe('api')
    expect(r.article?.title).toBe('真实旧版文章')
    expect(r.article?.content).toBe('真实正文')
    expect(r.article?.lengthType).toBe('medium')
  })
})
