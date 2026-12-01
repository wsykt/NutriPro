<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue'
import { ElDrawer } from 'element-plus'
import { fetchDietRun, recoverDietRun, type DietRunView } from '@/api/personalDiet'
import { getIdentityGeneration, onIdentityChange } from '@/utils/storage'

const props = defineProps<{ runId: string }>()
const emit = defineEmits<{ close: [] }>()
const run = ref<DietRunView | null>(null)
const busy = ref(false)
const error = ref('')
let requestVersion = 0
const labels: Record<string, string> = {
  intake: '食记 · 解析饮食',
  nutrition: '量衡 · 核算营养',
}
const stepLabels: Record<string, string> = {
  pending: '等待', running: '进行中', completed: '已完成', succeeded: '已完成',
  completed_with_blockers: '待补充', failed: '失败', partial: '部分完成',
  cancelled: '已取消', blocked: '已阻止',
}
const canRecover = computed(() => run.value?.status === 'failed'
  || run.value?.display_state === 'saved_pending_nutrition')
const officeTarget = computed(() => ({
  path: '/dashboard/agent-office',
  query: { mode: 'diet', run_id: props.runId },
}))

async function load(recover = false) {
  const id = props.runId
  if (!id) return
  const version = ++requestVersion
  const generation = getIdentityGeneration()
  const current = () => version === requestVersion && id === props.runId
    && generation === getIdentityGeneration()
  busy.value = true
  error.value = ''
  try {
    const result = await (recover ? recoverDietRun(id) : fetchDietRun(id))
    if (current()) run.value = result
  } catch {
    if (current()) error.value = recover ? '未能恢复任务，请刷新状态后再试。' : '无法读取此任务，请刷新状态后再试。'
  } finally {
    if (current()) busy.value = false
  }
}

watch(() => props.runId, (id) => {
  requestVersion++
  run.value = null
  busy.value = false
  error.value = ''
  if (id) void load()
}, { immediate: true })

const stop = onIdentityChange(() => {
  requestVersion++
  run.value = null
  emit('close')
})
onScopeDispose(() => {
  requestVersion++
  stop()
})
</script>

<template>
  <ElDrawer :model-value="Boolean(runId)" title="知衡任务" size="min(420px, 92vw)"
            @update:model-value="value => { if (!value) emit('close') }">
    <div class="run-content" :aria-busy="busy">
      <h3>饮食记录与营养核算</h3>
      <p v-if="busy" role="status">正在读取任务状态…</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <template v-if="run">
        <p>{{ run.message || run.coordinator?.label }}</p>
        <ol>
          <li v-for="step in run.steps" :key="step.step_id">
            <span>{{ labels[step.step_id] || step.step_id }}</span>
            <strong>{{ stepLabels[step.status || ''] || step.status || '暂无状态' }}</strong>
          </li>
        </ol>
        <p v-if="run.display_state === 'waiting_user_confirm'">请返回原对话卡确认，确认后才会记录餐次。</p>
      </template>
      <div class="run-actions">
        <button type="button" :disabled="busy" @click="load()">刷新状态</button>
        <button v-if="canRecover" type="button" :disabled="busy" @click="load(true)">恢复任务</button>
        <RouterLink :to="officeTarget">在 Agent 办公室查看</RouterLink>
      </div>
    </div>
  </ElDrawer>
</template>

<style scoped>
.run-content { color: #302820; }
.run-content h3 { margin: 0 0 12px; font-size: 18px; }
.run-content ol { margin: 16px 0; padding: 0; list-style: none; }
.run-content li { display: flex; justify-content: space-between; gap: 12px; padding: 10px 0; border-bottom: 1px solid #e5ded0; }
.run-content li strong { color: #66512e; font-weight: 600; }
.run-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-top: 16px; }
.run-actions button { padding: 5px 10px; border: 1px solid #d5c7ad; border-radius: 6px; }
.run-actions a { color: #79571f; text-decoration: underline; }
</style>
