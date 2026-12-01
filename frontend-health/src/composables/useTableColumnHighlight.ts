/**
 * 表格列高亮
 *
 * 横跨 6~8 列时，读者的眼睛会"串行"：看到第 3 行的备注，回头找不到它属于哪一列。
 * 竖线解决"列边界"，行带解决"整行"，剩下的"当前在哪一列"只能靠悬停时的实时反馈——
 * 纯 CSS 做不到（一个格子的 hover 无法影响同列其它格子），所以这里用事件委托补上。
 *
 * 设计约束：
 * - **事件委托**：正文是 v-html 出来的，表格节点随时会被整体替换，逐个绑定必然失效；
 *   这里只在容器上挂 mouseover/mouseout，靠 closest 找当前格。
 * - **只对 ≥3 列生效**（`.cols`）：两列的键值表高亮起来反而像在闪。
 * - **触屏跳过**：`(hover: hover)` 不成立时直接返回，避免点一下就粘住一片底色。
 * - **整列比较**：每次移动只在"换列"时改 DOM，不在每个 mousemove 上重排。
 */
import { onBeforeUnmount, watch, type Ref } from 'vue'

const HL = 'col-hl'

export function useTableColumnHighlight(root: Ref<HTMLElement | null>) {
  let current: { table: HTMLTableElement; index: number } | null = null

  function hoverable(): boolean {
    // 测试环境没有 matchMedia；当作支持，行为可被断言
    if (typeof window.matchMedia !== 'function') return true
    return window.matchMedia('(hover: hover)').matches
  }

  function clear() {
    if (!current) return
    current.table.querySelectorAll('.' + HL).forEach(n => n.classList.remove(HL))
    current.table.closest('.table-wrap')?.classList.remove('is-hl')
    current = null
  }

  function onOver(e: Event) {
    if (!hoverable()) return
    const target = e.target as HTMLElement | null
    const cell = target?.closest?.('td, th') as HTMLTableCellElement | null
    if (!cell) return
    const wrap = cell.closest('.table-wrap')
    const table = cell.closest('table') as HTMLTableElement | null
    if (!wrap || !table || !wrap.classList.contains('cols')) return

    const index = cell.cellIndex
    if (index < 0) return
    if (current && current.table === table && current.index === index) return

    clear()
    Array.from(table.rows).forEach(row => {
      const c = row.children[index] as HTMLElement | undefined
      if (c) c.classList.add(HL)
    })
    wrap.classList.add('is-hl')
    current = { table, index }
  }

  function onOut(e: Event) {
    if (!current) return
    const to = (e as MouseEvent).relatedTarget as HTMLElement | null
    // 还在同一张表里移动 → 不清；移出表格 → 清
    if (to && current.table.contains(to)) return
    clear()
  }

  function attach(el: HTMLElement) {
    el.addEventListener('mouseover', onOver)
    el.addEventListener('mouseout', onOut)
  }

  function detach(el: HTMLElement) {
    el.removeEventListener('mouseover', onOver)
    el.removeEventListener('mouseout', onOut)
  }

  // 正文容器常常在 v-else 分支里（loading 结束后才出现），所以监听 ref 而不是只在 mounted 挂
  watch(root, (el, old) => {
    if (old) detach(old)
    if (el) attach(el)
    clear()
  }, { immediate: true })

  onBeforeUnmount(() => {
    if (root.value) detach(root.value)
    clear()
  })
}
