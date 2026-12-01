<template>
  <DemoShell :hide-enter="false">
    <div class="wrap">
      <div class="backrow">
        <a class="back" href="#/demo">← 返回展厅</a>
        <a class="back" href="#/demo/specimen">表格与插图样张 →</a>
      </div>

      <div v-if="loading" class="state">正在读取文章…</div>
      <div v-else-if="error" class="state err">{{ error }} <button type="button" @click="load">重新加载</button></div>

      <div v-else-if="article" class="layout">
        <article class="main">
          <div class="kicker">
            <span class="cat">{{ categories.join(' · ') }}</span>
            <span v-if="article.audience" class="aud">{{ article.audience }}</span>
          </div>

          <h1>{{ title }}</h1>
          <p class="stand">{{ summary }}</p>

          <div class="byline">
            <span>{{ article.createdAt }}</span>
            <span>{{ words }} 字</span>
            <span v-if="figures.length">{{ figures.length }} 图</span>
            <span>{{ article.viewsCount }} 阅读</span>
            <span>AI 健康助手</span>
          </div>

          <div class="lenrow">
            <span class="lenlabel">篇幅</span>
            <button
              v-for="s in siblings" :key="s.id"
              class="lenbtn" :class="{ on: s.id === article.id }"
              @click="go(s.id)"
            >{{ LEN_LABEL[s.lengthType] }}<i>{{ s.wordCount }}字</i></button>
            <button class="printbtn" @click="printPage" title="打印 / 导出 PDF">打印 / PDF</button>
          </div>

          <!-- 证据概览：先告诉读者本篇有多少段结论能追到来源，避免"看起来都一样可靠" -->
          <div class="evi-glance">
            <span class="eg-h">来源标注</span>
            <template v-if="evidence.length">
              <span>已绑定 {{ decoration.bound }} 处来源</span>
              <span v-if="decoration.unboundParagraphs" class="eg-warn">· {{ decoration.unboundParagraphs }} 段标注「未绑定来源」</span>
              <span v-if="decoration.unmatched.length">· {{ decoration.unmatched.length }} 条未能在正文定位</span>
            </template>
            <span v-else>本篇没有可展示的逐段来源绑定</span>
          </div>

          <!-- 封面：按分类取图，无登记则整块不渲染（不留灰占位） -->
          <figure v-if="figure" class="hero">
            <img :src="figure.src" :alt="figure.alt" fetchpriority="high" decoding="async" />
            <figcaption>
              <span>{{ figure.caption }}</span>
              <span class="credit">{{ figure.credit }}</span>
            </figcaption>
          </figure>

          <div
            ref="bodyRef"
            class="body"
            v-html="html"
            @click="onBodyClick"
            @mouseover="onTermOver"
            @mouseout="onTermOut"
            @focusin="onTermOver"
            @focusout="onTermOut"
            @scroll.passive="hideTerm"
          ></div>

          <section v-if="sources.length" class="refs">
            <h3>参考文献</h3>
            <ol>
              <li v-for="(s, i) in sources" :id="`ref-${i + 1}`" :key="i">{{ s }}</li>
            </ol>
          </section>

          <section class="evi-note">
            <h3>关于来源标注</h3>
            <p>
              「可用于对外引用」表示来源等级为官方/标准原件或同行评议文献，可作为对外引用；
              「仅内部参考」表示该来源只能用于辅助解释，不能当作对外引用依据。
              正文中没有绑定来源的段落会单独标注「该段未绑定来源」，不与已绑定段落混同。
            </p>
            <p>
              来源绑定由后端按原文片段机器核对，只证明来源中出现过对应数值或表述，
              不等于人工审核通过，也不代表结论适用于所有人。营养科普不替代个体化医疗建议。
            </p>
          </section>

        <!-- 术语悬浮卡：替身放在正文外，避免被 .body 的排版规则影响 -->
        <div
          v-if="termPop.show"
          class="term-pop"
          :style="{ left: termPop.x + 'px', top: termPop.y + 'px' }"
          role="tooltip"
          @mouseenter="cancelHideTerm"
          @mouseleave="hideTerm"
        >
          <p class="tp-h">{{ termPop.term }}<i v-if="termPop.alias">{{ termPop.alias }}</i></p>
          <p class="tp-d">{{ termPop.def }}</p>
          <button class="tp-more" @click="goTerm(termPop.term)">查看术语卡 →</button>
        </div>
        </article>

        <aside class="rail">
          <div class="progress"><i :style="{ width: progress + '%' }"></i></div>

          <div class="rail-block">
            <p class="rail-h">目录<span class="rail-count">{{ groups.length }} 节</span></p>
            <div v-for="g in groups" :key="g.id" class="toc-group">
              <button
                class="toc-h2"
                :class="{ on: inGroup(g) }"
                @click="openGroup = g.id; jump(g.id)"
              >
                <span>{{ g.text }}</span>
                <i v-if="g.children.length" class="toc-arrow" :class="{ open: openGroup === g.id }">›</i>
              </button>
              <div v-if="openGroup === g.id && g.children.length" class="toc-sub">
                <button
                  v-for="c in g.children" :key="c.id"
                  class="toc-h3" :class="{ on: activeId === c.id }"
                  @click="jump(c.id)"
                >{{ c.text }}</button>
              </div>
            </div>
            <p v-if="!groups.length" class="rail-empty">（本文无小标题）</p>
          </div>

          <div v-if="terms.length" class="rail-block">
            <p class="rail-h">本篇术语<button class="rail-more" @click="goGlossary">全部 →</button></p>
            <div v-for="t in terms" :key="t.term" class="term">
              <p class="term-h">{{ t.term }}<i v-if="t.alias">{{ t.alias }}</i></p>
              <p class="term-d">{{ t.def }}</p>
            </div>
          </div>

          <div v-if="sources.length" class="rail-block">
            <p class="rail-h">参考文献<span class="rail-count">{{ sources.length }} 条</span></p>
            <button v-for="(s, i) in sources" :key="i" class="ref" @click="jumpRef(i + 1)">
              <b>{{ i + 1 }}</b><span>{{ shortRef(s) }}</span>
            </button>
          </div>
        </aside>
      </div>
    </div>
  </DemoShell>
</template>

<script setup lang="ts">
import { fetchDemoList } from '@/api/demo'
/**
 * 展厅 · 文章详情（公开路由）
 *
 * 排版取向：期刊式。大号宋体标题 + 导语 + 首字下沉 + 1.95 行高的正文，
 * 右侧是一条细目录，正文里的 `## 一、…` 会自动进目录。
 * Markdown 复用 `utils/articleRendering.renderMarkdown`，与站内详情页同一份实现。
 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DemoShell from './DemoShell.vue'
import { renderMarkdown, linkTermsAndRefs, GLOSSARY } from '@/utils/articleRendering'
import { splitTags } from '@/utils/articleTags'
import { articleFigure, inlineFiguresFor, injectFigures } from '@/utils/articleMedia'
import { useTableColumnHighlight } from '@/composables/useTableColumnHighlight'
import { decorateBodyWithEvidence, parsePublicEvidence } from '@/utils/articleEvidence'

interface Row {
  id: number
  title: string
  topic: string
  topicGroupId: string
  lengthType: 'short' | 'medium' | 'long'
  category?: string
  audience?: string
  summary?: string
  summaryShort?: string
  summaryMedium?: string
  summaryLong?: string
  content?: string
  contentShort?: string
  contentMedium?: string
  contentLong?: string
  wordCount?: number
  sourcesJson?: string
  /** 公开端逐段证据（docs/212 §5）：JSON 数组字符串 */
  evidenceJson?: string
  viewsCount?: number
  createdAt?: string
}

const route = useRoute()
const router = useRouter()
const all = ref<Row[]>([])
const loading = ref(true)
const error = ref('')
// 正文容器：表格列高亮挂在这里（v-html 内容不能逐个绑事件）
const bodyRef = ref<HTMLElement | null>(null)
useTableColumnHighlight(bodyRef)

const LEN_LABEL: Record<string, string> = { short: '速读卡', medium: '深度文', long: '综述文' }
const LEN_ORDER = ['short', 'medium', 'long']

const article = computed(() => {
  const id = Number(route.params.id)
  return all.value.find(a => a.id === id) || null
})

const siblings = computed(() => {
  if (!article.value) return []
  return all.value
    .filter(a => a.topicGroupId === article.value!.topicGroupId)
    .sort((x, y) => LEN_ORDER.indexOf(x.lengthType) - LEN_ORDER.indexOf(y.lengthType))
})

const title = computed(() => (article.value?.title || '').replace(/【.+】$/, ''))
const categories = computed(() => splitTags(article.value?.category))
const figure = computed(() => articleFigure(article.value?.category))

const summary = computed(() => {
  const a = article.value
  if (!a) return ''
  if (a.lengthType === 'short') return a.summaryShort || a.summary || ''
  if (a.lengthType === 'long') return a.summaryLong || a.summary || ''
  return a.summaryMedium || a.summary || ''
})

const body = computed(() => {
  const a = article.value
  if (!a) return ''
  if (a.lengthType === 'short') return a.contentShort || a.content || ''
  if (a.lengthType === 'long') return a.contentLong || a.content || ''
  return a.contentMedium || a.content || ''
})

// 正文配图：张数由篇幅决定（速读卡 0 / 深度文 1 / 综述文 2），位置由主题登记表决定
const figures = computed(() => inlineFiguresFor(article.value?.topic, article.value?.lengthType))
const bodyWithFigures = computed(() => injectFigures(body.value, figures.value))

/**
 * Markdown → HTML → 角标化 → 分节嵌套。
 *
 * 为什么要做 DOM 分节（而不是只靠 CSS 字号）：
 * 「一级 / 二级 / 三级」如果没有结构性容器，就没法表达"哪段属于哪节"。
 * 这里把 h2 包成 `<section class="chap">`、h3 包成 `<div class="sect">`，
 * 让 CSS 能用缩进 + 左侧细线表达层级，而不是只靠字号大小猜。
 */
function nestSections(raw: string): string {
  if (typeof DOMParser === 'undefined' || !raw) return raw
  const doc = new DOMParser().parseFromString(`<div id="__root">${raw}</div>`, 'text/html')
  const root = doc.getElementById('__root')
  if (!root) return raw

  const out = doc.createElement('div')
  let chap: HTMLElement | null = null
  let sect: HTMLElement | null = null

  const makeAnchor = (id: string) => {
    const a = doc.createElement('button')
    a.className = 'anchor'
    a.setAttribute('data-anchor', id)
    a.setAttribute('aria-label', '复制本节链接')
    a.textContent = '#'
    return a
  }

  for (const node of Array.from(root.childNodes)) {
    const el = node as HTMLElement
    if (node.nodeType === 1 && el.tagName === 'H2') {
      chap = doc.createElement('section')
      chap.className = 'chap'
      out.appendChild(chap)
      sect = null
      // 「一、标题」→ 数字单独成列，标题文字回正文位置
      const m = (el.textContent || '').match(/^([一二三四五六七八九十百]+)、\s*(.+)$/)
      if (m) {
        const num = doc.createElement('span')
        num.className = 'chap-num'
        num.textContent = m[1]
        el.textContent = m[2]
        el.insertBefore(num, el.firstChild)
      }
      el.setAttribute('data-title', (m ? m[2] : el.textContent || '').trim())
      el.appendChild(makeAnchor(el.id))
      chap.appendChild(el)
      continue
    }
    if (node.nodeType === 1 && el.tagName === 'H3') {
      if (!chap) { chap = doc.createElement('section'); chap.className = 'chap'; out.appendChild(chap) }
      sect = doc.createElement('div')
      sect.className = 'sect'
      el.setAttribute('data-title', (el.textContent || '').trim())
      el.appendChild(makeAnchor(el.id))
      sect.appendChild(el)
      chap.appendChild(sect)
      continue
    }
    // 配图属于整章，不属于最后一个二级小节：直接挂到章上，
    // 否则图会继承 .sect 的缩进和左侧竖线（图片被缩进 18px，还挂着一条小节的线）。
    if (node.nodeType === 1 && el.tagName === 'FIGURE') {
      if (!chap) { chap = doc.createElement('section'); chap.className = 'chap'; out.appendChild(chap) }
      chap.appendChild(node)
      continue
    }
    ;(sect || chap || out).appendChild(node)
  }
  return out.innerHTML
}

const bodyHtml = computed(() =>
  nestSections(
    linkTermsAndRefs(
      renderMarkdown(bodyWithFigures.value, { figureCredit: '示意图 · AI 生成' }),
      { refs: false }   // 引用角标由展厅自己转，样式和站内不同
    ).replace(/\[(\d{1,2})\]/g, '<sup class="cite">[$1]</sup>')
  )
)

/**
 * 逐段来源证据（docs/212 §5）。
 *
 * 后端 `evidenceJson` 为空时不做任何"从参考文献倒推"的补全；
 * 有证据的段落在段落后面追加来源块，其余正文段落显式标注「该段未绑定来源」，
 * 两者不能长得一样。
 */
const evidence = computed(() => parsePublicEvidence(article.value?.evidenceJson))

const decoration = computed(() =>
  decorateBodyWithEvidence(
    bodyHtml.value,
    evidence.value,
    sources.value,
    article.value?.lengthType || 'medium'
  )
)

const html = computed(() => decoration.value.html)

/**
 * 术语悬浮卡
 *
 * 术语本身在正文里是绿色的下划线（.term-mark），鼠标移上去出释义卡，
 * 点击跳到术语库。三条交互都要照顾：
 *   - 鼠标：mouseover/mouseout 有 140ms 延迟，否则从词移向卡片时会闪
 *   - 键盘：focusin/focusout 同一套逻辑，读屏用户 Tab 到词上也能看
 *   - 滚动：一滚就关，否则卡片会飘在别处
 */
const termPop = reactive({ show: false, term: '', alias: '', def: '', x: 0, y: 0 })
let hideTimer: number | undefined

function scheduleHideTerm() {
  if (hideTimer) window.clearTimeout(hideTimer)
  hideTimer = window.setTimeout(() => { termPop.show = false; hideTimer = undefined }, 140)
}
function cancelHideTerm() {
  if (hideTimer) { window.clearTimeout(hideTimer); hideTimer = undefined }
}
function hideTerm() {
  cancelHideTerm()
  termPop.show = false
}

function onTermOver(e: Event) {
  const el = (e.target as HTMLElement)?.closest?.('.term-mark') as HTMLElement | null
  if (!el) return
  cancelHideTerm()
  const key = el.getAttribute('data-term') || ''
  const entry = GLOSSARY[key]
  if (!entry) return
  if (termPop.show && termPop.term === key) return

  const r = el.getBoundingClientRect()
  const width = 300
  const x = Math.min(Math.max(12, r.left + r.width / 2 - width / 2), window.innerWidth - width - 12)
  termPop.show = true
  termPop.term = key
  termPop.alias = entry.alias || ''
  termPop.def = entry.def
  termPop.x = x
  termPop.y = r.bottom + 8
}

function onTermOut(e: Event) {
  const to = (e as MouseEvent).relatedTarget as HTMLElement | null
  // 移到卡片里不算离开（卡片上有"查看术语卡"按钮）
  if (to && (to.closest?.('.term-mark') || to.closest?.('.term-pop'))) return
  scheduleHideTerm()
}

function goTerm(name: string) {
  hideTerm()
  router.push({ path: '/demo/glossary', query: { t: name } })
}

function goGlossary() {
  router.push('/demo/glossary')
}

/** 点击标题旁的 # → 复制带 ?h= 的链接（hash 路由下用 query 承载锚点，避免和路由冲突） */
async function onBodyClick(e: MouseEvent) {
  const t = e.target as HTMLElement
  // 证据块的文末来源是 hash 路由下的裸锚点，拦下来滚动到参考文献，别跳路由
  const refLink = t?.closest?.('.evi-name[data-ref], .evi-open[data-ref]') as HTMLElement | null
  if (refLink) {
    e.preventDefault()
    const n = Number(refLink.getAttribute('data-ref') || 0)
    if (n > 0) jumpRef(n)
    return
  }
  if (t?.classList?.contains('term-mark')) {
    goTerm(t.getAttribute('data-term') || '')
    return
  }
  if (!t || !t.classList?.contains('anchor')) return
  const id = t.getAttribute('data-anchor') || ''
  if (!id) return
  const url = `${location.origin}${location.pathname}#/demo/article/${article.value?.id}?h=${id}`
  const flash = () => {
    t.textContent = '✓'
    t.classList.add('ok')
    setTimeout(() => { t.textContent = '#'; t.classList.remove('ok') }, 1600)
  }
  try {
    await navigator.clipboard.writeText(url)
    flash()
  } catch {
    window.prompt('复制本节链接', url)
  }
}
/** 打印 / 导出 PDF：样式走 styles/print.css（目录栏、篇幅切换、锚点按钮都不打印） */
function printPage() {
  window.print()
}

const words = computed(() => {
  const a = article.value
  if (!a) return 0
  return a.wordCount || (body.value.replace(/[^\u4e00-\u9fa5]/g, '').length)
})

const sources = computed<string[]>(() => {
  try {
    const v = JSON.parse(article.value?.sourcesJson || '[]')
    return Array.isArray(v) ? v : []
  } catch { return [] }
})

interface TocGroup { id: string; text: string; children: { id: string; text: string }[] }

/**
 * 解码 HTML 实体。
 *
 * `data-title` 是属性，序列化进 html 字符串时 `"` 会变成 `&quot;`。
 * 目录再把这个属性值当**纯文本**渲染，就会原样显示 `&quot;` ——
 * 正文用的是 ASCII 引号时必然出现（实测标题「先分清"全天总量"和"额外补充"」）。
 */
function decodeEntities(s: string): string {
  if (!s || s.indexOf('&') < 0) return s
  const el = document.createElement('textarea')
  el.innerHTML = s
  return el.value
}

/**
 * 目录只做两级：h2（章）常驻，h3（节）挂在当前章下面展开。
 * h4 及更深在渲染时已被并入 h3，不再单独出现在目录里——
 * 目录的职责是"让人知道自己在哪、能快速跳"，不是把正文结构复述一遍。
 */
const groups = computed<TocGroup[]>(() => {
  const out: TocGroup[] = []
  const re = /<h([23])([^>]*)>([\s\S]*?)<\/h\1>/g
  let m: RegExpExecArray | null
  while ((m = re.exec(html.value)) !== null) {
    const level = Number(m[1])
    const attrs = m[2]
    const id = (attrs.match(/id="([^"]+)"/) || [])[1] || ''
    // data-title 是分节时写下的干净标题（不含章节序号、不含 # 按钮），优先用它
    const rawTitle = (attrs.match(/data-title="([^"]*)"/) || [])[1]
    const text = decodeEntities(rawTitle || m[3].replace(/<[^>]*>/g, ''))
      .replace(/^[一二三四五六七八九十百]+、/, '')
      .trim()
    if (!text || !id) continue
    if (level === 2) out.push({ id, text, children: [] })
    else if (out.length) out[out.length - 1].children.push({ id, text })
  }
  return out
})

const activeId = ref('')
const openGroup = ref('')
const progress = ref(0)

const inGroup = (g: TocGroup) =>
  activeId.value === g.id || g.children.some(c => c.id === activeId.value)

function jump(id: string) {
  const el = document.getElementById(id)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

/** 参考文献在文末，点右栏条目滚过去并闪一下 */
function jumpRef(n: number) {
  const el = document.getElementById(`ref-${n}`)
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  el.classList.add('flash')
  setTimeout(() => el.classList.remove('flash'), 1200)
}

/** 参考文献太长会把右栏撑爆，取前 34 字 */
function shortRef(s: string) {
  const t = s.replace(/^\[\d+\]\s*/, '')
  return t.length > 34 ? t.slice(0, 34) + '…' : t
}

/**
 * 本篇术语：从正文里挑出命中的术语，最多 4 条。
 * 站内详情页是悬停下划线提示，这里改成"右栏常驻小词典"——
 * 演示场景没有交互前置动作，读者扫一眼就知道这篇在讲什么概念。
 */
const terms = computed(() => {
  const text = body.value
  const hit = Object.keys(GLOSSARY)
    .filter(k => text.includes(k))
    .slice(0, 4)
  return hit.map(k => ({ term: k, alias: GLOSSARY[k].alias || '', def: GLOSSARY[k].def }))
})

/* 滚动跟随：取最后一个越过阈值(140px)的标题作为当前章节，同时算阅读进度 */
function onScroll() {
  const heads: HTMLElement[] = []
  for (const g of groups.value) {
    const h2 = document.getElementById(g.id)
    if (h2) heads.push(h2)
    for (const c of g.children) {
      const h3 = document.getElementById(c.id)
      if (h3) heads.push(h3)
    }
  }
  let cur = ''
  for (const el of heads) {
    if (el.getBoundingClientRect().top <= 140) cur = el.id
  }
  if (cur && cur !== activeId.value) {
    activeId.value = cur
    const g = groups.value.find(x => x.id === cur || x.children.some(c => c.id === cur))
    if (g && openGroup.value !== g.id) openGroup.value = g.id
  }
  // 页面还在最顶部（没有任何标题越过阈值）时，默认展开第一章并把第一章标为当前，
  // 否则右栏只剩一排没有下级的标题，读者以为这篇没有小节
  if (!cur && groups.value.length) {
    if (!activeId.value) activeId.value = groups.value[0].id
    if (!openGroup.value) openGroup.value = groups.value[0].id
  }
  const doc = document.documentElement
  const total = doc.scrollHeight - doc.clientHeight
  progress.value = total > 0 ? Math.min(100, Math.round((doc.scrollTop / total) * 100)) : 0
}

function go(id: number) {
  router.push(`/demo/article/${id}`)
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchDemoList<any>('/api/articles')
    all.value = res
    // 撤回（下线）的文章不会出现在公开列表里：明确说"已下线"，
    // 而不是让读者以为只是一次加载失败、刷新就能恢复。
    if (!article.value) error.value = '该文章不存在或已下线'
  } catch (e: any) {
    error.value = `读取失败：${e?.message || e}`
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await load()
  window.addEventListener('scroll', onScroll, { passive: true })
  onScroll()
  // 从别人分享的「?h=标题id」进来时，等正文渲染完再滚到那一节
  const h = String(route.query?.h || '')
  if (h) {
    await nextTick()
    setTimeout(() => jump(h), 120)
  }
})
onUnmounted(() => window.removeEventListener('scroll', onScroll))
watch(() => route.params.id, () => {
  window.scrollTo({ top: 0 })
  activeId.value = ''
  openGroup.value = ''
  progress.value = 0
})
</script>

<style scoped>
.wrap { padding: 30px 48px 70px; max-width: 1180px; margin: 0 auto; }
.back { font-size: 12px; color: var(--muted); text-decoration: none; }
.back:hover { color: var(--amber); }
.backrow { display: flex; justify-content: space-between; gap: 16px; }
.state { padding: 50px 0; font-size: 13px; color: var(--muted); }
.state.err { color: #a33; }

.layout { display: grid; grid-template-columns: minmax(0, 1fr) 232px; gap: 56px; margin-top: 26px; }

.kicker { display: flex; align-items: center; gap: 10px; margin-bottom: 16px; }
.cat { font-size: 11px; letter-spacing: .12em; color: var(--amber); }
.aud { font-size: 10.5px; color: var(--muted); border: 1px solid var(--line); padding: 2px 9px; border-radius: 999px; }

.main h1 {
  font-family: Georgia, "Songti SC", "SimSun", serif;
  font-size: 40px; line-height: 1.32; font-weight: 500; letter-spacing: -.01em;
  margin: 0 0 18px;
}
.stand {
  font-family: Georgia, "Songti SC", serif;
  font-size: 15px; line-height: 1.95; color: #4b4438; margin: 0 0 22px;
  padding-left: 16px; border-left: 2px solid var(--amber-soft);
}
.byline { display: flex; flex-wrap: wrap; gap: 18px; font-size: 11.5px; color: var(--muted); padding-bottom: 18px; border-bottom: 1px solid var(--line); }

.lenrow { display: flex; align-items: center; gap: 8px; margin: 20px 0 30px; }
.lenlabel { font-size: 11px; color: var(--muted); letter-spacing: .1em; margin-right: 4px; }
.lenbtn {
  font-family: inherit; font-size: 12px; cursor: pointer; color: var(--muted);
  border: 1px solid var(--line); background: transparent; border-radius: 999px;
  padding: 5px 13px; display: inline-flex; align-items: center; gap: 6px;
}
.lenbtn i { font-style: normal; font-size: 10px; opacity: .75; }
.lenbtn:hover { border-color: var(--amber); color: var(--amber); }
.lenbtn.on { background: var(--ink); border-color: var(--ink); color: var(--paper); }
.printbtn {
  margin-left: auto; font-family: inherit; font-size: 11.5px; cursor: pointer;
  color: var(--muted); background: none; border: none;
  border-bottom: 1px solid var(--line); padding: 0 0 2px;
}
.printbtn:hover { color: var(--amber); border-color: var(--amber); }

/* 证据概览：一眼看出本篇有多少结论能追到来源 */
.evi-glance {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px;
  margin: -12px 0 30px; padding: 9px 12px;
  border: 1px solid var(--line); border-left: 2px solid var(--amber);
  background: rgba(168, 101, 28, .035);
  font-size: 11.5px; line-height: 1.7; color: #4b4438;
  overflow-wrap: anywhere;
}
.eg-h { font-size: 10px; letter-spacing: .14em; color: var(--muted); margin-right: 2px; }
.eg-warn { color: #8a4d12; }

/* 封面：固定高度 + cover，避免不同图片比例把正文顶得忽上忽下；
   高度用 clamp 而不是 aspect-ratio，窄屏时不会占掉整屏 */
.hero { margin: 30px 0 36px; }
.hero img {
  display: block; width: 100%; height: clamp(200px, 34vw, 400px);
  object-fit: cover; background: var(--amber-soft); border: 1px solid var(--line);
}
.hero figcaption {
  display: flex; justify-content: space-between; gap: 16px;
  margin-top: 9px; font-size: 11.5px; line-height: 1.8; color: var(--muted);
}
.hero .credit { flex: 0 0 auto; color: #9a9081; }

/* 正文排版
   层级靠"结构 + 缩进 + 竖线"三层表达，而不是只靠字号：
   一级（章 .chap）整块顶部分隔线；二级（节 .sect）左缩进 18px + 一条细竖线；
   三级（正文里的加粗小标题）不再缩进，靠字号和间距区分。 */
.body {
  font-size: 15px; line-height: 2.05; color: #2f2a21;
  /* 长英文术语/URL 不允许把版心撑破（移动端尤其明显） */
  overflow-wrap: anywhere;
  /* 表格/插图的共用样式在 styles/prose.css，这里只给这套版式自己的取值 */
  --tbl-line: rgba(33, 28, 21, .12);
  --tbl-col: rgba(33, 28, 21, .14);
  --tbl-col-strong: rgba(33, 28, 21, .3);
  --tbl-hl: rgba(168, 101, 28, .07);
  --tbl-strong: rgba(33, 28, 21, .55);
  --tbl-head-bg: rgba(33, 28, 21, .035);
  --tbl-card: #fbf7ef;
  --tbl-hover: rgba(168, 101, 28, .045);
  --tbl-muted: #7a7164;
}
.body :deep(p) { margin: 0 0 18px; }
.body :deep(> p) { margin-bottom: 20px; }

.body :deep(.chap) {
  margin-top: 46px; padding-top: 24px; border-top: 1px solid var(--line);
}
.body :deep(.chap:first-of-type) { margin-top: 34px; padding-top: 0; border-top: none; }

.body :deep(.chap > h2) {
  display: flex; align-items: baseline; gap: 10px;
  font-family: Georgia, "Songti SC", serif;
  font-size: 22px; font-weight: 500; line-height: 1.5;
  margin: 0 0 18px; position: relative;
}
.body :deep(.chap-num) {
  flex: 0 0 auto; font-size: 12.5px; font-weight: 600; letter-spacing: .06em;
  color: #8a4d12; background: var(--amber-soft);
  padding: 1px 7px; border-radius: 3px; transform: translateY(-3px);
}

.body :deep(.sect) {
  margin: 26px 0 0 2px; padding-left: 18px;
  border-left: 1px solid rgba(33, 28, 21, .1);
}
.body :deep(.sect > h3) {
  font-size: 15.5px; font-weight: 600; line-height: 1.7;
  margin: 0 0 12px; color: #1c1811;
}
.body :deep(.sect > *:last-child) { margin-bottom: 6px; }

/* 标题旁的 # 复制锚点：默认极淡，hover 才亮 */
.body :deep(.anchor) {
  position: absolute; right: -2px; top: 50%; transform: translateY(-50%);
  font-family: inherit; font-size: 14px; line-height: 1;
  color: var(--muted); background: none; border: none; cursor: pointer;
  opacity: 0; transition: opacity .18s, color .18s;
}
.body :deep(.chap > h2:hover .anchor) { opacity: .55; }
.body :deep(.anchor:hover) { opacity: 1; color: var(--amber); }
.body :deep(.anchor.ok) { opacity: 1; color: var(--amber); }
.body :deep(.sect > h3) { position: relative; padding-right: 22px; }
.body :deep(.sect > h3 .anchor) { right: 0; }
.body :deep(.sect > h3:hover .anchor) { opacity: .55; }

.body :deep(ul), .body :deep(ol) { margin: 0 0 18px; padding-left: 22px; }
.body :deep(li) { margin-bottom: 8px; }
.body :deep(strong) { font-weight: 600; color: #1c1811; }

/* 术语：绿字 + 下划线，鼠标移上去出释义卡，点击进术语库 */
.body :deep(.term-mark) {
  color: #2f6b4f;
  border-bottom: 1px solid rgba(47, 107, 79, .45);
  cursor: pointer;
  padding-bottom: 1px;
  transition: background .15s, border-color .15s;
}
.body :deep(.term-mark:hover),
.body :deep(.term-mark:focus-visible) {
  background: rgba(47, 107, 79, .08);
  border-bottom-color: #2f6b4f;
  outline: none;
}

/* 悬浮卡：固定定位，靠 JS 按术语位置算 left/top，滚出视野就关 */
.term-pop {
  position: fixed;
  z-index: 60;
  width: 300px;
  background: #fffdf8;
  border: 1px solid rgba(33, 28, 21, .12);
  border-radius: 6px;
  box-shadow: 0 14px 30px rgba(33, 28, 21, .16);
  padding: 12px 14px 10px;
}
.tp-h { margin: 0 0 6px; font-size: 13px; font-weight: 600; color: var(--ink); }
.tp-h i { font-style: normal; font-size: 10px; color: var(--muted); margin-left: 6px; }
.tp-d { margin: 0 0 8px; font-size: 12px; line-height: 1.8; color: #4a4437; }
.tp-more {
  font-family: inherit; font-size: 11px; color: var(--amber);
  background: none; border: none; padding: 0; cursor: pointer;
}
.tp-more:hover { text-decoration: underline; }

.rail-more {
  float: right; font-family: inherit; font-size: 10px; color: var(--muted);
  background: none; border: none; padding: 0; cursor: pointer;
}
.rail-more:hover { color: var(--amber); }
.body :deep(sup.cite) {
  font-size: 9.5px; color: var(--amber); vertical-align: super;
  margin: 0 1px; letter-spacing: .02em;
}

/* 逐段证据块（由 utils/articleEvidence 注入到 v-html 内，必须用 :deep） */
.body :deep(.evi) {
  display: block;
  margin: -6px 0 22px;
  padding: 10px 12px 11px;
  border: 1px solid var(--line);
  border-left: 2px solid var(--amber);
  border-radius: 3px;
  background: #fffdf8;
  font-size: 11.5px;
  line-height: 1.75;
  color: #4b4438;
  overflow-wrap: anywhere;
  min-width: 0;
}
.body :deep(.evi-head) {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px;
  margin-bottom: 7px;
}
.body :deep(.evi-title) {
  font-size: 10px; letter-spacing: .14em; color: var(--amber);
}
.body :deep(.evi-verdict) { font-size: 10.5px; color: var(--muted); }
.body :deep(.evi-item) { min-width: 0; }
.body :deep(.evi-item + .evi-item) {
  margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--line);
}
.body :deep(.evi-line) {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px;
  min-width: 0;
}
.body :deep(.evi-ref) {
  flex: 0 0 auto;
  font-size: 10px; line-height: 16px; color: var(--amber);
  background: var(--amber-soft); border-radius: 3px; padding: 0 5px;
}
.body :deep(.evi-name) {
  flex: 1 1 12em; min-width: 0;
  color: var(--ink); text-decoration: none;
  overflow-wrap: anywhere; word-break: break-word;
}
.body :deep(.evi-name:hover) { color: var(--amber); text-decoration: underline; }
.body :deep(.evi-open) {
  flex: 0 0 auto;
  font-size: 10.5px; color: var(--amber); text-decoration: none;
  border-bottom: 1px solid var(--amber-soft);
}
.body :deep(.evi-open:hover) { border-bottom-color: var(--amber); }
.body :deep(.evi-meta) {
  display: flex; flex-wrap: wrap; align-items: center; gap: 5px;
  margin: 6px 0 8px;
}
.body :deep(.evi-tier) {
  font-size: 10px; line-height: 1.6; padding: 1px 7px; border-radius: 999px;
  border: 1px solid var(--line);
}
.body :deep(.evi-tier--public) {
  color: #2f6b4f; border-color: rgba(47, 107, 79, .35); background: rgba(47, 107, 79, .06);
}
.body :deep(.evi-tier--internal) {
  color: #8a4d12; border-color: rgba(168, 101, 28, .4); background: rgba(168, 101, 28, .07);
}
.body :deep(.evi-views), .body :deep(.evi-section) { font-size: 10px; color: var(--muted); }
.body :deep(.evi-review) {
  font-size: 10px; line-height: 1.6; padding: 1px 7px; border-radius: 999px;
  border: 1px solid var(--line);
}
.body :deep(.evi-review--pending) { color: #8a4d12; border-color: rgba(168, 101, 28, .4); }
.body :deep(.evi-review--done) { color: #2f6b4f; border-color: rgba(47, 107, 79, .35); }
.body :deep(.evi-claim) {
  margin: 0 0 6px; font-size: 11px; line-height: 1.75; color: #4b4438;
  overflow-wrap: anywhere;
}
.body :deep(.evi-claim-label) {
  font-size: 9.5px; letter-spacing: .12em; color: var(--muted); margin-right: 5px;
}
.body :deep(.evi-frag) {
  display: block;
  margin: 6px 0 5px; padding: 7px 9px;
  border: none; border-left: 2px solid var(--line); border-radius: 0;
  background: rgba(33, 28, 21, .035);
  font-size: 11px; line-height: 1.8; color: #4b4438;
  overflow-wrap: anywhere; word-break: break-word;
}
.body :deep(.evi-frag-label) {
  display: block; font-size: 9.5px; letter-spacing: .12em;
  color: var(--muted); margin-bottom: 2px;
}
.body :deep(.evi-frag-text) { display: block; }
.body :deep(.evi-hash) {
  display: inline-block; font-size: 9.5px; color: #9a9081;
  overflow-wrap: anywhere;
}
.body :deep(.evi-missing) {
  margin: 6px 0; font-size: 10.5px; color: #8a4d12;
}
.body :deep(.evi-unbound) {
  margin: -8px 0 20px;
  padding: 6px 10px;
  border: 1px dashed rgba(168, 101, 28, .45);
  background: rgba(168, 101, 28, .045);
  font-size: 10.5px;
  line-height: 1.7;
  color: #8a4d12;
  overflow-wrap: anywhere;
}
.body :deep(.evi-unbound-title) { font-weight: 600; margin-right: 4px; }
.body :deep(.evi-unbound-hint) { color: #7a5a33; }
.body :deep(.evi-appendix) {
  margin-top: 34px; padding-top: 18px; border-top: 1px dashed var(--line);
}
.body :deep(.evi-appendix-title) {
  font-size: 13px; font-weight: 600; margin: 0 0 6px; color: var(--ink);
}
.body :deep(.evi-appendix-hint) {
  margin: 0 0 10px; font-size: 10.5px; color: var(--muted);
}

/* 表格样式不在这里写：见 styles/prose.css（站内详情与展厅共用），
   本页只通过 .body 上的 --tbl-* 变量给取值。 */
.body :deep(blockquote) {
  margin: 22px 0; padding: 4px 0 4px 18px; border-left: 2px solid var(--amber);
  color: var(--muted); font-style: normal;
}
/* 首字下沉：只作用于正文第一段 */
.body :deep(> p:first-of-type::first-letter) {
  float: left; font-family: Georgia, "Songti SC", serif;
  font-size: 52px; line-height: .92; padding: 6px 10px 0 0; color: var(--amber);
}

.refs { margin-top: 46px; padding-top: 22px; border-top: 1px solid var(--line); }
.refs h3 { font-family: Georgia, "Songti SC", serif; font-size: 16px; font-weight: 500; margin: 0 0 14px; }
.refs ol { margin: 0; padding-left: 20px; }
.refs li { font-size: 11.5px; line-height: 1.9; color: var(--muted); margin-bottom: 6px; }
.refs li.flash {
  background: var(--amber-soft); box-shadow: 0 0 0 6px var(--amber-soft);
  border-radius: 2px; color: var(--ink); transition: background .3s;
}

.evi-note {
  margin-top: 34px; padding-top: 20px; border-top: 1px solid var(--line);
}
.evi-note h3 {
  font-family: Georgia, "Songti SC", serif;
  font-size: 14px; font-weight: 500; margin: 0 0 10px;
}
.evi-note p {
  margin: 0 0 8px; font-size: 11px; line-height: 1.9; color: var(--muted);
  overflow-wrap: anywhere;
}

/* 右栏：跟随滚动，自身可独立滚动（目录长时不把页面撑长） */
.rail {
  position: sticky; top: 86px; align-self: start;
  max-height: calc(100vh - 110px); overflow-y: auto;
  scrollbar-width: none; padding-right: 2px;
}
.rail::-webkit-scrollbar { display: none; }

.progress { height: 2px; background: rgba(33, 28, 21, .08); margin-bottom: 20px; }
.progress i { display: block; height: 100%; background: var(--amber); transition: width .15s linear; }

.rail-block { padding-bottom: 18px; margin-bottom: 18px; border-bottom: 1px solid var(--line); }
.rail-block:last-child { border-bottom: none; }
.rail-h {
  display: flex; justify-content: space-between; align-items: baseline;
  font-size: 10.5px; letter-spacing: .16em; color: var(--muted); margin: 0 0 12px;
}
.rail-count { letter-spacing: 0; font-size: 10px; opacity: .8; }

/* 目录：一级常驻，二级挂在当前章下 */
.toc-group { margin-bottom: 2px; }
.toc-h2 {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  width: 100%; text-align: left; cursor: pointer;
  font-family: inherit; font-size: 12.5px; line-height: 1.55; color: #4b4438;
  background: none; border: none; border-left: 2px solid transparent;
  padding: 5px 0 5px 10px; transition: color .18s, border-color .18s;
}
.toc-h2:hover { color: var(--amber); }
.toc-h2.on { color: var(--ink); border-color: var(--amber); font-weight: 500; }
.toc-arrow { font-style: normal; color: var(--muted); font-size: 13px; transform: rotate(0deg); transition: transform .2s; }
.toc-arrow.open { transform: rotate(90deg); }
.toc-sub { padding: 2px 0 6px 12px; border-left: 1px solid var(--line); margin-left: 1px; }
.toc-h3 {
  display: block; width: 100%; text-align: left; cursor: pointer;
  font-family: inherit; font-size: 11.5px; line-height: 1.6; color: var(--muted);
  background: none; border: none; padding: 3px 0 3px 10px; border-left: 2px solid transparent;
}
.toc-h3:hover { color: var(--amber); }
.toc-h3.on { color: var(--amber); border-color: var(--amber); }

.rail-empty { font-size: 11.5px; color: var(--muted); }

/* 术语小词典 */
.term { margin-bottom: 12px; }
.term-h { font-size: 12px; color: var(--ink); margin: 0 0 3px; font-weight: 500; }
.term-h i { font-style: normal; font-size: 9.5px; color: var(--muted); margin-left: 5px; }
.term-d { font-size: 10.5px; line-height: 1.7; color: var(--muted); margin: 0; }

/* 参考文献条目 */
.ref {
  display: flex; gap: 8px; width: 100%; text-align: left; cursor: pointer;
  background: none; border: none; padding: 5px 0; border-bottom: 1px dashed var(--line);
  font-family: inherit;
}
.ref b {
  flex: 0 0 16px; height: 16px; border-radius: 3px; background: var(--amber-soft);
  color: var(--amber); font-size: 9.5px; font-weight: 500; line-height: 16px; text-align: center;
}
.ref span { font-size: 10.5px; line-height: 1.6; color: var(--muted); }
.ref:hover span { color: var(--amber); }

@media (max-width: 1080px) {
  .wrap { padding: 24px 24px 56px; }
  .layout { grid-template-columns: 1fr; gap: 32px; }
  .main h1 { font-size: 30px; }
  .rail { position: static; }
}

/* 390px 宽：证据块不靠固定宽度，长来源名/片段一律换行，不把版心撑破 */
@media (max-width: 560px) {
  .wrap { padding: 20px 14px 48px; }
  .layout { gap: 26px; }
  .main h1 { font-size: 26px; }
  .evi-glance { margin-bottom: 24px; }
  .body :deep(.evi) { padding: 9px 10px 10px; font-size: 11px; }
  .body :deep(.evi-line) { gap: 3px 6px; }
  .body :deep(.evi-name) { flex: 1 1 100%; }
  .body :deep(.evi-frag) { padding: 6px 8px; }
  .body :deep(.evi-unbound) { margin-top: -4px; }
}
</style>
