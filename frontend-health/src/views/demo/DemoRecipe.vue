<template>
  <DemoShell>
    <div class="wrap">
      <a class="back" href="#/demo">← 返回展厅</a>

      <div v-if="loading" class="state">正在读取菜谱…</div>
      <div v-else-if="error" class="state err">{{ error }} <button type="button" @click="load">重新加载</button></div>

      <div v-else-if="recipe" class="layout">
        <article class="main">
          <div class="kicker">
            <span class="cat">菜谱</span>
            <span class="aud">{{ recipe.ingredients.length }} 种食材</span>
          </div>

          <h1>{{ recipe.recipeName }}</h1>
          <p class="desc">{{ recipe.description }}</p>

          <div class="tags">
            <span v-for="t in tags" :key="t" class="tag">{{ t }}</span>
          </div>

          <section class="block">
            <h2>食材清单</h2>
            <table class="ing">
              <thead>
                <tr><th>食材</th><th class="r">用量</th><th class="r">占比</th></tr>
              </thead>
              <tbody>
                <tr v-for="(i, idx) in recipe.ingredients" :key="idx">
                  <td>{{ i.ingredientName }}
                    <a v-if="findFood(i.ingredientName)" :href="`#/demo/food/${findFood(i.ingredientName)!.foodId}`" class="food-ref">成分参考 →</a>
                    <small v-else class="food-ref">未匹配成分记录</small>
                  </td>
                  <td class="r">{{ i.amount }} {{ i.unit }}</td>
                  <td class="r">
                    <span class="ing-bar"><i :style="{ width: share(i) + '%' }"></i></span>
                    {{ share(i) }}%
                  </td>
                </tr>
              </tbody>
            </table>
            <p class="hint">
              占比按克数估算：液体按 1 g/ml，一条鱼约 400 g、一个约 100 g、一汤匙约 15 g。
              仅用于看相对份量，不做精确营养折算。
              “成分参考”按名称或别名匹配，不代表菜谱已绑定食物 ID，需核对生熟状态。
            </p>
          </section>

          <section v-if="substitutable.length" class="block">
            <h2>食材替代</h2>
            <div class="sub-chips">
              <button
                v-for="s in substitutable" :key="s.food.foodId"
                class="sub-chip"
                :class="{ on: pickedItem?.ing.ingredientName === s.ing.ingredientName }"
                @click="picked = s.ing.ingredientName"
              >{{ s.ing.ingredientName }}</button>
            </div>

            <div v-if="pickedItem" class="sub-base">
              <b>{{ pickedItem.ing.ingredientName }}</b>
              <span>
                {{ pickedItem.food.foodCategory }} · {{ Math.round(Number(pickedItem.food.calorie)) }} kcal
                · 蛋白 {{ fnum(pickedItem.food.protein) }} g ／100g
              </span>
            </div>

            <div v-if="alts.length" class="sub-list">
              <div v-for="a in alts" :key="a.f.foodId" class="sub-item">
                <div class="si-top">
                  <b>{{ a.f.foodName }}</b>
                  <i>{{ a.match }}% 接近</i>
                </div>
                <p class="si-num">{{ Math.round(Number(a.f.calorie)) }} kcal · 蛋白 {{ fnum(a.f.protein) }} g</p>
                <p class="si-delta">
                  <span :class="a.dKcal <= 0 ? 'down' : 'up'">热量 {{ a.dKcal > 0 ? '+' : '' }}{{ a.dKcal }}</span>
                  <span :class="a.dP <= 0 ? 'down' : 'up'">蛋白 {{ a.dP > 0 ? '+' : '' }}{{ a.dP }} g</span>
                </p>
              </div>
            </div>
            <p v-else class="hint">同类里没有足够接近的食材（差异都超过 55%），不强行凑数。</p>

            <p class="hint">
              匹配度 = 热量 45% + 蛋白 40% + 脂肪 15% 的加权差异，只比较每 100g 数值，
              不考虑口感与做法；差值相对所选食材本身。
            </p>
          </section>

          <section class="block">
            <h2>营养构成（每 100g 成品）</h2>
            <div class="macro">
              <div v-for="m in macros" :key="m.key" class="mrow">
                <span class="mname">{{ m.name }}</span>
                <span class="mval">{{ m.gram }} g</span>
                <span class="mbar"><i :style="{ width: m.pct + '%', background: m.color }"></i></span>
                <span class="mpct">{{ m.pct }}% 供能</span>
              </div>
            </div>
            <p class="hint">
              供能比按 Atwater 系数换算（蛋白 4 / 碳水 4 / 脂肪 9 kcal per g），
              与热量合计存在小幅差异属正常。
            </p>
          </section>
        </article>

        <aside class="rail">
          <div class="kcal-box">
            <p class="kb-label">热量</p>
            <p class="kb-num">{{ Math.round(recipe.calories) }}<i>kcal / 100g</i></p>
            <div class="kb-grid">
              <span><b>{{ num(recipe.protein) }}</b>蛋白</span>
              <span><b>{{ num(recipe.fat) }}</b>脂肪</span>
              <span><b>{{ num(recipe.carbs) }}</b>碳水</span>
              <span><b>{{ num(recipe.fiber) }}</b>纤维</span>
            </div>
            <p class="kb-total">
              整道菜约 {{ Math.round(totalGram) }} g · 约 {{ totalKcal }} kcal · 蛋白 {{ totalProtein }} g
            </p>
          </div>

          <div class="rail-block">
            <p class="rail-h">数据来源</p>
            <p class="rail-kv"><span>记录号</span><b>#{{ recipe.recipeId }}</b></p>
            <p class="rail-kv"><span>来源</span><b>{{ recipe.source || 'system' }}</b></p>
            <p class="rail-kv"><span>营养计算</span><b>食材 × 食物库</b></p>
          </div>

          <div class="rail-block">
            <p class="rail-h">同类菜谱</p>
            <button v-for="o in others" :key="o.recipeId" class="other" @click="go(o.recipeId)">
              <span>{{ o.recipeName }}</span>
              <i>{{ Math.round(o.calories) }} kcal</i>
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
 * 展厅 · 菜谱详情（公开路由）
 *
 * 这份菜谱数据只有「食材 + 每 100g 营养 + 描述」，**没有分步做法**，
 * 所以页面不去编造步骤：把"食材清单 + 用量占比"和"营养供能构成"做成主体，
 * 这两块都能从数据真实算出来。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DemoShell from './DemoShell.vue'

interface Ing { ingredientName: string; amount: number; unit: string }
interface FoodRow {
  foodId: number; foodName: string; foodCategory: string
  calorie: number | null; protein: number | null; fat: number | null; carb: number | null
}
interface Row {
  recipeId: number; recipeName: string; calories: number; protein: number; fat: number
  carbs: number; fiber: number; description: string; tags: string; source: string
  ingredients: Ing[]
}

const route = useRoute()
const router = useRouter()
const all = ref<Row[]>([])
const foods = ref<FoodRow[]>([])
const loading = ref(true)
const error = ref('')

const recipe = computed(() => {
  const id = Number(route.params.id)
  return all.value.find(r => r.recipeId === id) || null
})

const tags = computed(() => String(recipe.value?.tags || '').split(',').filter(Boolean))

function num(v: number) { return Number(v || 0).toFixed(1) }

/**
 * 克数估算：菜谱的 `amount` 单位五花八门（g / ml / 条 / 个 / 汤匙）。
 * 早期版本把非 g 单位一律乘 100，结果 30 ml 的酱油算成 3000 g，
 * 占比全被调味料占满（实测「蒸鱼豉油 58%、食用油 39%、鲈鱼 2%」）。
 * 这里改为按单位给近似克重：液体按 1 g/ml，个体按常见份量。
 */
const UNIT_GRAM: Record<string, number> = {
  g: 1, 克: 1, ml: 1, 毫升: 1,
  kg: 1000, 千克: 1000, l: 1000, 升: 1000,
  '条': 400, '个': 100, '只': 100, '根': 50, '片': 10, '块': 20,
  '碗': 200, '杯': 240, '汤匙': 15, '茶匙': 5
}
function gramOf(i: Ing): number {
  const u = String(i.unit || '').trim()
  const n = Number(i.amount) || 0
  const w = UNIT_GRAM[u] ?? UNIT_GRAM[u.toLowerCase()]
  return w ? n * w : n
}
const totalGram = computed(() =>
  (recipe.value?.ingredients || []).reduce((s, i) => s + gramOf(i), 0) || 1
)
/** 整道菜的估算值 = 每 100g × 总克数 / 100（这是读者真正关心的"吃下去多少"） */
const totalKcal = computed(() =>
  Math.round(((Number(recipe.value?.calories) || 0) * totalGram.value) / 100)
)
const totalProtein = computed(() =>
  Math.round(((Number(recipe.value?.protein) || 0) * totalGram.value) / 100)
)
function share(i: Ing) {
  return Math.max(1, Math.round((gramOf(i) / totalGram.value) * 100))
}

const macros = computed(() => {
  const r = recipe.value
  if (!r) return []
  const p = Number(r.protein) || 0
  const f = Number(r.fat) || 0
  const c = Number(r.carbs) || 0
  const energy = { p: p * 4, f: f * 9, c: c * 4 }
  const total = energy.p + energy.f + energy.c || 1
  return [
    { key: 'p', name: '蛋白质', gram: p.toFixed(1), pct: Math.round((energy.p / total) * 100), color: '#a8651c' },
    { key: 'c', name: '碳水', gram: c.toFixed(1), pct: Math.round((energy.c / total) * 100), color: '#c99a4b' },
    { key: 'f', name: '脂肪', gram: f.toFixed(1), pct: Math.round((energy.f / total) * 100), color: '#7a7164' }
  ]
})

const others = computed(() =>
  all.value.filter(r => r.recipeId !== recipe.value?.recipeId).slice(0, 5)
)

/* ===================== 同类替代 =====================
 * 旧实现在站内，靠后端预先算好的一份 `substitutions`，命中率低、也解释不清为什么。
 * 这里改成**从食物库现算**：先解析食材名（精确 → 别名 → 去掉形态后缀），
 * 再在同分类里按 热量/蛋白/脂肪 的加权差异找最近的 3 个，并把差值直接写在卡片上。
 */
const FORM_TAIL = /(片|段|末|蓉|丝|丁|块|粒|颗)$/
const ALIAS: Record<string, string> = {
  '食用油': '花生油', '排骨': '猪小排', '冰糖': '白砂糖', '盐': '食盐',
  '鸡胸肉': '鸡胸脯肉', '燕麦片': '燕麦片(干生纯燕麦)', '虾仁': '虾', '牛腩': '牛腩(生)',
  '姜片': '姜', '葱段': '大葱', '葱花': '大葱', '蒜末': '大蒜', '蒜蓉': '大蒜',
  '花生米': '花生(均值)'
}
/** 只在大类食材里给替代；调味料/油脂的"替代"没有意义 */
const ALLOW_CAT = ['蔬菜', '水果', '肉蛋类', '水产', '豆制品', '主食', '奶类']

function findFood(name: string): FoodRow | null {
  if (!name) return null
  const exact = foods.value.find(f => f.foodName === name)
  if (exact) return exact
  const alias = ALIAS[name]
  if (alias) {
    const a = foods.value.find(f => f.foodName === alias)
    if (a) return a
  }
  const stem = name.replace(FORM_TAIL, '')
  if (stem !== name) {
    const s = foods.value.find(f => f.foodName === stem)
    if (s) return s
  }
  return null
}

/** 去掉括号里的形态说明：「鲈鱼(生)」→「鲈鱼」，用于排掉"自己替代自己" */
function baseName(name: string) {
  return String(name || '').replace(/[（(][^）)]*[）)]/g, '').trim()
}

const substitutable = computed(() => {
  const out: { ing: Ing; food: FoodRow }[] = []
  const seen = new Set<number>()
  for (const ing of recipe.value?.ingredients || []) {
    // 只给"主料"做替代：克重太小（姜片 10g）或属于调味/油脂的大类，替代没有意义
    if (gramOf(ing) < 30) continue
    const f = findFood(ing.ingredientName)
    if (!f || !ALLOW_CAT.includes(f.foodCategory) || !(Number(f.calorie) > 0)) continue
    if (seen.has(f.foodId)) continue
    seen.add(f.foodId)
    out.push({ ing, food: f })
  }
  return out
})

const picked = ref('')
const pickedItem = computed(
  () => substitutable.value.find(x => x.ing.ingredientName === picked.value) || substitutable.value[0] || null
)

const alts = computed(() => {
  const base = pickedItem.value?.food
  if (!base) return []
  const bk = Number(base.calorie) || 0
  const bp = Number(base.protein) || 0
  const bf = Number(base.fat) || 0
  const bName = baseName(base.foodName)
  return foods.value
    // 排掉同名不同写法的"自己"：「鲈鱼(生)」「鲈鱼(均值)」不该出现在替代里
    .filter(f =>
      f.foodCategory === base.foodCategory &&
      f.foodId !== base.foodId &&
      Number(f.calorie) > 0 &&
      baseName(f.foodName) !== bName
    )
    .map(f => {
      const kcal = Number(f.calorie) || 0
      const p = Number(f.protein) || 0
      const fat = Number(f.fat) || 0
      const score =
        0.45 * (Math.abs(kcal - bk) / Math.max(bk, 20)) +
        0.40 * (Math.abs(p - bp) / Math.max(bp, 5)) +
        0.15 * (Math.abs(fat - bf) / Math.max(bf, 5))
      return { f, score, dKcal: Math.round(kcal - bk), dP: Math.round((p - bp) * 10) / 10 }
    })
    .filter(x => x.score <= 0.55)
    .sort((a, b) => a.score - b.score)
    .slice(0, 3)
    .map(x => ({ ...x, match: Math.max(40, Math.round((1 - x.score) * 100)) }))
})

/** 食物字段可能是 null，展示成「—」而不是 0 */
function fnum(v: any) {
  return v === null || v === undefined || v === '' ? '—' : Number(v).toFixed(1)
}

function go(id: number) { router.push(`/demo/recipe/${id}`) }

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [res, foodRes] = await Promise.all([
      fetchDemoList<any>('/api/recipes'),
      fetchDemoList<any>('/api/food/list').catch(() => [])
    ])
    all.value = res
    foods.value = foodRes
    picked.value = ''
    if (!recipe.value) throw new Error('这道菜谱不存在')
  } catch (e: any) {
    error.value = `读取失败：${e?.message || e}`
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => route.params.id, () => window.scrollTo({ top: 0 }))
</script>

<style scoped>
.food-ref { display: block; color: var(--amber); font-size: 11px; margin-top: 5px; text-decoration: none; }
.wrap { padding: 30px 48px 70px; max-width: 1180px; margin: 0 auto; }
.back { font-size: 12px; color: var(--muted); text-decoration: none; }
.back:hover { color: var(--amber); }
.state { padding: 50px 0; font-size: 13px; color: var(--muted); }
.state.err { color: #a33; }

.layout { display: grid; grid-template-columns: minmax(0, 1fr) 260px; gap: 56px; margin-top: 26px; }

.kicker { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
.cat { font-size: 11px; letter-spacing: .12em; color: var(--amber); }
.aud { font-size: 10.5px; color: var(--muted); border: 1px solid var(--line); padding: 2px 9px; border-radius: 999px; }

.main h1 {
  font-family: Georgia, "Songti SC", "SimSun", serif;
  font-size: 38px; line-height: 1.3; font-weight: 500; margin: 0 0 16px;
}
.desc { font-size: 14px; line-height: 1.95; color: #4b4438; margin: 0 0 18px; max-width: 640px; }
.tags { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.tag { font-size: 10.5px; color: var(--amber); background: var(--amber-soft); padding: 3px 9px; border-radius: 3px; }

.block { margin-top: 40px; padding-top: 22px; border-top: 1px solid var(--line); }
.block h2 { font-family: Georgia, "Songti SC", serif; font-size: 19px; font-weight: 500; margin: 0 0 16px; }

.ing { width: 100%; border-collapse: collapse; }
.ing th {
  font-size: 10.5px; font-weight: 500; color: var(--muted); text-align: left;
  letter-spacing: .08em; padding: 0 0 9px; border-bottom: 1px solid var(--ink);
}
.ing th.r, .ing td.r { text-align: right; }
.ing td { font-size: 13px; padding: 10px 0; border-bottom: 1px solid var(--line); color: #2f2a21; }
.ing-bar { display: inline-block; width: 54px; height: 5px; background: rgba(33,28,21,.07); border-radius: 999px; margin-right: 7px; vertical-align: middle; overflow: hidden; }
.ing-bar i { display: block; height: 100%; background: var(--amber); opacity: .8; }

.macro { display: flex; flex-direction: column; gap: 12px; }
.mrow { display: grid; grid-template-columns: 62px 58px 1fr 78px; gap: 12px; align-items: center; }
.mname { font-size: 12.5px; color: var(--ink); }
.mval { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.mbar { height: 7px; background: rgba(33,28,21,.07); border-radius: 999px; overflow: hidden; }
.mbar i { display: block; height: 100%; opacity: .85; }
.mpct { font-size: 11px; color: var(--muted); text-align: right; }

/* 食材替代 */
.sub-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 16px; }
.sub-chip {
  font-family: inherit; font-size: 11.5px; cursor: pointer;
  padding: 5px 12px; border-radius: 999px; border: 1px solid var(--line);
  background: transparent; color: var(--muted);
}
.sub-chip:hover { border-color: var(--amber); color: var(--amber); }
.sub-chip.on { background: var(--ink); border-color: var(--ink); color: var(--paper); }

.sub-base {
  display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap;
  padding-bottom: 14px; border-bottom: 1px solid var(--line); margin-bottom: 16px;
}
.sub-base b { font-family: Georgia, "Songti SC", serif; font-size: 18px; font-weight: 500; }
.sub-base span { font-size: 11px; color: var(--muted); }

.sub-list { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1px; background: var(--line); border: 1px solid var(--line); }
.sub-item { background: var(--card); padding: 14px 14px 12px; }
.si-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 7px; }
.si-top b { font-size: 13px; font-weight: 600; }
.si-top i {
  font-style: normal; font-size: 9.5px; color: var(--amber); background: var(--amber-soft);
  padding: 2px 6px; border-radius: 3px; white-space: nowrap;
}
.si-num { font-size: 11px; color: var(--muted); margin: 0 0 8px; font-variant-numeric: tabular-nums; }
.si-delta { display: flex; gap: 12px; font-size: 10.5px; margin: 0; font-variant-numeric: tabular-nums; }
.si-delta span { color: var(--muted); }

.hint { font-size: 11px; line-height: 1.8; color: var(--muted); margin: 14px 0 0; }

.rail { position: sticky; top: 86px; align-self: start; }
.kcal-box { border: 1px solid var(--line); background: var(--card); padding: 20px; margin-bottom: 22px; }
.kb-label { font-size: 10.5px; letter-spacing: .16em; color: var(--muted); margin: 0 0 6px; }
.kb-num { font-family: Georgia, serif; font-size: 40px; line-height: 1; margin: 0 0 16px; }
.kb-num i { font-style: normal; font-size: 10px; color: var(--muted); margin-left: 6px; letter-spacing: .04em; }
.kb-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 8px; }
.kb-grid span { font-size: 10.5px; color: var(--muted); display: flex; flex-direction: column; gap: 3px; }
.kb-grid b { font-family: Georgia, serif; font-size: 17px; color: var(--ink); font-weight: 500; }
.kb-total {
  margin: 16px 0 0; padding-top: 12px; border-top: 1px solid var(--line);
  font-size: 10.5px; line-height: 1.7; color: var(--muted);
}

.rail-block { padding-bottom: 18px; margin-bottom: 18px; border-bottom: 1px solid var(--line); }
.rail-block:last-child { border-bottom: none; }
.rail-h { font-size: 10.5px; letter-spacing: .16em; color: var(--muted); margin: 0 0 10px; }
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
  .rail { position: static; }
}
</style>
