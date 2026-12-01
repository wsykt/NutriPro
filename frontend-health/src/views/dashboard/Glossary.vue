<!--
  站内 · 术语库

  和展厅那份共用 GlossaryPanel，只是外壳换成后台的浅色卡片风格。
  入口：文章详情里点术语（tooltip 上的「完整释义 →」或直接点词）。
-->
<template>
  <div class="gl-page">
    <div class="gl-band">
      <StarCrumbs
        hub-label="知识中心"
        hub-group="knowledge"
        :hub-icon="BookOpen"
        leaf-label="术语库"
        :leaf-icon="BookA"
        hide-on-mobile
      />
      <div class="ttl"><BookA :size="15" />术语库 · 词条 </div>
      <span class="cnt">{{ items.length }} 条</span>
    </div>

    <header class="gl-head">
      <h1>读懂这些词，文章就不难了</h1>
      <p>
        文章里绿色带下划线的词都可以点进来。每条只回答三件事：是什么、为什么重要、
        常见误区。
      </p>
    </header>

    <div class="gl-body">
      <GlossaryPanel :items="items" :query="query" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useRoute } from 'vue-router'
import { BookA, BookOpen } from 'lucide-vue-next'
import StarCrumbs from '@/components/StarCrumbs.vue'
import GlossaryPanel from '@/components/GlossaryPanel.vue'
import { buildGlossaryItems } from '@/utils/glossary'

const route = useRoute()

const items = buildGlossaryItems()
const query = ref(String(route.query.t || ''))
</script>

<style scoped>
/* 词条是长文本，铺满 1200px 一行会有 80+ 字，读起来跳行；限宽居中 */
.gl-page { padding: 4px 4px 60px; max-width: 1040px; margin: 0 auto; }

.gl-band {
  display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
  padding: 0 0 14px;
}
.ttl {
  display: inline-flex; align-items: center; gap: 6px;
  font-size: 13px; font-weight: 600; color: var(--morandi-text, #3d3a35);
}
.cnt { margin-left: auto; font-size: 11px; color: var(--morandi-lightText, #8a857c); }

.gl-head { margin: 6px 0 22px; }
.gl-head h1 {
  margin: 0 0 10px; font-size: 26px; font-weight: 600; letter-spacing: .01em;
  color: var(--morandi-text, #3d3a35);
}
.gl-head p {
  margin: 0; max-width: 720px; font-size: 13px; line-height: 1.9;
  color: var(--morandi-lightText, #8a857c);
}

/* 浅色卡片容器 + 给共用面板喂主题变量 */
.gl-body {
  background: #fff; border: 1px solid rgba(0, 0, 0, .06); border-radius: 18px;
  padding: 26px 28px 30px;
}
.gl-body :deep(.gp) {
  --g-ink: #3d3a35;
  --g-muted: #8a857c;
  --g-line: rgba(0, 0, 0, .07);
  --g-accent: #2f5d4a;
  --g-soft: rgba(47, 93, 74, .06);
  --g-term: #2f6b4f;
}

@media (max-width: 760px) {
  .gl-head h1 { font-size: 21px; }
  .gl-body { padding: 18px 16px 22px; border-radius: 14px; }
}
</style>
