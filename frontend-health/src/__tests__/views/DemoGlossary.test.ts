/**
 * 展厅术语库页面（2026-10-23）
 *
 * 面板本身在 components/GlossaryPanel.test.ts 里测；这里只验页面这层：
 * 词条是否完整渲染、?t= 是否透传、定位是否高亮。
 *
 * 注：文章反查（"出现在…"）已按产品要求移除，页面不再请求文章接口——
 * 有断言钉住"不请求"，否则以后有人顺手加回来会悄悄多出一次接口调用。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const routeState = vi.hoisted(() => ({
  query: {} as Record<string, string>,
  path: '/demo/glossary'
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), back: vi.fn() })
}))

import DemoGlossary from '@/views/demo/DemoGlossary.vue'
import { GLOSSARY } from '@/utils/articleRendering'

const fetchSpy = vi.fn(() => Promise.resolve({ json: () => Promise.resolve({ data: [] }) }))

beforeEach(() => {
  routeState.query = {}
  fetchSpy.mockClear()
  Element.prototype.scrollIntoView = vi.fn()
  vi.stubGlobal('fetch', fetchSpy)
})

describe('展厅术语库页面', () => {
  it('渲染全部词条，并把 ?t= 透传给面板', async () => {
    routeState.query = { t: '优质蛋白' }
    const w = mount(DemoGlossary, { attachTo: document.body })
    await flushPromises()

    expect(w.findAll('.gp-card')).toHaveLength(Object.keys(GLOSSARY).length)
    expect(w.find('.gp-card.on').attributes('id')).toBe('term-优质蛋白')
  })

  it('不再有「出现在」区块，也不再请求文章接口', async () => {
    const w = mount(DemoGlossary, { attachTo: document.body })
    await flushPromises()

    expect(w.find('.gp-article').exists()).toBe(false)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('词条卡片同时给出释义与相关术语', async () => {
    const w = mount(DemoGlossary, { attachTo: document.body })
    await flushPromises()

    const card = w.find('#term-优质蛋白')
    expect(card.find('.gp-def').text().length).toBeGreaterThan(10)
    expect(card.findAll('.gp-tag').length).toBeGreaterThan(0)
  })
})
