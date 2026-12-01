/**
 * 文章页 · 大数据量渲染测试（2026-10-18 演示数据扩充后）
 *
 * 背景：文章从 3 个主题扩到 24 个主题后暴露两个"数据一多就坏"的问题：
 * 1. 星轨按**主题**出节点、却显示**分类**标签 → 24 个节点、标签只有 6 种重复，
 *    节点互相压字，完全点不动；
 * 2. 轨道容器 `overflow: hidden`，节点变多后直接被裁掉。
 *
 * 修法：星轨按分类聚合（6 个节点），轨道可横向滚动，节点标签限宽省略。
 * 本测试用"24 主题 / 6 分类 / 6 人群"的仿真数据挂载真实组件，钉住渲染结果。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() })
}))

vi.mock('@/api', () => ({
  api: {
    article: { list: vi.fn(), detail: vi.fn() },
    profile: { getInfo: vi.fn() }
  }
}))

import { api } from '@/api'
import Articles from '@/views/dashboard/Articles.vue'
import { useUserStore } from '@/stores/user'

const CATEGORIES = ['慢病管理', '运动营养', '消化健康', '母婴营养', '老年营养', '青少年营养']
const AUDIENCES = ['普通人群', '健身人群', '青少年', '老年人', '孕妇', '糖尿病患者']

/** 造 24 个主题（6 分类 × 4 主题），每个主题 3 篇幅，人群按主题轮转 */
function buildArticles() {
  const list: any[] = []
  let id = 1
  for (let i = 0; i < 24; i++) {
    const category = CATEGORIES[i % CATEGORIES.length]
    const audience = AUDIENCES[i % AUDIENCES.length]
    const topic = `演示主题${i + 1}`
    for (const len of ['short', 'medium', 'long'] as const) {
      list.push({
        id: id++,
        title: `${topic}标题`,
        topic,
        topicGroupId: `tg-${i}`,
        lengthType: len,
        category,
        audience,
        summary: `${topic}的摘要`,
        content: '正文',
        createdAt: '2026-08-01'
      })
    }
  }
  return list
}

describe('文章页 · 大数据量渲染', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  it('24 主题渲染成 24 张书卡，星轨按 6 个分类聚合成 7 个节点', async () => {
    ;(api.article.list as any).mockResolvedValue(buildArticles())

    const pinia = createPinia()
    setActivePinia(pinia)
    const userStore = useUserStore()
    userStore.user = { crowdType: '普通人', token: 't', role: 'user' } as any

    const wrapper = mount(Articles, { global: { plugins: [pinia] } })
    await flushPromises()

    // 书卡：24 个主题（不是 72 篇文章）
    expect(wrapper.findAll('.ar-cards .bk')).toHaveLength(24)

    // 星轨：全部 + 6 个分类 = 7 个节点（修复前是 25 个）
    const stars = wrapper.findAll('.star-node')
    expect(stars).toHaveLength(7)
    expect(stars[0].text()).toContain('全部')
    // 分类标签唯一，不重复
    const labels = stars.map(s => s.find('.lb').text())
    expect(new Set(labels).size).toBe(labels.length)
  })

  it('人群筛选条：全部 + 我的 + 6 种人群', async () => {
    ;(api.article.list as any).mockResolvedValue(buildArticles())

    const pinia = createPinia()
    setActivePinia(pinia)
    const userStore = useUserStore()
    userStore.user = { crowdType: '普通人', token: 't', role: 'user' } as any

    const wrapper = mount(Articles, { global: { plugins: [pinia] } })
    await flushPromises()

    const chips = wrapper.findAll('.ar-chips .chip')
    expect(chips).toHaveLength(8)
    expect(chips[0].text()).toContain('全部星域')
    expect(chips.some(c => c.text().includes('我的人群'))).toBe(true)
  })

  it('点击星轨分类后只剩该分类的主题卡', async () => {
    ;(api.article.list as any).mockResolvedValue(buildArticles())

    const pinia = createPinia()
    setActivePinia(pinia)
    const userStore = useUserStore()
    userStore.user = { crowdType: '普通人', token: 't', role: 'user' } as any

    const wrapper = mount(Articles, { global: { plugins: [pinia] } })
    await flushPromises()

    // 点第二个节点（第一个分类「慢病管理」）
    await wrapper.findAll('.star-node')[1].trigger('click')

    const cards = wrapper.findAll('.ar-cards .bk')
    expect(cards).toHaveLength(4)
    for (const c of cards) {
      expect(c.text()).toContain('慢病管理')
    }
  })

  // ===== 三维联动检索：分类 × 人群 × 关键词/篇幅 =====

  async function mountPage() {
    ;(api.article.list as any).mockResolvedValue(buildArticles())
    const pinia = createPinia()
    setActivePinia(pinia)
    const userStore = useUserStore()
    userStore.user = { crowdType: '普通人', token: 't', role: 'user' } as any
    const wrapper = mount(Articles, { global: { plugins: [pinia] } })
    await flushPromises()
    return wrapper
  }

  it('输入关键词 → 切成文章粒度命中结果（不再显示主题书卡）', async () => {
    const wrapper = await mountPage()

    await wrapper.find('.ar-search input').setValue('演示主题3')
    await flushPromises()

    const hits = wrapper.findAll('.ar-hits .hit')
    expect(hits).toHaveLength(3) // 同一个主题的三档篇幅
    for (const h of hits) {
      expect(h.text()).toContain('演示主题3')
    }
    // 主题书卡应隐藏
    expect(wrapper.findAll('.ar-cards:not(.ar-hits)')).toHaveLength(0)
    expect(wrapper.find('.ar-count').text()).toContain('3 篇')
  })

  it('选择篇幅 → 每种主题只命中对应篇幅', async () => {
    const wrapper = await mountPage()

    // 第二个 lens chip = 速读卡
    await wrapper.findAll('.ar-lens .lchip')[1].trigger('click')
    await flushPromises()

    const hits = wrapper.findAll('.ar-hits .hit')
    expect(hits).toHaveLength(24)
    for (const h of hits) {
      expect(h.text()).toContain('速读卡')
    }
  })

  it('三维同时生效：分类 + 人群 + 关键词取交集', async () => {
    const wrapper = await mountPage()

    // 分类：慢病管理
    await wrapper.findAll('.star-node')[1].trigger('click')
    // 人群：普通人群（chips[2]：全部 / 我的人群 / 普通人群）
    await wrapper.findAll('.ar-chips .chip')[2].trigger('click')
    // 关键词
    await wrapper.find('.ar-search input').setValue('演示主题')
    await flushPromises()

    const hits = wrapper.findAll('.ar-hits .hit')
    expect(hits.length).toBeGreaterThan(0)
    for (const h of hits) {
      expect(h.text()).toContain('慢病管理')
      expect(h.text()).toContain('普通人群')
    }
  })

  it('检索无结果时给出提示与"清空筛选"', async () => {
    const wrapper = await mountPage()

    await wrapper.find('.ar-search input').setValue('完全不存在的关键词zzz')
    await flushPromises()

    expect(wrapper.findAll('.ar-hits .hit')).toHaveLength(0)
    expect(wrapper.text()).toContain('没有匹配')
    expect(wrapper.text()).toContain('清空筛选')
  })

  it('重置按钮把三个维度一起还原', async () => {
    const wrapper = await mountPage()

    await wrapper.findAll('.star-node')[1].trigger('click')
    await wrapper.findAll('.ar-lens .lchip')[1].trigger('click')
    await wrapper.find('.ar-search input').setValue('演示')
    await flushPromises()

    await wrapper.find('.ar-reset').trigger('click')
    await flushPromises()

    expect((wrapper.find('.ar-search input').element as HTMLInputElement).value).toBe('')
    // 回到浏览态：24 张主题书卡、没有命中卡
    expect(wrapper.findAll('.ar-cards:not(.ar-hits) .bk')).toHaveLength(24)
    expect(wrapper.findAll('.ar-hits .hit')).toHaveLength(0)
  })
})
