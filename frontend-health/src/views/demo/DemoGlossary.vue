<!--
  展厅 · 术语库

  正文里带绿色下划线的词点进来落在这里。页面只负责外壳与数据，
  搜索/分类/词条卡片由 GlossaryPanel 提供（站内术语库共用同一份）。
-->
<template>
  <DemoShell>
    <div class="wrap">
      <header class="gh">
        <p class="eyebrow">术语库</p>
        <h1>读懂这些词，文章就不难了</h1>
        <p class="lede">
          正文里绿色带下划线的词都可以点进来。这里给的是定义、机制和常见误区，不是百科条目。
        </p>
      </header>

      <GlossaryPanel :items="items" :query="query" />

      <p class="gback"><button @click="back">← 返回文章</button></p>
    </div>
  </DemoShell>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DemoShell from './DemoShell.vue'
import GlossaryPanel from '@/components/GlossaryPanel.vue'
import { buildGlossaryItems } from '@/utils/glossary'

const route = useRoute()
const router = useRouter()

const items = buildGlossaryItems()
const query = ref(String(route.query.t || ''))

function back() {
  if (window.history.length > 1) router.back()
  else router.push('/demo')
}
</script>

<style scoped>
.wrap { max-width: 860px; margin: 0 auto; padding: 48px 48px 90px; }

.gh { margin-bottom: 26px; }
.eyebrow {
  margin: 0 0 10px; font-size: 10.5px; letter-spacing: .16em;
  text-transform: uppercase; color: var(--amber);
}
h1 {
  margin: 0 0 12px; font-family: Georgia, "Songti SC", serif;
  font-size: 32px; font-weight: 500; line-height: 1.35; color: var(--ink);
}
.lede { margin: 0; font-size: 14px; line-height: 1.9; color: var(--muted); max-width: 620px; }

/* 把展厅的纸色/琥珀色喂给共用面板 */
:deep(.gp) {
  --g-ink: var(--ink);
  --g-muted: var(--muted);
  --g-line: var(--line);
  --g-accent: var(--amber);
  --g-soft: rgba(168, 101, 28, .07);
  --g-term: #2f6b4f;
}

.gback { margin: 34px 0 0; }
.gback button {
  font-family: inherit; font-size: 12px; color: var(--muted);
  background: none; border: none; padding: 0; cursor: pointer;
}
.gback button:hover { color: var(--amber); }

@media (max-width: 720px) {
  .wrap { padding: 28px 20px 60px; }
  h1 { font-size: 25px; }
}
</style>
