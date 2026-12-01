<script setup lang="ts">
defineProps<{
  card: {
    title?: string
    status?: string
    version?: number
    note?: string
    items?: Array<{ key?: string; content?: string; done?: boolean }>
  }
}>()

const emit = defineEmits<{ (e: 'edit'): void }>()

const STATUS_LABEL: Record<string, string> = {
  active: '进行中',
  pending: '待开始',
  done: '已完成',
  cancelled: '已取消',
  completed: '已完成'
}

function label(status?: string): string {
  return STATUS_LABEL[status || ''] || status || '—'
}

function progress(items: Array<{ done?: boolean }> | undefined): number {
  if (!items || !items.length) return 0
  return Math.round((items.filter(i => i.done).length / items.length) * 100)
}
</script>

<template>
  <div class="tc">
    <div class="tc-head">
      <span class="tc-kind">任务卡</span>
      <span class="tc-title">{{ card.title || '多轮任务' }}</span>
      <span class="badge" :class="card.status === 'active' ? 'ok' : ''">{{ label(card.status) }}</span>
      <span v-if="card.version" class="badge v">v{{ card.version }}</span>
    </div>

    <div class="tc-bar"><i :style="{ width: progress(card.items) + '%' }"></i></div>
    <div class="tc-num">
      {{ (card.items || []).filter(i => i.done).length }}/{{ (card.items || []).length }} 天已排
    </div>

    <ul v-if="(card.items || []).length" class="tc-items">
      <li v-for="it in card.items" :key="it.key || it.content" :class="{ done: it.done }">
        <span class="tc-k">{{ it.key }}</span>
        <span class="tc-c">{{ it.content }}</span>
      </li>
    </ul>
    <div v-else class="hint">还没有排期，直接说「周一安排清蒸鱼」即可。</div>

    <div class="tc-foot">
      <span class="hint">v{{ card.version || 1 }} · 直接说「周二换蒸鱼」就能改</span>
      <button class="btn ghost" style="font-size:11.5px" @click="emit('edit')">去改</button>
    </div>
  </div>
</template>

<style scoped>
.tc{background:var(--surface-2);border:1px solid var(--line);border-radius:12px;padding:11px 13px;margin-top:9px}
.tc-head{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.tc-kind{font-size:10.5px;color:var(--text-3);letter-spacing:.06em}
.tc-title{font-weight:600;font-size:13px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tc-bar{height:5px;border-radius:999px;background:var(--surface);margin-top:9px;overflow:hidden}
.tc-bar>i{display:block;height:100%;border-radius:999px;background:var(--brand);transition:width .4s}
.tc-num{font-size:11px;color:var(--text-3);margin-top:5px}
.tc-items{list-style:none;margin:8px 0 0;padding:0;display:flex;flex-direction:column;gap:4px}
.tc-items li{display:flex;gap:8px;font-size:12px;color:var(--text-2);align-items:baseline}
.tc-items li .tc-k{flex:0 0 34px;color:var(--text-3)}
.tc-items li .tc-c{flex:1}
.tc-items li.done .tc-c{color:var(--text-3);text-decoration:line-through}
.tc-foot{display:flex;align-items:center;gap:8px;margin-top:9px}
</style>
