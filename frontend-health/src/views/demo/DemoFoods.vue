<template>
  <DemoShell>
    <main class="catalog">
      <a href="#/demo">← 返回展厅</a>
      <p class="eyebrow">FOOD LIBRARY · 食物成分</p>
      <h1>从一份食材，了解一餐的营养</h1>
      <p class="intro">查询数据库中已审核公开的食物。数值按每100克可食部展示，进入详情可按实际克数换算。</p>
      <form class="filters" @submit.prevent="applyFilters">
        <label>食物名称<input v-model="keyword" type="search" maxlength="80" placeholder="例如：牛奶、鸡蛋、燕麦" /></label>
        <label>分类<select v-model="category"><option value="">全部分类</option><option v-for="name in categories" :key="name" :value="name">{{ name }}</option></select></label>
        <button type="submit" :disabled="loading">查询</button>
        <button type="button" :disabled="loading" @click="reset">重置</button>
      </form>
      <p role="status" aria-live="polite">{{ loading ? '正在读取食物数据库…' : error ? '食物数量暂不可用' : `共 ${total} 条 · 每100克可食部` }}</p>
      <p v-if="error" role="alert">{{ error }} <button @click="load">重试</button></p>
      <div v-else-if="!loading && !items.length" class="empty">没有匹配的食物，请尝试其他名称或分类。</div>
      <div v-else class="grid" :aria-busy="loading">
        <a v-for="food in items" :key="food.foodId" class="card" :href="`#/demo/food/${food.foodId}`">
          <span class="category">{{ food.foodCategory || '未分类' }}</span><h2>{{ food.foodName }}</h2>
          <p class="energy">{{ show(food.calorie) }} <small>kcal</small></p>
          <p>蛋白质 {{ show(food.protein) }} g · 脂肪 {{ show(food.fat) }} g</p>
          <p>碳水 {{ show(food.carb) }} g</p><span class="more">查看成分与份量换算 →</span>
        </a>
      </div>
      <nav v-if="!error" class="pages" aria-label="食物分页">
        <button :disabled="loading || page <= 0" @click="setPage(page - 1)">上一页</button>
        <span>第 {{ totalPages ? page + 1 : 0 }} / {{ totalPages }} 页</span>
        <button :disabled="loading || page + 1 >= totalPages" @click="setPage(page + 1)">下一页</button>
      </nav>
      <p class="intro">数据库审核状态不等于原始文献溯源已完成；来源和生熟状态请以具体记录为准。未记录的成分不代表含量为零。</p>
    </main>
  </DemoShell>
</template>

<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { fetchFoodCatalog } from '@/api/demoFood'
import DemoShell from './DemoShell.vue'

interface Food { foodId: number; foodName: string; foodCategory: string; calorie: number | null; protein: number | null; fat: number | null; carb: number | null }
interface Catalog { items: Food[]; categories: string[]; page: number; total: number; totalPages: number }
const route = useRoute()
const router = useRouter()
const keyword = ref(''), category = ref(''), page = ref(0), total = ref(0), totalPages = ref(0)
const items = ref<Food[]>([]), categories = ref<string[]>([])
const loading = ref(false), error = ref('')
let sequence = 0
function show(value: unknown) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  return Number.isFinite(number) && number >= 0 ? number.toFixed(1) : '—'
}
function applyFilters() { setPage(0) }
function setPage(value: number) {
  const query = { q: keyword.value.trim() || undefined, category: category.value || undefined, page: value ? String(value) : undefined }
  // A repeated query is useful as an explicit refresh.
  if (String(route.query.q || '') === (query.q || '') && String(route.query.category || '') === (query.category || '') && Number(route.query.page || 0) === value) load()
  else router.replace({ path: '/demo/foods', query })
}
function reset() { keyword.value = ''; category.value = ''; setPage(0) }
async function load() {
  const request = ++sequence
  loading.value = true
  error.value = ''
  keyword.value = String(route.query.q || '').slice(0, 80)
  category.value = String(route.query.category || '').slice(0, 80)
  const rawPage = Number(route.query.page || 0)
  page.value = Number.isSafeInteger(rawPage) && rawPage >= 0 ? rawPage : 0
  const params = new URLSearchParams({ keyword: keyword.value, category: category.value, page: String(page.value), size: '24' })
  try {
    const data = await fetchFoodCatalog<Catalog>(params)
    if (request !== sequence) return
    if (!Array.isArray(data?.items) || !Array.isArray(data.categories) || !Number.isFinite(data.total) || !Number.isInteger(data.totalPages)) throw new Error('食物目录数据格式异常')
    items.value = data.items; categories.value = data.categories
    total.value = data.total; totalPages.value = data.totalPages
  } catch (e: any) {
    if (request === sequence) { error.value = e?.message || '读取失败'; items.value = []; total.value = 0; totalPages.value = 0 }
  } finally { if (request === sequence) loading.value = false }
}
onMounted(load)
watch(() => route.fullPath, load)
onUnmounted(() => { sequence++ })
</script>

<style scoped>
.catalog { max-width: 1200px; margin: auto; padding: 36px 40px 70px; }
.catalog a { color: var(--amber); text-decoration: none; }
.eyebrow { color: var(--amber); font-size: 12px; letter-spacing: .12em; margin-top: 40px; }
h1 { font: 36px/1.4 Georgia, 'Songti SC', serif; }
.intro { color: var(--muted); line-height: 1.9; font-size: 13px; }
.filters, .pages { display: flex; gap: 14px; align-items: end; flex-wrap: wrap; margin: 26px 0; }
label { display: grid; gap: 8px; font-size: 13px; }
input, select, button { background: var(--card); border: 1px solid var(--line); border-radius: 6px; color: var(--ink); padding: 11px 14px; font: inherit; }
button { cursor: pointer; } button:disabled { opacity: .5; cursor: default; }
.grid { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 18px; }
.catalog .card { padding: 24px; border: 1px solid var(--line); border-radius: 12px; background: var(--card); color: var(--ink); }
.card:hover { border-color: var(--amber); }
.category, .more { font-size: 12px; color: var(--amber); }
.card h2 { font: 22px/1.5 Georgia,'Songti SC',serif; }
.card p { font-size: 13px; color: var(--muted); }
.card .energy { font: 36px/1.3 Georgia,serif; color: var(--ink); }.energy small { font: 12px sans-serif; }
.pages { justify-content: center; align-items: center; }.empty { padding: 48px; text-align: center; }
@media(max-width:800px) { .grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media(max-width:520px) { .catalog { padding:24px 16px; } .grid { grid-template-columns:1fr; } h1 { font-size:28px; } }
</style>
