/**
 * 公开端逐段证据（docs/212 §5）
 *
 * 后端 `article.evidenceJson` 里每条记录对应一句"需要证据的结论"：
 *   { paragraph_id, section, text, views, source: { reference, pmid, doi,
 *     tier, tier_label, fragment, fragment_sha256 },
 *     verdict, clinical_review_complete }
 *
 * 本工具只做三件事：
 *   1. 解析并校验后端返回的字段（缺字段就明说，不编造来源）；
 *   2. 把等级映射成"可用于对外引用 / 仅内部参考"两档展示口径；
 *   3. 在已渲染的正文 DOM 里，把证据块挂到对应段落后面；
 *      找不到对应段落的条目进入文末证据附录，绝不静默丢弃。
 *
 * 不做的事：不从文末参考文献倒推逐段出处，不把"机器绑定"写成"审核通过"。
 */

export interface PublicEvidenceSource {
  reference: string
  pmid: string
  doi: string
  tier: string
  tierLabel: string
  fragment: string
  fragmentSha256: string
}

export interface PublicEvidenceItem {
  paragraphId: string
  section: string
  text: string
  views: string[]
  source: PublicEvidenceSource
  verdict: string
  clinicalReviewComplete: boolean
}

export type TierAccess = 'public' | 'internal'

/**
 * 与 `ai_service/config/knowledge_source_policy.json` 的
 * `usages.public_citation.allowed_tiers` 对齐：只有 A/B 可作为对外引用。
 * 后端 `publicEvidence()` 目前不返回 `public_citation_allowed`，
 * 因此这里按同一份政策做展示映射；未知等级一律 fail-closed 到"仅内部参考"。
 */
export const PUBLIC_CITATION_TIERS = new Set(['A_official', 'B_peer_reviewed'])

export function tierAccessOf(tier: unknown): TierAccess {
  return PUBLIC_CITATION_TIERS.has(String(tier || '').trim()) ? 'public' : 'internal'
}

export function tierAccessLabel(tier: unknown): string {
  return tierAccessOf(tier) === 'public' ? '可用于对外引用' : '仅内部参考'
}

export interface EvidenceLink {
  href: string
  label: string
  external: boolean
}

function textOf(value: unknown): string {
  return value == null ? '' : String(value).trim()
}

function referenceNumber(reference: string): number {
  const m = reference.match(/\d{1,3}/)
  return m ? Number(m[0]) : 0
}

/** 优先 PubMed（PMID）→ DOI → 文末参考文献锚点 */
export function evidenceLinkOf(source: PublicEvidenceSource): EvidenceLink {
  const pmid = textOf(source.pmid)
  if (/^\d+$/.test(pmid)) {
    return { href: `https://pubmed.ncbi.nlm.nih.gov/${pmid}/`, label: 'PubMed', external: true }
  }
  const doi = textOf(source.doi)
  if (doi) {
    // DOI 里的 "/" 不编码，其余字符编码，避免把合法 DOI 变成无法解析的形式
    const path = doi.split('/').map(seg => encodeURIComponent(seg)).join('/')
    return { href: `https://doi.org/${path}`, label: 'DOI', external: true }
  }
  const n = referenceNumber(source.reference)
  return n
    ? { href: `#ref-${n}`, label: `文末 [${n}]`, external: false }
    : { href: '#refs', label: '文末参考文献', external: false }
}

/**
 * 来源名称：优先用文末参考文献的完整条目（后端公开证据不返回 title），
 * 其次 PMID / DOI，最后退回编号。返回空串时由调用方显示"来源 [n]"。
 */
export function sourceNameOf(source: PublicEvidenceSource, sources: string[]): string {
  const n = referenceNumber(source.reference)
  const raw = n > 0 ? textOf(sources[n - 1]) : ''
  if (raw) return raw.replace(/^\[\d{1,3}\]\s*/, '')
  const pmid = textOf(source.pmid)
  if (pmid) return `PubMed ${pmid}`
  const doi = textOf(source.doi)
  if (doi) return `DOI ${doi}`
  return ''
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

/**
 * 解析 `evidenceJson`。接受 JSON 字符串或已解析数组。
 * 只跳过"连编号/正文都没有"的行；字段缺失时保留条目并由展示层明说缺什么。
 */
export function parsePublicEvidence(raw: unknown): PublicEvidenceItem[] {
  let data: unknown = raw
  if (typeof raw === 'string') {
    if (!raw.trim()) return []
    try {
      data = JSON.parse(raw)
    } catch {
      return []
    }
  }
  if (!Array.isArray(data)) return []

  const out: PublicEvidenceItem[] = []
  for (const row of data) {
    if (!row || typeof row !== 'object') continue
    const r = row as Record<string, unknown>
    const sourceRaw = r.source
    if (!sourceRaw || typeof sourceRaw !== 'object') continue
    const s = sourceRaw as Record<string, unknown>
    const reference = textOf(s.reference)
    const text = textOf(r.text)
    if (!reference || !text) continue
    out.push({
      paragraphId: textOf(r.paragraph_id),
      section: textOf(r.section),
      text,
      views: asArray(r.views).map(v => textOf(v)).filter(Boolean),
      source: {
        reference,
        pmid: textOf(s.pmid),
        doi: textOf(s.doi),
        tier: textOf(s.tier),
        tierLabel: textOf(s.tier_label) || textOf(s.tierLabel) || textOf(s.tier),
        fragment: textOf(s.fragment),
        fragmentSha256: textOf(s.fragment_sha256) || textOf(s.fragmentSha256)
      },
      verdict: textOf(r.verdict),
      clinicalReviewComplete: r.clinical_review_complete === true
    })
  }
  return out
}

/** 机器绑定结论只写"待人工复核"，不出现 approved 字样 */
export function verdictLabel(item: PublicEvidenceItem): string {
  if (item.verdict === 'machine_bound_pending_human_review') return '机器已绑定 · 待人工复核'
  return item.verdict || ''
}

export function shortSha256(value: string): string {
  return value ? `${value.slice(0, 12)}…` : ''
}

const VIEW_LABELS: Record<string, string> = { short: '短篇', medium: '中篇', long: '长篇' }

export function viewLabel(view: string): string {
  return VIEW_LABELS[view] || view
}

function normalize(value: string): string {
  return (value || '')
    .replace(/<[^>]*>/g, '')
    .replace(/[\s\u3000]+/g, '')
    .replace(/[*_`~]/g, '')
    .replace(/[“”]/g, '"')
    .replace(/[‘’]/g, "'")
}

const BLOCK_SELECTOR = 'p, li, blockquote, td'

function containsSentence(blockText: string, sentence: string): boolean {
  const haystack = normalize(blockText)
  const needle = normalize(sentence)
  if (!haystack || !needle) return false
  if (haystack.includes(needle)) return true
  // 句子被行内标签切散或长度被截断时，用前 24 个字符做保守定位
  return needle.length > 24 && haystack.includes(needle.slice(0, 24))
}

/**
 * 是否需要在段落后面标「该段未绑定来源」。
 *
 * 只排除标题、图表说明、表格单元和过短的导航句；不做"这段看起来不需要来源"
 * 的主观豁免 —— 后端没有暴露"哪些段落应当有证据"，漏标才是真正的问题。
 */
function shouldMarkUnbound(block: Element): boolean {
  if (block.tagName !== 'P' && block.tagName !== 'LI') return false
  return (block.textContent || '').trim().length >= 8
}

export interface EvidenceDecoration {
  html: string
  bound: number
  unboundParagraphs: number
  /** 在正文中找不到对应段落的证据，统一放进文末附录 */
  unmatched: PublicEvidenceItem[]
}

function appendAfter(doc: Document, block: Element, node: Element): void {
  if (block.tagName === 'LI') {
    block.appendChild(node)
    return
  }
  const parent = block.parentNode
  if (!parent) return
  parent.insertBefore(node, block.nextSibling)
}

function makeEl(doc: Document, tag: string, className: string, text?: string): HTMLElement {
  const el = doc.createElement(tag)
  el.className = className
  if (text != null) el.textContent = text
  return el
}

function buildEvidenceBlock(
  doc: Document,
  items: PublicEvidenceItem[],
  sources: string[],
  showClaim = false
): HTMLElement {
  const box = makeEl(doc, 'div', 'evi')
  box.setAttribute('role', 'note')
  box.setAttribute('aria-label', '本段结论的来源与等级')

  const head = makeEl(doc, 'div', 'evi-head')
  head.appendChild(makeEl(doc, 'span', 'evi-title', '来源绑定'))
  const verdicts = Array.from(new Set(items.map(verdictLabel).filter(Boolean)))
  if (verdicts.length) head.appendChild(makeEl(doc, 'span', 'evi-verdict', verdicts.join(' · ')))
  box.appendChild(head)

  for (const item of items) {
    const row = makeEl(doc, 'div', 'evi-item')

    const line = makeEl(doc, 'div', 'evi-line')
    line.appendChild(makeEl(doc, 'span', 'evi-ref', `[${referenceNumber(item.source.reference) || item.source.reference}]`))

    const link = evidenceLinkOf(item.source)
    const name = sourceNameOf(item.source, sources) || `来源 [${referenceNumber(item.source.reference) || item.source.reference}]`
    const a = doc.createElement('a')
    a.className = 'evi-name'
    a.href = link.href
    a.textContent = name
    if (link.external) {
      a.target = '_blank'
      a.rel = 'noopener noreferrer'
    } else {
      // 展厅是 hash 路由，裸 #ref-n 会被当成路由跳转；交给页面委托滚动到文末
      a.dataset.ref = String(referenceNumber(item.source.reference))
    }
    line.appendChild(a)

    const open = doc.createElement('a')
    open.className = 'evi-open'
    open.href = link.href
    open.textContent = `${link.label} ↗`
    if (link.external) {
      open.target = '_blank'
      open.rel = 'noopener noreferrer'
    } else {
      open.dataset.ref = String(referenceNumber(item.source.reference))
    }
    line.appendChild(open)
    row.appendChild(line)

    const meta = makeEl(doc, 'div', 'evi-meta')
    const access = tierAccessOf(item.source.tier)
    meta.appendChild(
      makeEl(doc, 'span', `evi-tier evi-tier--${access}`, `${item.source.tierLabel} · ${tierAccessLabel(item.source.tier)}`)
    )
    meta.appendChild(
      makeEl(
        doc,
        'span',
        `evi-review evi-review--${item.clinicalReviewComplete ? 'done' : 'pending'}`,
        item.clinicalReviewComplete ? '临床复核：已完成' : '临床复核：未完成'
      )
    )
    if (item.views.length) meta.appendChild(makeEl(doc, 'span', 'evi-views', `适用篇幅：${item.views.map(viewLabel).join(' / ')}`))
    if (item.section) meta.appendChild(makeEl(doc, 'span', 'evi-section', `位置：${item.section}`))
    row.appendChild(meta)

    if (showClaim && item.text) {
      const claim = makeEl(doc, 'p', 'evi-claim')
      claim.appendChild(makeEl(doc, 'span', 'evi-claim-label', '绑定结论'))
      claim.appendChild(makeEl(doc, 'span', 'evi-claim-text', item.text))
      row.appendChild(claim)
    }

    if (item.source.fragment) {
      const quote = makeEl(doc, 'blockquote', 'evi-frag')
      quote.appendChild(makeEl(doc, 'span', 'evi-frag-label', '原文片段'))
      quote.appendChild(makeEl(doc, 'span', 'evi-frag-text', item.source.fragment))
      row.appendChild(quote)
    } else {
      row.appendChild(makeEl(doc, 'p', 'evi-missing', '后端未提供原文片段，无法在此核对。'))
    }

    if (item.source.fragmentSha256) {
      const hash = makeEl(
        doc,
        'span',
        'evi-hash',
        `片段指纹 ${shortSha256(item.source.fragmentSha256)}`
      )
      hash.title = item.source.fragmentSha256
      row.appendChild(hash)
    }

    box.appendChild(row)
  }
  return box
}

function buildUnboundMarker(doc: Document): HTMLElement {
  const box = makeEl(doc, 'div', 'evi-unbound')
  box.setAttribute('role', 'note')
  box.appendChild(makeEl(doc, 'span', 'evi-unbound-title', '该段未绑定来源'))
  box.appendChild(
    makeEl(
      doc,
      'span',
      'evi-unbound-hint',
      '本段没有可展示的来源绑定，不能按已核实内容引用。'
    )
  )
  return box
}

/**
 * 把证据块注入正文 HTML。
 *
 * 匹配方式：按证据里的原文句子在渲染后的段落文本中查找。
 * 同段多条证据合并成一个块；找不到段落的条目进入文末附录。
 * 未命中任何证据、但含数字/引用/结论信号的段落，追加「该段未绑定来源」。
 */
export function decorateBodyWithEvidence(
  rawHtml: string,
  evidence: PublicEvidenceItem[],
  sources: string[],
  lengthType: string
): EvidenceDecoration {
  const rows = evidence.filter(
    item => !item.views.length || item.views.includes(lengthType)
  )
  if (typeof DOMParser === 'undefined' || !rawHtml) {
    return { html: rawHtml, bound: rows.length, unboundParagraphs: 0, unmatched: [] }
  }

  const doc = new DOMParser().parseFromString(`<div id="__evi_root">${rawHtml}</div>`, 'text/html')
  const root = doc.getElementById('__evi_root')
  if (!root) return { html: rawHtml, bound: rows.length, unboundParagraphs: 0, unmatched: [] }

  const blocks = Array.from(root.querySelectorAll(BLOCK_SELECTOR))
  const grouped = new Map<Element, PublicEvidenceItem[]>()
  const unmatched: PublicEvidenceItem[] = []

  for (const item of rows) {
    const candidates = blocks.filter(block => containsSentence(block.textContent || '', item.text))
    if (!candidates.length) {
      unmatched.push(item)
      continue
    }
    // 嵌套 li/p 同时命中时，取文本最短的（最贴近这句话的块）
    const target = candidates.reduce((best, cur) =>
      (cur.textContent || '').length < (best.textContent || '').length ? cur : best
    )
    const list = grouped.get(target) || []
    list.push(item)
    grouped.set(target, list)
  }

  let bound = 0
  for (const [block, items] of grouped) {
    appendAfter(doc, block, buildEvidenceBlock(doc, items, sources))
    bound += items.length
  }

  let unboundParagraphs = 0
  for (const block of blocks) {
    if (grouped.has(block)) continue
    if (!shouldMarkUnbound(block)) continue
    appendAfter(doc, block, buildUnboundMarker(doc))
    unboundParagraphs += 1
  }

  if (unmatched.length) {
    const section = makeEl(doc, 'section', 'evi-appendix')
    section.appendChild(makeEl(doc, 'h3', 'evi-appendix-title', '证据条目（未能在正文段落中定位）'))
    section.appendChild(
      makeEl(
        doc,
        'p',
        'evi-appendix-hint',
        '以下来源绑定由后端返回，但正文渲染后没有找到对应句子；原样列出，便于核对。'
      )
    )
    section.appendChild(buildEvidenceBlock(doc, unmatched, sources, true))
    root.appendChild(section)
  }

  return { html: root.innerHTML, bound, unboundParagraphs, unmatched }
}
