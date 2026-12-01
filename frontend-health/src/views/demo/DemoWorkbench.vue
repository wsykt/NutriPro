<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowDown, ArrowRight, BookOpen, Bot, Check, ChevronRight, ClipboardList, LayoutDashboard, Leaf, RotateCcw, Salad, Sparkles } from 'lucide-vue-next'

const foods = [
  { name: '糙米饭', detail: '熟重', grams: 150, kcal: 123, protein: 2.7, carbs: 25.6, fat: 1, color: '#a97248' },
  { name: '鸡胸肉', detail: '熟重', grams: 100, kcal: 165, protein: 31, carbs: 0, fat: 3.6, color: '#d39547' },
  { name: '西兰花', detail: '熟重', grams: 100, kcal: 35, protein: 2.4, carbs: 7.2, fat: 0.4, color: '#608451' },
] as const
const weights = ref<(number | string)[]>(foods.map(food => food.grams))
const stage = ref<'intro' | 'editing' | 'saved'>('intro')
const heading = ref<HTMLHeadingElement | null>(null)
const meal = ref<HTMLElement | null>(null)
const valid = computed(() => weights.value.every(w => typeof w === 'number' && Number.isInteger(w) && w >= 1 && w <= 2000))
const stats = computed(() => (['kcal', 'protein', 'carbs', 'fat'] as const).map(key =>
  foods.reduce((sum, food, i) => sum + (Number(weights.value[i]) || 0) * food[key] / 100, 0),
))
const macros = [
  { label: '蛋白质', color: '#38674f' },
  { label: '碳水', color: '#d59b57' },
  { label: '脂肪', color: '#adb979' },
]
async function start() {
  if (stage.value === 'intro') stage.value = 'editing'
  await nextTick()
  heading.value?.focus({ preventScroll: true })
  meal.value?.scrollIntoView({ block: 'nearest' })
}
function reset() {
  weights.value = foods.map(food => food.grams)
  stage.value = 'editing'
  void nextTick(() => heading.value?.focus({ preventScroll: true }))
}
function confirm() {
  if (!valid.value) return
  stage.value = 'saved'
  void nextTick(() => heading.value?.focus({ preventScroll: true }))
}
</script>

<template>
  <div class="workbench">
    <aside class="rail">
      <RouterLink to="/demo/workbench" class="brand"><span class="brand-icon"><Leaf :size="21" /></span><span>NutriPro<small>个人健康助手</small></span></RouterLink>
      <nav aria-label="演示导航">
        <RouterLink to="/demo/workbench" class="active"><LayoutDashboard /> 今日饮食</RouterLink>
        <RouterLink to="/demo/foods"><Salad /> 食物成分</RouterLink>
        <RouterLink to="/demo"><BookOpen /> 知识展厅</RouterLink>
        <RouterLink to="/demo/agent-office"><Bot /> Agent 办公室</RouterLink>
      </nav>
      <div class="rail-foot"><span></span> 本页使用示例数据</div>
    </aside>

    <main class="canvas">
      <header class="top"><span>个人健康 <ChevronRight :size="13" /> <strong>今日饮食</strong></span><RouterLink to="/demo">数据展厅 <ArrowRight :size="15" /></RouterLink></header>
      <div class="content">
        <div class="page-title"><div><h1>今日饮食</h1><p>从一句话，记下认真吃过的一餐。</p></div><span class="demo">交互演示</span></div>
        <section class="hero" aria-labelledby="hero-title">
          <div class="hero-copy"><span class="hero-label"><Sparkles :size="15" /> 一餐记录</span><h2 id="hero-title">午餐吃了什么？</h2><p>先核对食物和份量，再看这一餐的营养结果。</p>
            <button class="hero-button" type="button" @click="start">{{ stage === 'intro' ? '试记一餐' : '查看示例餐' }} <ArrowDown :size="16" /></button>
          </div>
          <img src="/demo/articles/protein-sources.jpg" alt="" />
        </section>

        <div class="panels">
          <section ref="meal" class="panel meal" aria-labelledby="meal-title">
            <div class="panel-head"><div class="panel-icon"><ClipboardList :size="19" /></div><div><h2 id="meal-title" ref="heading" tabindex="-1">午餐记录</h2><p>糙米饭、鸡胸肉和西兰花</p></div><span v-if="stage === 'saved'" class="saved" role="status"><Check :size="15" /> 已确认</span></div>
            <div class="food-list">
              <div v-for="(food, i) in foods" :key="food.name" class="food-row">
                <span class="food-dot" :style="{ background: food.color }"></span><div class="food-label"><strong>{{ food.name }}</strong><small>{{ food.detail }}</small></div>
                <label v-if="stage === 'editing'" class="weight-input"><input v-model.number="weights[i]" type="number" min="1" max="2000" step="1" :aria-label="food.name + '克重'" /><span>g</span></label>
                <span v-else class="weight">{{ weights[i] }} g</span>
              </div>
            </div>
            <div v-if="stage === 'editing'" class="actions"><p v-if="!valid" id="weight-help" role="status">请为每种食物填写 1–2000 的整数克重。</p><button class="primary" :disabled="!valid" @click="confirm">确认本餐 <ArrowRight :size="16" /></button></div>
            <div v-else-if="stage === 'saved'" class="actions"><button class="reset" @click="reset"><RotateCcw :size="15" /> 重试示例</button></div>
            <div v-else class="actions"><button class="reset" @click="start">调整份量 <ArrowRight :size="15" /></button></div>
          </section>

          <section class="panel result" aria-labelledby="result-title">
            <div class="panel-head"><div class="panel-icon"><Salad :size="19" /></div><div><h2 id="result-title">本餐营养</h2><p>{{ stage === 'saved' ? '按确认份量计算' : '按示例份量预览' }}</p></div></div>
            <div class="energy" aria-live="polite"><span>能量</span><div><strong>{{ valid ? Math.round(stats[0]) : '—' }}</strong> <span>kcal</span></div></div>
            <div class="macro-grid">
              <div v-for="(macro, i) in macros" :key="macro.label">
                <span><i :style="{ background: macro.color }"></i>{{ macro.label }}</span><strong>{{ valid ? stats[i + 1].toFixed(1) : '—' }} <small>g</small></strong>
              </div>
            </div>
            <p class="result-note">仅统计这一餐。营养数值随示例份量变化。</p>
          </section>
        </div>

        <section class="handoff" aria-label="AI 协作">
          <div class="panel-icon"><Bot :size="19" /></div><div><h2>这餐是怎么记下来的？</h2><p>食记整理食物，你确认份量，量衡计算本餐营养。</p></div><RouterLink to="/demo/agent-office">看 Agent 协作 <ArrowRight :size="16" /></RouterLink>
        </section>
      </div>
    </main>
  </div>
</template>

<style scoped>
.workbench{--ink:#182d25;--muted:#58685e;--line:#e1e6df;--green:#214b39;min-height:100vh;display:grid;grid-template-columns:216px minmax(0,1fr);background:#f3f5ee;color:var(--ink);font-family:Inter,"PingFang SC","Microsoft YaHei",sans-serif}
.rail{position:sticky;top:0;height:100vh;display:flex;flex-direction:column;background:#152f25;color:#eaf0e8;padding:31px 18px 23px;gap:48px}
.brand{display:flex;align-items:center;gap:12px;padding:0 8px;color:inherit;text-decoration:none;font-weight:800;font-size:22px;letter-spacing:-.045em}
.brand small{display:block;color:#b5c7b8;font-weight:500;font-size:11px;letter-spacing:.09em;margin-top:3px}
.brand-icon{width:38px;height:38px;border-radius:12px;background:#d6e5b1;color:#213e2d;display:grid;place-items:center;flex-shrink:0}
.rail nav{display:grid;gap:7px}
.rail nav a{padding:12px;display:flex;align-items:center;gap:11px;border-radius:9px;color:#c2d0c5;text-decoration:none;font-size:14px;white-space:nowrap}
.rail nav a:hover,.rail nav .active{color:#f1f6ed;background:#2b4c3d}
.rail nav svg{width:17px;height:17px}
.rail-foot{display:flex;align-items:center;gap:8px;padding:0 9px;margin-top:auto;color:#c2d0c5;font-size:12px}
.rail-foot span{width:7px;height:7px;border-radius:50%;background:#bad08c}
.top{display:flex;align-items:center;justify-content:space-between;min-height:63px;padding:0 4%;border-bottom:1px solid var(--line);background:#fafbf7;font-size:13px;color:var(--muted)}
.top span,.top a,.handoff a{display:flex;gap:7px;align-items:center}.top a,.handoff a{color:var(--green);text-decoration:none;font-weight:650}
.content{max-width:1260px;margin:auto;padding:29px 4% 35px}
.page-title{display:flex;align-items:center;justify-content:space-between;gap:15px;margin-bottom:22px}
.page-title h1{font-size:32px;font-weight:800;letter-spacing:-.045em;margin:0 0 4px}.page-title p,.panel p,.handoff p{margin:0;color:var(--muted);font-size:13px;line-height:1.6}
.demo{font-size:12px;color:#395641;background:#e7eddc;padding:6px 10px;border-radius:30px;white-space:nowrap}
.hero{display:grid;grid-template-columns:1.05fr 1fr;min-height:218px;overflow:hidden;border-radius:17px;background:#244b39;color:#faf9f0;margin-bottom:18px}
.hero-copy{padding:26px 31px;z-index:1}.hero-label{display:flex;gap:8px;align-items:center;color:#d5e5b9;font-size:12px;font-weight:650}
.hero h2{font-size:clamp(26px,3vw,42px);font-weight:800;margin:8px 0 4px;letter-spacing:-.05em}.hero p{color:#dbe5d9;font-size:13px;margin:0 0 17px}
.hero img{width:100%;height:100%;min-height:0;object-fit:cover;object-position:50% 58%;max-height:260px}
button{cursor:pointer}.hero-button,.primary,.reset{display:inline-flex;align-items:center;gap:9px;font-size:13px;font-weight:700;border:0;border-radius:8px;padding:9px 13px}.hero-button{background:#dcebb7;color:#1d392b}.hero-button:hover{background:#edf5d6}.primary{background:var(--green);color:white}.primary:disabled{opacity:.45;cursor:not-allowed}.reset{color:var(--green);background:#eaf0e4}
.panels{display:grid;grid-template-columns:1.17fr 1fr;gap:17px}.panel,.handoff{background:#fffefa;border:1px solid var(--line);border-radius:15px;padding:19px 21px;min-width:0}
.panel-head,.handoff{display:flex;align-items:center;gap:10px}.panel-head h2,.handoff h2{font-size:16px;line-height:1.25;font-weight:800;margin:0 0 2px}.panel-icon{width:37px;height:37px;flex-shrink:0;display:grid;place-items:center;border-radius:10px;background:#e9efe1;color:var(--green)}
.food-list,.energy{margin-top:12px}.food-row{display:flex;align-items:center;gap:10px;border-bottom:1px solid var(--line);min-height:47px}.food-dot,.macro-grid i{width:8px;height:8px;border-radius:50%}.food-label{display:flex;align-items:baseline;gap:8px;flex:1}.food-label strong,.weight{font-size:13px}.food-label small,.weight-input span{font-size:11px;color:var(--muted)}.weight,.energy,.macro-grid{font-variant-numeric:tabular-nums}.weight-input{display:flex;align-items:center;gap:4px}.weight-input input{width:78px;padding:5px 7px;border:1px solid #bac9bb;border-radius:6px;color:var(--ink);background:white}
.actions{display:flex;align-items:center;justify-content:flex-end;gap:10px;margin-top:13px}.actions p{color:#8b3220;margin-right:auto}.saved{margin-left:auto;display:flex;align-items:center;gap:4px;color:var(--green);font-size:12px}
.energy{display:flex;align-items:baseline;justify-content:space-between;color:var(--muted);font-size:13px}.energy strong{font-size:42px;color:var(--ink);font-weight:800;letter-spacing:-.05em}.macro-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;margin:6px 0 11px}
.macro-grid>div{background:#f1f4eb;border-radius:8px;padding:8px 9px}.macro-grid span{display:flex;align-items:center;gap:5px;color:var(--muted);font-size:11px}.macro-grid strong{display:block;font-size:17px;margin-top:4px}.macro-grid small{font-size:11px;font-weight:500}
.handoff{margin-top:17px;padding-block:14px}.handoff>div:nth-child(2){flex:1}.handoff a{white-space:nowrap;font-size:13px}
.workbench :is(a,button,input,h2):focus-visible{outline:2px solid #558760;outline-offset:3px}
@media(max-width:900px){.workbench{grid-template-columns:170px minmax(0,1fr)}.rail{padding-inline:12px}.panels{gap:12px}.panel{padding:15px}.content{padding-inline:3%}}
@media(max-width:700px){.workbench{display:block}.rail{position:static;height:auto;padding:14px 15px;gap:13px}.rail nav{display:flex;flex-wrap:wrap;gap:3px}.rail nav a{padding:8px;font-size:12px;gap:5px}.rail-foot{display:none}.top{min-height:45px}.content{padding:19px 14px}.panels{grid-template-columns:1fr}.hero-copy{padding:20px}.hero{grid-template-columns:1fr .52fr}.hero img{max-height:none}.page-title h1{font-size:27px}.handoff{flex-wrap:wrap}.handoff a{margin-left:47px}}
@media(max-width:390px){.hero{grid-template-columns:1fr}.hero img{height:100px}}
</style>
