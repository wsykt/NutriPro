/**
 * 展厅三个详情页（文章 / 菜谱 / 食材）渲染测试（2026-10-20）
 *
 * 这些页面都靠公开接口 + 客户端计算拼出来，最容易坏的是"算错"而不是"报错"：
 *  - 文章：三档篇幅要能互切、摘要要跟篇幅走；
 *  - 菜谱：食材占比要按单位折算（曾经把 30 ml 酱油算成 3000 g，占比全被调味料占满）；
 *  - 食材：分类内排名要真按热量排序。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const routeState = vi.hoisted(() => ({ params: { id: '1' } as Record<string, string>, query: {} as Record<string, string> }))
const routerPush = vi.hoisted(() => vi.fn())

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: routerPush, back: vi.fn() })
}))

import DemoArticle from '@/views/demo/DemoArticle.vue'
import DemoRecipe from '@/views/demo/DemoRecipe.vue'
import DemoFood from '@/views/demo/DemoFood.vue'

const ARTICLES = [
  {
    id: 10, title: '补钙速览【速读卡】', topic: '老年补钙', topicGroupId: 'tg-cal',
    lengthType: 'short', category: '慢病管理/老年营养', audience: '老年人',
    summaryShort: '速读结论甲', summaryMedium: '中档摘要乙', summaryLong: '长档摘要丙',
    contentShort: '## 一、每天多少钙\n### 吸收要点\n正文甲[1]', wordCount: 300,
    sourcesJson: '["[1] 膳食指南2022"]', viewsCount: 12, createdAt: '2026-08-10'
  },
  {
    id: 11, title: '补钙深度【深度文】', topic: '老年补钙', topicGroupId: 'tg-cal',
    lengthType: 'medium', category: '慢病管理/老年营养', audience: '老年人',
    summaryShort: '速读结论甲', summaryMedium: '中档摘要乙', summaryLong: '长档摘要丙',
    contentMedium: '## 二、机制\n正文乙', wordCount: 1500,
    sourcesJson: '["[1] 膳食指南2022"]', viewsCount: 9, createdAt: '2026-08-10'
  },
  {
    id: 12, title: '补钙综述【综述文】', topic: '老年补钙', topicGroupId: 'tg-cal',
    lengthType: 'long', category: '慢病管理/老年营养', audience: '老年人',
    summaryShort: '速读结论甲', summaryMedium: '中档摘要乙', summaryLong: '长档摘要丙',
    contentLong: '## 三、争议\n正文丙', wordCount: 2300,
    sourcesJson: '["[1] 膳食指南2022"]', viewsCount: 3, createdAt: '2026-08-10'
  },
  {
    // 唯一在 BODY_FIGURES 里登记过正文配图的主题，用来验证"按篇幅插几张"
    id: 13, title: '增肌蛋白质【深度文】', topic: '健身增肌期的蛋白质摄入指南', topicGroupId: 'tg-pro',
    lengthType: 'medium', category: '运动营养/消化健康', audience: '健身人群',
    summaryMedium: '中档摘要',
    contentMedium: '## 一、为什么需要更多蛋白质\n正文甲，需要配合抗阻训练。\n\n## 二、深度拓展\n正文乙\n\n## 三、结论\n正文丙',
    wordCount: 1600, sourcesJson: '[]', viewsCount: 5, createdAt: '2026-09-01'
  }
]

const RECIPES = [{
  recipeId: 1, recipeName: '清蒸鲈鱼', calories: 180, protein: 28, fat: 6, carbs: 3, fiber: 0.5,
  description: '鲜嫩多汁', tags: '水产,清淡,孕妇', source: 'system',
  ingredients: [
    { ingredientName: '鲈鱼', amount: 1, unit: '条' },
    { ingredientName: '食用油', amount: 20, unit: 'ml' },
    { ingredientName: '姜片', amount: 10, unit: 'g' }
  ]
}, {
  recipeId: 2, recipeName: '蒜蓉西兰花', calories: 80, protein: 5, fat: 4, carbs: 8, fiber: 2,
  description: '清爽', tags: '蔬菜,减脂', source: 'system', ingredients: []
}]

const FOODS = [
  { foodId: 1, foodName: '牛奶', foodCategory: '奶类', calorie: 65, protein: 3.3, fat: 3.6, carb: 4.9, calcium: 116.6 },
  { foodId: 2, foodName: '酸奶', foodCategory: '奶类', calorie: 86, protein: 2.8, fat: 2.6, carb: 12.9 },
  { foodId: 3, foodName: '奶酪', foodCategory: '奶类', calorie: 328, protein: 25.7, fat: 23.5, carb: 3.5 }
]

function mockFetch(payload: any) {
  ;(globalThis as any).fetch = vi.fn(() => Promise.resolve({
    json: () => Promise.resolve(payload)
  }))
}

describe('展厅详情页', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('文章：按 id 取到对应篇幅，三档可互切，引用转上标', async () => {
    mockFetch(ARTICLES)
    routeState.params.id = '10'

    const w = mount(DemoArticle)
    await flushPromises()

    expect(w.find('h1').text()).toContain('补钙速览')       // 后缀【速读卡】被去掉
    expect(w.text()).toContain('速读结论甲')
    expect(w.findAll('.lenbtn')).toHaveLength(3)
    expect(w.find('.lenbtn.on').text()).toContain('速读卡')
    expect(w.html()).toContain('sup class="cite"')
    expect(w.findAll('.toc-h2').length).toBeGreaterThan(0)
    // 分节结构：h2 包成 .chap（章节序号单独成块），h3 包成 .sect（缩进 + 竖线）
    expect(w.html()).toContain('class="chap"')
    expect(w.html()).toContain('class="sect"')
    expect(w.find('.chap-num').text()).toBe('一')

    // 封面：按分类首段取图（慢病管理 → chronic.jpg），且必须标明是生成图
    const hero = w.find('.hero img')
    expect(hero.exists()).toBe(true)
    expect(hero.attributes('src')).toContain('chronic.jpg')
    expect(hero.attributes('alt')).toBeTruthy()
    expect(w.find('.hero .credit').text()).toContain('AI 生成')
  })

  it('文章：深度文插 2 张数据图，分别落在第二、三章末尾', async () => {
    mockFetch(ARTICLES)
    routeState.params.id = '13'

    const w = mount(DemoArticle)
    await flushPromises()

    expect(w.find('.byline').text()).toContain('2 图')

    const figs = w.findAll('.prose-figure')
    expect(figs).toHaveLength(2)
    // 两张都是数据图表：内联 <svg>，不是 <img> 静态资源
    expect(figs.every(f => f.find('svg').exists())).toBe(true)
    expect(figs.every(f => !f.find('img').exists())).toBe(true)
    expect(figs[0].find('.fig-no').text()).toBe('图 1')
    expect(figs[1].find('.fig-no').text()).toBe('图 2')
    // 来源来自 chart 块里的 source，而不是页面的"示意图 · AI 生成"
    expect(figs[0].find('.fig-src').text()).toContain('膳食指南')
    expect(figs[0].find('figcaption').text()).toContain('蛋白')

    // 位置：第一章在 .chap 1，第二章（深度拓展）在 .chap 2
    const chaps = w.findAll('.chap')
    expect(chaps).toHaveLength(3)
    expect(chaps[1].find('.prose-figure').exists()).toBe(true)
    expect(chaps[2].find('.prose-figure').exists()).toBe(true)
  })

  it('文章：术语标绿，悬停出释义卡，点击跳术语库', async () => {
    mockFetch(ARTICLES)
    routeState.params.id = '13'
    routerPush.mockClear()

    const w = mount(DemoArticle)
    await flushPromises()

    const term = w.find('.term-mark')
    expect(term.exists()).toBe(true)
    expect(term.text()).toBe('抗阻训练')

    await term.trigger('mouseover')
    const pop = w.find('.term-pop')
    expect(pop.exists()).toBe(true)
    expect(pop.find('.tp-h').text()).toContain('抗阻训练')
    expect(pop.find('.tp-d').text().length).toBeGreaterThan(10)

    await term.trigger('click')
    expect(routerPush).toHaveBeenCalledWith({ path: '/demo/glossary', query: { t: '抗阻训练' } })
  })

  it('菜谱：食材占比按单位折算，调味料不再占满', async () => {
    mockFetch({ data: RECIPES })
    routeState.params.id = '1'

    const w = mount(DemoRecipe)
    await flushPromises()

    expect(w.find('h1').text()).toBe('清蒸鲈鱼')
    const rows = w.findAll('.ing tbody tr')
    expect(rows).toHaveLength(3)
    // 1 条=400g / 20ml=20g / 10g → 总计 430g，鲈鱼 93%
    expect(rows[0].text()).toContain('93%')
    expect(rows[1].text()).toContain('5%')
    // 供能比：蛋白 112 / 脂肪 54 / 碳水 12
    expect(w.findAll('.mrow')[0].text()).toContain('63%')
  })

  it('食材：热量与分类内排名正确', async () => {
    mockFetch({ data: { food: FOODS[0], neighbors: FOODS.slice(1), basis: '每100克可食部', sourceLabel: '数据库',
      categoryStats: { totalCount: 3, validCalorieCount: 3, rank: 3, min: 65, max: 328, median: 86, average: 159.67 } } })
    routeState.params.id = '1'

    const w = mount(DemoFood)
    await flushPromises()

    expect(w.find('h1').text()).toBe('牛奶')
    expect(w.find('.hn').text()).toBe('65')
    // 奶酪 328 > 酸奶 86 > 牛奶 65 → 排第 3
    expect(w.text()).toContain('排名第 3')
    expect(w.findAll('.ncell')).toHaveLength(8)
    await w.get('input[type="number"]').setValue(250)
    expect(w.text()).toContain('162.5 kcal')
    expect(w.text()).toContain('蛋白质 8.3 g')
    w.unmount()
  })

  it('食材：缺失值不显示成零或参与排名', async () => {
    mockFetch({ data: { food: { foodId: 1, foodName: '未完整食材', foodCategory: '测试' },
      neighbors: [], basis: '每100克可食部', sourceLabel: '数据库',
      categoryStats: { totalCount: 1, validCalorieCount: 0 } } })
    routeState.params.id = '1'
    const w = mount(DemoFood)
    await flushPromises()
    expect(w.find('.hn').text()).toBe('—')
    expect(w.text()).not.toContain('排名第')
    expect(w.find('.ebar').exists()).toBe(false)
    w.unmount()
  })
})
