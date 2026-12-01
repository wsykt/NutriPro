<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue'
import { ElDrawer } from 'element-plus'
import {
  fetchWeeklyRun,
  recoverWeeklyRun,
  type WeeklyRunView,
} from '@/api/personalWeekly'
import {
  canRecover,
  coverageText,
  dataQualityVisual,
  failedSteps,
  pendingSteps,
  periodText,
  statementText,
  weeklyFailure,
  weeklyStatusVisual,
  weeklyStepLabel,
  weeklyStepStatusText,
  type WeeklyFailure,
} from '@/features/agent-office/weeklyRun'
import { getIdentityGeneration, onIdentityChange } from '@/utils/storage'

const props = defineProps<{ runId: string; relationId?: number | null }>()
const emit = defineEmits<{ close: []; updated: [run: WeeklyRunView] }>()

const run = ref<WeeklyRunView | null>(null)
const busy = ref(false)
const failure = ref<WeeklyFailure | null>(null)
let requestVersion = 0

const status = computed(() => weeklyStatusVisual(run.value?.status))
const quality = computed(() => dataQualityVisual(run.value?.result?.data_quality))
const missing = computed(() => failedSteps(run.value))
const pending = computed(() => pendingSteps(run.value))
const statement = computed(() => statementText(run.value))
const summary = computed(() => run.value?.result?.report?.summary || '')
const limitations = computed(() => run.value?.result?.report?.limitations || [])
const recoverable = computed(() => canRecover(run.value))
const reportTarget = computed(() => ({
  path: '/dashboard/health-report',
  query: { type: 'weekly' },
}))

async function load(recover = false) {
  const id = props.runId
  if (!id) return
  const version = ++requestVersion
  const generation = getIdentityGeneration()
  const current = () => version === requestVersion
    && id === props.runId
    && generation === getIdentityGeneration()
  busy.value = true
  failure.value = null
  try {
    const result = await (recover
      ? recoverWeeklyRun(id, props.relationId ?? null)
      : fetchWeeklyRun(id, props.relationId ?? null))
    if (!current()) return
    run.value = result
    emit('updated', result)
  } catch (error) {
    if (!current()) return
    const parsed = weeklyFailure(error)
    failure.value = parsed
    // 无权/撤权的旧结果不能再留在界面上
    if (parsed.clearResult) run.value = null
  } finally {
    if (current()) busy.value = false
  }
}

watch(() => [props.runId, props.relationId], ([id]) => {
  requestVersion++
  run.value = null
  busy.value = false
  failure.value = null
  if (id) void load()
}, { immediate: true })

const stopIdentityWatch = onIdentityChange(() => {
  // 切身份：立刻丢弃在途响应并关闭抽屉，旧任务不再展示
  requestVersion++
  run.value = null
  failure.value = null
  emit('close')
})
onScopeDispose(() => {
  requestVersion++
  stopIdentityWatch()
})
</script>

<template>
  <ElDrawer :model-value="Boolean(runId)" title="知衡任务 · 个人周报" size="min(460px, 94vw)"
            @update:model-value="value => { if (!value) emit('close') }">
    <div class="wr" :aria-busy="busy">
      <p v-if="busy" role="status">正在读取周报任务…</p>
      <p v-if="failure" role="alert" class="wr-error">{{ failure.text }}</p>

      <template v-if="run">
        <div class="wr-row">
          <span>任务编号</span>
          <b class="wr-id">{{ run.run_id }}</b>
        </div>
        <div class="wr-row">
          <span>状态</span>
          <b :class="['wr-tone', status.tone]">{{ status.label }}</b>
        </div>
        <div class="wr-row">
          <span>统计区间</span>
          <b>{{ periodText(run.period) }}</b>
        </div>
        <div class="wr-row">
          <span>覆盖天数</span>
          <b>{{ coverageText(run.result?.coverage) }}</b>
        </div>
        <div v-if="quality" class="wr-row">
          <span>数据质量</span>
          <b>{{ quality.label }}</b>
        </div>
        <p v-if="quality" class="wr-note">{{ quality.note }}</p>
        <p v-if="statement" class="wr-note wr-strong">{{ statement }}</p>

        <h4>缺项</h4>
        <ul v-if="missing.length" class="wr-list">
          <li v-for="step in missing" :key="step.step_id">
            <span>{{ weeklyStepLabel(step.step_id) }}</span>
            <strong class="wr-bad">{{ weeklyStepStatusText(step) }}</strong>
          </li>
        </ul>
        <p v-else class="wr-note">服务端未返回取数失败的来源。</p>
        <p v-if="pending.length" class="wr-note">
          尚未执行：{{ pending.map(step => weeklyStepLabel(step.step_id)).join('、') }}
        </p>

        <h4>阶段</h4>
        <ol class="wr-list">
          <li v-for="step in run.steps || []" :key="step.step_id">
            <span>{{ weeklyStepLabel(step.step_id) }}</span>
            <strong :class="{ 'wr-bad': step.status === 'failed' }">{{ weeklyStepStatusText(step) }}</strong>
          </li>
        </ol>

        <template v-if="summary">
          <h4>报告入口</h4>
          <div class="wr-report">{{ summary }}</div>
          <ul v-if="limitations.length" class="wr-limits">
            <li v-for="(item, idx) in limitations" :key="idx">{{ item }}</li>
          </ul>
          <RouterLink class="wr-link" :to="reportTarget">在健康星报查看完整周报</RouterLink>
        </template>
        <p v-else class="wr-note">本期还没有可展示的报告正文。</p>
      </template>

      <div class="wr-actions">
        <button type="button" :disabled="busy || !runId" @click="load()">刷新状态</button>
        <button v-if="recoverable" type="button" :disabled="busy" @click="load(true)">继续处理</button>
      </div>
    </div>
  </ElDrawer>
</template>

<style scoped>
.wr { color: #302820; }
.wr-row { display: flex; justify-content: space-between; gap: 12px; padding: 8px 0; border-bottom: 1px solid #e5ded0; }
.wr-row span { color: #7a6a55; }
.wr-id { word-break: break-all; text-align: right; font-weight: 600; }
.wr-tone.done { color: #2f6b45; }
.wr-tone.retry { color: #9a5b16; }
.wr-tone.running { color: #2b5f86; }
.wr-tone.unknown { color: #7a6a55; }
.wr-note { margin: 10px 0; color: #6b5c47; font-size: 13px; line-height: 1.6; }
.wr-strong { color: #3a3020; }
.wr-error { color: #9a2f2f; font-size: 13px; line-height: 1.6; }
.wr h4 { margin: 18px 0 8px; font-size: 14px; color: #4a3d2b; }
.wr-list { margin: 0; padding: 0; list-style: none; }
.wr-list li { display: flex; justify-content: space-between; gap: 12px; padding: 7px 0; border-bottom: 1px dashed #ece4d6; font-size: 13px; }
.wr-list li strong { font-weight: 600; color: #66512e; }
.wr-bad { color: #9a2f2f; }
.wr-report { white-space: pre-wrap; font-size: 13px; line-height: 1.7; background: #faf7f0; border: 1px solid #ece4d6; border-radius: 8px; padding: 10px 12px; }
.wr-limits { margin: 10px 0 0; padding-left: 18px; color: #6b5c47; font-size: 12px; line-height: 1.6; }
.wr-link { display: inline-block; margin-top: 10px; color: #79571f; text-decoration: underline; font-size: 13px; }
.wr-actions { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 18px; }
.wr-actions button { padding: 5px 10px; border: 1px solid #d5c7ad; border-radius: 6px; background: #fff; }
</style>
