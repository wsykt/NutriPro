<template>
  <DemoShell :anchors="anchors" :foot-note="footNote">
    <!-- Hero -->
    <section class="sc-hero">
      <div class="hero-left">
        <p class="eyebrow">DEMO · 真实数据体验</p>
        <h1>把「该吃什么」<br />变成看得见、算得准的建议</h1>
        <p class="lede">
          同一份营养知识，按人群拆开、按篇幅分级、按数据体检。<br />
          浏览已发布的文章、食物成分和菜谱，点击卡片查看完整内容。
        </p>
      </div>
      <div class="hero-stats">
        <div class="stat"><b>{{ counts.articles || '—' }}</b><span>科普文章</span></div>
        <div class="stat"><b>{{ counts.topics || '—' }}</b><span>主题</span></div>
        <div class="stat"><b>{{ counts.foods || '—' }}</b><span>食物成分</span></div>
        <div class="stat"><b>{{ counts.recipes || '—' }}</b><span>菜谱</span></div>
      </div>
    </section>

    <div class="connection-strip" role="status" aria-live="polite">
      <span>{{ loading ? '正在连接数据服务…' : (loadWarnings.length ? '部分数据暂不可用' : '数据已同步') }}</span>
      <span v-if="lastLoaded">更新于 {{ lastLoaded }}</span>
      <button :disabled="loading" @click="load">{{ loading ? '同步中…' : '刷新数据' }}</button>
    </div>
    <div v-if="loadWarnings.length" class="state err" role="alert">{{ loadWarnings.join('；') }}</div>
    <section class="experience">
      <h2>从知识到一餐的行动</h2>
      <p>先选适合自己人群的文章，再查食物成分，最后找到一份可执行的菜谱。</p>
      <div><button @click="jumpSection('articles')">01 阅读科普 ↓</button><button @click="jumpSection('foods')">02 查食物 ↓</button><button @click="jumpSection('recipes')">03 选菜谱 ↓</button><a href="#/login">登录体验 AI 咨询 →</a><RouterLink to="/demo/workbench">试用新版饮食工作台 →</RouterLink></div>
    </section>
    <!-- 文章 -->
    <section id="articles" class="sec">
      <div class="sec-head">
        <span class="idx">01</span>
        <div>
          <h2>科普文章</h2>
          <p>{{ counts.topics }} 个主题 · 速读、深度、综述按实际可用篇幅展示 · 点卡片阅读</p>
        </div>
        <a class="spec-link" href="#/demo/specimen">排版样张 →</a>
      </div>

      <div class="filters">
        <div class="fgroup">
          <span class="ftag">分类</span>
          <button
            v-for="c in categories" :key="c" class="chip" :class="{ on: cat === c }"
            @click="cat = cat === c ? '' : c"
          >{{ c }}</button>
        </div>
        <div class="fgroup">
          <span class="ftag">人群</span>
          <button
            v-for="a in audiences" :key="a" class="chip" :class="{ on: aud === a }"
            @click="aud = aud === a ? '' : a"
          >{{ a }}</button>
        </div>
        <input v-model="kw" class="search" type="search" placeholder="搜索标题或摘要…" />
        <button v-if="cat || aud || kw" class="chip" @click="cat = ''; aud = ''; kw = ''">清除筛选</button>
      </div>

      <!-- 精选轮播：当前筛选下的前三篇，各带分类配图。手动可翻、可点圆点；
           悬停/聚焦暂停自动播放；系统开启「减少动态效果」时不自动播放。 -->
      <div
        v-if="leadSlides.length"
        class="lead-carousel"
        tabindex="0"
        role="region"
        aria-roledescription="carousel"
        aria-label="精选文章"
        @mouseenter="pauseAuto" @mouseleave="startAuto"
        @focusin="pauseAuto" @focusout="startAuto"
        @keydown.left.prevent="prevSlide" @keydown.right.prevent="nextSlide"
      >
        <figure
          :key="leadSlides[slideIdx].topic.id"
          class="lead"
          @click="openTopic(leadSlides[slideIdx].topic)"
        >
          <!-- 箭头与圆点都放在 media 里：它们相对「图片」定位，
               放在 figure 上会落到图注那一行去 -->
          <div class="lead-media">
            <img :src="leadSlides[slideIdx].figure.src" :alt="leadSlides[slideIdx].figure.alt"
                 loading="lazy" decoding="async" />

            <template v-if="leadSlides.length > 1">
              <button class="lc-nav prev" aria-label="上一篇" @click.stop="prevSlide">‹</button>
              <button class="lc-nav next" aria-label="下一篇" @click.stop="nextSlide">›</button>
              <div class="lc-dots" role="tablist" aria-label="选择精选文章">
                <button
                  v-for="(s, i) in leadSlides" :key="s.topic.id"
                  class="lc-dot" :class="{ on: i === slideIdx }"
                  role="tab" :aria-selected="i === slideIdx"
                  :aria-label="`第 ${i + 1} 篇：${s.topic.title}`"
                  @click.stop="goSlide(i)"
                />
              </div>
            </template>
          </div>

          <figcaption>
            <b>{{ leadSlides[slideIdx].topic.title }}</b>
            <span class="lead-cap">{{ leadSlides[slideIdx].figure.caption }}</span>
            <span class="lead-credit">{{ leadSlides[slideIdx].figure.credit }}</span>
          </figcaption>
        </figure>
      </div>

      <div v-if="loading" class="state">正在读取本地数据…</div>
      <div v-else-if="error" class="state err">{{ error }} <button type="button" @click="load">重新加载</button></div>
      <div v-else-if="!visibleTopics.length" class="state">没有匹配的主题，换个条件试试。</div>

      <div v-else class="tgrid">
        <article v-for="(t, ti) in visibleTopics" :key="t.id" class="tcard" @click="openTopic(t)">
          <img
            v-if="thumbOf(t, ti)"
            class="tthumb"
            :src="thumbOf(t, ti)!.src"
            :alt="thumbOf(t, ti)!.alt"
            :style="thumbStyle(ti)"
            loading="lazy" decoding="async"
          />
          <header>
            <span class="cat">{{ t.categories[0] }}</span>
            <span v-if="t.categories.length > 1" class="more">+{{ t.categories.length - 1 }}</span>
            <span class="aud">{{ t.audience }}</span>
          </header>
          <h3>{{ t.title }}</h3>
          <p class="sum">{{ t.summary }}</p>
          <footer>
            <span v-for="l in t.levels" :key="l.key" class="lvl">{{ l.label }} <i>{{ l.words }}字</i></span>
          </footer>
        </article>
      </div>
    </section>

    <!-- 食物库 -->
    <section id="foods" class="sec">
      <div class="sec-head">
        <span class="idx">02</span>
        <div>
          <h2>食物成分库</h2>
          <p>{{ counts.foods }} 条成分数据，按业务分类统计热量与条数 · 点食材看成分卡</p>
        </div>
        <a class="spec-link" href="#/demo/foods">搜索全部食物 →</a>
      </div>

      <div class="foods">
        <div class="bars">
          <div v-for="f in foodStats" :key="f.name" class="bar-row">
            <span class="bn">{{ f.name }}</span>
            <span class="bar"><i :style="{ width: f.pct + '%' }"></i></span>
            <span class="bc">{{ f.count }}</span>
            <span class="bk">{{ f.kcal }} kcal</span>
          </div>
        </div>
        <aside class="food-note">
          <p class="small">平均热量最高的分类</p>
          <p class="big">{{ topKcal.name }}</p>
          <p class="small">{{ topKcal.kcal }} kcal / 100g</p>
          <hr />
          <p class="small">分类均值只统计已有热量记录。不同食材与烹调方式存在差异，具体数值请查看食材详情。</p>
        </aside>
      </div>

      <div class="chips-row">
        <span class="ftag">常见食材</span>
        <button v-for="f in featuredFoods" :key="f.foodId" class="food-chip" @click="openFood(f.foodId)">
          {{ f.foodName }}<i>{{ f.calorie }} kcal</i>
        </button>
      </div>
    </section>

    <!-- 菜谱 -->
    <section id="recipes" class="sec">
      <div class="sec-head">
        <span class="idx">03</span>
        <div>
          <h2>菜谱</h2>
          <p>{{ counts.recipes }} 道菜，营养值由食材克数从食物库现算 · 点卡片看食材与营养构成</p>
        </div>
      </div>
      <div class="rgrid">
        <article v-for="r in recipeCards.slice(0, 8)" :key="r.id" class="rcard" @click="openRecipe(r.id)">
          <div class="rtop">
            <h3>{{ r.name }}</h3>
            <span class="rk">{{ r.kcal }}<i>kcal/100g</i></span>
          </div>
          <div class="rhead">
            <span class="rcat" :data-cat="r.tags[0]">{{ r.tags[0] }}</span>
            <span class="rsub">{{ r.tags.slice(1, 3).join(' · ') }}</span>
          </div>
          <p class="rdesc">{{ r.desc }}</p>
          <div class="rmeta">
            <span>蛋白 {{ r.protein }}g</span>
            <span>脂肪 {{ r.fat }}g</span>
            <span>碳水 {{ r.carb }}g</span>
          </div>
          <!-- 供能占比：按 蛋白4/脂肪9/碳水4 kcal·g⁻¹ 折算，比单纯列克数直观 -->
          <div class="rmacro" :aria-label="macroLabel(r)">
            <span class="rm-p" :style="{ width: macro(r).p + '%' }"></span>
            <span class="rm-f" :style="{ width: macro(r).f + '%' }"></span>
            <span class="rm-c" :style="{ width: macro(r).c + '%' }"></span>
          </div>
          <div class="rlegend">
            <span><i class="dot p"></i>蛋白 {{ macro(r).p }}%</span>
            <span><i class="dot f"></i>脂肪 {{ macro(r).f }}%</span>
            <span><i class="dot c"></i>碳水 {{ macro(r).c }}%</span>
          </div>
        </article>
      </div>
    </section>
  </DemoShell>
</template>

<script setup lang="ts">
import { fetchDemoList } from '@/api/demo'
/**
 * 演示展厅首页（公开，无需登录）
 *
 * 数据全部来自三只公开只读接口：/api/articles、/api/food/list、/api/recipes。
 * 刻意不走项目里的 axios 实例——那套拦截器 401 时会清 token 并跳登录页，
 * 而这里就是给没登录的人看的。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import DemoShell from './demo/DemoShell.vue'
import { splitTags } from '@/utils/articleTags'
import { articleFigure, type ArticleFigure } from '@/utils/articleMedia'

interface RawArticle {
  id: number
  title: string
  topic: string
  topicGroupId: string
  lengthType: 'short' | 'medium' | 'long'
  category?: string
  audience?: string
  summary?: string
  wordCount?: number
  sourcesJson?: string
}
type LenKey = 'short' | 'medium' | 'long'
interface TopicCard {
  id: string
  title: string
  categories: string[]
  audience: string
  summary: string
  levels: { key: LenKey; label: string; words: number }[]
  idOf: Partial<Record<LenKey, number>>
}
interface FoodRow { foodId: number; foodName: string; foodCategory: string; calorie: number | null }
interface RecipeRow {
  recipeId: number; recipeName: string; calories: number; protein: number; fat: number
  carbs: number; description: string; tags: string
}

const router = useRouter()
const loading = ref(true)
const error = ref('')
const loadWarnings = ref<string[]>([])
const lastLoaded = ref('')
function jumpSection(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
const raw = ref<RawArticle[]>([])
const foods = ref<FoodRow[]>([])
const recipes = ref<RecipeRow[]>([])

const cat = ref('')
const aud = ref('')
const kw = ref('')

const anchors = [
  { id: 'articles', label: '科普文章' },
  { id: 'foods', label: '食物成分' },
  { id: 'recipes', label: '菜谱' }
]

const LEN_LABEL: Record<string, string> = { short: '速读卡', medium: '深度文', long: '综述文' }
const LEN_ORDER = ['short', 'medium', 'long']
const FEATURED = ['牛奶', '鸡蛋', '豆腐', '西兰花', '鸡胸脯肉', '苹果', '米饭', '燕麦片(干生纯燕麦)']

const counts = computed(() => ({
  articles: raw.value.length,
  topics: new Set(raw.value.map(a => a.topicGroupId)).size,
  foods: foods.value.length,
  recipes: recipes.value.length
}))

const footNote = computed(
  () => `文章 ${counts.value.articles} 篇 · 食物 ${counts.value.foods} 条 · 菜谱 ${counts.value.recipes} 道`
)

const categories = computed(() =>
  Array.from(new Set(raw.value.flatMap(a => splitTags(a.category)))).sort()
)
const audiences = computed(() =>
  Array.from(new Set(raw.value.map(a => a.audience).filter(Boolean))) as string[]
)

const topics = computed<TopicCard[]>(() => {
  const map = new Map<string, TopicCard>()
  for (const a of raw.value) {
    const key = a.topicGroupId || String(a.id)
    let card = map.get(key)
    if (!card) {
      card = {
        id: key,
        title: a.topic || a.title,
        categories: splitTags(a.category),
        audience: a.audience || '',
        summary: a.summary || '',
        levels: [],
        idOf: {}
      }
      map.set(key, card)
    }
    card.levels.push({ key: a.lengthType, label: LEN_LABEL[a.lengthType] || a.lengthType, words: a.wordCount || 0 })
    card.idOf[a.lengthType] = a.id
    if ((a.summary || '').length > card.summary.length) card.summary = a.summary || ''
  }
  for (const c of map.values()) {
    c.levels.sort((x, y) => LEN_ORDER.indexOf(x.key) - LEN_ORDER.indexOf(y.key))
  }
  return Array.from(map.values())
})

/**
 * 卡片缩略图
 *
 * 一个分类只登记一张图，同分类的主题挨在一起时会出现"同一种餐盘连排三张"。
 * 两个不增加素材成本的办法：
 *   1) 主题若挂了多个分类，按序号轮换用不同分类的图（语义上也成立，它确实属于两类）；
 *   2) 同一张图用不同 object-position 取景——卡片是 3:1 的宽裁切，三段画面差别很明显。
 */
const THUMB_POS = ['50% 50%', '26% 45%', '74% 55%']

function thumbOf(t: TopicCard, i: number): ArticleFigure | null {
  const cats = t.categories?.length ? t.categories : ['x']
  for (const idx of [i % cats.length, 0]) {
    const f = articleFigure(cats[idx])
    if (f) return f
  }
  return null
}

function thumbStyle(i: number) {
  return { objectPosition: THUMB_POS[i % THUMB_POS.length] }
}

const visibleTopics = computed(() => {
  const k = kw.value.trim().toLowerCase()
  return topics.value.filter(t => {
    if (cat.value && !t.categories.includes(cat.value)) return false
    if (aud.value && t.audience !== aud.value) return false
    if (k && !(t.title + t.summary).toLowerCase().includes(k)) return false
    return true
  })
})

/** 精选轮播：当前筛选下的前三篇，各配分类图（同一分类共用一张，页面内不重复堆图） */
const leadSlides = computed(() => {
  // 显式构造数组而不是 map+filter：filter 不会把 `figure: ArticleFigure | null`
  // 收窄成非空，模板里访问 .figure.caption 会报 TS2531。
  const out: Array<{ topic: (typeof visibleTopics.value)[number]; figure: ArticleFigure }> = []
  for (const t of visibleTopics.value.slice(0, 3)) {
    const f = articleFigure(t.categories[0])
    if (f) out.push({ topic: t, figure: f })
  }
  return out
})
const slideIdx = ref(0)
/** 系统级「减少动态效果」：开了就不自动播放（无障碍基本要求） */
const prefersReduced = typeof window !== 'undefined'
  && !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches

function goSlide(i: number) {
  const n = leadSlides.value.length
  if (!n) return
  slideIdx.value = ((i % n) + n) % n
}
const nextSlide = () => goSlide(slideIdx.value + 1)
const prevSlide = () => goSlide(slideIdx.value - 1)

let autoTimer: ReturnType<typeof setInterval> | null = null
function startAuto() {
  if (prefersReduced || autoTimer || leadSlides.value.length < 2) return
  autoTimer = setInterval(() => goSlide(slideIdx.value + 1), 6000)
}
function pauseAuto() {
  if (autoTimer) { clearInterval(autoTimer); autoTimer = null }
}
// 筛选一变，回到第一张（否则可能停在已经不存在的下标上）
watch(leadSlides, () => { slideIdx.value = 0 })

/** 三大营养素供能占比（蛋白 4、脂肪 9、碳水 4 kcal/g）；全为 0 时返回等分避免除零 */
function macro(r: { protein: number | string; fat: number | string; carb: number | string }) {
  const p = Math.max(0, Number(r.protein) || 0) * 4
  const f = Math.max(0, Number(r.fat) || 0) * 9
  const c = Math.max(0, Number(r.carb) || 0) * 4
  const total = p + f + c
  if (total <= 0) return { p: 33, f: 34, c: 33 }
  return {
    p: Math.round((p / total) * 100),
    f: Math.round((f / total) * 100),
    c: Math.round((c / total) * 100)
  }
}
function macroLabel(r: any) {
  const m = macro(r)
  return `供能占比：蛋白 ${m.p}%、脂肪 ${m.f}%、碳水 ${m.c}%`
}

const foodStats = computed(() => {
  const bucket = new Map<string, { n: number; kcal: number }>()
  for (const f of foods.value) {
    const name = f.foodCategory || '未分类'
    const b = bucket.get(name) || { n: 0, kcal: 0 }
    b.n += 1
    b.kcal += Number(f.calorie) || 0
    bucket.set(name, b)
  }
  const rows = Array.from(bucket.entries()).map(([name, b]) => ({
    name, count: b.n, kcal: Math.round(b.kcal / (b.n || 1))
  }))
  rows.sort((a, b) => b.count - a.count)
  const max = rows[0]?.count || 1
  return rows.map(r => ({ ...r, pct: Math.round((r.count / max) * 100) }))
})

const topKcal = computed(() => {
  const rows = [...foodStats.value].sort((a, b) => b.kcal - a.kcal)
  return rows[0] || { name: '—', kcal: 0 }
})

const featuredFoods = computed(() => {
  const picked = FEATURED
    .map(n => foods.value.find(f => f.foodName === n))
    .filter(Boolean) as FoodRow[]
  return picked.length ? picked : foods.value.slice(0, 8)
})

const recipeCards = computed(() =>
  recipes.value.map(r => ({
    id: r.recipeId,
    name: r.recipeName,
    kcal: Math.round(Number(r.calories) || 0),
    protein: Number(r.protein || 0).toFixed(1),
    fat: Number(r.fat || 0).toFixed(1),
    carb: Number(r.carbs || 0).toFixed(1),
    desc: r.description || '',
    tags: String(r.tags || '').split(',').filter(Boolean).slice(0, 3)
  }))
)

function openTopic(t: TopicCard) {
  const id = t.idOf.medium ?? t.idOf.short ?? t.idOf.long
  if (id) router.push(`/demo/article/${id}`)
}
function openFood(id: number) {
  router.push(`/demo/food/${id}`)
}
function openRecipe(id: number) {
  router.push(`/demo/recipe/${id}`)
}

async function load() {
  if (loading.value && lastLoaded.value) return
  loading.value = true
  error.value = ''
  try {
    const results = await Promise.allSettled([
      fetchDemoList<RawArticle>('/api/articles'),
      fetchDemoList<FoodRow>('/api/food/list'),
      fetchDemoList<RecipeRow>('/api/recipes')
    ])
    loadWarnings.value = []
    const targets = [raw, foods, recipes]
    const labels = ['文章', '食物', '菜谱']
    results.forEach((result, i) => {
      if (result.status === 'fulfilled') targets[i].value = result.value as any
      else loadWarnings.value.push(`${labels[i]}读取失败，${targets[i].value.length ? '保留上次数据' : '暂不可用'}，请刷新重试`)
    })
    if (results.some(result => result.status === 'fulfilled')) lastLoaded.value = new Date().toLocaleTimeString('zh-CN')
    if (results[0].status === 'rejected') error.value = '文章服务暂不可用，请稍后重试'
  } catch (e: any) {
    error.value = `读取本地数据失败：${e?.message || e}`
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  load()
  startAuto()
})
onUnmounted(pauseAuto)
</script>

<style scoped>
.connection-strip, .experience { margin: 20px 48px; padding: 20px; border: 1px solid var(--line); border-radius: 12px; }
.connection-strip { display: flex; gap: 16px; align-items: center; flex-wrap: wrap; font-size: 13px; }
.connection-strip button { margin-left: auto; }
.experience h2 { margin-top: 0; font-size: 22px; }
.experience p { color: var(--muted); line-height: 1.8; }
.experience div { display: flex; gap: 18px; flex-wrap: wrap; align-items: center; }
.experience button, .connection-strip button { padding: 8px 12px; background: var(--card); border: 1px solid var(--line); border-radius: 6px; color: var(--ink); cursor: pointer; }
.experience a { color: var(--amber); }
@media (max-width: 680px) { .connection-strip, .experience { margin: 16px; } }
/* Hero */
.sc-hero {
  display: grid; grid-template-columns: 1.35fr 1fr; gap: 56px; align-items: end;
  padding: 76px 48px 64px; border-bottom: 1px solid var(--line);
}
.eyebrow { font-size: 11px; letter-spacing: .22em; color: var(--amber); margin-bottom: 20px; }
.sc-hero h1 {
  font-family: Georgia, "Songti SC", "SimSun", serif;
  font-size: 46px; line-height: 1.22; font-weight: 500; margin: 0 0 22px;
}
.lede { font-size: 14px; line-height: 1.95; color: var(--muted); margin: 0; }
.hero-stats {
  display: grid; grid-template-columns: 1fr 1fr; gap: 1px;
  background: var(--line); border: 1px solid var(--line);
}
.stat { background: var(--paper); padding: 22px 20px; }
.stat b {
  display: block; font-family: Georgia, "Songti SC", serif;
  font-size: 38px; font-weight: 500; line-height: 1; letter-spacing: -.02em;
}
.stat span { display: block; margin-top: 9px; font-size: 11.5px; color: var(--muted); letter-spacing: .08em; }

/* 区块 */
.sec { padding: 64px 48px; border-bottom: 1px solid var(--line); }
.sec-head { display: flex; gap: 18px; align-items: flex-start; margin-bottom: 30px; }
.idx {
  font-family: Georgia, serif; font-size: 12px; color: var(--amber);
  border: 1px solid var(--amber-soft); background: var(--amber-soft);
  padding: 3px 8px; border-radius: 4px; margin-top: 4px;
}
.sec-head h2 { font-family: Georgia, "Songti SC", serif; font-size: 27px; font-weight: 500; margin: 0 0 6px; }
.sec-head p { margin: 0; font-size: 12.5px; color: var(--muted); }
.spec-link {
  margin-left: auto; align-self: center; white-space: nowrap;
  font-size: 11.5px; color: var(--muted); text-decoration: none;
  border-bottom: 1px solid var(--line); padding-bottom: 2px;
}
.spec-link:hover { color: var(--amber); border-color: var(--amber); }

/* 栏目主图 */
.lead-carousel { position: relative; margin: 0 0 26px; outline: none; }
.lead-media { position: relative; }
.lead-carousel:focus-visible { box-shadow: 0 0 0 2px var(--amber); }
.lead { margin: 0; cursor: pointer; }
/* 切换时淡入：只动透明度，避免整块重排 */
.lead { animation: leadIn .45s ease both; }
@keyframes leadIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
@media (prefers-reduced-motion: reduce) {
  .lead { animation: none; }
}
.lc-nav {
  position: absolute; top: calc(clamp(180px, 26vw, 320px) / 2 - 20px);
  width: 40px; height: 40px; border-radius: 999px; cursor: pointer;
  border: 1px solid rgba(255,255,255,.7); background: rgba(28,26,23,.45);
  color: #fff; font-size: 22px; line-height: 1; backdrop-filter: blur(4px);
  display: grid; place-items: center; transition: background .18s;
}
.lc-nav:hover { background: rgba(28,26,23,.7); }
.lc-nav.prev { left: 14px; }
.lc-nav.next { right: 14px; }
.lc-dots {
  position: absolute; left: 50%; transform: translateX(-50%);
  bottom: 14px; display: flex; gap: 7px; align-items: center;
  /* 白点直接压在浅色照片上会看不见，加一层深色胶囊底托 */
  padding: 6px 10px; border-radius: 999px;
  background: rgba(28,26,23,.42); backdrop-filter: blur(4px);
}
.lc-dot {
  width: 7px; height: 7px; padding: 0; border-radius: 999px; cursor: pointer;
  border: 1px solid rgba(255,255,255,.9); background: rgba(255,255,255,.4);
  transition: width .2s, background .2s;
}
.lc-dot.on { width: 22px; background: #fff; }

.lead img {
  display: block; width: 100%; height: clamp(180px, 26vw, 320px);
  object-fit: cover; background: var(--amber-soft); border: 1px solid var(--line);
}
.lead figcaption { display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: baseline; margin-top: 9px; }
.lead figcaption b { font-family: Georgia, "Songti SC", serif; font-size: 14px; font-weight: 500; }
.lead-cap { font-size: 11.5px; color: var(--muted); }
.lead-credit { margin-left: auto; font-size: 10.5px; color: #9a9081; }

/* 筛选 */
.filters { display: flex; flex-wrap: wrap; gap: 10px 22px; align-items: center; margin-bottom: 26px; }
.fgroup { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.ftag { font-size: 11px; color: var(--muted); margin-right: 4px; letter-spacing: .1em; }
.chip {
  font-family: inherit; font-size: 12px; cursor: pointer;
  padding: 5px 12px; border-radius: 999px;
  border: 1px solid var(--line); background: transparent; color: var(--muted);
  transition: all .18s;
}
.chip:hover { border-color: var(--amber); color: var(--amber); }
.chip.on { background: var(--ink); border-color: var(--ink); color: var(--paper); }
.search {
  font-family: inherit; font-size: 12.5px; color: var(--ink);
  padding: 7px 14px; border-radius: 999px; min-width: 220px;
  border: 1px solid var(--line); background: var(--card);
}
.search:focus { outline: none; border-color: var(--amber); }

/* 文章卡 */
.tgrid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1px; background: var(--line); border: 1px solid var(--line); }
.tcard {
  background: var(--card); padding: 22px 22px 18px; cursor: pointer;
  display: flex; flex-direction: column; transition: background .2s;
}
.tcard:hover { background: #fff; }
/* 缩略图：56×56 圆角方块，放在标题区左侧，只做视觉锚点不抢正文 */
.tthumb {
  width: 100%; height: 104px; object-fit: cover; display: block;
  border-radius: 4px; margin-bottom: 14px; background: var(--amber-soft);
  filter: saturate(.92);
  transition: filter .2s;
}
.tcard:hover .tthumb { filter: saturate(1.05); }
.tcard header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
.cat { font-size: 10.5px; letter-spacing: .1em; color: var(--amber); }
.more { font-size: 9.5px; color: var(--muted); margin-right: auto; padding-left: 5px; }
.aud { font-size: 10.5px; color: var(--muted); border: 1px solid var(--line); padding: 2px 8px; border-radius: 999px; }
.tcard h3 { font-family: Georgia, "Songti SC", serif; font-size: 17px; font-weight: 500; line-height: 1.5; margin: 0 0 10px; }
.sum {
  font-size: 12px; line-height: 1.85; color: var(--muted); margin: 0 0 16px;
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
}
.tcard footer { margin-top: auto; display: flex; flex-wrap: wrap; gap: 6px; }
.lvl { font-size: 10.5px; color: var(--muted); border-top: 1px solid var(--line); padding-top: 6px; }
.lvl i { font-style: normal; color: var(--ink); }

/* 食物库 */
.foods { display: grid; grid-template-columns: 1.6fr 1fr; gap: 48px; }
.bars { display: flex; flex-direction: column; gap: 11px; }
.bar-row { display: grid; grid-template-columns: 74px 1fr 44px 92px; gap: 12px; align-items: center; }
.bn { font-size: 12px; color: var(--ink); }
.bar { height: 7px; background: rgba(33, 28, 21, .07); border-radius: 999px; overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--amber); opacity: .85; }
.bc { font-size: 12px; text-align: right; font-variant-numeric: tabular-nums; }
.bk { font-size: 11.5px; text-align: right; color: var(--muted); font-variant-numeric: tabular-nums; }
.food-note { border-left: 1px solid var(--line); padding-left: 32px; }
.food-note .small { font-size: 11.5px; color: var(--muted); margin: 0 0 6px; line-height: 1.8; }
.food-note .big { font-family: Georgia, "Songti SC", serif; font-size: 22px; margin: 0 0 4px; font-weight: 500; }
.food-note hr { border: none; border-top: 1px solid var(--line); margin: 18px 0; }

.chips-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 30px; }
.food-chip {
  font-family: inherit; font-size: 12px; cursor: pointer; color: var(--ink);
  border: 1px solid var(--line); background: var(--card); border-radius: 999px;
  padding: 6px 13px; display: inline-flex; align-items: center; gap: 7px;
}
.food-chip i { font-style: normal; font-size: 10.5px; color: var(--muted); }
.food-chip:hover { border-color: var(--amber); color: var(--amber); }

/* 菜谱 */
.rgrid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 1px; background: var(--line); border: 1px solid var(--line); }
.rcard { background: var(--card); padding: 20px; display: flex; flex-direction: column; cursor: pointer; transition: background .2s; }
.rcard:hover { background: #fff; }
.rhead { display: flex; align-items: center; gap: 8px; margin: 2px 0 10px; }
.rcat {
  font-size: 10.5px; letter-spacing: .08em; padding: 2px 8px; border-radius: 999px;
  background: var(--amber-soft); color: #8a6a2f; border: 1px solid rgba(176,138,66,.25);
}
.rcat[data-cat="水产"] { background: #e8f1f4; color: #2f6b7d; border-color: #cfe2e8; }
.rcat[data-cat="蔬菜"] { background: #eaf2e6; color: #4a6b3a; border-color: #d6e5cd; }
.rcat[data-cat="汤品"] { background: #f6efe4; color: #8a6a2f; border-color: #eadcc4; }
.rcat[data-cat="主食"] { background: #f3eee2; color: #7a6437; border-color: #e4dbc4; }
.rcat[data-cat="豆制品"] { background: #f0efe6; color: #6d6a45; border-color: #e0dfcd; }
.rcat[data-cat="奶制品"] { background: #eef0f6; color: #4f5a7a; border-color: #dbe0ee; }
.rsub { font-size: 10.5px; color: var(--muted); }
/* 供能占比条：三段堆叠，颜色与图例一一对应 */
.rmacro {
  display: flex; height: 6px; border-radius: 999px; overflow: hidden;
  margin: 12px 0 7px; background: var(--line);
}
.rmacro span { display: block; height: 100%; }
.rm-p { background: #7a9e7e; }
.rm-f { background: #c8a05a; }
.rm-c { background: #8fa7c4; }
.rlegend { display: flex; gap: 12px; font-size: 10px; color: var(--muted); margin-bottom: 12px; }
.rlegend .dot { display: inline-block; width: 6px; height: 6px; border-radius: 999px; margin-right: 4px; vertical-align: 1px; }
.rlegend .dot.p { background: #7a9e7e; }
.rlegend .dot.f { background: #c8a05a; }
.rlegend .dot.c { background: #8fa7c4; }
.rtop { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.rtop h3 { min-width: 0; }
.rcard h3 { font-size: 14.5px; font-weight: 600; margin: 0 0 8px; }
.rk { font-family: Georgia, serif; font-size: 15px; color: var(--amber); white-space: nowrap; }
.rk i { font-style: normal; font-size: 9.5px; color: var(--muted); margin-left: 3px; }
.rdesc {
  font-size: 11.5px; line-height: 1.8; color: var(--muted); margin: 0 0 12px;
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
}
.rmeta { display: flex; gap: 12px; font-size: 10.5px; color: var(--muted); margin-bottom: 12px; }
.rcard footer { margin-top: auto; display: flex; gap: 5px; flex-wrap: wrap; }
.rtag { font-size: 9.5px; color: var(--amber); background: var(--amber-soft); padding: 2px 7px; border-radius: 3px; }

.state { padding: 40px 0; font-size: 13px; color: var(--muted); }
.state.err { color: #a33; }

@media (max-width: 1080px) {
  .sc-hero { grid-template-columns: 1fr; gap: 34px; padding: 48px 24px 40px; }
  .sc-hero h1 { font-size: 34px; }
  .sec { padding: 44px 24px; }
  .tgrid { grid-template-columns: 1fr 1fr; }
  .foods { grid-template-columns: 1fr; gap: 26px; }
  .food-note { border-left: none; padding-left: 0; border-top: 1px solid var(--line); padding-top: 20px; }
  .rgrid { grid-template-columns: 1fr 1fr; }
}

/* 手机竖屏（≤640px）。
   菜谱卡必须单列：两列时内容宽约 155px，「清蒸鲈鱼」和「180 kcal/100g」
   挤在同一行会把标题压成「清蒸鲈 / 鱼」两行，读起来是断的（390px 实测）。
   文章卡两列仍然可读，保留 —— 它有缩略图撑着，单列会拉得很长。 */
@media (max-width: 640px) {
  .sc-hero { padding: 36px 18px 32px; gap: 26px; }
  .sc-hero h1 { font-size: 27px; line-height: 1.32; }
  .sec { padding: 34px 18px; }
  .rgrid { grid-template-columns: 1fr; }
  .rcard { padding: 18px; }
  /* 箭头在 390px 上占宽太多，缩小并贴近边缘 */
  .lc-nav { width: 34px; height: 34px; font-size: 19px; top: calc(180px / 2 - 17px); }
  .lc-nav.prev { left: 8px; }
  .lc-nav.next { right: 8px; }
  .lc-dots { bottom: 10px; padding: 5px 9px; }
  .lead-cap { font-size: 11.5px; }
}
</style>
