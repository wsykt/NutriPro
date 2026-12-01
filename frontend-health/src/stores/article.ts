import { defineStore } from 'pinia'
import { setPublicCache, getPublicCache } from '@/utils/storage'

const CACHE_KEY_ARTICLES = 'article_list'

export interface ArticleFilters {
  category?: string
  audience?: string
}

export const useArticleStore = defineStore('article', {
  state: () => ({
    articles: [] as any[],
    selectedArticle: null as any | null,
    loading: false as boolean,
    error: '' as string,
    /**
     * 当前列表是否来自本地演示数据（后端不可用时的兜底）。
     * 2026-10-18 新增：只在前端演示场景为 true，页面据此显示"演示数据"提示，
     * 避免把 mock 当成真实内容误导用户。
     */
    usingMock: false as boolean,
    filters: {
      category: '',
      audience: ''
    } as ArticleFilters,
    currentTopic: '' as string
  }),
  actions: {
    async fetchArticles(params?: any) {
      this.loading = true
      this.error = ''
      const cacheKey = params?.category
        ? `${CACHE_KEY_ARTICLES}_${params.category}`
        : CACHE_KEY_ARTICLES
      const cached = getPublicCache<any[]>(cacheKey)
      if (cached) {
        this.articles = cached
        this.loading = false
        return
      }
      const { api } = await import('../api')
      try {
        const data: any = await api.article.list(params)
        this.articles = Array.isArray(data) ? data : []
        this.usingMock = false
        setPublicCache(cacheKey, this.articles, 30)
      } catch (e: any) {
        // 切账号时被丢弃的在途请求不是失败，不该弹出错误（T2 / C03）
        const { isSilentError, readFailureText } = await import('../utils/apiError')
        if (isSilentError(e)) {
          this.error = ''
          return
        }
        // 后端不可用（5xx/断网）→ 回退本地演示数据，并用 usingMock 让页面挂出横幅；
        // 4xx（404/403）不能用演示稿顶替：那是"不存在/无权限"的明确结论，
        // 必须如实展示失败与下一步，否则用户会把演示内容当成真实书库。
        const { canFallbackToDemo, filterMockArticles } = await import('../api/articleMock')
        if (canFallbackToDemo(e)) {
          const mock = filterMockArticles(params)
          if (mock.length > 0) {
            console.warn('获取文章列表失败，已回退本地演示数据', e)
            this.articles = mock
            this.usingMock = true
            this.error = ''
            this.loading = false
            return
          }
        }
        console.warn('获取文章列表失败', e)
        this.usingMock = false
        this.error = readFailureText(e, '科普文章')
        this.articles = []
      } finally {
        this.loading = false
      }
    },
    async fetchArticleById(id: number) {
      const { api } = await import('../api')
      try {
        const data: any = await api.article.detail(id)
        this.selectedArticle = data
        return data
      } catch (e) {
        console.warn('获取文章详情失败', e)
        this.selectedArticle = null
        return null
      }
    },
    async fetchByCategory(category: string) {
      const cacheKey = `${CACHE_KEY_ARTICLES}_${category}`
      const cached = getPublicCache<any[]>(cacheKey)
      if (cached) {
        this.articles = cached
        return
      }
      const { api } = await import('../api')
      try {
        const data: any = await api.article.list({ category })
        this.articles = Array.isArray(data) ? data : []
        setPublicCache(cacheKey, this.articles, 30)
      } catch (e) {
        console.warn('按分类获取文章失败', e)
        this.articles = []
      }
    },
    async fetchByTopic(topic: string) {
      this.currentTopic = topic
      const cacheKey = `${CACHE_KEY_ARTICLES}_topic_${topic}`
      const cached = getPublicCache<any[]>(cacheKey)
      if (cached) {
        this.articles = cached
        return
      }
      const { api } = await import('../api')
      try {
        // 优先用 topicGroup 接口获取同一话题的三版文章
        const data: any = await api.article.topicGroup(topic)
        this.articles = Array.isArray(data) ? data : []
        setPublicCache(cacheKey, this.articles, 30)
      } catch {
        // 回退：用 list 接口按关键词搜索
        try {
          const { api } = await import('../api')
          const data: any = await api.article.search(topic)
          this.articles = Array.isArray(data) ? data : []
          setPublicCache(cacheKey, this.articles, 30)
        } catch (e) {
          console.warn('按话题获取文章失败', e)
          this.articles = []
        }
      }
    },
    async fetchRelatedArticles(topicGroupId: string, excludeId?: number) {
      const { api } = await import('../api')
      try {
        const data: any = await api.article.related(topicGroupId, excludeId)
        return Array.isArray(data) ? data : []
      } catch (e) {
        console.warn('获取相关文章失败', e)
        return []
      }
    },
    async searchArticles(keyword: string) {
      const { api } = await import('../api')
      try {
        const data: any = await api.article.search(keyword)
        this.articles = Array.isArray(data) ? data : []
      } catch (e) {
        console.warn('搜索文章失败', e)
        this.articles = []
      }
    },
    setFilter(filter: Partial<ArticleFilters>) {
      this.filters = { ...this.filters, ...filter }
    },
    setTopic(topic: string) {
      this.currentTopic = topic
    },
    clearFilters() {
      this.filters = { category: '', audience: '' }
      this.currentTopic = ''
    }
  },
  getters: {
    filteredArticles: (state) => {
      let list = state.articles
      if (state.filters.category) {
        list = list.filter((a: any) => a.category === state.filters.category)
      }
      if (state.filters.audience) {
        list = list.filter((a: any) => a.audience === state.filters.audience)
      }
      return list
    },
    articleCount: (state) => state.articles.length,
    hasArticles: (state) => state.articles.length > 0
  }
})
