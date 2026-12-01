<template>
  <div v-if="loading" class="py-24 text-center text-morandi-lightText text-sm">加载中...</div>

  <!-- 加载失败（服务异常 / 无权限 / 网络失败）：与"文章不存在"分开，给可执行下一步 -->
  <div v-else-if="loadErrorMsg" class="py-24 text-center px-6" role="alert">
    <p class="text-morandi-lightText max-w-xl mx-auto leading-relaxed">{{ loadErrorMsg }}</p>
    <div class="mt-4 flex items-center justify-center gap-3">
      <button @click="load" class="px-4 py-2 rounded-xl bg-morandi-accent text-white text-sm hover:opacity-90">重新加载</button>
      <button @click="goBack" class="text-morandi-accent text-sm hover:underline">返回列表</button>
    </div>
  </div>

  <div v-else-if="!article" class="py-24 text-center">
    <p class="text-morandi-lightText">文章不存在或已下线</p>
    <button @click="goBack" class="mt-4 text-morandi-accent text-sm hover:underline">返回列表</button>
  </div>

  <div v-else class="min-h-screen bg-morandi-bg/30">
    <div class="mx-auto max-w-[1200px] px-4 py-8 md:py-10">
      <div class="flex gap-8">

        <!-- ============ 主文章区 ============ -->
        <div class="flex-1 min-w-0">

          <!-- 返回 / 操作栏 -->
          <div class="no-print flex items-center justify-between mb-6">
            <button @click="goBack" class="inline-flex items-center gap-1.5 text-sm text-morandi-lightText hover:text-morandi-accent transition">
              <ArrowLeft class="w-4 h-4" />
              返回文章列表
            </button>
            <div class="flex items-center gap-2">
              <button
                @click="toggleLike"
                :disabled="usingDemo"
                :title="usingDemo ? '演示内容不支持收藏' : '收藏'"
                :class="['p-2 rounded-xl border transition-all duration-200 disabled:opacity-40 disabled:cursor-not-allowed', liked ? 'bg-red-50 text-red-500 border-red-200' : 'border-morandi-soft text-morandi-lightText hover:bg-red-50 hover:border-red-200 hover:text-red-500']"
              >
                <Heart :class="['w-4 h-4', liked ? 'fill-current' : '']" />
              </button>
              <button @click="printPage" :disabled="usingDemo" :title="usingDemo ? '演示内容不支持导出' : '打印 / 导出 PDF'" class="p-2 rounded-xl border border-morandi-soft text-morandi-lightText hover:bg-morandi-soft/40 hover:text-morandi-text transition disabled:opacity-40 disabled:cursor-not-allowed">
                <Printer class="w-4 h-4" />
              </button>
              <button @click="handleShare" :disabled="usingDemo" :title="usingDemo ? '演示内容不支持分享' : '分享'" class="p-2 rounded-xl border border-morandi-soft text-morandi-lightText hover:bg-morandi-soft/40 hover:text-morandi-text transition disabled:opacity-40 disabled:cursor-not-allowed">
                <Share2 class="w-4 h-4" />
              </button>
              <button @click="showReport = !showReport" class="p-2 rounded-xl border border-morandi-soft text-morandi-lightText hover:bg-amber-50 hover:border-amber-200 hover:text-amber-600 transition">
                <Flag class="w-4 h-4" />
              </button>
            </div>
          </div>

          <!-- 演示内容强提示：断网回退 mock 时必须与真实文章区分 -->
          <div v-if="usingDemo" class="no-print mb-6 flex items-start gap-2.5 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-amber-900" role="status">
            <Info class="w-4 h-4 mt-0.5 shrink-0 text-amber-600" />
            <div class="text-xs leading-relaxed">
              <b>当前显示的是演示内容</b>
              <span class="block text-amber-800/80 mt-0.5">
                后端暂时不可用，本文为内置演示稿，不是你的真实阅读数据。网络恢复后请刷新页面查看真实文章。
                演示内容不支持收藏、打印导出与分享。<template v-if="relatedUsingDemo"> 下方“相关阅读”同样是演示内容。</template>
              </span>
            </div>
          </div>

          <!-- 举报面板 -->
          <div v-if="showReport" class="no-print mb-6 bg-amber-50 border border-amber-200 rounded-2xl p-5">
            <div v-if="reportSubmitted" class="flex items-center gap-2 text-morandi-accent text-sm">
              <CheckCircle class="w-4 h-4" />
              已提交，我们会尽快核实，谢谢反馈
            </div>
            <div v-else class="space-y-3">
              <div class="flex items-center gap-2 text-amber-800 font-medium text-sm">
                <AlertTriangle class="w-4 h-4" />
                报告内容有误
              </div>
              <select v-model="reportReason" class="w-full text-sm px-3 py-2 rounded-lg border border-amber-200 bg-white outline-none focus:border-morandi-accent">
                <option value="">请选择问题类型</option>
                <option>数据/数值错误</option>
                <option>参考文献虚假/不准确</option>
                <option>医疗建议不当</option>
                <option>排版混乱</option>
                <option>其他</option>
              </select>
              <textarea v-model="reportDetail" placeholder="详细描述（选填）" rows="3" class="w-full text-sm px-3 py-2 rounded-lg border border-amber-200 bg-white outline-none focus:border-morandi-accent resize-none" />
              <div class="flex justify-end gap-2">
                <button @click="showReport = false" class="px-4 py-1.5 text-xs rounded-lg text-morandi-lightText hover:bg-white/60">取消</button>
                <button @click="submitReport" :disabled="!reportReason" class="px-4 py-1.5 text-xs rounded-lg bg-amber-600 text-white disabled:opacity-50 hover:bg-amber-700">提交</button>
              </div>
            </div>
          </div>

          <!-- ============ 主卡片容器 ============ -->
          <article class="bg-white rounded-3xl border border-morandi-soft/60 shadow-xl shadow-morandi-text/5 overflow-hidden">

            <!-- 头部信息区 -->
            <header class="px-6 md:px-10 pt-8 md:pt-10 pb-6 border-b border-morandi-soft/40">
              <div class="flex flex-wrap items-center gap-2 mb-4">
                <span :class="['inline-flex items-center gap-1 text-xs font-semibold px-2.5 py-1 rounded-full border', LEN_BADGE[currentLen]]">
                  <component :is="lenIcon(currentLen)" class="w-3 h-3" />
                  {{ LEN_LABEL[currentLen] }}
                </span>
                <span class="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded-full bg-morandi-gray text-morandi-lightText border border-morandi-soft/60">
                  <Tag class="w-3 h-3" />{{ article.category || '综合营养' }}
                </span>
                <span v-if="article.audience" class="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded-full bg-morandi-accent/10 text-morandi-accent border border-morandi-accent/30">
                  <Users class="w-3 h-3" />{{ article.audience }}
                </span>

              </div>

              <h1 class="text-2xl md:text-3xl font-bold text-morandi-text leading-tight tracking-tight">
                {{ displayTitle }}
              </h1>
              <p class="mt-2 text-base text-morandi-lightText leading-relaxed">{{ displaySummary }}</p>

              <div class="mt-5 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-morandi-lightText">
                <span class="inline-flex items-center gap-1.5"><Calendar class="w-3.5 h-3.5" />{{ formatDateOnly(article.createdAt) }}</span>
                <span class="inline-flex items-center gap-1.5"><FileText class="w-3.5 h-3.5" />{{ displayWordCount }} 字</span>
                <span class="inline-flex items-center gap-1.5"><Eye class="w-3.5 h-3.5" />{{ article.viewsCount?.toLocaleString?.() ?? article.viewsCount }} 阅读</span>
                <span class="inline-flex items-center gap-1.5"><Heart class="w-3.5 h-3.5" />{{ article.likesCount }} 收藏</span>
                <span class="inline-flex items-center gap-1.5"><Sparkles class="w-3.5 h-3.5 text-morandi-accent" />作者：{{ article.authorName || 'AI 健康助手' }}</span>
              </div>
            </header>

            <!-- 正文区 -->
            <div ref="contentRef" class="px-6 md:px-10 py-8 md:py-10">
              <!-- 移动端篇幅切换 -->
              <div class="no-print lg:hidden mb-6">
                <div class="grid grid-cols-3 gap-2 p-1.5 rounded-2xl bg-morandi-gray border border-morandi-soft/60">
                  <button
                    v-for="t in LEN_TABS"
                    :key="t.key"
                    @click="switchLen(t.key)"
                    :class="[
                      'rounded-xl p-3 text-center transition-all duration-200 border-2',
                      currentLen === t.key
                        ? 'bg-white shadow-sm border-morandi-accent/40'
                        : 'bg-transparent border-transparent text-morandi-lightText hover:bg-white/60'
                    ]"
                  >
                    <component :is="t.icon" class="w-4 h-4 mx-auto mb-1" />
                    <div class="text-xs font-medium">{{ t.label }}</div>
                  </button>
                </div>
              </div>

              <!-- 封面：按分类取图，未登记的分类不留空白 -->
              <figure v-if="figure" class="art-hero">
                <img :src="figure.src" :alt="figure.alt" loading="lazy" decoding="async" />
                <figcaption>
                  <span>{{ figure.caption }}</span>
                  <i>{{ figure.credit }}</i>
                </figcaption>
              </figure>

              <!-- 卡片化正文内容 -->
              <div v-if="contentCards.length" class="space-y-4">
                <div
                  v-for="(card, idx) in contentCards"
                  :key="card.id"
                  :id="card.h2Id"
                  class="content-card rounded-2xl border border-morandi-soft/60 overflow-hidden bg-white"
                >
                  <!-- 卡片头部：标题 + 展开/收起 -->
                  <button
                    class="w-full flex items-center justify-between px-5 py-4 hover:bg-morandi-gray/40 transition-colors"
                    @click="toggleCard(card.id, idx)"
                  >
                    <div class="flex items-center gap-3 min-w-0">
                      <span class="w-1 h-5 rounded-full bg-morandi-accent flex-shrink-0"></span>
                      <span class="text-base font-bold text-morandi-text text-left truncate">{{ card.title }}</span>
                    </div>
                    <component
                      :is="card.expanded ? ChevronUp : ChevronDown"
                      class="w-4 h-4 text-morandi-lightText flex-shrink-0 transition-transform duration-300"
                    />
                  </button>
                  <!-- 卡片内容 -->
                  <transition name="card-collapse">
                    <div
                      v-show="card.expanded"
                      class="card-body article-body px-5 py-5 border-t border-morandi-soft/40"
                      v-html="card.html"
                    />
                  </transition>
                </div>
              </div>
              <!-- Fallback for articles without h2 headings -->
              <div v-else class="article-body" v-html="processedContent" />
            </div>

            <!-- ============ 参考文献区 ============ -->
            <footer v-if="sources.length" class="px-6 md:px-10 py-8 bg-gradient-to-br from-morandi-bg/30 to-morandi-bg/10 border-t border-morandi-soft/40">
              <div class="flex items-center gap-2 mb-5">
                <div class="w-8 h-8 rounded-xl bg-morandi-accent/15 flex items-center justify-center">
                  <BookMarked class="w-4 h-4 text-morandi-accent" />
                </div>
                <div>
                  <h3 class="text-base font-bold text-morandi-text">参考文献</h3>
                  <p class="text-xs text-morandi-lightText">共 {{ sources.length }} 篇权威来源 · 点击文中角标可跳转</p>
                </div>
                <button @click="showSources = !showSources" class="ml-auto text-xs text-morandi-lightText hover:text-morandi-accent flex items-center gap-1">
                  {{ showSources ? '收起' : '展开' }}
                  <component :is="showSources ? ChevronUp : ChevronDown" class="w-3.5 h-3.5" />
                </button>
              </div>
              <transition name="expand">
                <div v-show="showSources" class="space-y-3">
                  <div
                    v-for="(s, i) in sources"
                    :key="i"
                    :id="`ref-${i + 1}`"
                    class="flex gap-4 p-4 rounded-xl bg-white border border-morandi-soft/50 hover:border-morandi-accent/30 hover:shadow-sm transition-all cursor-pointer"
                  >
                    <span class="flex-shrink-0 w-7 h-7 rounded-lg bg-morandi-accent/10 text-morandi-accent text-xs font-bold flex items-center justify-center border border-morandi-accent/20">
                      {{ i + 1 }}
                    </span>
                    <p class="text-sm text-morandi-lightText leading-relaxed flex-1">{{ s }}</p>
                  </div>
                </div>
              </transition>
            </footer>
          </article>

          <!-- 跳转提示：查看其他篇幅 -->
          <div class="mt-8 text-center">
            <p class="text-sm text-morandi-lightText mb-4">想深入了解该话题？</p>
            <div class="flex flex-col sm:flex-row gap-3 justify-center">
              <button
                v-for="t in otherTabs"
                :key="t.key"
                @click="switchLen(t.key); scrollToTop()"
                class="inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-white border border-morandi-soft hover:border-morandi-accent hover:bg-morandi-accent/5 transition-all duration-200 text-sm text-morandi-text hover:text-morandi-accent group"
              >
                <component :is="t.icon" class="w-4 h-4" />
                查看{{ t.label }}
                <ChevronRight class="w-3.5 h-3.5 group-hover:translate-x-0.5 transition-transform" />
              </button>
            </div>
          </div>

          <!-- 免责声明 -->
          <div class="mt-6 p-4 rounded-xl bg-amber-50/50 border border-amber-100 flex gap-3">
            <Info class="w-4 h-4 text-amber-600 flex-shrink-0 mt-0.5" />
            <p class="text-xs text-morandi-lightText leading-relaxed">
              本文为 AI 生成的膳食科普参考，仅用于一般性健康知识普及，不构成任何医疗诊断或治疗建议。涉及疾病、药物、特殊人群等专业问题，请务必咨询医生或注册营养师。
            </p>
          </div>

          <!-- 相关阅读 -->
          <div v-if="relatedArticles.length" class="mt-8">
            <h3 class="text-base font-bold text-morandi-text mb-4 flex items-center gap-2">
              <Sparkles class="w-4 h-4 text-morandi-accent" />
              同主题其它篇幅
              <span v-if="relatedUsingDemo" class="text-[10px] font-semibold px-2 py-0.5 rounded-full border border-amber-300 bg-amber-50 text-amber-700">演示内容</span>
            </h3>
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <button
                v-for="a in relatedArticles"
                :key="a.id"
                @click="goDetail(a.id)"
                class="text-left p-4 rounded-2xl border border-morandi-soft/60 bg-white hover:border-morandi-accent/40 hover:shadow-md transition group"
              >
                <div class="flex items-center gap-2 mb-2">
                  <span :class="['text-[10px] font-semibold px-2 py-0.5 rounded-full border', LEN_BADGE[a.lengthType as LengthType] || '']">
                    {{ LEN_LABEL[a.lengthType as LengthType] || '文章' }}
                  </span>
                  <span class="ml-auto text-[10px] text-morandi-lightText">{{ a.wordCount }}字</span>
                </div>
                <div class="text-sm font-medium text-morandi-text group-hover:text-morandi-accent transition line-clamp-2">{{ a.title.replace(/【.+】$/, '') }}</div>
                <div class="flex items-center justify-between mt-2 text-[11px] text-morandi-lightText">
                  <span class="inline-flex items-center gap-0.5"><Eye class="w-3 h-3" />{{ a.viewsCount }}</span>
                  <span class="inline-flex items-center gap-0.5 text-morandi-accent opacity-0 group-hover:opacity-100 transition-all">查看<ChevronRight class="w-3 h-3" /></span>
                </div>
              </button>
            </div>
          </div>
        </div>

        <!-- ============ 右侧跟随栏 ============ -->
        <aside class="no-print hidden lg:block w-60 flex-shrink-0">
          <ArticleSidebar
            :current-len="currentLen"
            :toc="toc"
            :active-id="activeId"
            @switch-len="switchLen"
            @jump="jumpTo"
          />
        </aside>

      </div>
    </div>

    <!-- 术语 Tooltip 浮层 -->
    <Teleport to="body">
      <div
        v-if="termTooltip.show"
        class="term-tooltip fixed z-[100] max-w-xs p-4 rounded-xl bg-white shadow-2xl border border-morandi-soft pointer-events-auto"
        role="tooltip"
        :style="{ top: termTooltip.y + 'px', left: termTooltip.x + 'px' }"
        @mouseenter="keepTooltip"
        @mouseleave="hideTooltip"
      >
        <div class="flex items-center gap-2 mb-1.5">
          <span class="w-5 h-5 rounded-md bg-morandi-accent/15 text-morandi-accent flex items-center justify-center">
            <BookA class="w-3 h-3" />
          </span>
          <span class="text-sm font-bold text-morandi-text">{{ termTooltip.term }}</span>
        </div>
        <p class="text-xs text-morandi-lightText leading-relaxed">{{ termTooltip.def }}</p>
        <button
          class="mt-2 text-[11px] text-morandi-accent hover:underline"
          @click="openGlossary(termTooltip.raw)"
        >
          完整释义与相关文章 →
        </button>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft, Eye, Heart, Share2, Flag, AlertTriangle, Calendar,
  BookMarked, ChevronRight, ChevronUp, ChevronDown, CheckCircle, FileText,
  Sparkles, Star, Tag, Users, Info, BookA, Printer
} from 'lucide-vue-next'
import { api } from '@/api'
import { formatDateOnly } from '@/utils/date'
import {
  fetchRelatedArticlesWithSource, findMockArticle, parseSources,
  canFallbackToDemo,
  LEN_LABEL,
  type Article, type LengthType
} from '@/api/articleMock'
import { readFailureText } from '@/utils/apiError'
import {
  LEN_BADGE, LEN_TABS, lenIcon,
  GLOSSARY, renderMarkdown, linkTermsAndRefs
} from '@/utils/articleRendering'
import { articleFigure } from '@/utils/articleMedia'
import { useTableColumnHighlight } from '@/composables/useTableColumnHighlight'
import ArticleSidebar from './ArticleSidebar.vue'

const route = useRoute()
const router = useRouter()

const article = ref<Article | null>(null)
const loading = ref(false)
const loadErrorMsg = ref('')
/** 当前正文是否为演示稿（断网 / 后端不可用时的 mock 回退），必须在界面上明示。 */
const usingDemo = ref(false)
/** 相关阅读是否来自演示稿。 */
const relatedUsingDemo = ref(false)
const currentLen = ref<LengthType>('medium')
const liked = ref(false)
const showReport = ref(false)
const reportReason = ref('')
const reportDetail = ref('')
const reportSubmitted = ref(false)
const showSources = ref(true)
const contentRef = ref<HTMLElement | null>(null)
// 表格列高亮（正文跨多张折叠卡片，事件委托挂在共同父容器上）
useTableColumnHighlight(contentRef)
const toc = ref<{ id: string; text: string; level: number }[]>([])
const relatedArticles = ref<Article[]>([])
const activeId = ref('')
const cardExpanded = ref<Record<string, boolean>>({})

// 其他篇幅 Tab（除当前篇幅外）
const otherTabs = computed(() => LEN_TABS.filter(t => t.key !== currentLen.value))

// 封面：按分类取图（登记表在 utils/articleMedia.ts），未登记的分类返回 null → 不渲染
const figure = computed(() => articleFigure(article.value?.category))

// ===== 术语 Tooltip =====
const termTooltip = ref({ show: false, term: '', raw: '', def: '', x: 0, y: 0 })
let hideTimer: any = null

// 锚点元素：滚动时据此重新定位（而不是直接关掉浮层）
let tooltipAnchor: HTMLElement | null = null

/** 依据锚点位置算浮层坐标（上下翻转 + 左右夹取，避免出屏） */
function positionTooltip(anchor: HTMLElement) {
  const rect = anchor.getBoundingClientRect()
  const tooltipW = 320
  let x = rect.left + rect.width / 2 - tooltipW / 2
  x = Math.max(8, Math.min(x, window.innerWidth - tooltipW - 8))
  let y = rect.bottom + 8
  if (y + 160 > window.innerHeight) y = rect.top - 168
  termTooltip.value = { ...termTooltip.value, x, y }
}

function showTermTooltip(term: string, event: Event) {
  clearTimeout(hideTimer)
  const entry = GLOSSARY[term]
  if (!entry) return
  const anchor = event.target as HTMLElement
  if (!anchor) return
  tooltipAnchor = anchor
  const rect = anchor.getBoundingClientRect()
  const tooltipW = 320
  let x = rect.left + rect.width / 2 - tooltipW / 2
  x = Math.max(8, Math.min(x, window.innerWidth - tooltipW - 8))
  let y = rect.bottom + 8
  if (y + 160 > window.innerHeight) y = rect.top - 168
  const displayTerm = entry.alias ? `${term}（${entry.alias}）` : term
  termTooltip.value = { show: true, term: displayTerm, raw: term, def: entry.def, x, y }
}
function keepTooltip() { clearTimeout(hideTimer) }
function hideTooltip() {
  hideTimer = setTimeout(() => { termTooltip.value.show = false }, 200)
}

// ===== 数据加载 =====
// 快速切换文章 / 返回重进时，只认最后一次请求的结果，避免迟到响应覆盖当前页
let loadSeq = 0
async function load() {
  const id = Number(route.params.id)
  if (!id) return
  const seq = ++loadSeq
  loading.value = true
  loadErrorMsg.value = ''
  usingDemo.value = false
  relatedUsingDemo.value = false
  article.value = null
  try {
    // 站内详情同样只认公开版本：撤回/下线后按 ID 直接访问必须显示"文章不存在"，
    // 不能走 mock 兜底把同 ID 的旧演示内容复活（mock 只用于网络不可用时的离线演示）。
    let data: any = null
    try {
      data = await api.article.detail(id)
    } catch (e: any) {
      // 404/403 是真实结论，不许用演示稿顶替；
      // 只有后端不可用（5xx / 断网）才回退离线演示，并在页面上显著标注
      if (e?.response?.status === 404) {
        data = null
      } else if (canFallbackToDemo(e)) {
        // 已经确认后端不可用，直接用本地演示稿，不再打一次必然失败的请求
        data = findMockArticle(id)
        usingDemo.value = !!data
      } else {
        if (seq === loadSeq) loadErrorMsg.value = readFailureText(e, '文章详情')
        return
      }
    }
    if (seq !== loadSeq) return
    article.value = data
    if (article.value) currentLen.value = article.value.lengthType || 'medium'
    if (article.value?.topicGroupId) {
      const groupId = article.value.topicGroupId
      fetchRelatedArticlesWithSource(groupId, article.value?.id).then(r => {
        if (seq !== loadSeq) return
        relatedArticles.value = r.articles
        relatedUsingDemo.value = r.source === 'mock'
      }).catch(() => {
        // 相关阅读拿不到就空着，不伪造推荐
        if (seq !== loadSeq) return
        relatedArticles.value = []
        relatedUsingDemo.value = false
      })
    } else {
      relatedArticles.value = []
    }
  } catch (e: any) {
    if (seq === loadSeq) loadErrorMsg.value = readFailureText(e, '文章详情')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
onMounted(() => {
  load()
  document.addEventListener('pointerdown', onDocPointerDown, true)
  window.addEventListener('scroll', onDocScroll, true)
})
watch(() => route.params.id, load)

// ===== 内容显示 =====
const displayContent = computed(() => {
  if (!article.value) return ''
  if (currentLen.value === 'short') return article.value.contentShort || article.value.content
  if (currentLen.value === 'long') return article.value.contentLong || article.value.content
  return article.value.contentMedium || article.value.content
})
const displaySummary = computed(() => {
  if (!article.value) return ''
  if (currentLen.value === 'short') return article.value.summaryShort || article.value.summary
  if (currentLen.value === 'long') return article.value.summaryLong || article.value.summary
  return article.value.summaryMedium || article.value.summary
})
const displayTitle = computed(() => {
  if (!article.value) return ''
  return article.value.title.replace(/【.+】$/, '')
})
const displayWordCount = computed(() => {
  const c = displayContent.value || ''
  return c.replace(/[^\u4e00-\u9fa5]/g, '').length
})
const sources = computed(() => parseSources(article.value?.sourcesJson))

// ===== 处理后的内容 =====
const processedContent = computed(() => {
  const raw = displayContent.value
  if (!raw) return ''
  let html = renderMarkdown(raw)
  if (typeof document !== 'undefined') {
    html = linkTermsAndRefs(html)
  }
  return html
})

// ===== 卡片化内容（按 h2 分割为可折叠卡片） =====
interface ContentCard {
  id: string
  title: string
  html: string
  expanded: boolean
  h2Id: string
}

const contentCards = computed<ContentCard[]>(() => {
  const html = processedContent.value
  if (!html) return []

  const h2Regex = /<h2[^>]*id="([^"]+)"[^>]*>.*?<\/h2>/g
  const matches: { id: string; start: number; end: number; title: string }[] = []
  let m: RegExpExecArray | null
  while ((m = h2Regex.exec(html)) !== null) {
    const id = m[1]
    const title = m[0].replace(/<[^>]*>/g, '').trim()
    matches.push({ id, start: m.index, end: m.index + m[0].length, title })
  }

  if (matches.length === 0) {
    return [{ id: 'intro', title: '全文', html, expanded: true, h2Id: '' }]
  }

  const cards: ContentCard[] = []
  if (matches[0].start > 0) {
    const introHtml = html.substring(0, matches[0].start).trim()
    if (introHtml) {
      cards.push({ id: 'intro', title: '导读', html: introHtml, expanded: true, h2Id: '' })
    }
  }

  for (let i = 0; i < matches.length; i++) {
    const start = matches[i].start
    const end = i + 1 < matches.length ? matches[i + 1].start : html.length
    let cardHtml = html.substring(start, end).trim()
    // Remove the h2 tag from card body (it's shown in the card header)
    cardHtml = cardHtml.replace(/<h2[^>]*>.*?<\/h2>/, '').trim()
    const cardId = `card-${i}`
    const expanded = cardExpanded.value[cardId] ?? (cards.length < 2)
    cards.push({ id: cardId, title: matches[i].title, html: cardHtml, expanded, h2Id: matches[i].id })
  }

  return cards
})

function toggleCard(cardId: string, idx: number) {
  const current = cardExpanded.value[cardId] ?? (idx < 2)
  cardExpanded.value = { ...cardExpanded.value, [cardId]: !current }
  nextTick(() => {
    extractToc()
    setupObserver()
    bindTermEvents()
    bindCiteEvents()
  })
}

// ===== TOC 提取 =====
watch(processedContent, () => {
  nextTick(() => {
    extractToc()
    setupObserver()
    bindTermEvents()
    bindCiteEvents()
  })
})
watch(contentCards, () => {
  nextTick(() => {
    extractToc()
    setupObserver()
    bindTermEvents()
    bindCiteEvents()
  })
}, { deep: true })

function extractToc() {
  if (!contentRef.value) return
  const items: { id: string; text: string; level: number }[] = []

  // 按卡片顺序：每个 h2 后紧跟其下属的 h3，确保层级关系正确
  contentCards.value.forEach(card => {
    if (!card.h2Id) return
    items.push({ id: card.h2Id, text: card.title, level: 1 })

    const h3Regex = /<h3[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/h3>/g
    let h3m: RegExpExecArray | null
    while ((h3m = h3Regex.exec(card.html)) !== null) {
      const h3Id = h3m[1]
      const h3Text = h3m[2].replace(/<[^>]*>/g, '').trim()
      items.push({ id: h3Id, text: h3Text, level: 2 })
    }
  })

  toc.value = items
}

// ===== 滚动跟随目录（scroll-spy：取最后一个越过阈值的标题为当前区块） =====
let spyCleanup: (() => void) | null = null
function setupObserver() {
  if (spyCleanup) spyCleanup()
  const pick = () => {
    const heads: HTMLElement[] = []
    contentCards.value.forEach(c => {
      if (c.h2Id) {
        const el = document.getElementById(c.h2Id)
        if (el) heads.push(el)
      }
    })
    contentRef.value?.querySelectorAll('.card-body h3[id]').forEach(h => heads.push(h as HTMLElement))
    let current = ''
    for (const el of heads) {
      if (el.getBoundingClientRect().top <= 140) current = el.id // 最后一个越过阈值者 = 正在阅读区块
    }
    if (current) activeId.value = current
  }
  const onScroll = () => pick()
  window.addEventListener('scroll', onScroll, { passive: true })
  window.addEventListener('resize', onScroll, { passive: true })
  spyCleanup = () => {
    window.removeEventListener('scroll', onScroll)
    window.removeEventListener('resize', onScroll)
  }
  nextTick(pick)
}

function openGlossary(term: string) {
  if (!term) return
  termTooltip.value.show = false
  router.push({ path: '/dashboard/knowledge/glossary', query: { t: term } })
}

// ===== 术语事件绑定 =====// ===== 术语事件绑定 =====
function bindTermEvents() {
  if (!contentRef.value) return
  const terms = contentRef.value.querySelectorAll('.term-mark')
  terms.forEach(el => {
    const term = (el as HTMLElement).dataset.term
    if (!term) return
    el.addEventListener('mouseenter', (e: Event) => showTermTooltip(term, e))
    el.addEventListener('mouseleave', hideTooltip)
    // 点击直接进术语库（浮层里也有入口）；悬停/聚焦仍看浮层
    el.addEventListener('click', () => openGlossary(term))
    // 键盘：Tab 能聚焦，回车/空格打开，Esc 关闭。
    // 原来只有 mouseenter/click —— 键盘和读屏用户完全打不开释义。
    el.addEventListener('focus', (e: Event) => showTermTooltip(term, e))
    el.addEventListener('blur', hideTooltip)
    el.addEventListener('keydown', (e: Event) => {
      const ke = e as KeyboardEvent
      if (ke.key === 'Enter' || ke.key === ' ') {
        ke.preventDefault()
        openGlossary(term)
      } else if (ke.key === 'Escape') {
        termTooltip.value.show = false
      }
    })
  })
}

/**
 * 点空白处 / 滚动页面时关闭释义浮层。
 *
 * 浮层是 fixed 定位、坐标在打开时算好就不再更新，页面一滚就「飘」到别处；
 * 触屏上又没有 mouseleave，点别处原本关不掉。两个问题一起收掉。
 */
function onDocPointerDown(e: Event) {
  if (!termTooltip.value.show) return
  const t = e.target as HTMLElement | null
  if (t && (t.closest('.term-mark') || t.closest('.term-tooltip'))) return
  termTooltip.value.show = false
}
/**
 * 滚动时**重新定位**而不是关闭。
 *
 * 曾经写成「一滚就关」，结果键盘用户按 Tab 聚焦术语时，浏览器会自动把它滚进
 * 视口 —— 这个滚动事件立刻把刚打开的浮层关掉了，focus 打开等于无效。
 * 现在跟随锚点重算坐标；锚点已从文档里移除才关。
 */
function onDocScroll() {
  if (!termTooltip.value.show) return
  if (!tooltipAnchor || !document.contains(tooltipAnchor)) {
    termTooltip.value.show = false
    tooltipAnchor = null
    return
  }
  positionTooltip(tooltipAnchor)
}

// ===== 引用角标事件 =====
function bindCiteEvents() {
  if (!contentRef.value) return
  const cites = contentRef.value.querySelectorAll('.cite-badge')
  cites.forEach(el => {
    const n = (el as HTMLElement).dataset.ref
    if (!n) return
    el.addEventListener('click', () => {
      showSources.value = true
      nextTick(() => {
        const refEl = document.getElementById(`ref-${n}`)
        if (refEl) {
          refEl.scrollIntoView({ behavior: 'smooth', block: 'center' })
          refEl.classList.add('ring-2', 'ring-morandi-accent', 'ring-offset-2', 'rounded-xl')
          setTimeout(() => refEl?.classList.remove('ring-2', 'ring-morandi-accent', 'ring-offset-2', 'rounded-xl'), 2500)
        }
      })
    })
  })
}

onUnmounted(() => {
  spyCleanup?.()
  document.removeEventListener('pointerdown', onDocPointerDown, true)
  window.removeEventListener('scroll', onDocScroll, true)
  clearTimeout(hideTimer)
})

// ===== 导航 =====
function switchLen(len: LengthType) {
  // 三篇幅按独立文章存储（同 topicGroupId，各填各的正文字段）：
  // 优先跳转到同主题对应篇幅的文章；无独立文章时才退化为单篇字段切换
  const target = relatedArticles.value.find(a => a.lengthType === len)
  if (target && len !== (article.value?.lengthType as LengthType)) {
    goDetail(target.id)
    return
  }
  currentLen.value = len
  cardExpanded.value = {}
  nextTick(() => {
    scrollToTop()
  })
}
function scrollToTop() { window.scrollTo({ top: 0, behavior: 'smooth' }) }
function jumpTo(id: string) {
  // Auto-expand the card containing this id
  const cards = contentCards.value
  for (let i = 0; i < cards.length; i++) {
    if (cards[i].h2Id === id || cards[i].html.includes(`id="${id}"`)) {
      cardExpanded.value = { ...cardExpanded.value, [cards[i].id]: true }
      break
    }
  }
  nextTick(() => {
    const el = document.getElementById(id)
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' })
      activeId.value = id
      setupObserver()
      bindTermEvents()
      bindCiteEvents()
    }
  })
}
function goBack() { router.push('/dashboard/articles') }
function goDetail(id: number) { router.push(`/dashboard/article-detail/${id}`) }

function toggleLike() {
  // 演示稿的 id 在后端不存在，点赞会写进一条虚假收藏
  if (usingDemo.value || !article.value) return
  liked.value = !liked.value
  if (liked.value) {
    api.article.like(article.value.id).catch(() => {})
  }
}
/** 打印 / 导出 PDF：样式走 styles/print.css（折叠卡片会全部展开） */
function printPage() {
  if (usingDemo.value) return
  window.print()
}

function handleShare() {
  if (usingDemo.value) return
  if (navigator.share) {
    navigator.share({ title: article.value?.title, url: window.location.href })
  } else {
    navigator.clipboard?.writeText(window.location.href)
  }
}
function submitReport() {
  reportSubmitted.value = true
  setTimeout(() => { showReport.value = false; reportSubmitted.value = false }, 2000)
}
</script>

<style scoped>
.expand-enter-active, .expand-leave-active { transition: all 0.3s ease; overflow: hidden; }
.expand-enter-from, .expand-leave-to { opacity: 0; max-height: 0; }
.expand-enter-to, .expand-leave-from { opacity: 1; max-height: 2000px; }
.card-collapse-enter-active, .card-collapse-leave-active {
  transition: all 0.35s cubic-bezier(0.4, 0, 0.2, 1);
  overflow: hidden;
}
.card-collapse-enter-from, .card-collapse-leave-to {
  opacity: 0;
  max-height: 0;
  transform: translateY(-4px);
}
.card-collapse-enter-to, .card-collapse-leave-from {
  opacity: 1;
  max-height: 5000px;
  transform: translateY(0);
}
</style>

<style>
/* ===== 文章正文样式 ===== */
/* 封面：高度固定 + cover，避免不同图比例把正文顶得忽上忽下 */
.art-hero { margin: 0 0 1.5rem; }
.art-hero img {
  display: block; width: 100%; height: clamp(180px, 26vw, 320px);
  object-fit: cover; border-radius: 1rem; background: #f3f4f6;
}
.art-hero figcaption {
  display: flex; justify-content: space-between; gap: 1rem;
  margin-top: 0.5rem; font-size: 0.75rem; line-height: 1.7; color: #6b7280;
}
.art-hero figcaption i { flex: 0 0 auto; font-style: normal; color: #9ca3af; }

.article-body {
  font-size: 15px;
  color: #2d3142;
  line-height: 1.9;
  /* 字体族：优先使用 Windows/Mac 上的中文无衬线，避免宋体 fallback */
  font-family:
    -apple-system, BlinkMacSystemFont,
    "PingFang SC", "Microsoft YaHei", "Microsoft YaHei UI",
    "Hiragino Sans GB", "Source Han Sans SC", "Noto Sans CJK SC",
    "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  text-rendering: optimizeLegibility;
  word-break: break-word;

  /* 表格/插图共用样式在 styles/prose.css，这里只给本页配色 */
  --tbl-line: #e5e7eb;
  --tbl-col: #eceff1;
  --tbl-col-strong: #cfd8d3;
  --tbl-hl: rgba(47, 93, 74, .05);
  --tbl-strong: #d1d5db;
  --tbl-head-bg: #f9fafb;
  --tbl-card: #ffffff;
  --tbl-hover: #fafafa;
  --tbl-muted: #6b7280;
}
.article-body h1 {
  font-size: 1.6rem; font-weight: 800; margin: 1.5rem 0 1rem;
  color: #1f2937; letter-spacing: -0.01em;
}
.article-body h2 {
  /* 明确区分于正文：更大字号 + 加粗 + 左侧色条 + 上方留白 */
  font-size: 1.25rem; font-weight: 700;
  margin: 2.2rem 0 1rem; color: #1f2937;
  padding: 0.35rem 0 0.35rem 0.85rem;
  border-left: 4px solid #2F5D4A;
  letter-spacing: 0.01em;
  line-height: 1.5;
  background: linear-gradient(90deg, rgba(67,176,134,0.06), transparent 70%);
  border-radius: 0 0.375rem 0.375rem 0;
}
.article-body h3 {
  /* h3 明显大于正文 + 加粗，与 <strong> 拉开差距：字号 + 颜色 + 上边距 */
  font-size: 1.1rem; font-weight: 700;
  margin: 1.75rem 0 0.85rem; color: #1f2937;
  line-height: 1.55;
  /* 小圆点前缀，视觉上与正文段落区分 */
  position: relative;
  padding-left: 0.9rem;
}
.article-body h3::before {
  content: '';
  position: absolute; left: 0; top: 0.55rem;
  width: 0.42rem; height: 0.42rem;
  border-radius: 9999px;
  background: #2F5D4A;
}
.article-body p { margin: 0.85rem 0; color: #374151; }
.article-body strong {
  /* strong 不再等于 h3：字号=正文、颜色稍深、只做加粗 */
  font-weight: 600; color: #1f2937; font-size: inherit;
}
.article-body em { font-style: italic; color: #4b5563; }
.article-body ul, .article-body ol { margin: 0.85rem 0; padding-left: 1.6rem; color: #374151; }
.article-body li { margin: 0.45rem 0; }
.article-body ul li { list-style: disc; }
.article-body ol li { list-style: decimal; }
.article-body blockquote {
  margin: 1.1rem 0; padding: 0.85rem 1.1rem;
  border-left: 3px solid #2F5D4A;
  background: #E4EDE7;
  border-radius: 0 0.6rem 0.6rem 0; color: #4b5563;
  font-size: 0.95rem;
}
/* 表格：样式统一在 styles/prose.css，这里不再覆盖（原来这里另写了一套圆角灰底，
   和展厅的细线版式并存，改一处另一处不动） */
.article-body .code-block { background: #1e293b; color: #e2e8f0; padding: 1rem; border-radius: 0.5rem; overflow-x: auto; margin: 1rem 0; font-size: 0.875rem; }
.article-body .code-block code { background: none; color: inherit; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }

/* ===== 术语标记：去图标、改用小圆点 + 下划线，避免浏览器 data URI 图标渲染异常 ===== */
.term-mark {
  display: inline;
  padding: 0 0.125rem;
  margin: 0 0.0625rem;
  border-radius: 0.2rem;
  background: rgba(67, 176, 134, 0.1);
  color: #2F5D4A;
  font-weight: 500;
  cursor: help;
  /* 用下划虚线 + 小圆点前缀的方式暗示"可解释术语"，不依赖外部图标 */
  border-bottom: 1px dashed rgba(15, 118, 110, 0.55);
  transition: background 0.2s, color 0.2s;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
  font-size: 0.97em;  /* 比正文略小 3%，不突兀 */
}
.term-mark::before {
  /* 非常小的实心圆点前缀（3×3），替代 12px 方框图标 */
  content: '';
  display: inline-block;
  width: 3px; height: 3px;
  border-radius: 9999px;
  background: #2F5D4A;
  margin: 0 0.18rem 0.22rem 0;
  vertical-align: middle;
  opacity: 0.85;
}
.term-mark:hover,
.term-mark:focus-visible {
  background: rgba(67, 176, 134, 0.2);
  color: #274d3d;
  border-bottom-color: #274d3d;
}
/* 键盘聚焦时给一个清晰的焦点环：正文里元素小，默认 outline 太细看不清 */
.term-mark:focus-visible {
  outline: 2px solid #43B086;
  outline-offset: 2px;
  border-radius: 3px;
}

/* ===== 引用角标 ===== */
.cite-badge {
  display: inline-flex; align-items: center; justify-content: center;
  width: 1rem; height: 1rem; margin: 0 0.125rem; border-radius: 9999px;
  background: rgba(67, 176, 134, 0.15); color: #2F5D4A;
  font-size: 0.625rem; font-weight: 700; cursor: pointer;
  vertical-align: super; transition: all 0.2s;
  font-family: inherit;
}
.cite-badge:hover { background: #2F5D4A; color: white; }

/* ===== 行数限制 ===== */
.line-clamp-2 { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
</style>
