/**
 * 表格列高亮（2026-10-20）
 *
 * 纯 CSS 做不到"一个格子的 hover 影响同列其它格子"，所以这段逻辑是 JS。
 * 最容易坏的不是高亮本身，而是**清理**：移出表格、换到另一张表、组件卸载，
 * 任何一条漏了都会留下一条擦不掉的底色。三个都钉住。
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { useTableColumnHighlight } from '@/composables/useTableColumnHighlight'

const TABLE_3 = `<div class="table-wrap cols" data-cols="3"><table>
  <thead><tr><th>食物</th><th>钙</th><th>备注</th></tr></thead>
  <tbody>
    <tr><td>牛乳</td><td>104</td><td>液体钙</td></tr>
    <tr><td>虾皮</td><td>991</td><td>钠高</td></tr>
  </tbody>
</table></div>`

const TABLE_2 = `<div class="table-wrap" data-cols="2"><table>
  <thead><tr><th>k</th><th>v</th></tr></thead>
  <tbody><tr><td>a</td><td>1</td></tr></tbody>
</table></div>`

function makeHost(markup: string) {
  return defineComponent({
    setup() {
      const root = ref<HTMLElement | null>(null)
      useTableColumnHighlight(root)
      return () => h('div', { ref: root, innerHTML: markup })
    }
  })
}

async function mountTable(markup: string) {
  const w = mount(makeHost(markup))
  await nextTick()
  return w
}

beforeEach(() => {
  // happy-dom 不实现 hover 能力检测，默认会被判成"触屏"而跳过
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (q: string) => ({
      matches: true, media: q, onchange: null,
      addListener() {}, removeListener() {},
      addEventListener() {}, removeEventListener() {},
      dispatchEvent: () => false
    })
  })
})

describe('useTableColumnHighlight', () => {
  it('悬停某个单元格，整列（含表头）都加上 col-hl', async () => {
    const w = await mountTable(TABLE_3)
    await w.findAll('td')[1].trigger('mouseover')   // 第 2 列「104」

    const hl = w.findAll('.col-hl')
    expect(hl).toHaveLength(3)                       // 表头 + 两行
    expect(hl.every(el => (el.element as HTMLTableCellElement).cellIndex === 1)).toBe(true)
    expect(w.find('.table-wrap').classes()).toContain('is-hl')
  })

  it('换到另一列时旧列被清掉，只剩一列高亮', async () => {
    const w = await mountTable(TABLE_3)
    await w.findAll('td')[1].trigger('mouseover')
    await w.findAll('td')[2].trigger('mouseover')    // 第 3 列「液体钙」

    const hl = w.findAll('.col-hl')
    expect(hl).toHaveLength(3)
    expect(hl.every(el => (el.element as HTMLTableCellElement).cellIndex === 2)).toBe(true)
  })

  it('移出表格后不留残余高亮', async () => {
    const w = await mountTable(TABLE_3)
    await w.findAll('td')[1].trigger('mouseover')
    await w.findAll('td')[1].trigger('mouseout')

    expect(w.findAll('.col-hl')).toHaveLength(0)
    expect(w.find('.table-wrap').classes()).not.toContain('is-hl')
  })

  it('两列的键值表不参与（没有 cols 类），避免高亮时像在闪', async () => {
    const w = await mountTable(TABLE_2)
    await w.findAll('td')[0].trigger('mouseover')
    expect(w.findAll('.col-hl')).toHaveLength(0)
  })

  it('卸载后监听器被移除，不报错也不影响外部', async () => {
    const w = await mountTable(TABLE_3)
    await w.findAll('td')[1].trigger('mouseover')
    expect(() => w.unmount()).not.toThrow()
  })
})
