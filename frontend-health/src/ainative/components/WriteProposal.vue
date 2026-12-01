<script setup lang="ts">
import { ref } from 'vue'
import { api } from '@/api'
import { errorText, isWriteConflict, WRITE_CONFLICT_MESSAGE } from '@/utils/apiError'
import { toast } from '../store'

const props = defineProps<{
  proposal: { connector?: string; params?: Record<string, any>; summary?: string; state?: 'pending' | 'done' | 'dismissed' }
}>()

const busy = ref(false)

async function confirm() {
  if (busy.value || props.proposal.state !== 'pending') return
  busy.value = true
  try {
    await api.ai.confirmWrite({
      connector: props.proposal.connector || '',
      params: props.proposal.params || {}
    })
    props.proposal.state = 'done'
    toast('已写入饮食记录（可撤销）')
  } catch (e: any) {
    // 同 token 内容冲突：明确说不一致，不提示成功，也不静默改写旧内容（docs/198）
    if (isWriteConflict(e)) {
      toast(WRITE_CONFLICT_MESSAGE)
      return
    }
    toast('写入失败：' + errorText(e, '未知错误'))
  } finally {
    busy.value = false
  }
}

function dismiss() {
  if (props.proposal.state !== 'pending') return
  props.proposal.state = 'dismissed'
  toast('已忽略，不会写入任何数据')
}
</script>

<template>
  <div class="wp" :class="proposal.state">
    <div class="wp-h">
      <span class="wp-kind">写回确认</span>
      <span class="wp-title">帮你记一笔</span>
      <span v-if="proposal.state === 'done'" class="badge ok">已记录</span>
      <span v-else-if="proposal.state === 'dismissed'" class="badge">已忽略</span>
    </div>
    <div class="wp-body">{{ proposal.summary || 'AI 想要写入一条记录' }}</div>
    <div v-if="proposal.state === 'pending'" class="wp-acts">
      <button class="btn primary" :disabled="busy" @click="confirm">{{ busy ? '记录中…' : '确认记录' }}</button>
      <button class="btn ghost" :disabled="busy" @click="dismiss">忽略</button>
    </div>
    <div v-else class="hint">AI 不会在你确认前写入任何数据。</div>
  </div>
</template>

<style scoped>
.wp{background:var(--surface-2);border:1px solid var(--line);border-radius:12px;padding:11px 13px;margin-top:9px}
.wp.done{border-color:var(--brand)}
.wp-h{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.wp-kind{font-size:10.5px;color:var(--text-3);letter-spacing:.06em}
.wp-title{font-weight:600;font-size:13px;flex:1}
.wp-body{font-size:12.5px;color:var(--text-2);margin-top:5px;line-height:20px}
.wp-acts{display:flex;gap:8px;margin-top:8px}
</style>
