import { describe, it, expect } from 'vitest'
import { renderMarkdown, LEN_BADGE, lenIcon } from '@/utils/articleRendering'

/**
 * Mark安全渲染防回归
 * =================
 *
 * 背景：05 审计曾把 ``utils/articleRendering.ts`` 记为"手写正则无消毒（XSS 隐患）"。
 * **复核结论：该条为误报** —— 本模块走的是"**先转义、后生成**"路线：
 * ``renderMarkdown`` 第一步就把 ``& < >`` 转成实体，之后再按 Markdown 语法生成
 * 标签。因此用户输入里的 ``<script>`` / ``<img onerror=...>`` 只可能变成纯文本，
 * 无法闭合出标签或属性。
 *
 * 与之对应的另一条链路 ``AiConsult.vue`` 走的是"先渲染、后清洗"路线
 * （marked 解析 → DOMParser 建树 → 剔除危险标签/``on*`` 属性/``javascript:`` 伪协议）。
 * 两条路线都能闭环，只是实现不同 —— 保留差异（文章页与聊天页排版需求不同），
 * 但必须用测试各自钉死，防止未来某次改动悄悄开洞。
 *
 * 典型威胁模型：AI 生成内容或回放的历史对话被提示词注入
 * ``<img src=x onerror=alert(1)>``，经 ``v-html`` 落地即存储型 XSS。
 */

const XSS_PAYLOADS = [
  '<script>alert(1)</script>',
  '<img src=x onerror=alert(1)>',
  '<a href="javascript:alert(1)">click</a>',
  '<iframe src="https://evil.test"></iframe>',
  '"><svg onload=alert(1)>',
  '<body onload=alert(1)>',
  '<div onclick="alert(1)">x</div>',
]

describe('renderMarkdown XSS 防护', () => {
  // 安全属性必须在**解析后的 DOM**上判定：直接对字符串正则匹配会把
  // "&lt;div onclick=...&gt;" 这种已转义的纯文本误判为漏洞。
  it.each(XSS_PAYLOADS)('解析后无危险节点: %s', (payload) => {
    const doc = new DOMParser().parseFromString(
      `<div>${renderMarkdown(payload)}</div>`, 'text/html')
    expect(doc.querySelectorAll('script, iframe, object, embed, svg').length).toBe(0)
    const withHandler = Array.from(doc.querySelectorAll('*')).filter((el) =>
      Array.from(el.attributes).some((a) => a.name.toLowerCase().startsWith('on')))
    expect(withHandler).toHaveLength(0)
    const jsUrl = Array.from(doc.querySelectorAll('[href], [src]')).filter((el) => {
      const v = (el.getAttribute('href') || el.getAttribute('src') || '').trim().toLowerCase()
      return v.startsWith('javascript:') || v.startsWith('vbscript:')
    })
    expect(jsUrl).toHaveLength(0)
  })

  it('危险标签以实体形式保留为纯文本（可看不可执行）', () => {
    const html = renderMarkdown('<script>alert(1)</script>')
    expect(html).toContain('&lt;script&gt;')
  })

  it('正常 Markdown 仍正常渲染（防护不能把功能也挡掉）', () => {
    const html = renderMarkdown('## 标题\n\n- 项目一\n- 项目二')
    expect(html).toContain('<h2')
    expect(html).toContain('<ul')      // 带 md-ul：Tailwind preflight 会清掉列表符号
    expect(html).toContain('项目一')
  })

  it('空输入返回空串', () => {
    expect(renderMarkdown('')).toBe('')
  })
})

describe('篇幅配置', () => {
  it('三档篇幅都有样式与图标', () => {
    for (const k of ['short', 'medium', 'long'] as const) {
      expect(LEN_BADGE[k]).toBeTruthy()
      expect(lenIcon(k)).toBeTruthy()
    }
  })
})

/**
 * 表格与插图渲染（2026-10-20）
 *
 * 这两块此前**没有任何数据在跑**：库里 72 篇正文既没有表格也没有图片，
 * 所以渲染器写错了也没人发现。改动时按"能被人看见的差异"钉：
 * 数值列对齐、空单元格不错列、宽表标记、窄屏用的 data-label、插图伪协议。
 */
function parse(md: string): Document {
  return new DOMParser().parseFromString(`<div>${renderMarkdown(md)}</div>`, 'text/html')
}

describe('表格渲染', () => {
  const MD = [
    '| 食物 | 钙含量（mg） | 备注 |',
    '|---|---:|---|',
    '| 牛乳 | 104 | 液体钙 |',
    '| 芝麻酱 |  | 缺值 |'
  ].join('\n')

  it('数值列右对齐（整列都是数字才判，不靠标题猜）', () => {
    const doc = parse(MD)
    const ths = Array.from(doc.querySelectorAll('th'))
    expect(ths[1].className).toBe('num')
    expect(ths[0].className).toBe('')
    // 第二列全是数字 → 两个 td 都要 num
    const row1 = doc.querySelectorAll('tbody tr')[0]
    expect(row1.querySelectorAll('td')[1].className).toBe('num')
  })

  it('空单元格被保留，整行不会左移一格', () => {
    const doc = parse(MD)
    const row2 = doc.querySelectorAll('tbody tr')[1]
    const tds = Array.from(row2.querySelectorAll('td'))
    expect(tds).toHaveLength(3)
    expect(tds[1].textContent).toBe('')      // 空值留在原位
    expect(tds[2].textContent).toBe('缺值')   // 备注不会挤到第二列
  })

  it('每个 td 带 data-label，窄屏才能切成"标签 + 值"的卡片', () => {
    const doc = parse(MD)
    const tds = Array.from(doc.querySelectorAll('tbody td'))
    expect(tds[0].getAttribute('data-label')).toBe('食物')
    expect(tds[2].getAttribute('data-label')).toBe('备注')
  })

  it('5 列以上标 wide（首列吸顶与横向滚动的前提）', () => {
    const md = [
      '| 营养素 | 推荐量 | 最高量 | 来源 | 缺乏表现 | 备注 |',
      '|---|---|---|---|---|---|',
      '| 钙 | 800 mg | 2000 mg | 乳制品 | 抽筋 | 分次补 |'
    ].join('\n')
    const wrap = parse(md).querySelector('.table-wrap')!
    expect(wrap.className).toContain('wide')
    expect(wrap.getAttribute('data-cols')).toBe('6')
  })

  it('≥3 列标 cols（竖向分隔线只给真表格，不给两列键值表）', () => {
    const three = ['| a | b | c |', '|---|---|---|', '| 1 | 2 | 3 |'].join('\n')
    const two = ['| a | b |', '|---|---|', '| 1 | 2 |'].join('\n')
    expect(parse(three).querySelector('.table-wrap')!.className).toContain('cols')
    expect(parse(two).querySelector('.table-wrap')!.className).not.toContain('cols')
  })

  it('≥12 行标 tall（容器内滚动 + 表头吸顶）', () => {
    const body = Array.from({ length: 12 }, (_, i) => `| 食物${i} | ${i} |`).join('\n')
    const md = ['| 食物 | 热量 |', '|---|---|', body].join('\n')
    expect(parse(md).querySelector('.table-wrap')!.className).toContain('tall')

    const short = ['| 食物 | 热量 |', '|---|---|', '| 牛乳 | 65 |'].join('\n')
    expect(parse(short).querySelector('.table-wrap')!.className).not.toContain('tall')
  })

  it('colgroup 按内容分配宽度，百分比合计 100', () => {
    const md = ['| 食物名称很长很长 | 钙 |', '|---|---|', '| 全脂牛奶 | 104 |'].join('\n')
    const cols = Array.from(parse(md).querySelectorAll('colgroup col'))
    expect(cols).toHaveLength(2)
    const pcts = cols.map(c => Number((c.getAttribute('style') || '').replace(/[^\d.]/g, '')))
    expect(pcts.reduce((a, b) => a + b, 0)).toBe(100)
    expect(pcts[0]).toBeGreaterThan(pcts[1])   // 文字列比数值列宽
  })

  it('数值单元格拆出单位（800 mg → 数字 + .unit），非数值列不动', () => {
    const md = ['| 营养素 | 推荐量 | 备注 |', '|---|---|---|', '| 钙 | 800 mg | 分次补 |'].join('\n')
    const tds = Array.from(parse(md).querySelectorAll('tbody td'))
    expect(tds[1].querySelector('.unit')!.textContent).toBe(' mg')
    expect(tds[1].querySelector('.n')!.textContent).toBe('800')
    expect(tds[2].querySelector('.unit')).toBeNull()
  })

  it('显式对齐标记优先于数值推断', () => {
    const md = ['| 指标 | 目标 | 判断 |', '|:---|:---:|---:|', '| 蛋白 | 15% | 区间内 |'].join('\n')
    const ths = Array.from(parse(md).querySelectorAll('th'))
    expect(ths[0].className).toBe('')
    expect(ths[1].className).toBe('center')
    expect(ths[2].className).toBe('num')
  })

  it('表题：紧贴上方的「表 1 · 标题」变成 figure 的 figcaption，且在表格之上', () => {
    const md = [
      '表 1 · 各人群钙推荐摄入量',
      '| 人群 | 钙 |',
      '|---|---:|',
      '| 成人 | 800 |'
    ].join('\n')
    const doc = parse(md)
    const fig = doc.querySelector('figure.tbl-fig')
    expect(fig).toBeTruthy()
    expect(fig!.querySelector('figcaption b')!.textContent).toBe('表 1')
    expect(fig!.querySelector('figcaption span')!.textContent).toBe('各人群钙推荐摄入量')
    // 表题在表格之前（中文排版：表题在上、图题在下）
    expect(fig!.firstElementChild!.tagName).toBe('FIGCAPTION')
    expect(fig!.querySelector('.table-wrap table')).toBeTruthy()
    // 表题不能留在正文里重复出现
    expect(doc.querySelectorAll('p').length).toBe(0)
  })

  it('没有编号的普通句子不会被当成表题吞掉', () => {
    const md = ['表格数据如下：', '| a | b |', '|---|---|', '| 1 | 2 |'].join('\n')
    const doc = parse(md)
    expect(doc.querySelector('figure.tbl-fig')).toBeNull()
    // Document.textContent 恒为 null，取 body
    expect(doc.body.textContent).toContain('表格数据如下')
  })
})

describe('插图渲染', () => {
  it('![图注](地址) → figure + img + figcaption（图注取自 alt）', () => {
    const doc = parse('![钙的来源不止乳制品](/demo/articles/elderly.jpg)')
    const img = doc.querySelector('figure.prose-figure img')!
    expect(img.getAttribute('src')).toBe('/demo/articles/elderly.jpg')
    expect(img.getAttribute('loading')).toBe('lazy')
    expect(doc.querySelector('figcaption')!.textContent).toContain('钙的来源不止乳制品')
  })

  it('插图按出现顺序编号（图 1 / 图 2），正文才能写"见图 2"', () => {
    const doc = parse('![甲](/a.jpg)\n\n正文\n\n![乙](/b.jpg)')
    const nos = Array.from(doc.querySelectorAll('.fig-no')).map(el => el.textContent)
    expect(nos).toEqual(['图 1', '图 2'])
  })

  it('javascript: 伪协议不会进 src（回退成纯文本）', () => {
    const html = renderMarkdown('![x](javascript:alert(1))')
    expect(html).not.toContain('javascript:')
    expect(html).not.toContain('<img')
  })

  it('外链与 dataURL 允许，相对路径也允许', () => {
    expect(renderMarkdown('![a](https://cdn.test/a.jpg)')).toContain('<img')
    expect(renderMarkdown('![a](/demo/a.jpg)')).toContain('<img')
    expect(renderMarkdown('![a](data:image/png;base64,AAA)')).toContain('<img')
  })
})

describe('图表块（```chart）', () => {
  const barBlock = [
    '```chart',
    'type: bar',
    'title: 同样 100 克，蛋白质差了 10 倍',
    'unit: g',
    'basis: 每100克可食部',
    'source: 中国食物成分表（第 6 版）',
    '黄豆（干） | 35',
    '鸡胸肉 | 19.4',
    '全脂牛奶 | 3',
    '```'
  ].join('\n')

  it('柱状图：生成内联 SVG + 图号 + 标题 + 来源', () => {
    const doc = parse(barBlock)
    const fig = doc.querySelector('figure.chart-fig')
    expect(fig).toBeTruthy()
    expect(fig!.querySelector('svg')).toBeTruthy()
    expect(fig!.querySelectorAll('rect').length).toBeGreaterThanOrEqual(3)
    expect(fig!.querySelector('.fig-no')!.textContent).toBe('图 1')
    expect(fig!.querySelector('figcaption span')!.textContent).toContain('蛋白质')
    expect(fig!.querySelector('.fig-src')!.textContent).toContain('食物成分表')
    // 数值带单位
    expect(fig!.textContent).toContain('35 g')
  })

  it('口径（basis）：渲染成"口径：xxx"chip，排在来源前', () => {
    const doc = parse(barBlock)
    const cap = doc.querySelector('figure.chart-fig figcaption')!
    const basis = cap.querySelector('.fig-basis')!
    expect(basis.textContent).toBe('口径：每100克可食部')
    // 顺序：标题 → 口径 → 来源（compareDocumentPosition 比下标更稳）
    const span = cap.querySelector('span')!
    const src = cap.querySelector('.fig-src')!
    expect(span.compareDocumentPosition(basis) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(basis.compareDocumentPosition(src) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('老文章没有 basis 字段时不渲染口径 chip（不显示"口径：undefined"）', () => {
    const md = [
      '```chart',
      'type: bar',
      'title: 旧图',
      'unit: g',
      'source: 指南',
      '甲 | 1',
      '乙 | 2',
      '```'
    ].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    expect(fig.querySelector('.fig-basis')).toBeNull()
    expect(fig.textContent).not.toContain('口径')
  })

  it('环形图：按比例分块并显示百分比', () => {
    const doc = parse([
      '```chart',
      'type: donut',
      'title: 一天的蛋白质从哪来',
      '肉禽鱼 | 45',
      '蛋奶 | 25',
      '豆制品 | 20',
      '蛋白粉 | 10',
      '```'
    ].join('\n'))
    const fig = doc.querySelector('figure.chart-fig')!
    expect(fig.querySelectorAll('path').length).toBe(4)
    expect(fig.textContent).toContain('45%')
    expect(fig.textContent).toContain('10%')
  })

  it('图表与图片共用一套图号（不会出现两个"图 1"）', () => {
    const doc = parse(barBlock + '\n\n正文\n\n![照片](/a.jpg)')
    const nos = Array.from(doc.querySelectorAll('.fig-no')).map(e => e.textContent)
    expect(nos).toEqual(['图 1', '图 2'])
  })

  it('数据不足两块时退回代码块，不吞内容也不画半张图', () => {
    const doc = parse(['```chart', 'type: bar', '黄豆 | 35', '```'].join('\n'))
    expect(doc.querySelector('figure.chart-fig')).toBeNull()
    expect(doc.querySelector('pre.code-block')).toBeTruthy()
    expect(doc.querySelector('pre')!.textContent).toContain('黄豆')
  })
})

describe('区间图（type: range）', () => {
  const rangeBlock = [
    '```chart',
    'type: range',
    'title: 每天该吃多少蛋白质',
    'unit: g/kg',
    'source: 中国居民膳食指南（2022）',
    '普通成人 | 1.0 | 1.2',
    '增肌训练 | 1.6 | 2.2',
    '```'
  ].join('\n')

  it('三列数据画成区间条，两端数值都写出来', () => {
    const fig = parse(rangeBlock).querySelector('figure.chart-fig')!
    expect(fig).toBeTruthy()
    // 两条区间 = 两条粗线（stroke-width 9）
    const bars = Array.from(fig.querySelectorAll('line')).filter(l => l.getAttribute('stroke-width') === '9')
    expect(bars).toHaveLength(2)
    expect(fig.textContent).toContain('1.0–1.2 g/kg')
    expect(fig.textContent).toContain('1.6–2.2 g/kg')
    expect(fig.textContent).toContain('普通成人')
  })

  it('type 写在数据后面也能认（两遍扫描的意义）', () => {
    const md = ['```chart', '普通成人 | 1.0 | 1.2', '增肌训练 | 1.6 | 2.2', 'type: range', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    const bars = Array.from(fig.querySelectorAll('line')).filter(l => l.getAttribute('stroke-width') === '9')
    expect(bars).toHaveLength(2)
  })

  it('只给了下限的行被跳过，不替作者编上限', () => {
    const md = ['```chart', 'type: range', '甲 | 1.0 | 1.2', '乙 | 2.0', '丙 | 3.0 | 3.5', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    const bars = Array.from(fig.querySelectorAll('line')).filter(l => l.getAttribute('stroke-width') === '9')
    expect(bars).toHaveLength(2)
    expect(fig.textContent).not.toContain('2.0–2.0')
  })

  it('上限写反了自动纠正（2.2 | 1.6 也能画）', () => {
    const md = ['```chart', 'type: range', '甲 | 2.2 | 1.6', '乙 | 1.0 | 1.2', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    expect(fig.textContent).toContain('1.6–2.2')
  })
})

describe('柱状图的编码规则', () => {
  it('只有最大值用重色（按行号上色没有信息含义）', () => {
    const md = ['```chart', 'type: bar', '黄豆 | 35', '鸡胸肉 | 19.4', '全脂牛奶 | 3', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    const fills = Array.from(fig.querySelectorAll('rect')).map(r => r.getAttribute('fill'))
    expect(fills.filter(f => f === '#a8651c')).toHaveLength(1)
    expect(fills.filter(f => f === '#dcbf99')).toHaveLength(2)
  })

  it('超长标签截断加省略号，不压到条形上', () => {
    const long = '这是一个非常非常长的食物名称用来测试截断'
    const md = ['```chart', 'type: bar', `${long} | 10`, '短名 | 5', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    expect(fig.textContent).toContain('…')
    expect(fig.textContent).not.toContain(long)
  })

  it('柱子顶到右边时数值改画在条内，不会溢出画布', () => {
    // 用长单位把数值挤出去：这时应改为画在条内右端，而不是冲出画布
    const md = ['```chart', 'type: bar', 'unit: kcal/100g', '甲 | 100', '乙 | 99', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    const valueTexts = Array.from(fig.querySelectorAll('text')).filter(t => /^(100|99) kcal\/100g$/.test(t.textContent || ''))
    // 两个数值都在，且至少一个用了 text-anchor=end（画在条内）
    expect(valueTexts.length).toBe(2)
    expect(valueTexts.some(t => t.getAttribute('text-anchor') === 'end')).toBe(true)
  })

  it('环形图带单位时图例同时给绝对量与占比', () => {
    const md = ['```chart', 'type: donut', 'unit: g', '肉禽鱼 | 63', '蛋奶 | 35', '```'].join('\n')
    const fig = parse(md).querySelector('figure.chart-fig')!
    expect(fig.textContent).toContain('63 g · 64%')
  })
})
