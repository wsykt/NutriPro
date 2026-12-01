/**
 * 文章渲染工具集（从 ArticleDetail.vue 拆分）
 * 纯函数，无状态，供文章详情页复用
 */
import type { Component } from 'vue'
import { Zap, FlaskConical, GraduationCap } from 'lucide-vue-next'
import type { LengthType } from '@/api/articleMock'

// ===== 篇幅配置 =====
export const LEN_BADGE: Record<string, string> = {
  short: 'bg-sky-50 text-sky-700 border-sky-200',
  medium: 'bg-morandi-accent/10 text-morandi-accent border-morandi-accent/30',
  long: 'bg-violet-50 text-violet-700 border-violet-200'
}
export const LEN_TABS: { key: LengthType; label: string; icon: Component }[] = [
  { key: 'short', label: '速读卡', icon: Zap },
  { key: 'medium', label: '深度文', icon: FlaskConical },
  { key: 'long', label: '综述文', icon: GraduationCap }
]
const LEN_ICON: Record<LengthType, Component> = {
  short: Zap, medium: FlaskConical, long: GraduationCap
}
export function lenIcon(k: LengthType) { return LEN_ICON[k] }

// ===== 学术术语词典 =====
// 词条数据在 data/glossary.ts：内容是内容，渲染是渲染，分开维护。
// 这里只 re-export，保持 ArticleDetail / 术语库页原有的 import 路径不变。
import { GLOSSARY, GLOSSARY_KEYS, TERM_MATCH_KEYS, TERM_MATCH_MAP } from '@/data/glossary'

export type { GlossaryEntry } from '@/data/glossary'
export { GLOSSARY, GLOSSARY_KEYS, TERM_MATCH_KEYS, TERM_MATCH_MAP }

// ===== Markdown 渲染 =====

/**
 * 拆表格行。
 * ⚠️ 必须保留空单元格：原实现 `.filter(Boolean)` 会把 `| 730 |  |` 里的空值吃掉，
 * 导致这一行整体左移一列（"备注"列显示成下一行的"食物"）。
 */
function splitCells(row: string): string[] {
  return row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim())
}

/** 纯数值判定：数字开头，后面只跟单位/符号，不含中文（"2000 mg/天" 因此不算纯数值列） */
function isNumericCell(cell: string): boolean {
  const t = (cell || '').replace(/<[^>]*>/g, '').trim()
  if (!t) return false
  return /^[<>≈≥≤~约±]?\s*-?\d[\d,.]*\s*[a-zA-Zμ°%/·.\-–—\s]*$/.test(t)
}

/** Markdown 分隔行的对齐写法：`:---` 左 / `---:` 右 / `:---:` 居中 */
function alignOf(sep: string): '' | 'left' | 'center' | 'right' {
  const l = sep.startsWith(':')
  const r = sep.endsWith(':')
  if (l && r) return 'center'
  if (r) return 'right'
  if (l) return 'left'
  return ''
}

/** 估算显示宽度：中日韩字符按 2 计，ASCII 按 1 计 */
function textWidth(s: string): number {
  const t = (s || '').replace(/<[^>]*>/g, '')
  let n = 0
  for (const ch of t) n += /[\u3000-\u303f\u4e00-\u9fa5\uff00-\uffef]/.test(ch) ? 2 : 1
  return n
}

/**
 * 按内容长度分配列宽。
 * 浏览器默认按内容均分，遇到"食物名（长） + 数值（短） + 备注（长）"时，
 * 数值列会被撑得很宽、文字列被压成一行两三个字。给个百分比提示，
 * 每列夹在 8%~44%，最后把误差补给末列凑够 100。
 */
function colWidths(heads: string[], rows: string[][]): number[] {
  const raw = heads.map((h, i) => {
    const max = Math.max(textWidth(h), ...rows.map(r => textWidth(r[i] || '')))
    return Math.min(Math.max(max, 4), 28)
  })
  const sum = raw.reduce((a, b) => a + b, 0) || 1
  // 先夹到 12%~44%：低于 12% 时 5 个字的中文列会折成两行（"维生素D"被拆成"维生素/D"）
  const clamped = raw.map(w => Math.max(12, Math.min(44, Math.round((w / sum) * 100))))
  const total = clamped.reduce((a, b) => a + b, 0) || 1
  const pct = clamped.map(p => Math.round((p / total) * 100))
  if (pct.length) pct[pct.length - 1] += 100 - pct.reduce((a, b) => a + b, 0)
  return pct
}

/** 数值 + 单位：单位弱化，「800 mg」里 800 才是要比较的东西 */
const UNIT_RE = /^([<>≈≥≤~约±]?\s*-?[\d,.]+)\s*((?:kcal|mg|kg|ml|IU|μg|ug|g|%)(?:\/[^\s]+)?)$/i
function withUnit(cell: string): string {
  const m = cell.match(UNIT_RE)
  if (!m) return cell
  // 百分号不留空格（"15 %" 不是中文排版习惯），其余单位留一个
  const gap = /^%/.test(m[2]) ? '' : ' '
  return `<span class="n">${m[1]}</span><span class="unit">${gap}${m[2]}</span>`
}

// ===== 图表（```chart 块）=====
//
// 为什么让模型写数据、前端画图，而不是生成图片：
//   图片是资产，要占位、要审核、要跟着文章走；数字是内容，改一个数就重画。
//   图表块让"生成的文章"天然带图，不需要为每篇再跑一次生图。
//
// 语法（首个 ```chart 之后）：
//   type: bar | donut | range
//   title: 同样 100 克，蛋白质差了 10 倍
//   unit: g
//   basis: 每100克可食部        ← 口径：每100克可食部 / 每日 / 每份，必填
//   source: 中国食物成分表（第 6 版）
//   标签 | 数值              ← bar / donut
//   标签 | 下限 | 上限        ← range（"每天该吃多少"这类推荐区间）
//   ...
//
// 输出是内联 <svg>：随正文缩放、打印不糊、不挑底色（不画背景）。

const CHART_COLORS = ['#a8651c', '#c08442', '#dcb37e', '#c9bfae', '#8f7a5f', '#b9a894', '#a8846a', '#d8c3a5']
const CHART_INK = '#211c15'
const CHART_MUTED = '#7a7164'
const CHART_FAINT = '#9a9081'
const CHART_LINE = '#e2dacd'
const CHART_FONT = "'Microsoft YaHei','Noto Sans SC',sans-serif"
const CHART_W = 640

type ChartType = 'bar' | 'donut' | 'range'

interface ChartRow {
  label: string
  value: number
  /** range 类型的上限；其它类型为空 */
  max?: number
}

interface ChartSpec {
  type: ChartType
  title: string
  unit: string
  /**
   * 口径：每100克可食部 / 每日 / 每份（生成侧硬要求，见 services/chart_lint）。
   * 同一个 35，是每 100 克牛奶还是每一份牛肉差一个量级——没有口径，
   * 读者无法判断数字大小。老文章没有这个字段，渲染时留空即可。
   */
  basis: string
  source: string
  /** 环形图中心的主文案，缺省用合计值 */
  center: string
  /** 中心文案下面的小字 */
  note: string
  rows: ChartRow[]
}

/** 模型爱写同义词：column、pie、interval 都见过 */
const CHART_TYPE_ALIAS: Record<string, ChartType> = {
  bar: 'bar', column: 'bar', hbar: 'bar',
  donut: 'donut', pie: 'donut', ring: 'donut',
  range: 'range', interval: 'range', band: 'range'
}

const CHART_KV = /^(type|title|unit|basis|source|center|note|dataset_id|food_ids|nutrient)\s*[:：]\s*(.*)$/i

/** 从「1.6 g」「约 35」「35-40」里取第一个数 */
function toNum(cell: string): number {
  const m = String(cell).match(/-?\d+(?:\.\d+)?/)
  return m ? Number(m[0]) : NaN
}

/**
 * 解析 chart 块。
 *
 * 分两遍扫：先把 type 定下来，再解析数据行。
 * 模型经常把 type 写在数据后面，一遍扫会先按 bar 解析，把 range 的三列
 * 截成两列——上限直接丢掉，画出来的"区间"其实是单个值。
 */
function parseChartSpec(raw: string): ChartSpec | null {
  const spec: ChartSpec = { type: 'bar', title: '', unit: '', basis: '', source: '', center: '', note: '', rows: [] }
  const dataLines: string[] = []

  for (const line of raw.split('\n')) {
    const t = line.trim()
    if (!t) continue
    const kv = t.match(CHART_KV)
    if (kv) {
      const key = kv[1].toLowerCase()
      const val = kv[2].trim()
      if (key === 'type') {
        spec.type = CHART_TYPE_ALIAS[val.toLowerCase()] || 'bar'
      } else {
        ;(spec as unknown as Record<string, string>)[key] = val
      }
      continue
    }
    dataLines.push(t)
  }

  for (const t of dataLines) {
    const cells = t.split(/\s*[|,，]\s*/).map(c => c.trim())
    if (cells.length < 2) continue
    const value = toNum(cells[1])
    if (!Number.isFinite(value)) continue

    if (spec.type === 'range') {
      const upper = cells.length >= 3 ? toNum(cells[2]) : NaN
      // 只给一个数时不画区间：画出来是在替作者编数据
      if (!Number.isFinite(upper)) continue
      spec.rows.push({ label: cells[0], value: Math.min(value, upper), max: Math.max(value, upper) })
    } else {
      spec.rows.push({ label: cells[0], value })
    }
  }

  return spec.rows.length >= 2 ? spec : null
}

/** 估算文字宽度：中文按全角、其余按半角，用于算标签列宽和防溢出 */
function textW(s: string, size: number): number {
  let w = 0
  for (const ch of s) w += /[\u3000-\u9fff\uff00-\uffef]/.test(ch) ? size : size * 0.55
  return w
}

/** SVG 没有 text-overflow：超宽就截断加省略号，宁可少一个字也不要压到图形上 */
function fitLabel(label: string, maxW: number, size = 11): string {
  if (textW(label, size) <= maxW) return label
  let out = ''
  for (const ch of label) {
    if (textW(out + ch + '…', size) > maxW) break
    out += ch
  }
  return out + '…'
}

function fmtNum(n: number): string {
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(1)))
}

/**
 * 区间的两个端点用同一精度：`1.0–1.2` 而不是 `1–1.2`。
 * 推荐量写成"1 到 1.2"会被读成"1 或 1.2"，小数位对齐才是区间的写法。
 */
function fmtPair(lo: number, hi: number): string {
  const d = Number.isInteger(lo) && Number.isInteger(hi) ? 0 : 1
  return `${lo.toFixed(d)}–${hi.toFixed(d)}`
}

function chartSvg(parts: string[], h: number, title: string): string {
  const t = title ? `<title>${title}</title>` : ''
  return `<svg viewBox="0 0 ${CHART_W} ${h}" width="100%" height="${h}" role="img" font-family="${CHART_FONT}">${t}${parts.join('')}</svg>`
}

/** 标签列宽：按最长标签算，夹在 90–200 之间 */
function labelColumn(rows: ChartRow[]): number {
  const widest = Math.max(...rows.map(r => textW(r.label, 11)))
  return Math.round(Math.min(200, Math.max(90, widest + 16)))
}

/**
 * 横向条形图。
 *
 * 只有最大值用重色——一张图通常只想让人记住"最高的那个是谁"，
 * 按行号上色（原实现是前三行重色）没有任何信息含义。
 */
function barChartSvg(spec: ChartSpec): string {
  const rowH = 32
  const H = spec.rows.length * rowH + 22
  const x0 = labelColumn(spec.rows)
  const x1 = CHART_W - 54
  const top = Math.max(...spec.rows.map(r => r.value))
  const scale = (x1 - x0) / (top || 1)
  const parts: string[] = []

  // 基线：没有它，条形像是浮在纸上的，长短不好比
  parts.push(`<line x1="${x0}" y1="6" x2="${x0}" y2="${H - 8}" stroke="${CHART_LINE}" stroke-width="1"/>`)

  spec.rows.forEach((r, i) => {
    const y = 6 + i * rowH
    const w = Math.max(2, r.value * scale)
    const isTop = r.value === top
    const barEnd = x0 + w
    const valueText = `${fmtNum(r.value)}${spec.unit ? ' ' + spec.unit : ''}`
    const roomOutside = barEnd + 7 + textW(valueText, 11) <= CHART_W - 2

    parts.push(
      `<text x="${x0 - 10}" y="${y + 15}" font-size="11" fill="${CHART_INK}" text-anchor="end">${fitLabel(r.label, x0 - 16)}</text>`,
      `<rect x="${x0}" y="${y + 4}" width="${w.toFixed(1)}" height="18" rx="3" fill="${isTop ? CHART_COLORS[0] : '#dcbf99'}"/>`,
      roomOutside
        // 数值放在条形外侧：位置长短一望即知，不需要读者心算
        ? `<text x="${(barEnd + 7).toFixed(1)}" y="${y + 15}" font-size="11" fill="${isTop ? CHART_INK : CHART_MUTED}"${isTop ? ' font-weight="600"' : ''}>${valueText}</text>`
        : `<text x="${(barEnd - 6).toFixed(1)}" y="${y + 15}" font-size="10.5" fill="#fffdf8" text-anchor="end">${valueText}</text>`
    )
  })

  return chartSvg(parts, H, spec.title)
}

/**
 * 区间图：一行一条「下限—上限」。
 *
 * 这是营养素推荐量最该用的形式——"每天该吃多少"本来就是区间，
 * 用柱状图只能画一个点，等于把区间信息丢掉。之前那张
 * protein-requirement.svg 是手工画的，生成器画不出来，现在补上。
 */
/**
 * 刻度取"整"：0 / 1 / 2 / 3 比 0 / 1.2 / 2.3 好读。
 *
 * 原实现取 max 的一半做中值，结果 2.2 的一半是 1.1，四舍五入成 1.2——
 * 与第一行数据「1–1.2」里的 1.2 撞在一起，看起来像标错了。
 */
function niceAxis(max: number): { upper: number; ticks: number[] } {
  const raw = max > 0 ? max : 1
  const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]
  const step = steps.find(s => raw / s <= 4) || Math.pow(10, Math.ceil(Math.log10(raw / 4)))
  const upper = Math.ceil(raw / step) * step
  const ticks: number[] = []
  // 浮点累加会飘（0.1+0.2），按索引乘出来更稳
  for (let i = 0; i * step <= upper + 1e-9; i++) ticks.push(Number((i * step).toFixed(4)))
  return { upper, ticks }
}

function rangeChartSvg(spec: ChartSpec): string {
  const rowH = 38
  const axisY = spec.rows.length * rowH + 16
  const H = axisY + 30
  const x0 = labelColumn(spec.rows)
  const x1 = CHART_W - 96
  const { upper, ticks } = niceAxis(Math.max(...spec.rows.map(r => r.max ?? r.value)))
  const scale = (x1 - x0) / (upper || 1)
  const parts: string[] = []

  parts.push(`<line x1="${x0}" y1="8" x2="${x0}" y2="${axisY}" stroke="${CHART_LINE}" stroke-width="1"/>`)
  parts.push(`<line x1="${x0}" y1="${axisY}" x2="${x1}" y2="${axisY}" stroke="${CHART_LINE}" stroke-width="1"/>`)

  ticks.forEach((tick, i) => {
    const x = x0 + tick * scale
    const anchor = i === 0 ? 'start' : i === ticks.length - 1 ? 'end' : 'middle'
    const label = `${fmtNum(tick)}${i === ticks.length - 1 && spec.unit ? ' ' + spec.unit : ''}`
    parts.push(
      `<line x1="${x.toFixed(1)}" y1="${axisY}" x2="${x.toFixed(1)}" y2="${axisY + 4}" stroke="${CHART_LINE}" stroke-width="1"/>`,
      `<text x="${x.toFixed(1)}" y="${axisY + 17}" font-size="10" fill="${CHART_FAINT}" text-anchor="${anchor}">${label}</text>`
    )
  })

  spec.rows.forEach((r, i) => {
    const y = 8 + i * rowH + rowH / 2 - 4
    const lo = r.value
    const hi = r.max ?? r.value
    const xs = x0 + lo * scale
    const xe = x0 + hi * scale

    parts.push(
      // 虚线轨道：读者能看出这段区间在整体刻度里的位置，而不是一根悬空的条
      `<line x1="${x0}" y1="${y}" x2="${x1}" y2="${y}" stroke="${CHART_LINE}" stroke-width="1" stroke-dasharray="2 4"/>`,
      `<line x1="${xs.toFixed(1)}" y1="${y}" x2="${xe.toFixed(1)}" y2="${y}" stroke="${CHART_COLORS[0]}" stroke-width="9" stroke-linecap="round"/>`,
      `<text x="${x0 - 10}" y="${y + 4}" font-size="11" fill="${CHART_INK}" text-anchor="end">${fitLabel(r.label, x0 - 16)}</text>`,
      `<text x="${(xe + 9).toFixed(1)}" y="${y + 4}" font-size="10.5" fill="${CHART_MUTED}">${fmtPair(lo, hi)}${spec.unit ? ' ' + spec.unit : ''}</text>`
    )
  })

  return chartSvg(parts, H, spec.title)
}

function donutChartSvg(spec: ChartSpec): string {
  const H = 300
  const cx = 168
  const cy = 150
  const rOut = 104
  const rIn = 66
  const total = spec.rows.reduce((a, r) => a + r.value, 0) || 1
  let angle = -90
  const parts: string[] = []

  spec.rows.forEach((r, i) => {
    const sweep = (r.value / total) * 360
    const a0 = (angle * Math.PI) / 180
    const a1 = ((angle + sweep) * Math.PI) / 180
    const large = sweep > 180 ? 1 : 0
    const p = (a: number, rad: number) => `${(cx + rad * Math.cos(a)).toFixed(1)},${(cy + rad * Math.sin(a)).toFixed(1)}`
    parts.push(
      `<path d="M${p(a0, rOut)} A${rOut},${rOut} 0 ${large} 1 ${p(a1, rOut)} L${p(a1, rIn)} A${rIn},${rIn} 0 ${large} 0 ${p(a0, rIn)} Z" fill="${CHART_COLORS[i % CHART_COLORS.length]}"/>`
    )
    const ly = 78 + i * 42
    parts.push(
      `<rect x="330" y="${ly - 9}" width="11" height="11" rx="2" fill="${CHART_COLORS[i % CHART_COLORS.length]}"/>`,
      `<text x="350" y="${ly + 1}" font-size="11.5" fill="${CHART_INK}">${fitLabel(r.label, 130, 11.5)}</text>`,
      // 图例给百分比，也给出绝对量：带单位的图只看占比会丢信息
      `<text x="600" y="${ly + 1}" font-size="11.5" fill="${CHART_MUTED}" text-anchor="end">${spec.unit ? `${fmtNum(r.value)} ${spec.unit} · ` : ''}${Math.round((r.value / total) * 100)}%</text>`
    )
    angle += sweep
  })

  // 中心文案：显式 center 优先；没有单位且合计正好 100 时多半是百分比数据，
  // 写个"100 合计"没有信息量，干脆留空
  const centerText = spec.center || (spec.unit ? `${fmtNum(total)} ${spec.unit}` : total === 100 ? '' : String(total))
  if (centerText) {
    parts.push(
      `<text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="26" font-weight="600" fill="${CHART_INK}">${centerText}</text>`,
      `<text x="${cx}" y="${cy + 20}" text-anchor="middle" font-size="10.5" fill="${CHART_MUTED}">${spec.note || (spec.center ? '' : '合计')}</text>`
    )
  }

  return chartSvg(parts, H, spec.title)
}

function chartFigure(raw: string, no: number, credit?: string): string {
  const spec = parseChartSpec(raw)
  if (!spec) {
    // 解析失败就退回代码块，别把用户写的内容吞掉
    return `<pre class="code-block"><code>${raw.trim()}</code></pre>`
  }
  const svg =
    spec.type === 'donut' ? donutChartSvg(spec)
    : spec.type === 'range' ? rangeChartSvg(spec)
    : barChartSvg(spec)
  const src = (spec.source || credit || '').trim()
  // 口径 chip：35 是每 100 克还是每一份，读者一眼可辨（老文章无此字段则不渲染）
  const basis = (spec.basis || '').trim()
  const cap = `<figcaption><b class="fig-no">图 ${no}</b><span>${spec.title || '数据图表'}</span>${
    basis ? `<i class="fig-basis">口径：${basis}</i>` : ''
  }${
    src ? `<i class="fig-src">${src}</i>` : ''
  }</figcaption>`
  return `<figure class="prose-figure chart-fig">${svg}${cap}</figure>`
}

export function renderMarkdown(md: string, options: { figureCredit?: string } = {}): string {
  if (!md) return ''
  let html = md
  // 正文插图编号：一篇里按出现顺序 图 1 / 图 2，方便正文写"见图 2"
  let figNo = 0

  // 转义 HTML
  html = html.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

  // 图表 / 代码块 / 图片：一次扫完，共用图号计数器。
  // 分开扫会让"图 1、图 2"按类型各自编号，正文里出现两个图 1。
  html = html.replace(
    /```chart[ \t]*\n([\s\S]*?)```|```([\s\S]*?)```|!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)/g,
    (m, chartBody: string | undefined, codeBody: string | undefined,
     alt: string, src: string, title: string) => {
    if (chartBody !== undefined) {
      figNo += 1
      return chartFigure(chartBody, figNo, options.figureCredit)
    }
    if (codeBody !== undefined) {
      return `<pre class="code-block"><code>${codeBody.trim()}</code></pre>`
    }
    // 图片：![图注](地址) → figure + figcaption
    // 放在转义之后执行：URL 里的 & 已被转成 &amp;，在属性里是合法写法；
    // alt 同时作为图注——生成正文时模型写的就是"这张图在讲什么"，不是重复标题。
    //
    // ⚠️ src 必须过白名单：`![x](javascript:alert(1))` 会原样落进属性，
    //    img 上虽不执行，但同一份产物未来给 <a> 复用时就是洞。
    if (!/^(https?:\/\/|\/|\.{1,2}\/|data:image\/)/i.test(src.trim())) return alt
    figNo += 1
    const safeAlt = alt.replace(/"/g, '&quot;')
    // 来源优先级：图自带的 title（`![图注](a.svg "数据图")`）> 页面的统一 figureCredit。
    // 数据图和 AI 生图不能共用一个来源标注。
    const creditText = (title || options.figureCredit || '').trim()
    const credit = creditText ? `<i class="fig-src">${creditText}</i>` : ''
    const cap = alt.trim()
      ? `<figcaption><b class="fig-no">图 ${figNo}</b><span>${alt}</span>${credit}</figcaption>`
      : ''
    // 数据图（SVG）铺满正文栏：矢量放大不糊，字也跟着变大；
    // 照片保持 640 上限，否则一张 3:2 的实拍会占掉半屏。
    const isData = /\.svg(\?|$)/i.test(src)
    const figCls = isData ? 'prose-figure fig-data' : 'prose-figure'
    return `<figure class="${figCls}"><img src="${src}" alt="${safeAlt}" loading="lazy" decoding="async">${cap}</figure>`
  })

  // 表格
  // 表题（可选）：紧贴表格上一行的「表 1 · 标题」。
  // **必须带编号**才认——否则"表格数据如下："这类正文也会被吞成表题。
  html = html.replace(
    /^(?:[ \t]*(表\s*[0-9一二三四五六七八九十]+\s*[·.、:：]\s*[^\n|]{1,60})\n)?\|(.+)\|\n\|([-:\s|]+)\|\n((?:\|.+\|\n?)*)/gm,
    (_m, caption: string | undefined, header: string, sep: string, body: string) => {
    const heads = splitCells(header)
    const aligns = splitCells(sep).map(alignOf)
    const rows: string[][] = String(body).trim().split('\n')
      .map((line: string) => splitCells(line))
      .filter((cells: string[]) => cells.some((c: string) => c !== ''))
    // 整列都是数字 → 右对齐 + 等宽数字，位数才能对齐（730 / 118 / 991）
    // 空单元格不参与判定：缺值不该让整列退回左对齐
    const numeric = heads.map((_, i) => {
      const filled = rows.map((r: string[]) => (r[i] || '').trim()).filter((c: string) => c !== '')
      return filled.length > 0 && filled.every(isNumericCell)
    })
    const clsOf = (i: number) => {
      const a = aligns[i] || (numeric[i] ? 'right' : '')
      // 左对齐是默认值，不加 class（少一个无用属性，也避免和 .num 叠加）
      if (!a || a === 'left') return ''
      return a === 'right' ? ' class="num"' : ` class="${a}"`
    }
    const cellOf = (i: number, raw: string) => (numeric[i] ? withUnit(raw) : raw)

    const widths = colWidths(heads, rows)
    const colgroup = `<colgroup>${widths.map(w => `<col style="width:${w}%">`).join('')}</colgroup>`
    const thead = `<thead><tr>${heads.map((h, i) => `<th${clsOf(i)}>${h}</th>`).join('')}</tr></thead>`
    // data-label 供窄屏用：表格在手机上切成逐行"标签 + 值"，不靠左右拖动看懂一行
    // 值外面包一层 .cell：窄屏时 td 是 flex 容器，不包的话"800"和"mg"会变成两个
    // flex item 被 space-between 拉开（数字和单位分家）。
    // 空值不包，否则 td:empty 失效，破折号就出不来了。
    const tbody = `<tbody>${rows.map((r: string[]) =>
      `<tr>${heads.map((_, i) => {
        const inner = cellOf(i, r[i] || '')
        return `<td${clsOf(i)} data-label="${(heads[i] || '').replace(/"/g, '&quot;')}">${inner ? `<span class="cell">${inner}</span>` : ''}</td>`
      }).join('')}</tr>`).join('')}</tbody>`

    // wide：≥5 列 → 首列吸顶 + 允许横向滚动
    // cols：≥3 列 → 加竖向分隔线（两列的"键值表"加竖线只会更花）
    // tall：≥12 行 → 容器内滚动 + 表头吸顶
    const mods = [
      heads.length >= 5 ? 'wide' : '',
      heads.length >= 3 ? 'cols' : '',
      rows.length >= 12 ? 'tall' : ''
    ].filter(Boolean).join(' ')
    const table = `<div class="table-wrap${mods ? ' ' + mods : ''}" data-cols="${heads.length}"><table>${colgroup}${thead}${tbody}</table></div>`

    if (!caption) return table
    const m = caption.match(/^表\s*([0-9一二三四五六七八九十]+)\s*[·.、:：]\s*(.+)$/)
    const num = m ? m[1] : ''
    const title = (m ? m[2] : caption).trim()
    // 中文排版惯例：表题在表**上方**（图题在图下方）。
    // 表题放在滚动容器外面，否则宽表横滑时标题会跟着滑走。
    return `<figure class="tbl-fig"><figcaption><b>表 ${num}</b><span>${title}</span></figcaption>${table}</figure>`
  })

  // ===== 模板标记残留清理（必须最先）：模型将 build_mother_format 提示词中的占位说明行原样写入正文 → 清洗
  // 历史问题实锤（数据库文章73-76）：如"通用引言（2~3句话）：点明健身人士人群核心痛点+1条流行病学数据"、
  // "共识基础内容（400~900字，参考约600字）：…"、"一级标题：一、…；二级标题：（一）…"、
  // "深度拓展（600~1350字，参考约900字）：…"、"深度文结论：内容总结+核心膳食建议" 等

  // 1) 整行删除：纯占位说明行（其后正文才是真实内容，标题无内容价值）
  //    注意：行级正则一律用 [ \t] 与 [^\n] 限定，避免 \s* 跨行吞掉正文
  const TEMPLATE_LABEL_PATTERNS = [
    /^[ \t]*通用引言[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm,
    /^[ \t]*共识基础内容[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm,
    /^[ \t]*板块标题单独一行[^\n]*$/gm,
    /^[ \t]*(?:速读卡摘要|深度文摘要|综述摘要)[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm
  ]
  for (const p of TEMPLATE_LABEL_PATTERNS) {
    html = html.replace(p, '')
  }

  // 2) 板块说明行 → 规范化为独立 ## 标题（让结论/深度拓展/学术争议成为独立卡片，而非并入上一板块）
  const SECTION_HEADING_RULES: { pattern: RegExp; heading: string }[] = [
    // 结论类：速读卡结论/深度文结论/综述结论 → ## 结论
    { pattern: /^[ \t]*(?:速读卡结论|深度文结论|综述结论|核心结论|研究结论|总结)[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm, heading: '结论' },
    { pattern: /^[ \t]*细分场景深度拓展[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm, heading: '细分场景深度拓展' },
    { pattern: /^[ \t]*深度拓展[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm, heading: '深度拓展' },
    { pattern: /^[ \t]*学术争议[ \t]*(?:（[^\n）]*）)?[ \t]*[:：][^\n]*$/gm, heading: '学术争议' },
    { pattern: /^[ \t]*参考文献[ \t]*[0-9]*~?[0-9]*条?[ \t]*[:：][^\n]*$/gm, heading: '参考文献' }
  ]
  for (const rule of SECTION_HEADING_RULES) {
    html = html.replace(rule.pattern, `\n## ${rule.heading}\n`)
  }

  // 3) 一级标题说明行：从"一级标题：一、增肌期蛋白质摄入的重要性；二级标题：（一）…"中
  //    提取真实一级标题，恢复被模板说明行吞掉的章节结构
  //    「一级标题：一、二、三」纯编号序列（无实义标题）→ 整行删除
  html = html.replace(
    /^[ \t]*一级标题[ \t]*[:：][ \t]*([一二三四五六七八九十百]+、[^\n；;]*?)[ \t]*(?:[；;][^\n；;]*)?$/gm,
    (_, h2Text) => {
      const t = h2Text.trim()
      const rest = t.replace(/^[一二三四五六七八九十百]+、/, '').trim()
      if (!rest || /^[一二三四五六七八九十百]+、/.test(rest)) return '' // 纯编号序列
      return `\n## ${t}\n`
    }
  )

  // 3.5) 兜底删除：多分号「一级标题：一、A；二、B；三、C」说明行（正文已含真实标题）→ 整行删除
  html = html.replace(/^[ \t]*一级标题[ \t]*[:：][ \t]*[^\n]*$/gm, '')

  // 4) 裸标题残留兜底（无括号无冒号的裸行）：标题行"通用引言"（正文已作为导读卡片展示）、
  //    "共识基础内容"（只是板块组名，非内容标题）→ 直接删除
  const TEMPLATE_LABEL_LINES = ['通用引言', '共识基础内容']
  for (const lbl of TEMPLATE_LABEL_LINES) {
    const escaped = lbl.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    html = html.replace(new RegExp(`^[ \\t]*${escaped}[ \\t]*$`, 'gm'), '')
  }

  // ===== 板块型裸标题预处理（必须放在 MD 标题转换之前）：学术争议/结论/深度拓展/特殊人群等单独成行 → 转成 ## 标题 =====
  const STANDALONE_SECTIONS = ['学术争议', '核心结论', '研究结论', '结论', '总结与展望', '总结', '参考文献', '引言', '摘要', '深度拓展', '细分场景深度拓展', '细分场景', '特殊人群']
  for (const sec of STANDALONE_SECTIONS) {
    const escaped = sec.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const pattern = new RegExp(`^([ \\t]*)(${escaped})([ \\t]*)$`, 'gm')
    html = html.replace(pattern, `\n## $2\n`)  // 转成 md 二级标题，下面的 ## 正则会接
  }

  // ===== 深度拓展板块子标题降级 =====
  // 「深度拓展」与其后裸板块（学术争议/结论等）之间的一级编号章节（一、特殊人群 / 二、细分场景深度拓展）
  // → 降为二级编号（（一）（二）），使它们作为「深度拓展」卡片的子章节合并展示：
  //   ① 深度拓展成为独立卡片（不再残留到上一卡片「通用行动清单」尾部）
  //   ② 消除与前面共识板块「一、…」「二、…」的编号冲突（TOC 不再出现重复的一/二）
  html = html.replace(/(##\s*深度拓展[^\n]*\n)([\s\S]*?)(?=\n##\s|$)/, (whole, head, inner) => {
    const degraded = inner
      .replace(/^###[ \t]*([一二三四五六七八九十百]+)、(.*)$/gm, '### （$1）$2')
      .replace(/^([一二三四五六七八九十百]+)、(.*)$/gm, '（$1）$2')
    return head + degraded
  })

  // 标题（带 ID 用于 TOC 跳转）
  // 「### 一、xxx」：科普文章一级章节（模型偶用三级标题书写）→ 提升为 h2 独立成卡
  html = html.replace(/^###\s+([一二三四五六七八九十百]+、.+)$/gm, (_, text) => {
    const id = 'h-' + text.replace(/[^\w\u4e00-\u9fa5]/g, '').slice(0, 20)
    return `<h2 id="${id}" class="scroll-mt-24">${text}</h2>`
  })
  html = html.replace(/^###\s+(.+)$/gm, (_, text) => {
    const id = 'h-' + text.replace(/[^\w\u4e00-\u9fa5]/g, '').slice(0, 20)
    return `<h3 id="${id}" class="scroll-mt-24">${text}</h3>`
  })
  // 「#### xxx」：模型偶用四级标题 → 统一转 h3（进 TOC 且有样式）
  html = html.replace(/^####\s+(.+)$/gm, (_, text) => {
    const id = 'h-' + text.replace(/[^\w\u4e00-\u9fa5]/g, '').slice(0, 20)
    return `<h3 id="${id}" class="scroll-mt-24">${text}</h3>`
  })
  html = html.replace(/^##\s+(.+)$/gm, (_, text) => {
    const id = 'h-' + text.replace(/[^\w\u4e00-\u9fa5]/g, '').slice(0, 20)
    return `<h2 id="${id}" class="scroll-mt-24">${text}</h2>`
  })
  html = html.replace(/^#\s+(.+)$/gm, (_, text) => `<h1>${text}</h1>`)

  // 中文编号标题（科普文章规范：一级"一、"，二级"（一）"）→ 转 h2/h3，支持 TOC 与卡片化
  // 注意："（一）最佳补充方式：目前存在两种观点..."  这整行原文标题内容后直接跟正文（用"："连接）
  //     → h3 里只取冒号/句号前作为标题文字，冒号后内容保留为同段 p 文本，避免整段加粗变标题
  // 连续 ≥3 条「（一）…（二）…（三）…」且每条都是短句 → 这是"行动清单"，不是三个小节。
  // 不识别的话会被逐条转成 h3，页面上变成"四个没有正文的标题"，读起来像结构坏了。
  // 判据用"连续 + 短句"：真正的小节标题后面一定跟着正文段落，不会三条连排。
  html = html.replace(/(?:^（[一二三四五六七八九十百]+）[^\n]{1,80}$\n?){3,}/gm, (block) => {
    const items = block.trim().split('\n')
      .map(line => {
        const m = line.match(/^（([一二三四五六七八九十百]+)）\s*(.*)$/)
        return m ? { n: m[1], t: m[2].trim() } : null
      })
      .filter((x): x is { n: string; t: string } => !!x && !!x.t)
    // 序号自己带出来（data-n）。不用 list-style: cjk-ideographic——
    // Chromium 里它并不生效，实际仍渲染成 1. 2. 3.
    return `<ol class="md-ol cn-list">${items
      .map(i => `<li data-n="${i.n}">${i.t}</li>`)
      .join('')}</ol>`
  })

  html = html.replace(/^（([一二三四五六七八九十百]+)）(.+)$/gm, (_, _n, text) => {
    // 找第一个 冒号、句号、问号。把前面当标题，后面当正文
    const m = text.match(/^(.+?)([：:。？?!！])(.*)$/s)
    let titleText: string, bodyRest: string
    if (m) {
      titleText = m[1].trim()  // 如 "最佳补充方式"
      bodyRest = (m[3]).trim()  // 只保留标点"之后"的真正文，不把 ：。？等作为开头（标题和正文断开后连接符已无意义）
    } else {
      titleText = text.trim()
      bodyRest = ''
    }
    const id = 'h-' + titleText.replace(/[^\w\u4e00-\u9fa5]/g, '').slice(0, 20)
    const h3 = `<h3 id="${id}" class="scroll-mt-24">${titleText}</h3>`
    return bodyRest ? `${h3}\n\n${bodyRest}` : h3
  })
  html = html.replace(/^([一二三四五六七八九十百]+)、(.+)$/gm, (_, num: string, text: string) => {
    // h2 同理做冒号截断
    const m = text.match(/^(.+?)([：:。？?!！])(.*)$/s)
    let titleText: string, bodyRest: string
    if (m) {
      titleText = m[1].trim()
      bodyRest = (m[3]).trim()  // 吞掉连接符 ：。？！
    } else {
      titleText = text.trim()
      bodyRest = ''
    }
    // ⚠️ 编号必须带出去：早期版本把 num 丢掉了，于是「二、每日营养素需求量」
    //    变成无编号的 h2，目录里只剩「一、」，其余章节看起来像没归类的段落。
    const id = 'h-' + `${num}${titleText}`.replace(/[^\w\u4e00-\u9fa5]/g, '').slice(0, 20)
    const h2 = `<h2 id="${id}" class="scroll-mt-24">${num}、${titleText}</h2>`
    return bodyRest ? `${h2}\n\n${bodyRest}` : h2
  })

  // 引用块
  html = html.replace(/^&gt;\s(.+)$/gm, '<blockquote>$1</blockquote>')

  // 列表
  html = html.replace(/^\d+\.\s+(.+)$/gm, '<li>$1</li>')
  html = html.replace(/^[-*]\s+(.+)$/gm, '<li class="ul-item">$1</li>')
  html = html.replace(/(<li[^>]*>.*<\/li>\n?)+/g, (m) => {
    // 中文行动清单在上一步已经自带 <ol class="cn-list">，别在外面再包一层
    // （包了会变成 ol > ol，序号样式落到内层，::before 的中文序号就出不来）
    if (m.includes('data-n=')) return m
    if (m.includes('ul-item')) {
      // 加 md-ul/md-ol：Tailwind preflight 把列表符号重置成 none，
      // 正文必须靠这两个类把 disc/decimal 还回来（样式在 styles/prose.css）
      return '<ul class="md-ul">' + m.replace(/ class="ul-item"/g, '') + '</ul>'
    }
    return '<ol class="md-ol">' + m + '</ol>'
  })

  // 粗体和斜体
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>')

  // 段落化之前，先把"已经成型的块"整体抽出来换成占位符。
  // 否则 `<figure><figcaption/><div class="table-wrap"><table>…` 会被下面的
  // 块级换行规则从内部切开，产生 `<p></div></p>` 这种残片——浏览器会自己纠正，
  // 但渲染出来的 DOM 已经脏了（历史版本里每个表格都会留一个这样的残片）。
  const blocks: string[] = []
  html = html.replace(
    /<figure[\s\S]*?<\/figure>|<div class="table-wrap[\s\S]*?<\/table><\/div>/g,
    (m) => {
      blocks.push(m)
      return `\u0000BLK${blocks.length - 1}\u0000`
    }
  )
  html = html.replace(/(\u0000BLK\d+\u0000)/g, '\n\n$1\n\n')

  // 段落：先强制在块级元素前后插入 \n\n 分隔符，避免 <p> 非法嵌套 <h2>/<h3>/<blockquote> 等
  // （场景：中文编号标题截断后的正文可能与 h3 同行或仅 \n 相隔，导致 split('\n\n') 不拆开）
  html = html
    .replace(/(<(h[1-3]|ul|ol|pre|blockquote|div|table|figure)[^>]*>)/g, '\n\n$1')
    .replace(/(<\/(h[1-3]|ul|ol|pre|blockquote|div|table|figure)>)/g, '$1\n\n')
    // 清理连续 3+ 换行 -> 只保留 2 个
    .replace(/\n{3,}/g, '\n\n');

  html = html.split('\n\n').map(block => {
    // 占位符以 \u0000 开头，不是 '<'，必须和块级标签分开判
    if (block.match(/^(?:\u0000BLK|<(?:h[1-3]|ul|ol|pre|blockquote|div|table|figure))/)) return block
    if (block.trim() === '') return ''
    return `<p>${block.replace(/\n/g, '<br>')}</p>`
  }).join('\n')

  // 占位符换回真正的块
  html = html.replace(/\u0000BLK(\d+)\u0000/g, (_, i: string) => blocks[Number(i)] ?? '')

  return html
}

// ===== 术语自动链接 + 引用角标 =====
export function linkTermsAndRefs(html: string, options: { refs?: boolean } = {}): string {
  // 1. 将 [1] [2] 等引用标记转为可点击角标（{ refs: false } 时交给调用方自己处理，
  //    展厅用的是 <sup class="cite">，需要和自己的样式一致）
  if (options.refs !== false) {
    html = html.replace(/[\[［]\s*(\d+)\s*[\]］]/g, (_, n) => {
      return `<sup class="cite-badge" data-ref="${n}" onclick="document.getElementById('ref-${n}')?.scrollIntoView({behavior:'smooth',block:'center'})">[${n}]</sup>`
    })
  }

  // 2. 用 DOM 扫描文本节点，包裹 GLOSSARY 术语（每篇内容仅标记术语首次出现）
  const firstOccurrence = new Set<string>()
  const tempDiv = document.createElement('div')
  tempDiv.innerHTML = html
  walkAndWrapTerms(tempDiv, firstOccurrence)
  return tempDiv.innerHTML
}

/** 正则转义 */
function escapeRe(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 术语匹配模式：三种写法都要命中，按"越长越优先"排列。
 *
 * 1. 中文（缩写）—— 「血糖生成指数（GI）」
 * 2. 中文全称     —— 「血糖生成指数」
 * 3. 裸缩写       —— 正文里直接写「GI 值」
 *
 * 第 3 条是补的：原实现只按中文名建模式，于是「GI」「CGM」这类裸缩写
 * **永远不会被标记**（它们只是 alias），而缩写恰恰是正文里更常见的写法 ——
 * 结果就是词典里有词条、正文里点不到。
 *
 * 纯 ASCII 缩写加前后边界：避免 GLP-1 命中 GL、GIP 命中 GI。
 */
/** 纯 ASCII 写法要加边界，否则 GLP-1 会命中 GL、GIP 会命中 GI */
function asciiBoundary(text: string): string {
  return /^[A-Za-z0-9-]+$/.test(text) ? `(?<![A-Za-z0-9])${text}(?![A-Za-z0-9])` : text
}

/**
 * 一个写法在正文里的匹配模式。
 *
 * variant 是正文里可能出现的具体写法（规范名，或 aka 里的「坏胆固醇」这类俗名）。
 * 只有规范名才展开成三种形式：中文（缩写）/ 中文全称 / 裸缩写——
 * aka 就是替身，再带上缩写会重复匹配同一段文字。
 */
function buildTermPattern(variant: string, isCanonical: boolean, alias?: string): RegExp {
  const v = escapeRe(variant)
  if (!isCanonical || !alias) return new RegExp(asciiBoundary(v))
  const a = escapeRe(alias)
  const parts = [`${v}[（(]${a}[）)]`, v]
  if (/^[A-Za-z0-9-]+$/.test(alias)) parts.push(`(?<![A-Za-z0-9])${a}(?![A-Za-z0-9])`)
  return new RegExp(parts.join('|'))
}

function walkAndWrapTerms(node: Node, firstOccurrence: Set<string>) {
  const children = Array.from(node.childNodes)
  for (const child of children) {
    if (child.nodeType === Node.TEXT_NODE) {
      const text = child.textContent || ''
      if (text.length < 2) continue
      const parentTag = (child.parentElement?.tagName || '').toLowerCase()
      if (['script', 'style', 'code', 'pre', 'sup', 'a'].includes(parentTag)) continue

      let replaced = text
      const replacements: { term: string; html: string; placeholder: string }[] = []
      let keepIdx = 0
      const keepGuard = new Map<string, string>()

      // 否定/限制前缀保护：术语前紧邻「不」「非」等限制词时，整个复合词不打标，
      // 避免子串误命中。例如「不饱和脂肪酸」不能命中「饱和脂肪酸」词条。
      // 仅当「不/非」+术语不构成更长 GLOSSARY 术语时才保护，
      // 从而不影响「多不饱和脂肪酸」等合法词条。
      // 如需扩展前缀（如「无」「反」），在 NEG_PREFIX 中追加即可。
      const NEG_PREFIX = '不非'
      const negGuard = new Map<string, string>()
      let negIdx = 0
      const negPattern = new RegExp(`[${NEG_PREFIX}](${TERM_MATCH_KEYS.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'g')
      const negHits: { index: number; length: number; full: string }[] = []
      let negMatch: RegExpExecArray | null
      while ((negMatch = negPattern.exec(replaced)) !== null) {
        const full = negMatch[0]
        const idx = negMatch.index
        const prev = idx > 0 ? replaced[idx - 1] : ''
        // 前缀+复合词若构成更长术语（如 多+不饱和脂肪酸=多不饱和脂肪酸），不保护
        if (prev && TERM_MATCH_KEYS.some(k => k === prev + full)) continue
        negHits.push({ index: idx, length: full.length, full })
      }
      // 从后往前替换，避免索引偏移
      for (let i = negHits.length - 1; i >= 0; i--) {
        const h = negHits[i]
        const ph = `\x00NEG${negIdx++}\x00`
        negGuard.set(ph, h.full)
        replaced = replaced.slice(0, h.index) + ph + replaced.slice(h.index + h.length)
      }

      // 按「写法」遍历而不是按「词条」遍历：改叫法也要能命中
      // （正文里写的是「坏胆固醇」，词条名却是「低密度脂蛋白胆固醇」）。
      // data-term 一律写规范名，否则点进去术语库找不到人。
      for (const variant of TERM_MATCH_KEYS) {
        const term = TERM_MATCH_MAP[variant]
        const entry = GLOSSARY[term]
        if (!entry) continue

        // 该词条已经标过首次出现：剩下的同名写法要保护起来。
        // 否则「坏胆固醇」里的「胆固醇」会被更短的词条吃掉——
        // 读者点开的"胆固醇"其实属于另一个概念。
        if (firstOccurrence.has(term)) {
          if (variant.length >= 3 && replaced.includes(variant)) {
            const g = buildTermPattern(variant, variant === term, entry.alias)
            replaced = replaced.replace(
              new RegExp(g.source, 'g'),
              m => {
                const ph = `\x00KEEP${keepIdx++}\x00`
                keepGuard.set(ph, m)
                return ph
              }
            )
          }
          continue
        }

        const pattern = buildTermPattern(variant, variant === term, entry.alias)
        const match = replaced.match(pattern)
        if (!match) continue

        const matchedText = match[0]
        const placeholder = `\x00TERM${replacements.length}\x00`
        // tabindex/role：术语提示原本只能鼠标悬停，键盘与读屏用户完全够不到。
        // aria-label 用「显示出来的文字」而不是中文全称 —— 正文里写的是 "GI"，
        // 读屏念「术语：GI」才对得上眼睛看到的。
        const replacementHtml =
          `<span class="term-mark" data-term="${term}" tabindex="0" role="button"`
          + ` aria-label="术语：${matchedText}，按回车查看释义">${matchedText}</span>`
        replaced = replaced.replace(pattern, placeholder)
        replacements.push({ term, html: replacementHtml, placeholder })
        firstOccurrence.add(term)
      }

      if (replacements.length > 0 || negGuard.size > 0 || keepGuard.size > 0) {
        replacements.forEach(r => {
          replaced = replaced.replace(r.placeholder, r.html)
        })
        negGuard.forEach((full, ph) => {
          replaced = replaced.replace(ph, full)
        })
        keepGuard.forEach((full, ph) => {
          replaced = replaced.replace(ph, full)
        })
        const span = document.createElement('span')
        span.innerHTML = replaced
        node.replaceChild(span, child)
      }
    } else if (child.nodeType === Node.ELEMENT_NODE) {
      const tag = (child as HTMLElement).tagName.toLowerCase()
      if (!['script', 'style', 'code', 'pre', 'sup'].includes(tag)) {
        walkAndWrapTerms(child, firstOccurrence)
      }
    }
  }
}
