/**
 * 公开阅读页（展厅文章详情）逐段证据展示
 *
 * 锁定的行为：
 *  - 后端 evidenceJson 里的来源、等级、片段、指纹要真的显示出来；
 *  - 「可用于对外引用 / 仅内部参考」必须能区分；
 *  - 没有证据但含数字/结论的段落要显式标注，不能看起来和已绑定段落一样可靠；
 *  - 没有 evidenceJson 时明确说"没有可展示的绑定"，不从前端补造。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const routeState = vi.hoisted(() => ({ params: { id: '21' } as Record<string, string>, query: {} as Record<string, string> }))
const routerPush = vi.hoisted(() => vi.fn())

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: routerPush, back: vi.fn() })
}))

import DemoArticle from '@/views/demo/DemoArticle.vue'

const EVIDENCE = [{
  paragraph_id: 'p-abc-1',
  section: 'SUMMARY_DEEP',
  text: '每天总蛋白建议达到1.4–2.0 g/kg[1]。',
  views: ['medium'],
  source: {
    reference: '1',
    pmid: '28642676',
    doi: '',
    tier: 'B_peer_reviewed',
    tier_label: '同行评议/权威综述',
    fragment: '1.4-2.0 g protein/kg body weight/day',
    fragment_sha256: '9f2c4c1b0a7d4e5f60718293a4b5c6d7e8f90123'
  },
  verdict: 'machine_bound_pending_human_review',
  clinical_review_complete: false
}]

function article(overrides: Record<string, unknown> = {}) {
  return {
    id: 21,
    title: '蛋白质怎么吃【深度文】',
    topic: '测试主题',
    topicGroupId: 'tg-test',
    lengthType: 'medium',
    category: '运动营养/日常饮食',
    audience: '健康成人',
    summaryMedium: '蛋白质分配比总量更重要。',
    contentMedium: [
      '## 一、每天需要多少',
      '### 分配原则',
      '每天总蛋白建议达到1.4–2.0 g/kg[1]。',
      '',
      '研究表明，分餐摄入比集中一餐更容易利用。',
      '',
      '肾功能异常者必须先由医生评估。'
    ].join('\n'),
    wordCount: 1200,
    sourcesJson: JSON.stringify(['[1] 中国居民膳食指南（2022）']),
    evidenceJson: JSON.stringify(EVIDENCE),
    viewsCount: 8,
    createdAt: '2026-11-14',
    ...overrides
  }
}

function mockFetch(payload: any) {
  ;(globalThis as any).fetch = vi.fn(() => Promise.resolve({
    ok: true,
    json: () => Promise.resolve(payload)
  }))
}

describe('公开阅读页 · 逐段证据', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    routeState.params.id = '21'
  })

  it('渲染来源名称、链接、等级、原文片段与指纹', async () => {
    mockFetch([article()])
    const w = mount(DemoArticle)
    await flushPromises()

    expect(w.find('.evi-glance').text()).toContain('已绑定 1 处来源')
    expect(w.find('.evi-glance').text()).toContain('2 段标注「未绑定来源」')

    const evi = w.find('.evi')
    expect(evi.exists()).toBe(true)
    expect(evi.text()).toContain('中国居民膳食指南（2022）')
    expect(evi.text()).toContain('同行评议/权威综述 · 可用于对外引用')
    expect(evi.text()).toContain('原文片段')
    expect(evi.text()).toContain('1.4-2.0 g protein/kg body weight/day')
    expect(evi.text()).toContain('机器已绑定 · 待人工复核')
    expect(evi.text()).toContain('临床复核：未完成')
    expect(evi.text()).toContain('片段指纹')
    expect(evi.find('.evi-open').attributes('href')).toBe('https://pubmed.ncbi.nlm.nih.gov/28642676/')
    expect(evi.find('.evi-tier--public').exists()).toBe(true)

    // 没有证据的正文段落必须显式标注，且不是正文段落样式
    const unbound = w.findAll('.evi-unbound')
    expect(unbound).toHaveLength(2)
    expect(unbound[0].text()).toContain('该段未绑定来源')
    expect(unbound[0].text()).toContain('不能按已核实内容引用')
    w.unmount()
  })

  it('没有 PMID/DOI 时回落到文末来源，点击不跳 hash 路由', async () => {
    const noLink = JSON.parse(JSON.stringify(EVIDENCE))
    noLink[0].source.pmid = ''
    noLink[0].source.doi = ''
    mockFetch([article({ evidenceJson: JSON.stringify(noLink) })])
    const scroll = vi.fn()
    ;(Element.prototype as any).scrollIntoView = scroll

    const w = mount(DemoArticle, { attachTo: document.body })
    await flushPromises()

    const link = w.find('.evi-open')
    expect(link.attributes('href')).toBe('#ref-1')
    expect(link.attributes('data-ref')).toBe('1')

    await link.trigger('click')
    expect(routerPush).not.toHaveBeenCalled()
    expect(scroll).toHaveBeenCalled()
    expect(w.find('#ref-1').classes()).toContain('flash')
    w.unmount()
  })

  it('没有 evidenceJson 时明说没有绑定，不补造来源', async () => {
    mockFetch([article({ evidenceJson: null })])
    const w = mount(DemoArticle)
    await flushPromises()

    expect(w.find('.evi-glance').text()).toContain('本篇没有可展示的逐段来源绑定')
    expect(w.find('.evi').exists()).toBe(false)
    // 没有证据的论断仍然要被标注出来
    expect(w.findAll('.evi-unbound').length).toBeGreaterThan(0)
    expect(w.find('.evi-note').text()).toContain('机器核对')
    w.unmount()
  })

  it('坏 evidenceJson 不抛错，按没有证据处理', async () => {
    mockFetch([article({ evidenceJson: '{broken' })])
    const w = mount(DemoArticle)
    await flushPromises()

    expect(w.find('.evi-glance').text()).toContain('本篇没有可展示的逐段来源绑定')
    expect(w.find('.evi').exists()).toBe(false)
    w.unmount()
  })

  it('撤回后文章不在公开列表：显示下线态，不渲染任何证据', async () => {
    mockFetch([article({ id: 99 })])
    routeState.params.id = '21'
    const w = mount(DemoArticle)
    await flushPromises()

    expect(w.text()).toContain('该文章不存在或已下线')
    expect(w.find('.evi').exists()).toBe(false)
    expect(w.find('.evi-glance').exists()).toBe(false)
    w.unmount()
  })
})
