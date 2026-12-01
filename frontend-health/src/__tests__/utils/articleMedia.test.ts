/**
 * 正文配图的登记与插入（2026-10-20，2026-10-23 改为图表优先）
 *
 * 这块的规则很容易在改版时被悄悄破坏：
 * 速读卡不该插图、深度文的图要全是数据图、图要落在正确的章末尾。
 *
 * 2026-10-23 起登记表里混着两种东西：
 *   - kind: 'chart' —— 数据图表，注入 ```chart 块，由渲染器画 SVG
 *   - 照片        —— 注入 ![图注](地址)，靠 figureCredit 标来源
 * "数据图优先、照片留给综述文"这条取舍就是靠这两种混排实现的，
 * 所以断言要能区分它们，而不是数 `![` 的个数。
 */
import { describe, it, expect } from 'vitest'
import { inlineFiguresFor, injectFigures } from '@/utils/articleMedia'
import { renderMarkdown } from '@/utils/articleRendering'

const TOPIC = '健身增肌期的蛋白质摄入指南'

const MD = [
  '## 一、为什么需要更多蛋白质',
  '正文甲',
  '',
  '## 二、深度拓展',
  '正文乙',
  '',
  '## 三、结论',
  '正文丙'
].join('\n')

const chartsOf = (figures: ReturnType<typeof inlineFiguresFor>) =>
  figures.filter(f => f.kind === 'chart')
const photosOf = (figures: ReturnType<typeof inlineFiguresFor>) =>
  figures.filter(f => f.kind !== 'chart')

describe('inlineFiguresFor', () => {
  it('速读卡不插正文图（七百字插图像把正文截断）', () => {
    expect(inlineFiguresFor(TOPIC, 'short')).toHaveLength(0)
  })

  it('深度文 2 张、综述文 4 张；照片只出现在综述文', () => {
    const medium = inlineFiguresFor(TOPIC, 'medium')
    const long = inlineFiguresFor(TOPIC, 'long')
    expect(medium).toHaveLength(2)
    expect(long).toHaveLength(4)
    // 深度文两张都是数据图，先把"能说明数量"的图给到，照片留给综述文
    expect(chartsOf(medium)).toHaveLength(2)
    expect(photosOf(medium)).toHaveLength(0)
    expect(photosOf(long)).toHaveLength(1)
    expect(chartsOf(long)).toHaveLength(3)
  })

  it('数据图是 chart 块而不是静态 SVG 资产', () => {
    for (const f of chartsOf(inlineFiguresFor(TOPIC, 'long'))) {
      if (f.kind !== 'chart') continue
      expect(f.chart).toMatch(/^type: (bar|donut|range)/)
      // 前端画不出来的类型等于没有图
      expect(['bar', 'donut', 'range']).toContain(f.chart.split('\n')[0].replace('type: ', ''))
      expect(f.chart).toContain('source:')
      // 口径必填：展厅在演示格式范本，登记表自己不能缺 basis
      expect(f.chart).toMatch(/basis: (每100克可食部|每日|每份)/)
    }
  })

  it('没登记的主题返回空，不会凭空造图', () => {
    expect(inlineFiguresFor('不存在的主题', 'long')).toEqual([])
    expect(inlineFiguresFor(undefined, 'long')).toEqual([])
  })
})

describe('injectFigures', () => {
  it('图表插在指定章节的末尾，而不是章标题下面', () => {
    const out = injectFigures(MD, inlineFiguresFor(TOPIC, 'medium'))
    const lines = out.split('\n')
    const figAt = lines.findIndex(l => l.startsWith('```chart'))
    expect(figAt).toBeGreaterThan(0)

    // 图之前应当是第二章的正文，而不是标题
    const before = lines.slice(0, figAt).filter(l => l.trim())
    expect(before[before.length - 1]).toBe('正文乙')

    // 图之后紧接第三章（chart 块是多行的，要跳过收尾的围栏）
    const fenceEnd = lines.indexOf('```', figAt + 1)
    expect(fenceEnd).toBeGreaterThan(figAt)
    const after = lines.slice(fenceEnd + 1).filter(l => l.trim())
    expect(after[0]).toContain('## 三、结论')
  })

  it('注入的 chart 块能被渲染成图表（不是裸露的反引号）', () => {
    const out = injectFigures(MD, inlineFiguresFor(TOPIC, 'medium'))
    const html = renderMarkdown(out, { figureCredit: '数据图 · 依据指南绘制' })
    expect(html).toContain('figure class="prose-figure chart-fig"')
    expect(html).toContain('<svg')
    expect(html).not.toContain('code-block')
    // 图号按出现顺序
    expect(html.match(/图 \d/g)).toEqual(['图 1', '图 2'])
  })

  it('综述文的图按章节落位，超出章节数的那张自动跳过', () => {
    const out = injectFigures(MD, inlineFiguresFor(TOPIC, 'long'))
    const charts = out.split('\n').filter(l => l.startsWith('```chart'))
    const photos = out.split('\n').filter(l => l.startsWith('!['))
    // 三章正文 + 四张图登记（2/3/5/1），afterH2=5 超出 → 只插 3 张
    expect(charts).toHaveLength(2)
    expect(photos).toHaveLength(1)
    const idx3 = out.indexOf('## 三、结论')
    expect(out.indexOf('```chart')).toBeLessThan(idx3)
    expect(out.indexOf('![')).toBeLessThan(idx3)   // 第 1 章之后的照片
  })

  it('章节数不够时跳过，不报错也不产生坏 Markdown', () => {
    const shortMd = '## 只有一章\n正文'
    const out = injectFigures(shortMd, [{ afterH2: 2, src: '/x.jpg', alt: 'A' }])
    expect(out).toBe(shortMd)
  })

  it('裸的「二、标题」也算一章（模型常与 ## 混用）', () => {
    const md = [
      '## 一、第一节',
      '正文甲',
      '',
      '二、第二节',
      '正文乙',
      '',
      '三、第三节',
      '正文丙'
    ].join('\n')
    const out = injectFigures(md, [
      { afterH2: 2, src: '/x.jpg', alt: '图A' }
    ])
    const fig = out.indexOf('![图A]')
    // 图应落在「二、」与「三、」之间，而不是文末
    expect(fig).toBeGreaterThan(out.indexOf('二、第二节'))
    expect(fig).toBeLessThan(out.indexOf('三、第三节'))
  })

  it('照片仍按 Markdown 图片插入，来源走 title 位', () => {
    const out = injectFigures(MD, [
      { afterH2: 1, src: '/x.jpg', alt: '图A', credit: '示意图 · AI 生成' }
    ])
    expect(out).toContain('![图A](/x.jpg "示意图 · AI 生成")')
  })

  it('没有图时原样返回（避免多出空行）', () => {
    expect(injectFigures(MD, [])).toBe(MD)
  })
})

describe('插图来源', () => {
  it('传 figureCredit 时图注行尾带来源', () => {
    const html = renderMarkdown('![说明](/a.jpg)', { figureCredit: '示意图 · AI 生成' })
    expect(html).toContain('fig-src')
    expect(html).toContain('AI 生成')
  })

  it('不传就不显示来源（站内真实照片不该被标成 AI 生成）', () => {
    const html = renderMarkdown('![说明](/a.jpg)')
    expect(html).not.toContain('fig-src')
  })

  it('图表的来源优先用块里写的 source，不沿用页面的 AI 生成标注', () => {
    const html = renderMarkdown(
      ['```chart', 'type: bar', 'title: 对比', 'unit: g', 'source: 中国食物成分表', '甲 | 1', '乙 | 2', '```'].join('\n'),
      { figureCredit: '示意图 · AI 生成' }
    )
    expect(html).toContain('中国食物成分表')
    expect(html).not.toContain('AI 生成')
  })
})
