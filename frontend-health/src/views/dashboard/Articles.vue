<template>
  <div class="ar-page">
    <!-- ===== 顶带 ===== -->
    <div class="ar-band">
      <StarCrumbs
          hub-label="知识中心"
          hub-group="knowledge"
          :hub-icon="BookOpen"
          leaf-label="科普文章"
          :leaf-icon="Newspaper"
              hide-on-mobile />
      <div class="ttl"><Library :size="15" />科普星文 · 书阁</div>
      <span class="date"><Calendar :size="11" />{{ todayLabel }} · 第{{ volumeNo }}卷</span>
    </div>

    <!-- 后端不可用时的演示数据提示（2026-10-18）：
         列表已回退到本地 articleMock，必须明确告知，避免把 mock 当成真实内容 -->
    <div v-if="articleStore.usingMock" class="ar-demo-tip">
      <AlertTriangle :size="13" />
      后端未连接，当前展示本地演示数据（{{ articles.length }} 篇 / {{ topicList.length }} 个主题），仅用于界面预览
    </div>

    <!-- ===== 书架视图 ===== -->
    <template v-if="!selectedTopic">
      <!-- 星轨主题带 -->
      <div v-if="topicList.length > 0" class="ar-orbit">
        <div class="ar-orbit-track" :style="{ width: orbitTrackWidth }">
          <svg class="line" viewBox="0 0 1000 86" preserveAspectRatio="none" aria-hidden="true">
            <path d="M0,52 C120,20 210,74 330,44 C450,14 540,70 660,42 C780,16 880,66 1000,40" />
          </svg>
          <button
            v-for="(s, i) in orbitStars"
            :key="s.key"
            class="star-node"
            :class="{ on: topicFilter === s.key }"
            :style="{ left: s.left + '%', animationDelay: (0.1 + i * 0.05) + 's' }"
            @click="topicFilter = s.key"
          >
            <span class="nd">{{ s.ch }}</span><span class="lb">{{ s.lb }}</span>
          </button>
        </div>
      </div>

      <!-- 主体两栏 -->
      <div class="ar-main">
        <div class="ar-list">
          <!-- 三维联动检索：分类（星轨）× 人群 × 关键词/篇幅 -->
          <div v-if="!loading && !error && topicList.length > 0" class="ar-filters">
            <div class="ar-search">
              <Search :size="13" class="s-ic" />
              <input
                v-model="keyword"
                type="search"
                placeholder="搜标题、主题、摘要…"
                aria-label="搜索科普文章"
              />
              <button v-if="keyword" class="s-clr" aria-label="清空搜索" @click="keyword = ''">×</button>
            </div>
            <div class="ar-lens">
              <button
                v-for="l in lengthFilters"
                :key="l.key"
                class="lchip"
                :class="{ on: selectedLength === l.key }"
                @click="selectedLength = l.key"
              >{{ l.label }}</button>
            </div>
            <button v-if="isSearchMode" class="ar-reset" @click="resetFilters">重置</button>
          </div>

          <!-- 星域筛选 -->
          <div v-if="!loading && !error && topicList.length > 0" class="ar-chips">
            <button
              v-for="item in audienceFilters"
              :key="item.key"
              class="chip"
              :class="{ on: selectedAudience === item.key }"
              @click="selectedAudience = item.key"
            >
              <span v-if="item.isUser">✦ </span>{{ item.label }}
            </button>
            <span class="ar-count">
              {{ isSearchMode ? `${searchResults.length} 篇` : `${filteredTopicList.length} 个主题` }}
            </span>
          </div>

          <!-- 检索命中：按文章粒度展示（关键词/篇幅参与时） -->
          <div v-if="!loading && !error && isSearchMode && searchResults.length > 0" class="ar-cards ar-hits">
            <button
              v-for="(a, i) in searchResults"
              :key="a.id"
              class="bk hit"
              :style="{ animationDelay: (0.1 + i * 0.04) + 's' }"
              @click="openArticleById(a.id)"
            >
              <span class="cover hit-cover">
                <b>{{ (a.topic || a.title).slice(0, 1) }}</b>
                <i class="tag">{{ lenLabel(a.lengthType) }}</i>
              </span>
              <span class="meta">
                <h5>{{ a.title }}</h5>
                <p>{{ a.summary }}</p>
                <span class="auds">
                  <i v-for="t in hitTags(a)" :key="t">{{ t }}</i>
                </span>
                <span class="go">约 {{ a.wordCount || 0 }} 字 · 立即阅读 <ChevronRight :size="11" /></span>
              </span>
            </button>
          </div>

          <!-- 书卡（浏览态：按主题聚合） -->
          <div v-if="!loading && !error && !isSearchMode && filteredTopicList.length > 0" class="ar-cards">
            <button
              v-for="(topic, i) in filteredTopicList"
              :key="topic.id"
              class="bk"
              :style="{ animationDelay: (0.14 + i * 0.06) + 's' }"
              @click="selectTopic(topic)"
            >
              <span class="cover">
                <b>{{ topic.id.slice(0, 1) }}</b>
                <i class="tag">{{ topic.category || '科普' }}</i>
              </span>
              <span class="meta">
                <h5>{{ topic.label }} <BadgeCheck :size="11" /></h5>
                <p>{{ topic.description }}</p>
                <span class="auds"><i v-for="a in topic.audiences" :key="a">{{ a }}</i></span>
                <span class="go">3 种篇幅 · 开始阅读 <ChevronRight :size="11" /></span>
              </span>
            </button>
          </div>

          <!-- 加载中 -->
          <div v-if="loading" class="ar-state">
            <div class="spin-ring"></div>
            <p class="mt-3 text-sm">正在点亮书阁的星辰...</p>
          </div>
          <!-- 加载出错 -->
          <div v-else-if="error" class="ar-state">
            <AlertTriangle :size="26" class="st-ic warn" />
            <p class="st-tt">{{ error }}</p>
            <button class="gold-btn" @click="articleStore.fetchArticles()">点击重试</button>
          </div>
          <!-- 数据库无文章 -->
          <div v-else-if="articles.length === 0" class="ar-state">
            <BookOpen :size="26" class="st-ic" />
            <p class="st-tt">书阁暂无藏书</p>
            <p v-if="userStore.user?.role !== 'admin'" class="st-ds">请联系管理员初始化科普文章数据</p>
            <template v-else>
              <p class="st-ds">首次使用需初始化数据，点击下方按钮生成 Demo 文章</p>
              <button class="gold-btn" :disabled="resetting" @click="resetDemo">
                {{ resetting ? '初始化中...' : '✦ 一键初始化 Demo 数据' }}
              </button>
            </template>
          </div>
          <!-- 检索无结果 -->
          <div v-else-if="isSearchMode && searchResults.length === 0" class="ar-state">
            <BookOpen :size="26" class="st-ic" />
            <p class="st-tt">没有匹配「{{ keyword || '所选篇幅' }}」的文章</p>
            <button class="gold-btn" @click="resetFilters">清空筛选</button>
          </div>
          <!-- 筛选无结果 -->
          <div v-else-if="!isSearchMode && filteredTopicList.length === 0" class="ar-state">
            <BookOpen :size="26" class="st-ic" />
            <p class="st-tt">暂无适配「{{ currentAudienceLabel }}」的科普主题</p>
            <button class="gold-btn" @click="selectedAudience = 'all'">查看全部主题</button>
          </div>
        </div>

        <!-- 篇牍侧栏（静态预览） -->
        <aside class="ar-side">
          <div class="side-h"><ScrollText :size="11" />篇牍 · 篇幅选择</div>
          <div
            v-for="opt in lengthOptions"
            :key="opt.key"
            class="pick"
            :class="{ reco: opt.recommended }"
          >
            <div class="ph"><b>{{ opt.label }}</b><span>{{ opt.wordCount }}</span></div>
            <p>{{ opt.description }}</p>
            <span v-if="opt.recommended" class="reco-tag">✦ 星标推荐</span>
            <div class="rt"><Clock :size="10" />{{ opt.readTime }}</div>
          </div>
          <div class="side-note">
            从书架选一册藏书，篇牍随即点亮 —— 不确定选哪个？推荐从 <b>深度文</b> 开始。
          </div>
        </aside>
      </div>
    </template>

    <!-- ===== 篇牍视图 ===== -->
    <template v-else>
      <div class="ar-viewbar">
        <button class="backlink" @click="selectedTopic = null"><ChevronLeft :size="11" />返回书架</button>
        <b class="vb-tt">{{ selectedTopic.category }} · {{ selectedTopic.label }}</b>
        <span class="crumb">书阁 / 篇牍</span>
      </div>
      <div class="ar-lenwrap">
        <div class="len-grid">
          <button
            v-for="opt in lengthOptions"
            :key="opt.key"
            class="len"
            :class="{ reco: opt.recommended }"
            @click="openArticle(opt.key)"
          >
            <span v-if="opt.recommended" class="seal">✦ 星标推荐</span>
            <div class="ic"><component :is="opt.icon" :size="16" /></div>
            <h5>{{ opt.label }}</h5>
            <div class="wc">{{ opt.wordCount }} · {{ opt.readTime.replace('预计阅读 ', '') }}</div>
            <p>{{ opt.description }}</p>
            <ul>
              <li v-for="(f, fi) in opt.features" :key="fi"><CheckCircle :size="11" />{{ f }}</li>
            </ul>
            <div class="foot">
              <span>{{ opt.readTime.replace('预计阅读 ', '') }}</span>
              <b>开始阅读 <ChevronRight :size="11" /></b>
            </div>
          </button>
        </div>
        <div class="len-note">不确定选哪个？推荐从 <b>深度文</b> 开始，内容完整且篇幅适中</div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useUserStore } from '@/stores/user'
import { useArticleStore } from '@/stores/article'
import { CROWD_TO_AUDIENCE, CROWD_LABELS, ARTICLE_AUDIENCE_FILTERS } from '@/constants'
import StarCrumbs from '@/components/StarCrumbs.vue'
import {
  Library, Calendar, ChevronRight, ChevronLeft, BadgeCheck, ScrollText, Clock,
  CheckCircle, Zap, FlaskConical, GraduationCap, BookOpen, AlertTriangle, Newspaper, Search
} from 'lucide-vue-next'
import { LEN_LABEL } from '@/api/articleMock'
import { splitTags, primaryTag } from '@/utils/articleTags'

const router = useRouter()
const userStore = useUserStore()
const articleStore = useArticleStore()

// 星轨面包屑：首页 / 知识中心中转站

// 从 store 获取文章列表和状态
const articles = computed(() => articleStore.articles)
const loading = computed(() => articleStore.loading)
const error = computed(() => articleStore.error)

// ===== 书阁日期 / 卷号 =====
const _now = new Date()
const _start = new Date(_now.getFullYear(), 0, 1)
const todayLabel = `${_now.getFullYear()}-${String(_now.getMonth() + 1).padStart(2, '0')}-${String(_now.getDate()).padStart(2, '0')}`
const volumeNo = Math.ceil(((_now.getTime() - _start.getTime()) / 86400000 + _start.getDay() + 1) / 7)

// ===== 适配人群筛选（星域） =====
interface AudienceFilter {
  key: string
  label: string
  isUser?: boolean
}

const selectedAudience = ref<string>('all')

const audienceFilters = computed<AudienceFilter[]>(() => {
  const filters: AudienceFilter[] = [{ key: 'all', label: '全部星域' }]
  const userCrowd = userStore.user?.crowdType
  const userLabel = CROWD_LABELS[userCrowd || '普通人'] || '普通人群'

  if (userCrowd && CROWD_TO_AUDIENCE[userCrowd]) {
    filters.push({ key: 'user', label: `我的人群(${userLabel})`, isUser: true })
  }

  for (const item of ARTICLE_AUDIENCE_FILTERS) {
    filters.push({ key: item.key, label: item.label })
  }
  return filters
})

const currentAudienceLabel = computed(() => {
  const f = audienceFilters.value.find(x => x.key === selectedAudience.value)
  return f?.label || '全部'
})

// ===== 主题数据（从后端文章动态提取） =====
interface TopicMeta {
  id: string
  label: string
  category: string
  description: string
  audience: string
  audiences: string[]
}

const topicList = computed<TopicMeta[]>(() => {
  const arts = articles.value
  if (!arts || arts.length === 0) return []

  const topicMap = new Map<string, TopicMeta>()
  for (const a of arts) {
    const key = a.topic
    // category 是多值字段（"慢病管理/运动营养/…"），取第一段作主分类，
    // 否则星轨上会出现一长串复合标签、并且同一主题被拆成多个节点。
    const primary = primaryTag(a.category)
    if (!topicMap.has(key)) {
      topicMap.set(key, {
        id: key,
        label: a.topic,
        category: primary || '科普',
        description: a.summary || '',
        audience: a.audience || '',
        audiences: [a.audience].filter(Boolean) as string[]
      })
    } else {
      const existing = topicMap.get(key)!
      if (a.audience && !existing.audiences.includes(a.audience)) {
        existing.audiences.push(a.audience)
      }
    }
  }
  return Array.from(topicMap.values())
})

// ===== 星轨主题带：全部 ✦ + 各分类星标 =====
const topicFilter = ref<string>('all')

/**
 * 星轨节点按**分类**聚合（2026-10-18 调整）。
 *
 * 原来按主题（`t.id`）出节点、却把 `t.category` 当标签显示：只有 3 个主题时
 * 看不出问题；文章扩到 24 个主题后，星轨上出现 24 个节点、标签只有 6 种
 * （慢病管理/运动营养/…）重复 4 次，节点互相压字完全没法点。
 * 改为按分类聚合：6 个节点、标签唯一，语义也更贴近"星域"。
 */
const orbitStars = computed(() => {
  const categories = Array.from(
    new Set(topicList.value.map(t => t.category).filter(Boolean))
  )
  const stars = [
    { key: 'all', ch: '✦', lb: '全部' },
    ...categories.map(c => ({ key: c, ch: c.slice(0, 1), lb: c }))
  ]
  const n = stars.length
  return stars.map((s, i) => ({ ...s, left: n === 1 ? 50 : 4 + (i * 92) / (n - 1) }))
})

/**
 * 星轨轨道宽度：节点多了就横向滚动，不再挤成一团。
 * 每个节点预留 88px，容器不足时铺满（max(100%, n×88px)）。
 */
const orbitTrackWidth = computed(() => {
  const min = orbitStars.value.length * 88
  return `max(100%, ${min}px)`
})

// 筛选后的主题列表（星轨分类 × 星域人群双重筛选）
const filteredTopicList = computed(() => {
  let all = topicList.value
  if (topicFilter.value !== 'all') {
    all = all.filter(t => t.category === topicFilter.value)
  }
  if (selectedAudience.value === 'all') return all
  if (selectedAudience.value === 'user') {
    const userCrowd = userStore.user?.crowdType || '普通人'
    const audiences = CROWD_TO_AUDIENCE[userCrowd] || ['普通人群']
    return all.filter(t => t.audiences.some(a => audiences.includes(a)))
  }
  return all.filter(t => t.audiences.includes(selectedAudience.value))
})

const selectedTopic = ref<TopicMeta | null>(null)

// ===== 三维联动检索：分类（星轨）× 人群 × 关键词/篇幅（2026-10-18） =====
// 说明：分类与人群是"浏览维度"，按主题聚合展示；关键词与篇幅是"检索维度"，
// 一旦参与就把列表切成文章粒度（一篇文章一个结果），点开直达对应篇幅。
const keyword = ref('')
const selectedLength = ref<'all' | 'short' | 'medium' | 'long'>('all')

const lengthFilters = [
  { key: 'all' as const, label: '全部篇幅' },
  { key: 'short' as const, label: '速读卡' },
  { key: 'medium' as const, label: '深度文' },
  { key: 'long' as const, label: '综述文' }
]

const isSearchMode = computed(
  () => keyword.value.trim().length > 0 || selectedLength.value !== 'all'
)

/** 当前人群筛选对应的受众标签集合；all = 不限 */
const audienceScope = computed<string[] | null>(() => {
  if (selectedAudience.value === 'all') return null
  if (selectedAudience.value === 'user') {
    const userCrowd = userStore.user?.crowdType || '普通人'
    return CROWD_TO_AUDIENCE[userCrowd] || ['普通人群']
  }
  return [selectedAudience.value]
})

/** 文章粒度的搜索结果：三个维度同时生效（交集） */
const searchResults = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  const scope = audienceScope.value
  return articles.value.filter(a => {
    if (topicFilter.value !== 'all' && a.category !== topicFilter.value) return false
    if (scope && !scope.includes(a.audience)) return false
    if (selectedLength.value !== 'all' && a.lengthType !== selectedLength.value) return false
    if (!k) return true
    return [a.title, a.topic, a.summary, a.category, a.audience]
      .some(v => String(v || '').toLowerCase().includes(k))
  })
})

/** 命中卡上的标签：分类（多值取前两段）+ 人群（篇幅已显示在封面角标） */
function hitTags(a: any): string[] {
  return [...splitTags(a.category).slice(0, 2), a.audience].filter(Boolean) as string[]
}

/** 篇幅中文名（后端 lengthType 是字符串，收窄成 Record 索引避免 any 下标报错） */
function lenLabel(t: unknown): string {
  return (LEN_LABEL as Record<string, string>)[String(t)] || '深度文'
}

function openArticleById(id: number) {
  router.push(`/dashboard/article-detail/${id}`)
}

function resetFilters() {
  keyword.value = ''
  selectedLength.value = 'all'
  selectedAudience.value = 'all'
  topicFilter.value = 'all'
}

function selectTopic(topic: TopicMeta) {
  selectedTopic.value = topic
}

// ===== 篇牍（篇幅选项） =====
const lengthOptions = computed(() => [
  {
    key: 'short' as const,
    label: '速读卡',
    icon: Zap,
    wordCount: '约 300 字',
    description: '快速掌握核心要点，适合碎片化阅读，三句话讲清「是什么、吃多少、怎么选」。',
    features: ['1分钟速览', '核心数据一览', '关键结论前置'],
    readTime: '预计阅读 1 分钟',
    recommended: false
  },
  {
    key: 'medium' as const,
    label: '深度文',
    icon: FlaskConical,
    wordCount: '约 1500 字',
    description: '循证论证 + 实操方案，机制讲透、内容完整且篇幅适中，读完即可落地。',
    features: ['循证医学依据', '分步实操指南', '适用人群分析', '常见误区避坑'],
    readTime: '预计阅读 5-8 分钟',
    recommended: true
  },
  {
    key: 'long' as const,
    label: '综述文',
    icon: GraduationCap,
    wordCount: '约 2500 字',
    description: '含学术争议与前沿研究，全景综述：剂量、时机、人群差异一网打尽。',
    features: ['完整知识体系', '学术争议解析', '最新研究进展', 'Meta分析支持'],
    readTime: '预计阅读 10-15 分钟',
    recommended: false
  }
])

function openArticle(lengthType: 'short' | 'medium' | 'long') {
  if (!selectedTopic.value) return
  const topicArticles = articles.value.filter(
    a => a.topic === selectedTopic.value!.id && a.lengthType === lengthType
  )
  if (topicArticles.length > 0) {
    router.push(`/dashboard/article-detail/${topicArticles[0].id}`)
  }
}

const resetting = ref(false)

async function resetDemo() {
  resetting.value = true
  try {
    const { api } = await import('@/api')
    await api.article.generate('钙与骨骼健康', '老年人')
    await api.article.generate('健身蛋白质摄入指南', '健身')
    await articleStore.fetchArticles()
  } catch (e: any) {
    console.warn('初始化 Demo 失败', e)
  } finally {
    resetting.value = false
  }
}

onMounted(async () => {
  try { userStore.init() } catch { /* ignore */ }
  await articleStore.fetchArticles()
})
</script>

<style scoped>
/* ================= P8-A 星藏书阁 ================= */
.ar-page {
  font-family: 'Noto Sans SC', -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif;
  background:
    radial-gradient(ellipse at 78% -8%, rgba(217, 162, 74, .14), transparent 44%),
    linear-gradient(168deg, #1C1710, #12100A 62%);
  border-radius: 18px;
  color: #F0E2C4;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  min-height: 620px;
}
.ar-page button { font-family: inherit; cursor: pointer; }

/* 入场动效（backwards：结束后归还 transform，hover 不受影响） */
@keyframes arRise {
  from { opacity: 0; transform: translateY(16px); }
  to { opacity: 1; transform: none; }
}

/* ===== 顶带 ===== */
.ar-band {
  display: flex; align-items: center; gap: 12px;
  padding: 16px 24px 12px;
  border-bottom: 1px solid rgba(217, 162, 74, .2);
  animation: arRise .7s ease backwards;
}
.ar-band .ttl {
  font-size: 15px; font-weight: 900; letter-spacing: .1em; color: #F6EAD6;
  display: inline-flex; align-items: center; gap: 7px;
}
.ar-band .ttl svg { color: #E8B973; }
.ar-band .date {
  margin-left: auto; display: inline-flex; align-items: center; gap: 6px;
  font-size: 11px; color: #B9A78A;
  border: 1px solid rgba(217, 162, 74, .3); background: rgba(217, 162, 74, .08);
  border-radius: 999px; padding: 3px 10px;
}
.ar-band .date svg { color: #E8B973; }

/* 演示数据提示条：低调但明确，暖金同族，不抢正文视线 */
.ar-demo-tip {
  display: flex; align-items: center; gap: 6px;
  margin: 10px 0 0; padding: 7px 12px;
  font-size: 11.5px; line-height: 1.5; color: #8A6D3B;
  border: 1px dashed rgba(217, 162, 74, .45);
  background: rgba(217, 162, 74, .07);
  border-radius: 10px;
}
.ar-demo-tip svg { flex-shrink: 0; color: #C08A2E; }

/* ===== 星轨主题带 ===== */
.ar-orbit {
  position: relative; height: 86px;
  border-bottom: 1px solid rgba(217, 162, 74, .14);
  /* 节点多时横向滚动，而不是压成一团（2026-10-18：24 个主题时轨道溢出） */
  overflow-x: auto; overflow-y: hidden;
  scrollbar-width: none;
  animation: arRise .7s ease .08s backwards;
}
.ar-orbit::-webkit-scrollbar { display: none; }
.ar-orbit-track { position: relative; height: 86px; min-width: 100%; }
.ar-orbit .line { position: absolute; inset: 0; width: 100%; height: 100%; }
.ar-orbit .line path {
  fill: none; stroke: rgba(217, 162, 74, .32); stroke-width: 1.1;
  stroke-dasharray: 4 7; vector-effect: non-scaling-stroke;
}
/* 星轨数据球入场：关键帧内链式保留 -50% 居中位移，避免动画期间丢失定位偏移 */
@keyframes arStarIn {
  from { opacity: 0; transform: translate(-50%, -50%) translateY(16px); }
  to { opacity: 1; transform: translate(-50%, -50%); }
}
.star-node {
  position: absolute; top: 50%; transform: translate(-50%, -50%);
  display: flex; flex-direction: column; align-items: center; gap: 5px;
  background: none; border: none; z-index: 3;
  animation: arStarIn .6s ease backwards;
}
.star-node .nd {
  width: 30px; height: 30px; border-radius: 50%;
  border: 1px solid rgba(217, 162, 74, .45); color: #9A8A6C;
  display: flex; align-items: center; justify-content: center;
  background: rgba(24, 19, 12, .92); transition: .3s;
  font-size: 10.5px; font-weight: 700; letter-spacing: .02em;
}
.star-node .lb {
  font-size: 10px; color: #8C7A5E; letter-spacing: .08em;
  transition: .3s; white-space: nowrap;
  /* 分类名可能较长（如"青少年营养"）：限定宽度省略，避免相邻节点文字互压 */
  max-width: 76px; overflow: hidden; text-overflow: ellipsis;
}
.star-node:hover .nd { color: #E8B973; border-color: #E8B973; box-shadow: 0 0 14px rgba(217, 162, 74, .4); }
.star-node.on .nd {
  color: #14110B; background: linear-gradient(135deg, #E8B973, #B36B2A);
  border-color: #E8B973; box-shadow: 0 0 18px rgba(217, 162, 74, .55);
}
.star-node.on .lb { color: #E8B973; }

/* ===== 主体两栏（浅芯暖纸） ===== */
.ar-main {
  flex: 1; display: grid; grid-template-columns: 1fr 264px; gap: 0; min-height: 0;
  animation: arRise .7s ease .16s backwards;
  background:
    radial-gradient(rgba(46, 42, 34, .05) 1px, transparent 1.2px) 0 0 / 7px 7px,
    #FDFAF3;
  color: #55503F;
}
.ar-list { padding: 16px 20px 20px; min-width: 0; }
.ar-side {
  border-left: 1px solid rgba(184, 134, 59, .28);
  padding: 16px 16px 20px; background: #F8F2E3;
}

/* 星域筛选 */
.ar-chips { display: flex; gap: 7px; flex-wrap: wrap; margin-bottom: 14px; }
.chip {
  font-size: 11.5px; padding: 5px 13px; border-radius: 999px;
  border: 1px solid rgba(184, 134, 59, .35); background: rgba(184, 134, 59, .06);
  color: #8a6d3b; transition: .25s; letter-spacing: .04em;
}
.chip:hover { color: #B8863B; border-color: #B8863B; }
.chip.on {
  color: #FDFAF3; background: linear-gradient(135deg, #C99A4B, #A0722F);
  border-color: transparent; font-weight: 700;
}
.ar-count { font-size: 10.5px; color: #847C63; margin-left: auto; align-self: center; }

/* ===== 三维联动检索条（关键词 + 篇幅） ===== */
.ar-filters {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  margin-bottom: 10px;
}
.ar-search {
  position: relative; flex: 1 1 240px; min-width: 200px;
  display: flex; align-items: center;
}
.ar-search .s-ic { position: absolute; left: 11px; color: #A7926C; pointer-events: none; }
.ar-search input {
  width: 100%; font-family: inherit; font-size: 12.5px; color: #4A4335;
  padding: 8px 30px 8px 32px; border-radius: 999px;
  border: 1px solid rgba(184, 134, 59, .35); background: #FDFAF3;
  transition: border-color .25s, box-shadow .25s;
}
.ar-search input::placeholder { color: #B3A588; }
.ar-search input:focus {
  outline: none; border-color: #C99A4B;
  box-shadow: 0 0 0 3px rgba(201, 154, 75, .14);
}
/* 去掉浏览器自带的 search 清除按钮，用自定义的 */
.ar-search input::-webkit-search-cancel-button { display: none; }
.ar-search .s-clr {
  position: absolute; right: 6px; width: 20px; height: 20px; border-radius: 50%;
  border: none; background: rgba(184, 134, 59, .12); color: #8A6D3B;
  font-size: 14px; line-height: 1; display: flex; align-items: center; justify-content: center;
}
.ar-search .s-clr:hover { background: rgba(184, 134, 59, .22); }
.ar-lens { display: flex; gap: 6px; flex-wrap: wrap; }
.lchip {
  font-size: 11.5px; padding: 6px 12px; border-radius: 999px;
  border: 1px solid transparent; background: rgba(184, 134, 59, .06);
  color: #8A6D3B; transition: .25s; letter-spacing: .03em;
}
.lchip:hover { background: rgba(184, 134, 59, .14); }
.lchip.on {
  color: #FDFAF3; background: linear-gradient(135deg, #C99A4B, #A0722F);
  font-weight: 700;
}
.ar-reset {
  font-size: 11px; padding: 6px 12px; border-radius: 999px;
  border: 1px dashed rgba(184, 134, 59, .45); background: transparent; color: #8A6D3B;
}
.ar-reset:hover { border-style: solid; color: #B8863B; }

/* 检索命中卡：去掉封面的窄条比例，信息更密 */
.ar-hits .hit .hit-cover { width: 54px; flex: 0 0 54px; }
.ar-hits .hit .cover .tag { font-size: 8.5px; letter-spacing: 0; }
.ar-hits .hit h5 { font-size: 12.5px; line-height: 1.45; }
.ar-hits .hit p {
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 书卡（字纹藏书封面） */
.ar-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.bk {
  position: relative; border: 1px solid rgba(184, 134, 59, .35); border-radius: 14px;
  overflow: hidden; background: #FDFAF3;
  transition: transform .35s, border-color .35s, box-shadow .35s;
  display: flex; cursor: pointer; text-align: left; padding: 0;
  animation: arRise .55s ease backwards;
}
.bk:hover {
  transform: translateY(-3px); border-color: rgba(184, 134, 59, .7);
  box-shadow: 0 16px 32px -16px rgba(46, 42, 34, .35), 0 0 18px rgba(184, 134, 59, .12);
}
.bk .cover {
  width: 74px; flex-shrink: 0; position: relative;
  display: flex; align-items: center; justify-content: center;
  background:
    radial-gradient(circle at 30% 22%, rgba(184, 134, 59, .16), transparent 68%),
    linear-gradient(160deg, #F5EDDA, #EFE2C4);
}
.bk .cover::after {
  content: ''; position: absolute; inset: 0;
  background-image: radial-gradient(rgba(184, 134, 59, .35) 1px, transparent 1.5px);
  background-size: 17px 17px; opacity: .3;
}
.bk .cover b {
  position: relative; z-index: 2;
  font-family: 'Noto Serif SC', serif; font-size: 30px; font-weight: 900;
  color: #B8863B; text-shadow: 0 2px 10px rgba(184, 134, 59, .3);
}
.bk .cover .tag {
  position: absolute; bottom: 5px; left: 0; right: 0; z-index: 2;
  text-align: center; font-style: normal; font-size: 8.5px;
  letter-spacing: .18em; color: #A08F6E;
}
.bk .meta { padding: 11px 12px; min-width: 0; display: block; }
.bk .meta h5 {
  font-size: 13.5px; font-weight: 700; color: #2E2A22; letter-spacing: .03em;
  display: flex; align-items: center; gap: 6px;
}
.bk .meta h5 svg { color: #A0722F; flex-shrink: 0; }
.bk .meta p {
  font-size: 10.8px; line-height: 1.7; color: #847C63; margin-top: 4px;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.bk .auds { margin-top: 7px; display: flex; gap: 4px; flex-wrap: wrap; }
.bk .auds i {
  font-style: normal; font-size: 9px; padding: 1.5px 7px; border-radius: 99px;
  background: rgba(184, 134, 59, .1); color: #8a6d3b; border: 1px solid rgba(184, 134, 59, .28);
}
.bk .go {
  margin-top: 8px; font-size: 10.5px; color: #B8863B;
  display: inline-flex; align-items: center; gap: 3px; font-weight: 600;
}
.bk .go svg { transition: .25s; }
.bk:hover .go svg { transform: translateX(3px); }

/* 空态 / 加载态 */
.ar-state { text-align: center; padding: 52px 20px; color: #847C63; }
.ar-state .st-ic { color: rgba(184, 134, 59, .75); }
.ar-state .st-ic.warn { color: #B5442E; }
.ar-state .st-tt { font-size: 13.5px; color: #2E2A22; margin-top: 10px; font-weight: 700; }
.ar-state .st-ds { font-size: 11.5px; margin-top: 6px; color: #847C63; }
.ar-state .gold-btn {
  margin-top: 14px; font-size: 12px; font-weight: 700; letter-spacing: .04em;
  color: #FDFAF3; background: linear-gradient(135deg, #C99A4B, #A0722F);
  border: none; border-radius: 999px; padding: 7px 16px; transition: .25s;
  box-shadow: 0 8px 20px -8px rgba(184, 134, 59, .5);
}
.ar-state .gold-btn:hover { filter: brightness(1.08); }
.ar-state .gold-btn:disabled { opacity: .55; cursor: not-allowed; }
.spin-ring {
  width: 30px; height: 30px; margin: 0 auto;
  border: 2px solid rgba(184, 134, 59, .25); border-top-color: #B8863B;
  border-radius: 50%; animation: arSpin .8s linear infinite;
}
@keyframes arSpin { to { transform: rotate(360deg); } }

/* 篇牍侧栏 */
.side-h {
  font-size: 10.5px; letter-spacing: .2em; color: #A0722F;
  margin-bottom: 10px; display: flex; align-items: center; gap: 6px;
}
.pick {
  border: 1px solid rgba(184, 134, 59, .3); border-radius: 12px;
  padding: 11px 12px; margin-bottom: 10px; background: rgba(184, 134, 59, .05);
}
.pick.reco {
  border-color: rgba(184, 134, 59, .65);
  background: linear-gradient(160deg, rgba(184, 134, 59, .14), rgba(184, 134, 59, .04));
}
.pick .ph { display: flex; align-items: baseline; gap: 7px; }
.pick .ph b { font-size: 12.5px; color: #2E2A22; font-weight: 700; }
.pick .ph span { font-size: 9.5px; color: #A08F6E; margin-left: auto; }
.pick p { font-size: 10.5px; line-height: 1.7; color: #847C63; margin-top: 4px; }
.pick .reco-tag {
  display: inline-block; margin-top: 7px; font-size: 9px; font-weight: 700;
  letter-spacing: .1em; color: #FDFAF3;
  background: linear-gradient(135deg, #C99A4B, #A0722F);
  padding: 2px 9px; border-radius: 99px;
}
.pick .rt {
  margin-top: 7px; font-size: 10px; color: #847C63;
  display: flex; align-items: center; gap: 5px;
}
.pick .rt svg { color: #B8863B; }
.side-note {
  margin-top: 12px; padding: 10px 11px; border-radius: 10px;
  border: 1px dashed rgba(184, 134, 59, .4);
  font-size: 10.5px; line-height: 1.8; color: #847C63;
}
.side-note b { color: #B8863B; }

/* ===== 篇牍视图 ===== */
.ar-viewbar {
  display: flex; align-items: center; gap: 12px;
  padding: 14px 24px; border-bottom: 1px solid rgba(217, 162, 74, .18);
  animation: arRise .6s ease backwards;
}
.ar-viewbar .vb-tt { font-size: 13.5px; color: #F6EAD6; letter-spacing: .06em; }
.ar-viewbar .crumb { font-size: 10.5px; color: #8C7A5E; margin-left: auto; }
.backlink {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 11.5px; color: #B9A78A; background: none;
  border: 1px solid rgba(217, 162, 74, .3); border-radius: 99px;
  padding: 4px 12px; transition: .25s;
}
.backlink:hover { color: #E8B973; border-color: #D9A24A; }
.ar-lenwrap {
  flex: 1; padding: 20px 24px 24px; animation: arRise .7s ease .08s backwards;
  background:
    radial-gradient(rgba(46, 42, 34, .05) 1px, transparent 1.2px) 0 0 / 7px 7px,
    #FDFAF3;
  color: #55503F;
}
.len-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
.len {
  border: 1px solid rgba(184, 134, 59, .35); border-radius: 16px; padding: 16px;
  background: #FDFAF3;
  cursor: pointer; transition: transform .35s, border-color .35s, box-shadow .35s;
  position: relative; text-align: left;
}
.len:hover {
  transform: translateY(-4px); border-color: rgba(184, 134, 59, .75);
  box-shadow: 0 18px 36px -18px rgba(46, 42, 34, .4), 0 0 18px rgba(184, 134, 59, .12);
}
.len.reco { border-color: rgba(184, 134, 59, .75); box-shadow: 0 0 22px rgba(184, 134, 59, .14); }
.len .seal {
  position: absolute; top: -9px; right: 12px;
  font-size: 9px; font-weight: 700; letter-spacing: .12em; color: #FDFAF3;
  background: linear-gradient(135deg, #C99A4B, #A0722F);
  padding: 3px 11px; border-radius: 99px;
}
.len .ic {
  width: 34px; height: 34px; border-radius: 10px;
  display: flex; align-items: center; justify-content: center;
  background: #F8F2E3; border: 1px solid rgba(184, 134, 59, .4);
  margin-bottom: 10px; color: #B8863B;
}
.len h5 { font-size: 14px; font-weight: 700; color: #2E2A22; }
.len .wc { font-size: 10px; color: #A08F6E; margin-top: 2px; }
.len p { font-size: 10.8px; line-height: 1.75; color: #847C63; margin-top: 8px; }
.len ul { list-style: none; margin-top: 9px; padding: 0; }
.len li {
  font-size: 10.3px; color: #55503F; display: flex; gap: 6px;
  align-items: flex-start; line-height: 1.7;
}
.len li svg { color: #5E8F5E; flex-shrink: 0; margin-top: 3px; }
.len .foot {
  margin-top: 11px; padding-top: 9px; border-top: 1px dashed rgba(184, 134, 59, .3);
  display: flex; justify-content: space-between; align-items: center;
  font-size: 10.5px; color: #847C63;
}
.len .foot b {
  color: #A0722F; font-size: 11px;
  display: inline-flex; align-items: center; gap: 4px;
}
.len-note {
  margin-top: 16px; text-align: center; font-size: 11px; color: #847C63;
}
.len-note b { color: #B8863B; }

/* ===== 响应式 ===== */
@media (max-width: 1020px) {
  .ar-main { grid-template-columns: 1fr; }
  .ar-side {
    border-left: none; border-top: 1px solid rgba(184, 134, 59, .28);
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px;
  }
  .side-h, .ar-side .side-note { grid-column: 1 / -1; }
  .ar-side .pick { margin-bottom: 0; }
}
@media (max-width: 760px) {
  .ar-cards { grid-template-columns: 1fr; }
  .len-grid { grid-template-columns: 1fr; }
  .ar-side { grid-template-columns: 1fr; }
  .star-node .lb { display: none; }
  .star-node .nd { width: 24px; height: 24px; font-size: 9px; }
}
</style>
