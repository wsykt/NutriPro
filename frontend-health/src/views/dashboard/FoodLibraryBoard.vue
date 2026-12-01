<template>
  <div class="fb-page">
    <!-- 加载中 -->
    <div v-if="loading" class="fb-state">
      <div class="spin"></div>
      <p>正在体检食物库…</p>
    </div>

    <!-- 失败 -->
    <div v-else-if="error" class="fb-state">
      <p class="st-tt">库看板加载失败</p>
      <p class="st-ds">{{ error }}</p>
      <button class="fb-btn" @click="load">重试</button>
    </div>

    <template v-else-if="data">
      <!-- 概览 -->
      <div class="fb-kpis">
        <div class="kpi">
          <b>{{ data.total }}</b>
          <span>食物总数</span>
        </div>
        <div class="kpi">
          <b>{{ data.categories.length }}</b>
          <span>业务分类</span>
        </div>
        <div class="kpi" :class="{ warn: quality.suspect > 0 }">
          <b>{{ quality.suspect }}</b>
          <span>能量不自洽</span>
        </div>
        <div class="kpi">
          <b>{{ quality.missing }}</b>
          <span>缺热量值</span>
        </div>
      </div>

      <p class="fb-note">
        体检时间 {{ data.generated_at }} · 判据：Atwater 4/4/9，
        <b>相对偏差 &gt;30% 且绝对偏差 &gt;15 kcal</b> 才判可疑（低热量蔬菜不会被误伤）；
        酒类 / 调味料含乙醇，不参与反算。
      </p>

      <!-- 分类分布 -->
      <section class="fb-card">
        <div class="fb-head">
          <h4>分类分布</h4>
          <span class="hint">
            按条数排序 · 点击分类可筛选下方明细
            <button v-if="activeCat" class="fb-link" @click="activeCat = ''">清除筛选</button>
          </span>
        </div>

        <div class="cat-list">
          <button
            v-for="c in data.categories"
            :key="c.category"
            class="cat-row"
            :class="{ on: activeCat === c.category }"
            @click="activeCat = activeCat === c.category ? '' : c.category"
          >
            <span class="cat-name">{{ c.category }}</span>
            <span class="cat-bar">
              <i :style="{ width: barWidth(c.count) }"></i>
            </span>
            <span class="cat-count">{{ c.count }}</span>
            <span class="cat-kcal">{{ c.avg_calorie }} kcal/100g</span>
            <span v-if="c.suspect" class="cat-badge">{{ c.suspect }} 可疑</span>
            <span v-else class="cat-badge ok">自洽</span>
          </button>
        </div>
      </section>

      <!-- 可疑项明细 -->
      <section class="fb-card">
        <div class="fb-head">
          <h4>能量不自洽明细</h4>
          <span class="hint">
            {{ activeCat ? `已筛选「${activeCat}」` : '全部分类' }} ·
            标称热量 vs 按宏量反算
            <button class="fb-link" @click="load">刷新</button>
          </span>
        </div>

        <p v-if="!filteredSuspects.length" class="fb-empty">
          {{ activeCat ? '该分类下没有可疑项 🎉' : '库里没有能量不自洽的记录 🎉' }}
        </p>

        <div v-else class="sus-scroll">
        <table class="sus-table">
          <thead>
            <tr>
              <th>食物</th>
              <th>分类</th>
              <th class="num">标称 kcal</th>
              <th class="num">反算 kcal</th>
              <th class="num">偏差</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in filteredSuspects" :key="s.name + s.category">
              <td class="nm" :title="s.reason">{{ s.name }}</td>
              <td class="ct">{{ s.category }}</td>
              <td class="num">{{ s.calorie }}</td>
              <td class="num calc">{{ s.atwater }}</td>
              <td class="num">
                <span class="dev" :style="{ width: devWidth(s.deviation) }"></span>
                <b class="dev-txt">{{ pct(s.deviation) }}</b>
              </td>
            </tr>
          </tbody>
        </table>
        </div>
        <p v-if="quality.suspects_truncated" class="fb-empty">
          仅展示偏差最大的前 {{ quality.suspects.length }} 条（共 {{ quality.suspect }} 条）
        </p>
      </section>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 食物库 · 库看板（2026-10-18）
 *
 * 展示两件事：
 * 1. 11 个业务分类的条数分布（条形）+ 各分类平均热量；
 * 2. 能量守恒体检结果：标称热量与 4/4/9 反算值对不上的条目，
 *    按偏差从大到小排列，可与上方分类联动筛选。
 *
 * 判据不在前端算：数据来自 `/api/ai/food/quality-audit`，
 * 背后是 AI 侧 `agent/food_quality.check_nutrition` 的唯一实现——
 * 前端只负责画，避免出现"看板一套阈值、AI 另一套"的分裂。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/api'

interface CatStat {
  category: string
  count: number
  avg_calorie: number
  avg_protein: number
  avg_fat: number
  avg_carb: number
  suspect: number
  missing: number
}
interface SuspectItem {
  name: string
  category: string
  calorie: number
  atwater: number
  deviation: number
  abs_deviation?: number
  reason: string
}
interface AuditData {
  total: number
  generated_at: string
  categories: CatStat[]
  quality: {
    ok: number
    suspect: number
    missing: number
    suspect_rate: number
    suspects: SuspectItem[]
    suspects_truncated: boolean
  }
}

const loading = ref(true)
const error = ref('')
const data = ref<AuditData | null>(null)
const activeCat = ref('')

const quality = computed(() => data.value?.quality ?? {
  ok: 0, suspect: 0, missing: 0, suspect_rate: 0, suspects: [], suspects_truncated: false
})

const maxCount = computed(() =>
  Math.max(1, ...(data.value?.categories ?? []).map(c => c.count))
)

const filteredSuspects = computed(() => {
  const list = quality.value.suspects ?? []
  return activeCat.value ? list.filter(s => s.category === activeCat.value) : list
})

function barWidth(count: number): string {
  // 最小 4%，避免 1 条的分类完全看不见
  return `${Math.max(4, (count / maxCount.value) * 100)}%`
}
function devWidth(dev: number): string {
  // 偏差 30%~100%+ 映射到 20%~100% 的红色条长
  return `${Math.min(100, Math.max(20, dev * 100))}%`
}
function pct(dev: number): string {
  return `${Math.round((dev || 0) * 100)}%`
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res: any = await api.ai.foodQualityAudit()
    // Java 包一层 ApiResponse、AI 再包一层 success_response，这里兼容两种形态
    const payload = res?.data?.data ?? res?.data ?? res
    if (!payload || typeof payload.total !== 'number') {
      throw new Error('返回结构异常')
    }
    data.value = payload as AuditData
  } catch (e: any) {
    error.value = e?.message || '无法连接后端服务'
    data.value = null
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.fb-page { display: flex; flex-direction: column; gap: 14px; }

.fb-state {
  text-align: center; padding: 44px 20px; color: #847C63;
  display: flex; flex-direction: column; align-items: center; gap: 10px;
}
.fb-state .st-tt { font-size: 14px; font-weight: 600; color: #5A5344; }
.fb-state .st-ds { font-size: 12px; color: #9A9078; }
.spin {
  width: 26px; height: 26px; border-radius: 50%;
  border: 2px solid rgba(184,134,59,.2); border-top-color: #C99A4B;
  animation: fbspin .9s linear infinite;
}
@keyframes fbspin { to { transform: rotate(360deg); } }
.fb-btn {
  font-size: 12px; padding: 7px 16px; border-radius: 999px; border: none; cursor: pointer;
  color: #FDFAF3; background: linear-gradient(135deg, #C99A4B, #A0722F);
}

/* 概览 */
.fb-kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }
.kpi {
  border: 1px solid rgba(184,134,59,.22); background: #FDFAF3; border-radius: 14px;
  padding: 14px 16px; display: flex; flex-direction: column; gap: 4px;
}
.kpi b { font-size: 24px; line-height: 1; color: #2E2A22; font-weight: 700; }
.kpi span { font-size: 11.5px; color: #8A8069; letter-spacing: .04em; }
.kpi.warn { border-color: rgba(190,80,60,.35); background: rgba(190,80,60,.05); }
.kpi.warn b { color: #B8503C; }

.fb-note {
  font-size: 11.5px; line-height: 1.7; color: #8A8069;
  background: rgba(184,134,59,.06); border-radius: 10px; padding: 9px 12px;
}
.fb-note b { color: #8A6D3B; }

/* 卡片 */
.fb-card {
  border: 1px solid rgba(184,134,59,.22); background: #FDFAF3;
  border-radius: 16px; padding: 16px 18px;
}
.fb-head {
  display: flex; align-items: baseline; justify-content: space-between;
  gap: 12px; flex-wrap: wrap; margin-bottom: 12px;
}
.fb-head h4 { font-size: 13.5px; font-weight: 700; color: #3C372C; letter-spacing: .04em; }
.fb-head .hint { font-size: 11px; color: #9A9078; }
.fb-link {
  border: none; background: none; cursor: pointer; font-size: 11px;
  color: #B8863B; text-decoration: underline; padding: 0 2px;
}

/* 分类条 */
.cat-list { display: flex; flex-direction: column; gap: 2px; }
.cat-row {
  display: grid; grid-template-columns: 84px 1fr 48px 104px 62px;
  align-items: center; gap: 10px; width: 100%;
  padding: 7px 6px; border: none; background: none; border-radius: 8px;
  cursor: pointer; text-align: left; transition: background .2s;
}
.cat-row:hover { background: rgba(184,134,59,.06); }
.cat-row.on { background: rgba(184,134,59,.12); }
.cat-name { font-size: 12px; color: #4A4335; }
.cat-bar {
  height: 9px; border-radius: 999px; background: rgba(184,134,59,.10); overflow: hidden;
}
.cat-bar i {
  display: block; height: 100%; border-radius: 999px;
  background: linear-gradient(90deg, #E0B267, #B8863B);
  transition: width .5s ease;
}
.cat-count { font-size: 12px; color: #2E2A22; text-align: right; font-variant-numeric: tabular-nums; }
.cat-kcal { font-size: 11px; color: #8A8069; text-align: right; font-variant-numeric: tabular-nums; }
.cat-badge {
  font-size: 10px; padding: 2px 7px; border-radius: 999px; text-align: center;
  background: rgba(190,80,60,.10); color: #B8503C;
}
.cat-badge.ok { background: rgba(90,140,90,.10); color: #5A8C5A; }

/* 可疑明细表 */
.fb-empty { font-size: 12px; color: #8A8069; padding: 14px 4px; text-align: center; }
/* 窄屏下 5 列表格可横向滑动，避免把页面撑出横向滚动条 */
.sus-scroll { overflow-x: auto; overscroll-behavior-x: contain; -webkit-overflow-scrolling: touch; }
.sus-table { width: 100%; border-collapse: collapse; }
.sus-table th {
  font-size: 10.5px; font-weight: 600; color: #9A9078; text-align: left;
  padding: 6px 8px; border-bottom: 1px solid rgba(184,134,59,.18); letter-spacing: .04em;
}
.sus-table th.num, .sus-table td.num { text-align: right; }
.sus-table td {
  font-size: 12px; color: #4A4335; padding: 7px 8px;
  border-bottom: 1px solid rgba(184,134,59,.08); font-variant-numeric: tabular-nums;
}
.sus-table td.nm { font-weight: 600; color: #2E2A22; }
.sus-table td.ct { color: #8A8069; }
.sus-table td.calc { color: #B8503C; }
.sus-table tr:hover td { background: rgba(184,134,59,.04); }

td.num .dev {
  display: inline-block; height: 6px; border-radius: 999px; vertical-align: middle;
  background: linear-gradient(90deg, #E8A18F, #C4543C); margin-right: 6px;
}
td.num .dev-txt { font-size: 11.5px; color: #B8503C; }

@media (max-width: 720px) {
  .fb-kpis { grid-template-columns: repeat(2, 1fr); }
  .cat-row { grid-template-columns: 68px 1fr 36px 46px; }
  .cat-kcal, .cat-badge { display: none; }
}
</style>
