<!--
  术语库面板（展厅与站内共用）

  props 只收数据，不收布局：外壳（导航、页头）由两个页面各自提供，
  配色靠 CSS 变量传进来，避免"展厅一套、站内一套"的重复实现。
-->
<template>
  <div class="gp">
    <div class="gp-tools">
      <input
        v-model="kw"
        class="gp-search"
        type="search"
        placeholder="搜索术语，如 GI、蛋白质互补、肌少症"
        aria-label="搜索术语"
      />
      <div class="gp-chips" role="tablist" aria-label="按分类筛选">
        <button
          class="gp-chip"
          :class="{ on: cat === 'all' }"
          role="tab"
          :aria-selected="cat === 'all'"
          @click="cat = 'all'"
        >
          全部<i>{{ items.length }}</i>
        </button>
        <button
          v-for="g in groups"
          :key="g.key"
          class="gp-chip"
          :class="{ on: cat === g.key }"
          role="tab"
          :aria-selected="cat === g.key"
          @click="cat = g.key"
        >
          {{ g.label }}<i>{{ g.count }}</i>
        </button>
      </div>
    </div>

    <p class="gp-count">
      {{ filtered.length }} 个术语<span v-if="kw.trim()"> · 关键词「{{ kw.trim() }}」</span>
    </p>

    <div v-if="!filtered.length" class="gp-empty">
      没有匹配的术语。<button class="gp-reset" @click="reset">清空筛选</button>
    </div>

    <div v-else class="gp-list">
      <article
        v-for="t in filtered"
        :id="'term-' + t.key"
        :key="t.key"
        class="gp-card"
        :class="{ on: hit === t.key }"
      >
        <header class="gp-h">
          <h2>
            {{ t.key }}<i v-if="t.alias">{{ t.alias }}</i><span class="gp-cat">{{ t.groupLabel }}</span>
          </h2>
          <button class="gp-copy" @click="copyLink(t.key)">
            {{ copied === t.key ? '已复制' : '复制链接' }}
          </button>
        </header>

        <p class="gp-def">{{ t.def }}</p>
        <p v-if="t.detail" class="gp-detail">{{ t.detail }}</p>

        <div v-if="t.related && t.related.length" class="gp-row">
          <span class="gp-row-k">相关术语</span>
          <button v-for="r in t.related" :key="r" class="gp-tag" @click="jump(r)">{{ r }}</button>
        </div>
      </article>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { GLOSSARY_GROUPS, type TermItem } from '@/utils/glossary'

const props = withDefaults(
  defineProps<{
    items: TermItem[]
    query?: string
  }>(),
  { query: '' }
)

const kw = ref('')
const cat = ref<string>('all')
const hit = ref('')
const copied = ref('')

/** 分类计数：只统计有词的分类，空分类不出现 */
const groups = computed(() =>
  GLOSSARY_GROUPS.map(g => ({
    ...g,
    count: props.items.filter(t => t.group === g.key).length
  })).filter(g => g.count > 0)
)

const filtered = computed(() => {
  const q = kw.value.trim().toLowerCase()
  return props.items.filter(t => {
    if (cat.value !== 'all' && t.group !== cat.value) return false
    if (!q) return true
    const hay = `${t.key} ${t.alias || ''} ${t.def} ${t.detail || ''}`.toLowerCase()
    return hay.includes(q)
  })
})

function reset() {
  kw.value = ''
  cat.value = 'all'
}

/** 滚到某个术语并高亮（从正文点进来、或点相关术语） */
async function focusTerm(name: string) {
  if (!name) return
  // 目标可能被当前分类或关键词挡住，先清筛选再找
  const exists = props.items.some(t => t.key === name)
  if (!exists) return
  if (!filtered.value.some(t => t.key === name)) reset()
  hit.value = name
  await nextTick()
  document.getElementById('term-' + name)?.scrollIntoView({ block: 'center' })
}

function jump(name: string) {
  hit.value = name
  window.history.replaceState(null, '', '?t=' + encodeURIComponent(name))
  focusTerm(name)
}

async function copyLink(name: string) {
  const url = `${location.origin}${location.pathname}${location.hash.split('?')[0]}?t=${encodeURIComponent(name)}`
  try {
    await navigator.clipboard.writeText(url)
    copied.value = name
    setTimeout(() => { if (copied.value === name) copied.value = '' }, 1600)
  } catch {
    window.prompt('复制这个链接', url)
  }
}

// 首次定位放在 onMounted：immediate 的 watch 在 setup 阶段就会跑，
// 那时节点还没挂到 document 上，getElementById 一定拿不到
onMounted(() => { if (props.query) focusTerm(props.query) })
watch(() => props.query, v => { if (v) focusTerm(v) })
</script>

<style scoped>
.gp {
  --g-ink: var(--g-ink, #211c15);
  --g-muted: var(--g-muted, #7a7164);
  --g-line: var(--g-line, rgba(33, 28, 21, .12));
  --g-accent: var(--g-accent, #a8651c);
  --g-soft: var(--g-soft, rgba(168, 101, 28, .06));
  --g-term: var(--g-term, #2f6b4f);
}

.gp-tools { display: flex; flex-direction: column; gap: 12px; }
.gp-search {
  width: 100%; font-family: inherit; font-size: 13px; color: var(--g-ink);
  background: #fff; border: 1px solid var(--g-line); border-radius: 4px;
  padding: 10px 12px; outline: none;
}
.gp-search:focus { border-color: var(--g-accent); }

.gp-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.gp-chip {
  font-family: inherit; font-size: 11.5px; color: var(--g-muted);
  background: none; border: 1px solid var(--g-line); border-radius: 999px;
  padding: 4px 10px; cursor: pointer; transition: all .15s;
}
.gp-chip i { font-style: normal; margin-left: 5px; opacity: .65; font-size: 10px; }
.gp-chip:hover { color: var(--g-accent); border-color: var(--g-accent); }
.gp-chip.on { color: #fff; background: var(--g-accent); border-color: var(--g-accent); }

.gp-count { margin: 14px 0 0; font-size: 11px; color: var(--g-muted); }
.gp-empty { padding: 36px 0; font-size: 13px; color: var(--g-muted); }
.gp-reset {
  margin-left: 8px; font-family: inherit; font-size: 12px; color: var(--g-accent);
  background: none; border: none; padding: 0; cursor: pointer; text-decoration: underline;
}

.gp-list { margin-top: 6px; border-top: 1px solid var(--g-line); }
.gp-card {
  padding: 22px 0 18px; border-bottom: 1px solid var(--g-line);
  scroll-margin-top: 90px; transition: background .45s;
}
.gp-card.on { background: var(--g-soft); }

.gp-h { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.gp-h h2 {
  margin: 0; font-family: Georgia, "Songti SC", serif;
  font-size: 19px; font-weight: 500; color: var(--g-ink);
}
.gp-h h2 i {
  font-style: normal; font-family: inherit; font-size: 10.5px;
  color: var(--g-muted); margin-left: 7px; letter-spacing: .04em;
}
.gp-cat {
  margin-left: 9px; font-family: inherit; font-size: 9.5px; letter-spacing: .08em;
  color: var(--g-muted); border: 1px solid var(--g-line); border-radius: 3px; padding: 1px 5px;
}
.gp-copy {
  flex: 0 0 auto; font-family: inherit; font-size: 10.5px; color: var(--g-muted);
  background: none; border: none; padding: 0; cursor: pointer;
}
.gp-copy:hover { color: var(--g-accent); }

.gp-def { margin: 9px 0 0; font-size: 14px; line-height: 1.95; color: var(--g-ink); }
.gp-detail {
  margin: 10px 0 0; font-size: 13px; line-height: 1.95; color: var(--g-muted);
  padding-left: 12px; border-left: 2px solid var(--g-soft);
}

.gp-row { display: flex; align-items: baseline; flex-wrap: wrap; gap: 7px; margin-top: 12px; }
.gp-row-k { font-size: 10.5px; color: var(--g-muted); }
.gp-tag {
  font-family: inherit; font-size: 10.5px; color: var(--g-term);
  background: rgba(47, 107, 79, .07); border: 1px solid rgba(47, 107, 79, .2);
  border-radius: 3px; padding: 3px 8px; cursor: pointer;
}
.gp-tag:hover { background: rgba(47, 107, 79, .14); }

@media (max-width: 720px) {
  .gp-h { flex-direction: column; align-items: flex-start; }
}
</style>
