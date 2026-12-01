/**
 * 排版样张页（2026-10-20）
 *
 * 这一页存在的唯一目的，是让"表格 / 插图"这类平时没有数据触发的样式有地方被看见、
 * 也有地方被断言。断言只钉看得见的差异：表数量、宽表标记、空值不错列、图注。
 */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import DemoSpecimen from '@/views/demo/DemoSpecimen.vue'

describe('排版样张', () => {
  it('渲染四张表，其中两张达到宽表阈值（≥5 列）', () => {
    const w = mount(DemoSpecimen)
    expect(w.findAll('.table-wrap')).toHaveLength(4)
    // 六列的"营养素"表和五列的"配图节奏"表
    expect(w.findAll('.table-wrap.wide')).toHaveLength(2)
    // ≥3 列才加竖线：四张表都是 3 列以上
    expect(w.findAll('.table-wrap.cols')).toHaveLength(4)
    // 六列那张同时是长表（12 行）→ 容器内滚动 + 表头吸顶
    expect(w.findAll('.table-wrap.tall')).toHaveLength(1)
  })

  it('空单元格保留在原位，后面的列不会被挤到前面', () => {
    const w = mount(DemoSpecimen)
    const rows = w.findAll('.table-wrap')[0].findAll('tbody tr')
    const tds = rows[4].findAll('td')
    expect(tds).toHaveLength(3)
    expect(tds[1].text()).toBe('')
    expect(tds[2].text()).toContain('左移')
  })

  it('插图带图注，地址指向本地静态资源', () => {
    const w = mount(DemoSpecimen)
    const img = w.find('.prose-figure img')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('/demo/articles/elderly.jpg')
    expect(w.find('.prose-figure figcaption').text()).toContain('钙的来源')
  })
})
