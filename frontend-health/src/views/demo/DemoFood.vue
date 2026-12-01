<template>
  <DemoShell>
    <div class="wrap">
      <a class="back" href="#/demo">← 返回展厅</a>
      <a class="back" href="#/demo/foods" style="margin-left: 20px;">全部食物与搜索 →</a>

      <div v-if="loading" class="state">正在读取食材…</div>
      <div v-else-if="error" class="state err">{{ error }} <button type="button" @click="load">重新加载</button></div>

      <div v-else-if="food" class="layout">
        <article class="main">
          <div class="kicker">
            <span class="cat">{{ food.foodCategory || '未分类' }}</span>
            <span class="aud">每 100g 可食部</span>
          </div>

          <h1>{{ food.foodName }}</h1>

          <div class="hero-num">
            <span class="hn">{{ display(food.calorie) }}</span>
            <span class="hn-unit">kcal</span>
            <span v-if="rank !== null" class="hn-note">
              在「{{ food.foodCategory }}」{{ stats.validCalorieCount }} 条有效热量记录中，
              热量排名第 {{ rank }}（高→低）
            </span>
          </div>
          <p class="hint">{{ sourceLabel }} · {{ basis }} · 缺失值显示为 —</p>
          <section class="block">
            <h2>按实际食用量换算</h2>
            <label>可食部克数 <input v-model.number="servingGrams" type="number" min="1" max="2000" step="1" /> g</label>
            <p v-if="!validServing" role="alert">请输入 1–2000 克的食用量。</p>
            <p v-else>该份约 {{ portion(food.calorie) }} kcal · 蛋白质 {{ portion(food.protein) }} g · 脂肪 {{ portion(food.fat) }} g · 碳水 {{ portion(food.carb) }} g</p>
            <p class="hint">按数据库每100克数据线性折算，未计烹调吸水、失水及额外用油。</p>
          </section>

          <section class="block">
            <h2>营养成分</h2>
            <div class="nutri">
              <div v-for="n in nutrients" :key="n.key" class="ncell" :class="{ empty: n.value === null }">
                <p class="nlabel">{{ n.label }}</p>
                <p class="nval">{{ n.value === null ? '—' : n.value }}<i>{{ n.unit }}</i></p>
                <p class="nhint">{{ n.hint }}</p>
              </div>
            </div>
          </section>

          <section class="block">
            <h2>供能构成</h2>
            <div v-if="macros.length" class="energy">
              <div class="ebar">
                <i v-for="m in macros" :key="m.key" :style="{ width: m.pct + '%', background: m.color }"></i>
              </div>
              <div class="elegend">
                <span v-for="m in macros" :key="m.key">
                  <i :style="{ background: m.color }"></i>{{ m.name }} {{ m.pct }}%
                </span>
              </div>
            </div>
            <p v-else class="hint">营养成分缺失或供能为零，暂不计算供能占比。</p>
            <p class="hint">
              按蛋白、碳水、脂肪的常用供能系数估算；酒精等其他供能成分未计入，不能据此核验全部食物的热量。
            </p>
          </section>
        </article>

        <aside class="rail">
          <div class="rail-block">
            <p class="rail-h">分类内位置</p>
            <p class="rank-line"><b>{{ rank ?? '—' }}</b> / {{ stats.validCalorieCount }}<i>热量由高到低</i></p>
            <div v-if="dist.hasMedian" class="track">
              <i class="axis"></i>
              <span v-if="dist.hasMedian" class="med" :style="{ left: dist.med + '%' }"></span>
              <span v-if="rank !== null" class="tick" :style="{ left: dist.pos + '%' }"></span>
            </div>
            <div class="scale">
              <span>{{ dist.min }}</span>
              <span class="mid">中位 {{ dist.median }}</span>
              <span>{{ dist.max }}</span>
            </div>
            <p class="hint-small">本分类均值 {{ display(stats.average) }} kcal / 100g，共 {{ stats.totalCount }} 条，其中 {{ stats.validCalorieCount }} 条有有效热量</p>
          </div>

          <div class="rail-block">
            <p class="rail-h">同类食材</p>
            <button v-for="o in neighbors" :key="o.foodId" class="other" @click="go(o.foodId)">
              <span>{{ o.foodName }}</span>
              <i>{{ round(o.calorie) }} kcal</i>
            </button>
          </div>
        </aside>
      </div>
    </div>
  </DemoShell>
</template>

<script setup lang="ts">
import { fetchFoodDetail } from '@/api/demoFood'
/**
 * 展厅 · 食材成分卡（公开路由）
 *
 * 数据只有「每 100g 的成分值」，没有图片也没有做法，所以页面把三件事做实：
 * 单个数字要够大（一眼看到热量）、八项成分要齐（蛋白/脂肪/碳水/纤维/钙/叶酸/DHA/GI）、
 * 再给一个**分类内横向对比**（同分类有多少条、热量排第几），避免孤立数字没有参照。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DemoShell from './DemoShell.vue'

interface Row {
  foodId: number
  foodName: string
  foodCategory: string
  calorie: number | null
  protein: number | null
  fat: number | null
  carb: number | null
  dietFiber?: number | null
  calcium?: number | null
  folicAcid?: number | null
  dha?: number | null
  giValue?: number | null
  showGi?: number | null
  showFolicAcid?: number | null
  showDha?: number | null
}

const route = useRoute()
const router = useRouter()
const food = ref<Row | null>(null)
const neighbors = ref<Row[]>([])
const stats = ref<{ totalCount: number; validCalorieCount: number; rank: number | null; min: number | null; max: number | null; median: number | null; average: number | null }>({ totalCount: 0, validCalorieCount: 0, rank: null, min: null, max: null, median: null, average: null })
const basis = ref('每100克可食部')
const sourceLabel = ref('')
const servingGrams = ref<number | string>(100)
const validServing = computed(() => Number.isFinite(Number(servingGrams.value)) && Number(servingGrams.value) >= 1 && Number(servingGrams.value) <= 2000)
const numeric = (value: unknown): number | null => {
  if (value === null || value === undefined || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) && n >= 0 ? n : null
}
function display(value: unknown) { const n = numeric(value); return n === null ? '—' : Math.round(n) }
function portion(value: unknown) { const n = numeric(value); return n === null || !validServing.value ? '—' : (n * Number(servingGrams.value) / 100).toFixed(1) }
const loading = ref(true)
const error = ref('')

const rank = computed(() => stats.value.rank ?? null)

/** 分类内热量分布：最低 / 中位 / 最高 + 当前食材的位置（0-100%） */
const dist = computed(() => {
  const { min, max, median } = stats.value
  if (min === null || max === null || median === null) return { min: '—', max: '—', median: '—', pos: 0, med: 0, hasMedian: false }
  const span = max - min || 1
  const value = Number(food.value?.calorie) || 0
  return {
    min: Math.round(min),
    max: Math.round(max),
    median: Math.round(median),
    pos: Math.min(100, Math.max(0, ((value - min) / span) * 100)),
    med: ((median - min) / span) * 100,
    hasMedian: true
  }
})

const nutrients = computed(() => {
  const f = food.value
  if (!f) return []
  const pick = numeric
  return [
    { key: 'protein', label: '蛋白质', value: pick(f.protein), unit: 'g', hint: '骨骼肌与酶的主要原料' },
    { key: 'fat', label: '脂肪', value: pick(f.fat), unit: 'g', hint: '9 kcal/g，能量密度最高' },
    { key: 'carb', label: '碳水', value: pick(f.carb), unit: 'g', hint: '主要供能来源' },
    { key: 'fiber', label: '膳食纤维', value: pick(f.dietFiber), unit: 'g', hint: '食物成分值' },
    { key: 'calcium', label: '钙', value: pick(f.calcium), unit: 'mg', hint: '食物成分值' },
    { key: 'folicAcid', label: '叶酸', value: f.showFolicAcid === 1 ? pick(f.folicAcid) : null, unit: 'μg', hint: '仅展示已启用的记录值' },
    { key: 'dha', label: 'DHA', value: f.showDha === 1 ? pick(f.dha) : null, unit: 'mg', hint: '仅展示已启用的记录值' },
    { key: 'gi', label: 'GI', value: f.showGi === 1 ? pick(f.giValue) : null, unit: '', hint: '仅展示已启用的记录值，不按克数缩放' }
  ]
})

const macros = computed(() => {
  const f = food.value
  if (!f) return []
  if ([f.protein, f.carb, f.fat].some(value => numeric(value) === null)) return []
  const p = (Number(f.protein) || 0) * 4
  const c = (Number(f.carb) || 0) * 4
  const fa = (Number(f.fat) || 0) * 9
  const total = p + c + fa
  if (total <= 0) return []
  return [
    { key: 'p', name: '蛋白', pct: Math.round((p / total) * 100), color: '#a8651c' },
    { key: 'c', name: '碳水', pct: Math.round((c / total) * 100), color: '#c99a4b' },
    { key: 'f', name: '脂肪', pct: Math.round((fa / total) * 100), color: '#7a7164' }
  ]
})

function round(v: any) { return display(v) }
function go(id: number) { router.push(`/demo/food/${id}`) }

let requestId = 0
async function load() {
  const request = ++requestId
  loading.value = true
  error.value = ''
  try {
    const id = Number(route.params.id)
    if (!Number.isSafeInteger(id) || id <= 0) throw new Error('食材编号无效')
    const res = await fetchFoodDetail<{ food: Row; neighbors: Row[]; categoryStats: typeof stats.value; basis: string; sourceLabel: string }>(id)
    if (request !== requestId) return
    if (!res?.food || res.food.foodId !== id || !res.categoryStats || !Array.isArray(res.neighbors)) throw new Error('食材数据格式异常')
    food.value = res.food
    neighbors.value = res.neighbors
    stats.value = { ...res.categoryStats, rank: res.categoryStats.rank ?? null,
      min: res.categoryStats.min ?? null, max: res.categoryStats.max ?? null,
      median: res.categoryStats.median ?? null, average: res.categoryStats.average ?? null }
    basis.value = res.basis
    sourceLabel.value = res.sourceLabel
  } catch (e: any) {
    if (request !== requestId) return
    error.value = `读取失败：${e?.message || e}`
  } finally {
    if (request === requestId) loading.value = false
  }
}

onMounted(load)
watch(() => route.params.id, () => { window.scrollTo({ top: 0 }); load() })
onUnmounted(() => { requestId++ })
</script>

<style scoped>
.wrap { padding: 30px 48px 70px; max-width: 1120px; margin: 0 auto; }
.back { font-size: 12px; color: var(--muted); text-decoration: none; }
.back:hover { color: var(--amber); }
.state { padding: 50px 0; font-size: 13px; color: var(--muted); }
.state.err { color: #a33; }

.layout { display: grid; grid-template-columns: minmax(0, 1fr) 250px; gap: 56px; margin-top: 26px; }

.kicker { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
.cat { font-size: 11px; letter-spacing: .12em; color: var(--amber); }
.aud { font-size: 10.5px; color: var(--muted); border: 1px solid var(--line); padding: 2px 9px; border-radius: 999px; }

.main h1 {
  font-family: Georgia, "Songti SC", "SimSun", serif;
  font-size: 38px; line-height: 1.28; font-weight: 500; margin: 0 0 22px;
}

.hero-num { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.hn { font-family: Georgia, serif; font-size: 64px; line-height: 1; letter-spacing: -.02em; }
.hn-unit { font-size: 13px; color: var(--muted); }
.hn-note { font-size: 11.5px; color: var(--muted); margin-left: auto; }

.block { margin-top: 38px; padding-top: 22px; border-top: 1px solid var(--line); }
.block h2 { font-family: Georgia, "Songti SC", serif; font-size: 19px; font-weight: 500; margin: 0 0 18px; }
.block input[type="number"] { width: 96px; padding: 8px 10px; margin: 0 6px; border: 1px solid var(--line); border-radius: 6px; background: var(--card); color: var(--ink); font: inherit; }

.nutri { display: grid; grid-template-columns: repeat(4, 1fr); gap: 1px; background: var(--line); border: 1px solid var(--line); }
.ncell { background: var(--card); padding: 16px 14px; }
.nlabel { font-size: 10.5px; letter-spacing: .1em; color: var(--muted); margin: 0 0 8px; }
.nval { font-family: Georgia, serif; font-size: 26px; line-height: 1; margin: 0 0 8px; }
.nval i { font-style: normal; font-size: 10.5px; color: var(--muted); margin-left: 3px; }
.nhint { font-size: 10px; color: var(--muted); margin: 0; opacity: .85; }
.ncell.empty .nval { color: #c9c2b4; }

.energy { margin-bottom: 4px; }
.ebar { display: flex; height: 12px; border-radius: 999px; overflow: hidden; background: rgba(33,28,21,.06); }
.ebar i { display: block; height: 100%; }
.elegend { display: flex; gap: 18px; margin-top: 10px; }
.elegend span { display: inline-flex; align-items: center; gap: 6px; font-size: 11px; color: var(--muted); }
.elegend i { width: 8px; height: 8px; border-radius: 2px; display: inline-block; }

.hint { font-size: 11px; line-height: 1.8; color: var(--muted); margin: 16px 0 0; }

.rail { position: sticky; top: 86px; align-self: start; }
.rail-block { padding-bottom: 18px; margin-bottom: 18px; border-bottom: 1px solid var(--line); }
.rail-block:last-child { border-bottom: none; }
.rail-h { font-size: 10.5px; letter-spacing: .16em; color: var(--muted); margin: 0 0 10px; }

/* 分类内位置：一条数轴 + 一个标记点，比"排名 3/34"更容易看懂 */
.rank-line { font-family: Georgia, "Songti SC", serif; font-size: 12px; color: var(--muted); margin: 0; display: flex; align-items: baseline; }
.rank-line b { font-size: 26px; color: var(--ink); font-weight: 500; margin-right: 5px; line-height: 1; }
.rank-line i { font-style: normal; font-size: 10.5px; margin-left: auto; color: var(--muted); }
.track { position: relative; height: 16px; margin: 16px 0 6px; }
.track .axis { position: absolute; left: 0; right: 0; top: 7px; height: 2px; background: rgba(33, 28, 21, .12); border-radius: 2px; display: block; }
.track .med { position: absolute; top: 3px; width: 1px; height: 10px; background: rgba(33, 28, 21, .3); }
.track .tick {
  position: absolute; top: 2px; width: 12px; height: 12px; margin-left: -6px;
  border-radius: 50%; background: var(--amber); box-shadow: 0 0 0 3px var(--paper);
}
.scale { display: flex; justify-content: space-between; font-size: 10px; color: var(--muted); font-variant-numeric: tabular-nums; }
.hint-small { font-size: 10.5px; color: var(--muted); margin: 12px 0 0; line-height: 1.7; }
.rail-kv { display: flex; justify-content: space-between; font-size: 11.5px; color: var(--muted); margin: 0 0 7px; }
.rail-kv b { color: var(--ink); font-weight: 500; }
.other {
  display: flex; justify-content: space-between; align-items: baseline; gap: 8px; width: 100%;
  font-family: inherit; font-size: 12px; color: #4b4438; text-align: left;
  background: none; border: none; padding: 6px 0; cursor: pointer; border-bottom: 1px dashed var(--line);
}
.other i { font-style: normal; font-size: 10.5px; color: var(--muted); }
.other:hover { color: var(--amber); }

@media (max-width: 1080px) {
  .wrap { padding: 24px 24px 56px; }
  .layout { grid-template-columns: 1fr; gap: 30px; }
  .main h1 { font-size: 28px; }
  .hn { font-size: 48px; }
  .hn-note { margin-left: 0; width: 100%; }
  .nutri { grid-template-columns: repeat(2, 1fr); }
  .rail { position: static; }
}
</style>
