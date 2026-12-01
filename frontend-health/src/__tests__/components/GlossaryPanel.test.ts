/**
 * 术语库面板（2026-10-23）
 *
 * 展厅和站内共用这一份，所以测试直接打在面板上，页面只负责外壳。
 * 重点：分类筛选、搜索、定位高亮、相关术语互跳。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import GlossaryPanel from '@/components/GlossaryPanel.vue'
import { buildGlossaryItems } from '@/utils/glossary'

const ITEMS = buildGlossaryItems()

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
})

const mountPanel = (props: Record<string, unknown> = {}) =>
  mount(GlossaryPanel, { props: { items: ITEMS, ...props }, attachTo: document.body })

describe('GlossaryPanel', () => {
  it('默认列出全部词条', () => {
    const w = mountPanel()
    expect(w.findAll('.gp-card')).toHaveLength(ITEMS.length)
  })

  it('分类筛选只留该组词条', async () => {
    const w = mountPanel()
    const chips = w.findAll('.gp-chip')
    const nutrientChip = chips.find(c => c.text().includes('营养素'))!
    expect(nutrientChip).toBeTruthy()

    await nutrientChip.trigger('click')
    const shown = w.findAll('.gp-card').map(c => c.attributes('id'))
    expect(shown.length).toBeGreaterThan(0)
    expect(shown.length).toBeLessThan(ITEMS.length)
    // 钙属于营养素组，胰岛素属于指标组
    expect(shown).toContain('term-钙')
    expect(shown).not.toContain('term-胰岛素')
  })

  it('搜索命中释义正文，不只是词名', async () => {
    const w = mountPanel()
    await w.find('.gp-search').setValue('胰腺')
    const ids = w.findAll('.gp-card').map(c => c.attributes('id'))
    expect(ids).toContain('term-胰岛素')
    expect(ids.length).toBeLessThan(ITEMS.length)
  })

  it('?t= 定位：滚动到词条并高亮', async () => {
    const w = mountPanel({ query: '优质蛋白' })
    await nextTick()
    const on = w.findAll('.gp-card.on')
    expect(on).toHaveLength(1)
    expect(on[0].attributes('id')).toBe('term-优质蛋白')
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled()
  })

  it('点相关术语会切到那一条', async () => {
    const w = mountPanel({ query: '优质蛋白' })
    const card = w.find('#term-优质蛋白')
    const rel = card.findAll('.gp-tag').find(t => t.text() === '蛋白质互补')!
    await rel.trigger('click')

    const on = w.findAll('.gp-card.on')
    expect(on).toHaveLength(1)
    expect(on[0].attributes('id')).toBe('term-蛋白质互补')
  })

  it('搜不到时给出清空入口', async () => {
    const w = mountPanel()
    await w.find('.gp-search').setValue('绝不可能存在的词')
    expect(w.findAll('.gp-card')).toHaveLength(0)
    expect(w.find('.gp-empty').exists()).toBe(true)

    await w.find('.gp-reset').trigger('click')
    expect(w.findAll('.gp-card')).toHaveLength(ITEMS.length)
  })
})
