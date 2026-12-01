<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowLeft, ArrowUpRight, Bot, Check, ChevronRight, CirclePause, CirclePlay, Layers3, Leaf, Monitor, MoveRight, RotateCcw, Search, Sparkles, Waves } from 'lucide-vue-next'
import OfficeScene from '@/components/agent-office/OfficeScene.vue'
import AgentInspector from '@/components/agent-office/AgentInspector.vue'
import { DEMO_STAGES, OFFICE_AGENTS, TEAM_COLORS, TEAM_LABELS, type OfficeAgent, type Team } from '@/features/agent-office/catalog'
import { useOfficeSimulation, type PetPosition } from '@/features/agent-office/useOfficeSimulation'
import { useRealWorkflow } from '@/features/agent-office/useRealWorkflow'
import {
  REAL_WORKFLOW_ID,
  STEP_ROLE_LABELS,
  STEP_ROLE_TO_AGENT,
  formatLimits,
  formatValue,
  latestStepsById,
  realActiveAgentId,
  realStateForAgent,
  runStateVisual,
  stepForAgent,
  stepStateVisual,
  type RealInspectorContext,
  type SourceMode,
  type StateVisual,
} from '@/features/agent-office/realRun'
import {
  DIET_AGENT_TO_STEP,
  DIET_STEP_LABELS,
  DIET_STEP_ORDER,
  DIET_STEP_TO_AGENT,
  DIET_WORKFLOW_ID,
  dietActiveAgentId,
  dietPendingText,
  dietRunStateVisual,
  dietStateForAgent,
  dietStepById,
  dietStepVisual,
} from '@/features/agent-office/dietRun'
import {
  ADVICE_AGENT_TO_STEP,
  ADVICE_STEP_LABELS,
  ADVICE_STEP_ORDER,
  ADVICE_STEP_TO_AGENT,
  ADVICE_WORKFLOW_ID,
  adviceActiveAgentId,
  adviceRunStateVisual,
  adviceStateForAgent,
  adviceStepById,
  adviceStepVisual,
  candidateNutrients,
  candidatesByMeal,
  conflictText,
  layersRows,
  safetyGaps,
  verdictLabel,
} from '@/features/agent-office/adviceRun'
import { getCurrentUserId, onIdentityChange } from '@/utils/storage'
import {
  cancelDietRun,
  fetchDietRun,
  fetchDietStepContext,
  fetchLatestDietRun,
  recoverDietRun,
  retryDietNutrition,
  type DietRunView,
  type DietStepContextView,
} from '@/api/personalDiet'
import {
  adoptAdviceRun,
  cancelAdviceRun,
  fetchAdviceRun,
  fetchAdviceStepContext,
  fetchLatestAdviceRun,
  recoverAdviceRun,
  startAdviceRun,
  type AdviceAdoptResult,
  type AdviceRunView,
  type AdviceStepContextView,
} from '@/api/personalAdvice'
import {
  fetchReviewPacket,
  reviewClaim,
  toWorkflowError,
  type ClaimReviewItemView,
  type ReviewPacketView,
  type WorkflowRequestError,
} from '@/api/teamWorkflow'

const props = withDefaults(defineProps<{ demoOnly?: boolean; runId?: string; initialMode?: 'real' | 'advice' | 'diet' }>(), { demoOnly: true, runId: '', initialMode: 'real' })
const router = useRouter()
const { selectedId, selectedAgent, stage, playing, motionEnabled, currentStage, activeId, position, selectAgent, advance, togglePlay, reset } = useOfficeSimulation()
const teamFilter = shallowRef<Team | 'all'>('all')
const search = shallowRef('')
const roomOpen = shallowRef(false)
const filters: { id: Team | 'all'; name: string }[] = [{ id: 'all', name: '全部成员' }, { id: 'content', name: '内容' }, { id: 'retrieval', name: '检索' }, { id: 'personal', name: '个人' }, { id: 'governance', name: '治理' }]
const roster = computed(() => OFFICE_AGENTS.filter(a => (teamFilter.value === 'all' || a.team === teamFilter.value) && `${a.name}${a.job}${a.id}`.toLowerCase().includes(search.value.trim().toLowerCase())))

// ---------------- 真实任务 / 演示来源 ----------------
const mode = shallowRef<SourceMode>(props.demoOnly ? 'demo' : (props.initialMode === 'advice' ? 'advice' : props.initialMode === 'diet' ? 'diet' : 'real'))
const { catalog, run, catalogError, runError, loadingCatalog, loadingRun, stepContext, stepContextError, loadingStepContext, loadCatalog, loadRun, loadStepContext, resetStepContext, resetRun, reset: resetRealData } = useRealWorkflow()
const workflow = computed(() => catalog.value?.workflows.find(item => item.workflow_id === REAL_WORKFLOW_ID) || null)
const workflowEnabled = computed(() => workflow.value?.enabled === true)
const activeRunId = shallowRef('')
const runIdInput = shallowRef('')
const localRunError = shallowRef<WorkflowRequestError | null>(null)
const effectiveRunError = computed(() => localRunError.value || runError.value)
const displayState = computed<StateVisual>(() => runStateVisual(run.value))

// ---------------- 真实饮食任务（个人服务站） ----------------
const dietRun = shallowRef<DietRunView | null>(null)
const dietError = shallowRef<WorkflowRequestError | null>(null)
const dietLoading = shallowRef(false)
/** URL 带 run_id 时固定读取该任务；为空才读 latest。 */
const dietTargetRunId = shallowRef(props.runId.trim())
const dietBusy = shallowRef<'' | 'cancel' | 'retry' | 'recover'>('')
const dietNotice = shallowRef('')
const dietContext = shallowRef<DietStepContextView | null>(null)
const dietContextError = shallowRef<WorkflowRequestError | null>(null)
const dietContextLoading = shallowRef(false)
let dietSeq = 0
let dietContextSeq = 0

const dietState = computed(() => dietRunStateVisual(dietRun.value))
const dietStepsView = computed(() => DIET_STEP_ORDER.map(stepId => ({
  step_id: stepId,
  role_id: DIET_STEP_TO_AGENT[stepId],
  title: DIET_STEP_LABELS[stepId] || stepId,
  visual: dietStepVisual(dietStepById(dietRun.value, stepId)),
})))
const dietCanCancel = computed(() => !!dietRun.value && ['running', 'waiting_user'].includes(String(dietRun.value.status)))
const dietCanRetry = computed(() => !!dietRun.value
  && dietRun.value.meal?.meal_id != null
  && ['saved_pending_nutrition', 'partial', 'failed'].includes(String(dietRun.value.display_state)))
const dietCanRecover = computed(() => !!dietRun.value
  && ['failed', 'blocked', 'cancelled', 'partial'].includes(String(dietRun.value.status)))
const dietSelectedVisual = computed(() => dietStateForAgent(dietRun.value, selectedAgent.value.id))
const selectedDietStepId = computed<string | null>(() => {
  if (mode.value !== 'diet' || !dietRun.value) {
    return null
  }
  return DIET_AGENT_TO_STEP[selectedAgent.value.id] || null
})
const NUTRIENT_LABELS: Record<string, string> = {
  calorie: '热量 kcal',
  protein: '蛋白 g',
  fat: '脂肪 g',
  carb: '碳水 g',
}
const dietNutritionHeadline = computed(() => {
  const headline = dietRun.value?.nutrition?.headline
  if (!headline) {
    return []
  }
  return Object.entries(headline).map(([key, value]) => ({
    key: NUTRIENT_LABELS[key] || key,
    value: value == null ? '未知' : String(value),
  }))
})
const dietInputText = computed(() => {
  const inputs = dietContext.value?.inputs
  if (!inputs || !Object.keys(inputs).length) {
    return '服务端未返回输入摘要'
  }
  return formatValue(inputs)
})
const dietOutputText = computed(() => {
  const output = dietContext.value?.output
  if (!output || !Object.keys(output).length) {
    return '服务端未返回输出'
  }
  return formatValue(output)
})

/** 切换来源/账号时作废旧响应，避免上一账号或上一次任务的上下文串进来。 */
function resetDiet(): void {
  dietSeq++
  dietRun.value = null
  dietError.value = null
  dietLoading.value = false
  dietBusy.value = ''
  dietNotice.value = ''
  resetDietContext()
}
function resetDietContext(): void {
  dietContextSeq++
  dietContext.value = null
  dietContextError.value = null
  dietContextLoading.value = false
}

async function loadDietLatest(): Promise<void> {
  if (mode.value !== 'diet') {
    return
  }
  const seq = ++dietSeq
  dietLoading.value = true
  dietError.value = null
  try {
    const data = await fetchLatestDietRun()
    if (seq !== dietSeq) {
      return
    }
    dietRun.value = data
  } catch (error) {
    if (seq !== dietSeq) {
      return
    }
    dietRun.value = null
    dietError.value = toWorkflowError(error)
  } finally {
    if (seq === dietSeq) {
      dietLoading.value = false
    }
  }
}

async function loadDietRun(runId: string): Promise<void> {
  if (mode.value !== 'diet' || !runId) {
    return
  }
  const seq = ++dietSeq
  dietLoading.value = true
  dietError.value = null
  try {
    const data = await fetchDietRun(runId)
    if (seq !== dietSeq) {
      return
    }
    dietRun.value = data
  } catch (error) {
    if (seq !== dietSeq) {
      return
    }
    dietRun.value = null
    dietError.value = toWorkflowError(error)
  } finally {
    if (seq === dietSeq) {
      dietLoading.value = false
    }
  }
}

async function loadDietContext(runId: string, stepId: string): Promise<void> {
  if (!runId || !stepId) {
    resetDietContext()
    return
  }
  const seq = ++dietContextSeq
  dietContextLoading.value = true
  dietContextError.value = null
  dietContext.value = null
  try {
    const data = await fetchDietStepContext(runId, stepId)
    if (seq !== dietContextSeq) {
      return
    }
    dietContext.value = data
  } catch (error) {
    if (seq !== dietContextSeq) {
      return
    }
    dietContext.value = null
    dietContextError.value = toWorkflowError(error)
  } finally {
    if (seq === dietContextSeq) {
      dietContextLoading.value = false
    }
  }
}

function reloadDietContext(): void {
  if (mode.value !== 'diet' || !dietRun.value || !selectedDietStepId.value) {
    return
  }
  void loadDietContext(dietRun.value.run_id, selectedDietStepId.value)
}

async function refreshDiet(): Promise<void> {
  if (mode.value !== 'diet') {
    return
  }
  // 有 run_id 就固定读该任务（刷新、前进后退都命中同一条）；没有才读 latest。
  if (dietTargetRunId.value) {
    await loadDietRun(dietTargetRunId.value)
  } else {
    await loadDietLatest()
  }
  if (dietRun.value && selectedDietStepId.value) {
    void loadDietContext(dietRun.value.run_id, selectedDietStepId.value)
  }
}

/** 明确放弃定位，回到最新任务；只改 URL 与读取目标，不触碰任务状态。 */
async function showLatestDiet(): Promise<void> {
  dietTargetRunId.value = ''
  dietError.value = null
  await router.replace({ path: '/dashboard/agent-office', query: { mode: 'diet' } })
  await refreshDiet()
}

watch(() => props.runId, (value) => {
  if (mode.value === 'diet') {
    dietTargetRunId.value = value.trim()
    void refreshDiet()
  } else if (mode.value === 'advice') {
    adviceTargetRunId.value = value.trim()
    void refreshAdvice()
  }
})

async function runDietAction(action: 'cancel' | 'retry' | 'recover'): Promise<void> {
  const current = dietRun.value
  if (!current || dietBusy.value) {
    return
  }
  const epoch = getCurrentUserId()
  dietBusy.value = action
  dietError.value = null
  dietNotice.value = ''
  try {
    const next = action === 'cancel'
      ? await cancelDietRun(current.run_id)
      : action === 'retry'
        ? await retryDietNutrition(current.run_id)
        : await recoverDietRun(current.run_id)
    if (getCurrentUserId() !== epoch) {
      return
    }
    dietRun.value = next
    dietNotice.value = action === 'cancel'
      ? '已取消协调任务；已保存的餐次不会被撤销'
      : action === 'retry'
        ? '已重新读取营养快照；没有重复保存餐次'
        : '已按有效产物恢复执行'
    await refreshDiet()
  } catch (error) {
    if (getCurrentUserId() !== epoch) {
      return
    }
    dietError.value = toWorkflowError(error)
  } finally {
    if (getCurrentUserId() === epoch) {
      dietBusy.value = ''
    }
  }
}

watch([mode, () => dietRun.value?.run_id || '', selectedDietStepId], ([nextMode, runId, stepId]) => {
  if (nextMode !== 'diet' || !runId || !stepId) {
    resetDietContext()
    return
  }
  void loadDietContext(runId, stepId)
})

// ---------------- 真实饮食建议（第二阶段：只出候选，不写记录） ----------------
const adviceRun = shallowRef<AdviceRunView | null>(null)
const adviceError = shallowRef<WorkflowRequestError | null>(null)
const adviceLoading = shallowRef(false)
/** URL 带 run_id 时固定读取该建议任务；为空才读 latest。 */
const adviceTargetRunId = shallowRef(props.runId.trim())
const adviceBusy = shallowRef<'' | 'cancel' | 'recover'>('')
const adviceNotice = shallowRef('')
const adviceContext = shallowRef<AdviceStepContextView | null>(null)
const adviceContextError = shallowRef<WorkflowRequestError | null>(null)
const adviceContextLoading = shallowRef(false)
const adviceMessage = shallowRef('')
const adviceGoal = shallowRef('')
const adviceSubmitting = shallowRef(false)
const adviceNote = shallowRef('')
const adviceAdopting = shallowRef(false)
const adviceAdoptResult = shallowRef<AdviceAdoptResult | null>(null)
let adviceSeq = 0
let adviceContextSeq = 0

const adviceState = computed(() => adviceRunStateVisual(adviceRun.value))
const adviceStepsView = computed(() => ADVICE_STEP_ORDER.map(stepId => ({
  step_id: stepId,
  role_id: ADVICE_STEP_TO_AGENT[stepId],
  title: ADVICE_STEP_LABELS[stepId] || stepId,
  visual: adviceStepVisual(adviceStepById(adviceRun.value, stepId)),
})))
const adviceCandidates = computed(() => candidatesByMeal(adviceRun.value?.candidates))
const adviceLayers = computed(() => layersRows(adviceRun.value?.layers))
const adviceGaps = computed(() => safetyGaps(adviceRun.value?.safety))
const adviceHighRisk = computed(() => adviceRun.value?.high_risk || null)
const adviceSignoff = computed(() => adviceRun.value?.safety?.professional_signoff || null)
const adviceCanCancel = computed(() => !!adviceRun.value && String(adviceRun.value.status) === 'running')
const adviceCanRecover = computed(() => !!adviceRun.value
  && ['failed', 'blocked', 'cancelled', 'partial'].includes(String(adviceRun.value.status)))
const adviceSelectedVisual = computed(() => adviceStateForAgent(adviceRun.value, selectedAgent.value.id))
const selectedAdviceStepId = computed<string | null>(() => {
  if (mode.value !== 'advice' || !adviceRun.value) {
    return null
  }
  return ADVICE_AGENT_TO_STEP[selectedAgent.value.id] || null
})

function resetAdvice(): void {
  adviceSeq++
  adviceRun.value = null
  adviceError.value = null
  adviceLoading.value = false
  adviceBusy.value = ''
  adviceNotice.value = ''
  adviceSubmitting.value = false
  adviceNote.value = ''
  adviceAdopting.value = false
  adviceAdoptResult.value = null
  resetAdviceContext()
}
function resetAdviceContext(): void {
  adviceContextSeq++
  adviceContext.value = null
  adviceContextError.value = null
  adviceContextLoading.value = false
}

async function loadAdviceLatest(): Promise<void> {
  if (mode.value !== 'advice') {
    return
  }
  const seq = ++adviceSeq
  adviceLoading.value = true
  adviceError.value = null
  try {
    const data = await fetchLatestAdviceRun()
    if (seq !== adviceSeq) {
      return
    }
    adviceRun.value = data
  } catch (error) {
    if (seq !== adviceSeq) {
      return
    }
    adviceRun.value = null
    adviceError.value = toWorkflowError(error)
  } finally {
    if (seq === adviceSeq) {
      adviceLoading.value = false
    }
  }
}

async function loadAdviceRun(runId: string): Promise<void> {
  if (mode.value !== 'advice' || !runId) {
    return
  }
  const seq = ++adviceSeq
  adviceLoading.value = true
  adviceError.value = null
  try {
    const data = await fetchAdviceRun(runId)
    if (seq !== adviceSeq) {
      return
    }
    adviceRun.value = data
  } catch (error) {
    if (seq !== adviceSeq) {
      return
    }
    adviceRun.value = null
    adviceError.value = toWorkflowError(error)
  } finally {
    if (seq === adviceSeq) {
      adviceLoading.value = false
    }
  }
}

async function loadAdviceContext(runId: string, stepId: string): Promise<void> {
  if (!runId || !stepId) {
    resetAdviceContext()
    return
  }
  const seq = ++adviceContextSeq
  adviceContextLoading.value = true
  adviceContextError.value = null
  adviceContext.value = null
  try {
    const data = await fetchAdviceStepContext(runId, stepId)
    if (seq !== adviceContextSeq) {
      return
    }
    adviceContext.value = data
  } catch (error) {
    if (seq !== adviceContextSeq) {
      return
    }
    adviceContext.value = null
    adviceContextError.value = toWorkflowError(error)
  } finally {
    if (seq === adviceContextSeq) {
      adviceContextLoading.value = false
    }
  }
}

function reloadAdviceContext(): void {
  if (mode.value !== 'advice' || !adviceRun.value || !selectedAdviceStepId.value) {
    return
  }
  void loadAdviceContext(adviceRun.value.run_id, selectedAdviceStepId.value)
}

async function refreshAdvice(): Promise<void> {
  if (mode.value !== 'advice') {
    return
  }
  if (adviceTargetRunId.value) {
    await loadAdviceRun(adviceTargetRunId.value)
  } else {
    await loadAdviceLatest()
  }
  if (adviceRun.value && selectedAdviceStepId.value) {
    void loadAdviceContext(adviceRun.value.run_id, selectedAdviceStepId.value)
  }
}

/** 明确放弃定位，回到最新建议任务；只改 URL 与读取目标，不触碰任务状态。 */
async function showLatestAdvice(): Promise<void> {
  adviceTargetRunId.value = ''
  adviceError.value = null
  await router.replace({ path: '/dashboard/agent-office', query: { mode: 'advice' } })
  await refreshAdvice()
}

/** 发起建议：只生成候选；不会写成"已吃"，也不会替换用户已选食物。 */
async function submitAdvice(): Promise<void> {
  if (mode.value !== 'advice' || adviceSubmitting.value) {
    return
  }
  const message = adviceMessage.value.trim()
  if (!message) {
    adviceError.value = { code: 'MESSAGE_REQUIRED', message: '先写清想要哪方面的饮食建议' }
    return
  }
  const epoch = getCurrentUserId()
  adviceSubmitting.value = true
  adviceError.value = null
  adviceNotice.value = ''
  try {
    const token = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`
    const goal = adviceGoal.value.trim()
    const next = await startAdviceRun({ message, ...(goal ? { goal } : {}), client_token: token })
    if (getCurrentUserId() !== epoch) {
      return
    }
    adviceRun.value = next
    adviceTargetRunId.value = next.run_id
    adviceAdoptResult.value = null
    adviceNotice.value = '候选已生成；它还不是你的饮食记录，也不会替换你已选的食物'
    await router.replace({
      path: '/dashboard/agent-office',
      query: { mode: 'advice', run_id: next.run_id },
    })
    if (selectedAdviceStepId.value) {
      void loadAdviceContext(next.run_id, selectedAdviceStepId.value)
    }
  } catch (error) {
    if (getCurrentUserId() !== epoch) {
      return
    }
    adviceError.value = toWorkflowError(error)
  } finally {
    if (getCurrentUserId() === epoch) {
      adviceSubmitting.value = false
    }
  }
}

async function runAdviceAction(action: 'cancel' | 'recover'): Promise<void> {
  const current = adviceRun.value
  if (!current || adviceBusy.value) {
    return
  }
  const epoch = getCurrentUserId()
  adviceBusy.value = action
  adviceError.value = null
  adviceNotice.value = ''
  try {
    const next = action === 'cancel'
      ? await cancelAdviceRun(current.run_id)
      : await recoverAdviceRun(current.run_id)
    if (getCurrentUserId() !== epoch) {
      return
    }
    adviceRun.value = next
    adviceNotice.value = action === 'cancel'
      ? '已取消协调任务；建议链没有写库，不存在撤销记录或迟到写入'
      : `已按有效产物恢复执行${next.recovery?.reused?.length ? `（复用 ${next.recovery.reused.join('、')}）` : ''}`
    await refreshAdvice()
  } catch (error) {
    if (getCurrentUserId() !== epoch) {
      return
    }
    adviceError.value = toWorkflowError(error)
  } finally {
    if (getCurrentUserId() === epoch) {
      adviceBusy.value = ''
    }
  }
}

watch([mode, () => adviceRun.value?.run_id || '', selectedAdviceStepId], ([nextMode, runId, stepId]) => {
  if (nextMode !== 'advice' || !runId || !stepId) {
    resetAdviceContext()
    return
  }
  void loadAdviceContext(runId, stepId)
})

/**
 * 采纳建议时补充的长期偏好：只提交用户原话，服务端落 pending 候选。
 * 不写正式记忆、不写餐次；确认仍在 AI 咨询的记忆面板完成。
 */
async function adoptAdvice(): Promise<void> {
  const current = adviceRun.value
  if (!current || adviceAdopting.value) {
    return
  }
  const text = adviceNote.value.trim()
  if (!text) {
    adviceNotice.value = '未填写补充内容：本次只查看建议，不会生成记忆候选'
    return
  }
  if (!['succeeded', 'partial'].includes(String(current.status))) {
    adviceNotice.value = '建议尚未生成候选，不能采纳'
    return
  }
  const epoch = getCurrentUserId()
  adviceAdopting.value = true
  adviceError.value = null
  adviceNotice.value = ''
  adviceAdoptResult.value = null
  try {
    const result = await adoptAdviceRun(current.run_id, { text })
    if (getCurrentUserId() !== epoch) {
      return
    }
    adviceAdoptResult.value = result
    const ids = result.memory_candidates?.candidate_ids || []
    const stored = result.memory_candidates?.stored ?? 0
    adviceNotice.value = stored > 0
      ? `已生成 ${stored} 条待确认候选（${ids.join('、')}）；到 AI 咨询右侧「AI 记住的我」确认后才成为记忆`
      : `没有新增候选（同一建议重复采纳不重复生成）；已有候选：${ids.join('、') || '无'}`
    if (stored > 0) {
      adviceNote.value = ''
    }
  } catch (error) {
    if (getCurrentUserId() !== epoch) {
      return
    }
    adviceError.value = toWorkflowError(error)
  } finally {
    if (getCurrentUserId() === epoch) {
      adviceAdopting.value = false
    }
  }
}

const storageKey = computed(() => `agent-office:last-run-id:${getCurrentUserId() ?? 'anonymous'}`)

function readSavedRunId(): string {
  try {
    return sessionStorage.getItem(storageKey.value) || ''
  } catch {
    return ''
  }
}
function saveRunId(runId: string): void {
  try {
    sessionStorage.setItem(storageKey.value, runId)
  } catch {
    // 浏览器禁用存储时只靠 URL 中的 run_id，不阻断页面
  }
}
function clearSavedRunId(): void {
  try {
    sessionStorage.removeItem(storageKey.value)
  } catch {
    // 同上
  }
}

const initialRunId = props.runId.trim() || readSavedRunId()
activeRunId.value = initialRunId
runIdInput.value = initialRunId

/** 先读目录：工作流关闭时不留旧 run，也不拉 run 接口。 */
async function refreshReal(): Promise<void> {
  if (mode.value !== 'real') {
    return
  }
  const ok = await loadCatalog()
  if (!ok) {
    return
  }
  if (!workflowEnabled.value) {
    resetRun()
    resetReview()
    return
  }
  if (activeRunId.value) {
    const loaded = await loadRun(activeRunId.value)
    if (!loaded) {
      clearSavedRunId()
      resetReview()
      return
    }
    void loadReviewPacket(activeRunId.value)
    // 同一个 run_id 再次刷新时 watcher 不会触发，这里显式重读当前步骤上下文。
    const stepId = selectedStepId.value
    if (stepId) {
      void loadStepContext(activeRunId.value, stepId)
    }
  }
}

async function readRunId(): Promise<void> {
  const value = runIdInput.value.trim()
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(value)) {
    localRunError.value = {
      code: 'WORKFLOW_RUN_INVALID',
      message: 'run_id 只允许字母、数字、下划线和短横线，长度 1-128',
    }
    return
  }
  localRunError.value = null
  if (!workflowEnabled.value) {
    await refreshReal()
    return
  }
  activeRunId.value = value
  const loaded = await loadRun(value)
  if (loaded) {
    saveRunId(value)
    void loadReviewPacket(value)
  } else {
    resetReview()
  }
}

function setMode(next: SourceMode): void {
  if (props.demoOnly || next === mode.value) {
    return
  }
  mode.value = next
  resetRealData()
  resetReview()
  resetDiet()
  resetAdvice()
  localRunError.value = null
  if (next === 'real') {
    void refreshReal()
  } else if (next === 'diet') {
    void refreshDiet()
  } else if (next === 'advice') {
    void refreshAdvice()
  }
}

let unsubscribeIdentity = (): void => {}
onMounted(() => {
  if (mode.value === 'real') {
    void refreshReal()
  } else if (mode.value === 'diet') {
    void refreshDiet()
  } else if (mode.value === 'advice') {
    void refreshAdvice()
  }
  unsubscribeIdentity = onIdentityChange(() => {
    resetRealData()
    resetReview()
    resetDiet()
    resetAdvice()
    localRunError.value = null
    activeRunId.value = readSavedRunId()
    runIdInput.value = activeRunId.value
    if (mode.value === 'real') {
      void refreshReal()
    } else if (mode.value === 'diet') {
      void refreshDiet()
    } else if (mode.value === 'advice') {
      adviceTargetRunId.value = ''
      void refreshAdvice()
    }
  })
})
onBeforeUnmount(() => unsubscribeIdentity())

// ---------------- 真实状态 → 工位 / 检查器 ----------------
const realAgentStates = computed<Record<string, { label: string; tone: string }>>(() => {
  if (mode.value !== 'real' || !run.value) {
    return {}
  }
  const states: Record<string, { label: string; tone: string }> = {}
  const ids = ['chief', ...Object.values(STEP_ROLE_TO_AGENT)]
  for (const id of ids) {
    const visual = realStateForAgent(run.value, id)
    states[id] = { label: visual.short, tone: visual.tone }
  }
  return states
})
/**
 * 饮食任务的角色状态直接来自服务端 agent_states；没有记录的角色明确标注
 * "未参与本次任务"，不会因为演示骨架或桌宠动画被点亮。
 */
const dietAgentStates = computed<Record<string, { label: string; tone: string }>>(() => {
  if (mode.value !== 'diet') {
    return {}
  }
  const states: Record<string, { label: string; tone: string }> = {}
  for (const agent of OFFICE_AGENTS) {
    const visual = dietStateForAgent(dietRun.value, agent.id)
    states[agent.id] = {
      label: visual.key === 'not_participated' ? '未参与本次任务' : visual.short,
      tone: visual.tone === 'unknown' ? 'idle' : visual.tone,
    }
  }
  return states
})
const adviceAgentStates = computed<Record<string, { label: string; tone: string }>>(() => {
  if (mode.value !== 'advice') {
    return {}
  }
  const states: Record<string, { label: string; tone: string }> = {}
  for (const agent of OFFICE_AGENTS) {
    const visual = adviceStateForAgent(adviceRun.value, agent.id)
    states[agent.id] = {
      label: visual.key === 'not_participated' ? '未参与本次任务' : visual.short,
      tone: visual.tone === 'unknown' ? 'idle' : visual.tone,
    }
  }
  return states
})
const officeAgentStates = computed<Record<string, { label: string; tone: string }>>(() => {
  if (mode.value === 'real') return realAgentStates.value
  if (mode.value === 'diet') return dietAgentStates.value
  if (mode.value === 'advice') return adviceAgentStates.value
  return Object.fromEntries(OFFICE_AGENTS.map(agent => [agent.id, agent.id === activeId.value
    ? { label: stage.value === DEMO_STAGES.length - 1 ? '等待人工审阅' : '工作中', tone: stage.value === DEMO_STAGES.length - 1 ? 'pending' : 'running' }
    : { label: '待命', tone: 'idle' }]))
})
const statusLabels = computed(() => Object.fromEntries(Object.entries(officeAgentStates.value).map(([id, value]) => [id, value.label])))
const statusTones = computed(() => Object.fromEntries(Object.entries(officeAgentStates.value).map(([id, value]) => [id, value.tone])))
const effectiveActiveId = computed(() => {
  if (mode.value === 'demo') {
    return activeId.value
  }
  if (mode.value === 'diet') {
    return dietActiveAgentId(dietRun.value)
  }
  if (mode.value === 'advice') {
    return adviceActiveAgentId(adviceRun.value)
  }
  return run.value ? realActiveAgentId(run.value) : 'chief'
})
function runtimePosition(agent: OfficeAgent): PetPosition {
  const status = officeAgentStates.value[agent.id]
  const motion = status?.tone === 'running'
    ? 'working'
    : status?.tone === 'pending' || status?.tone === 'blocked' ? 'waiting' : 'idle'
  return { x: agent.x, y: agent.y, motion, flip: false }
}
const positions = computed(() => Object.fromEntries(OFFICE_AGENTS.map(a => [a.id, mode.value === 'demo' ? position(a) : runtimePosition(a)])))

const realSteps = computed(() => {
  if (!run.value) {
    return []
  }
  const byId = latestStepsById(run.value)
  const definitions = workflow.value?.steps?.length
    ? workflow.value.steps
    : ['research', 'writing', 'verification'].map(stepId => ({ step_id: stepId, role_id: stepId }))
  return definitions.map(definition => {
    const record = byId[definition.step_id] || null
    return {
      ...definition,
      title: STEP_ROLE_LABELS[definition.role_id] || definition.step_id,
      visual: stepStateVisual(record),
    }
  })
})
const realFlowNote = computed(() => {
  if (!run.value) {
    return displayState.value.label
  }
  const revision = run.value.revision_count != null ? ` · revision ${run.value.revision_count}` : ''
  const evidence = run.value.evidence_refs?.length ? ` · 证据引用 ${run.value.evidence_refs.length}` : ''
  return `${displayState.value.label}${revision}${evidence}`
})
const overviewBadge = computed(() => {
  if (mode.value === 'demo') {
    return '交互预览'
  }
  if (mode.value === 'diet') {
    if (dietError.value) {
      return '接口异常'
    }
    return dietRun.value ? '真实饮食任务' : '未发起饮食任务'
  }
  if (mode.value === 'advice') {
    if (adviceError.value) {
      return '接口异常'
    }
    return adviceRun.value ? '饮食建议候选' : '未发起建议'
  }
  if (catalogError.value) {
    return '接口异常'
  }
  if (workflowEnabled.value) {
    return '真实只读'
  }
  if (workflow.value) {
    return '工作流未启用'
  }
  return '未读取目录'
})
/** 选中角色对应的真实步骤 id；只认 run 里已有的记录，未执行的步骤不假装有上下文。 */
const selectedStepId = computed<string | null>(() => {
  if (mode.value !== 'real' || !run.value) {
    return null
  }
  const role = Object.keys(STEP_ROLE_TO_AGENT).find(key => STEP_ROLE_TO_AGENT[key] === selectedAgent.value.id)
  if (!role) {
    return null
  }
  const matched = (run.value.steps || []).filter(step => step.step_id === role || step.role_id === role)
  if (!matched.length) {
    return null
  }
  return matched.reduce((latest, step) => (
    Number(step.revision || 0) >= Number(latest.revision || 0) ? step : latest
  )).step_id
})

// 切换角色 / 切换 run / 切换来源都重读；旧请求由序号作废，不会覆盖新选择。
watch([mode, () => run.value?.run_id || '', selectedStepId], ([nextMode, runId, stepId]) => {
  if (nextMode !== 'real' || !runId || !stepId) {
    resetStepContext()
    return
  }
  void loadStepContext(runId, stepId)
})

const realInspectorContext = computed<RealInspectorContext | null>(() => {
  if (mode.value !== 'real') {
    return null
  }
  return {
    workflowId: workflow.value?.workflow_id || REAL_WORKFLOW_ID,
    workflowEnabled: workflowEnabled.value,
    catalogSource: catalog.value?.source,
    catalogError: catalogError.value,
    run: run.value,
    step: stepForAgent(run.value, selectedAgent.value.id),
    state: realStateForAgent(run.value, selectedAgent.value.id),
    runError: effectiveRunError.value,
    hasRunId: Boolean(activeRunId.value),
    limits: formatLimits(workflow.value),
    stepId: selectedStepId.value,
    stepContext: stepContext.value,
    stepContextError: stepContextError.value,
    loadingStepContext: loadingStepContext.value,
  }
})

// ---------------- P07 逐论断审核（只读视图 + 管理端采用/驳回） ----------------
const reviewPacket = shallowRef<ReviewPacketView | null>(null)
const reviewError = shallowRef<WorkflowRequestError | null>(null)
const reviewLoading = shallowRef(false)
const claimBusyId = shallowRef('')
const claimReasons = shallowRef<Record<string, string>>({})
const claimNotice = shallowRef('')

const reviewClaims = computed(() => reviewPacket.value?.claims || [])

/** 证据身份不可用时只列原因码，不替服务端补默认值。 */
const reviewIdentityIssues = computed<string[]>(() => {
  const identity = reviewPacket.value?.identity
  if (!identity) {
    return []
  }
  const codes: string[] = []
  if (identity.error_code) {
    codes.push(String(identity.error_code))
  }
  if (identity.binding_error) {
    codes.push('CLAIM_BINDING_FAILED')
  }
  const pack = identity.pack as { available?: boolean; error_code?: string } | undefined
  if (pack && pack.available === false && pack.error_code) {
    codes.push(String(pack.error_code))
  }
  return codes
})

const REASON_LABELS: Record<string, string> = {
  CONTENT_CHANGED: '正文已变更',
  EVIDENCE_VERSION_CHANGED: '证据版本变更',
  EVIDENCE_DIGEST_CHANGED: '证据摘要变更',
  SOURCE_REVOKED_OR_DOWNGRADED: '来源被撤回或降级',
  EVIDENCE_VISIBILITY_UNAVAILABLE: '证据可见集不可用',
  EVIDENCE_PACK_UNAVAILABLE: '证据包不可用',
  CLAIM_SET_CHANGED: '论断集变更',
  CLAIM_FINGERPRINT_CHANGED: '论断内容变更',
  APPROVAL_NOT_VERSION_BOUND: '旧批准未绑定版本',
  CONTENT_IDENTITY_UNAVAILABLE: '正文身份不可用',
  PROGRAM_GATE_BLOCKED: '程序门禁未通过',
  COORDINATOR_REJECTED: '协调方已驳回',
  NO_VALID_COORDINATOR_ADOPTION: '无有效协调方采用',
  CLAIMS_NOT_ALL_ADOPTED: '仍有论断未采用',
  PROFESSIONAL_REVIEW_PENDING: '待专业审核',
  SUPERSEDED: '已被新记录替代',
  INVALIDATED: '已失效',
}

const SUPPORT_LABELS: Record<string, string> = {
  supported_surface: '词面支持',
  insufficient: '证据不足',
  undetermined: '无法判定',
  contradicted: '与来源矛盾',
  not_evaluated: '未评估',
}

const PUBLICATION_LABELS: Record<string, string> = {
  approval_invalidated: '批准已失效',
  coordinator_rejected: '协调方已驳回',
  pending_coordinator_adoption: '待协调方采用',
  pending_claim_review: '待逐论断采用',
  pending_professional_review: '待专业审核',
  program_blocked: '程序门禁阻断',
  ready: '双门禁通过（本轮不发布）',
}

function reasonText(code: string): string {
  return REASON_LABELS[code] || code
}

function supportLabel(status?: string | null): string {
  return status ? (SUPPORT_LABELS[status] || status) : '未评估'
}

function decisionLabel(decision?: ClaimReviewItemView['decision']): string {
  const status = decision?.status || 'pending'
  if (status === 'pending') {
    return '待决定'
  }
  if (status === 'stale') {
    return '决定已失效'
  }
  return decision?.decision === 'adopt' ? '已采用' : '已驳回'
}

function approvalLabel(status?: string): string {
  return {
    none: '无记录',
    active: '有效',
    invalidated: '已自动失效',
    superseded: '已被新复核替代',
  }[status || 'none'] || String(status)
}

function publicationLabel(status?: string): string {
  return status ? (PUBLICATION_LABELS[status] || status) : '未评估'
}

function shortSha(value?: string | null): string {
  if (!value) {
    return '—'
  }
  return value.length > 12 ? `${value.slice(0, 12)}…` : value
}

function formatTime(value?: number | null): string {
  if (!value) {
    return '时间未记录'
  }
  const date = new Date(value > 1e12 ? value : value * 1000)
  return Number.isNaN(date.getTime()) ? '时间未记录' : date.toLocaleString('zh-CN', { hour12: false })
}

function resetReview(): void {
  reviewPacket.value = null
  reviewError.value = null
  reviewLoading.value = false
  claimBusyId.value = ''
  claimReasons.value = {}
  claimNotice.value = ''
}

async function loadReviewPacket(runId: string): Promise<void> {
  if (!runId) {
    resetReview()
    return
  }
  reviewLoading.value = true
  reviewError.value = null
  try {
    reviewPacket.value = await fetchReviewPacket(runId)
  } catch (error) {
    reviewPacket.value = null
    reviewError.value = toWorkflowError(error)
  } finally {
    reviewLoading.value = false
  }
}

function reviewReason(claimId: string): string {
  return claimReasons.value[claimId] || ''
}

function setReviewReason(claimId: string, value: string): void {
  claimReasons.value = { ...claimReasons.value, [claimId]: value }
}

/** 理由必填：没有理由的采用/驳回不留记录，避免“谁为什么同意”查不到。 */
async function submitClaimDecision(claim: ClaimReviewItemView, decision: 'adopt' | 'reject'): Promise<void> {
  const reason = reviewReason(claim.claim_id).trim()
  if (mode.value !== 'real' || !activeRunId.value || claimBusyId.value || !reason) {
    return
  }
  claimBusyId.value = claim.claim_id
  reviewError.value = null
  claimNotice.value = ''
  try {
    reviewPacket.value = await reviewClaim(activeRunId.value, claim.claim_id, decision, reason)
    claimNotice.value = `已记录${decision === 'adopt' ? '采用' : '驳回'}：${claim.claim_id}`
    claimReasons.value = { ...claimReasons.value, [claim.claim_id]: '' }
  } catch (error) {
    reviewError.value = toWorkflowError(error)
  } finally {
    claimBusyId.value = ''
  }
}
</script>

<template>
  <div class="agent-office-page">
    <header class="office-header"><RouterLink to="/dashboard/home" class="office-brand"><span class="brand-icon"><Waves :size="23" /></span><strong>知衡<span>WORKSPACE</span></strong></RouterLink><nav><span class="nav-active">Agent 办公室</span><RouterLink to="/dashboard/ai-consult">AI 咨询 <ArrowUpRight :size="11" /></RouterLink><RouterLink to="/dashboard/articles">科普文章 <ArrowUpRight :size="11" /></RouterLink></nav><div class="header-right"><span><i /> {{ mode === 'demo' ? '本地交互演示' : mode === 'advice' ? '真实饮食建议' : mode === 'diet' ? '真实饮食任务' : '只读真实任务' }}</span><RouterLink to="/dashboard/home"><ArrowLeft :size="13" /> 返回工作台</RouterLink></div></header>
    <main class="office-main">
      <div class="breadcrumb">NutriPro <ChevronRight :size="11" /> AI 原生服务 <ChevronRight :size="11" /> <span>知衡办公室</span></div>
      <section class="page-intro"><div><div class="eyebrow"><Sparkles :size="12" /> A LITTLE OFFICE, A THOUGHTFUL TEAM</div><h1>每一份工作，<span>都有她在认真做。</span></h1><p>四个房间围绕知衡协作。点击房间进入，查看桌宠的任务、上下文与交接。</p></div><div class="intro-note"><span class="note-dots">✧ · ✧</span><span>一起工作，也各有边界。</span><small>HUMAN-GOVERNED · EVIDENCE-FIRST</small></div></section>
      <div class="overview"><div><span class="stat-icon"><Bot :size="17" /></span><section><span>逻辑角色</span><b>{{ OFFICE_AGENTS.length }}<small>位</small></b></section><i>按职责分工</i></div><div><span class="stat-icon"><Layers3 :size="17" /></span><section><span>专业团队</span><b>4<small>组</small></b></section><i>知衡统一协调</i></div><div><span class="stat-icon"><Monitor :size="17" /></span><section><span>真实模型调用</span><b>{{ mode === 'demo' ? '0' : '—' }}<small v-if="mode === 'demo'">次</small></b></section><i>{{ mode === 'demo' ? '本页不会发起生成' : '服务端未返回调用数' }}</i></div><div class="state-overview"><span class="state-badge" :class="{ real: mode === 'real', advice: mode === 'advice' }"><i /> {{ overviewBadge }}</span><p v-if="mode === 'demo'">生产角色与任务尚未连接<br /><b>动作与任务状态均为演示</b></p><p v-else-if="mode === 'advice' && adviceError">饮食建议读取失败<br /><b>{{ adviceError.code }} · 未用演示填充</b></p><p v-else-if="mode === 'advice' && adviceRun">数据来自服务端建议任务<br /><b>{{ adviceState.short }} · 候选不写入记录</b></p><p v-else-if="mode === 'advice'">当前账号还没有建议任务<br /><b>可在这里直接提出建议需求</b></p><p v-else-if="mode === 'diet' && dietError">饮食任务读取失败<br /><b>{{ dietError.code }} · 未用演示填充</b></p><p v-else-if="mode === 'diet' && dietRun">数据来自服务端饮食任务<br /><b>{{ dietState.short }}</b></p><p v-else-if="mode === 'diet'">当前账号还没有饮食任务<br /><b>去 AI 咨询提出饮食需求</b></p><p v-else-if="catalogError">真实接口读取失败<br /><b>{{ catalogError.code }} · 未用演示填充</b></p><p v-else-if="workflowEnabled">数据来自服务端只读投影<br /><b>{{ run ? displayState.short : '尚未读取 run_id' }}</b></p><p v-else-if="workflow">工作流当前关闭<br /><b>WORKFLOW_DISABLED · 不执行真实任务</b></p><p v-else>尚未读取到工作流目录<br /><b>不展示演示任务</b></p></div></div>
      <div class="workspace-grid" :class="{ 'diet-mode': mode === 'diet' || mode === 'advice' }"><div class="office-left">
        <div class="scene-heading"><div><span class="heading-marker" /><h2>团队工作舱</h2><span class="subtle">{{ mode === 'demo' ? '演示态 · 四个功能房间 · 知衡独立协调区' : mode === 'advice' ? '真实态 · 建议候选来自服务端，不写入记录' : mode === 'diet' ? '真实态 · 饮食任务状态来自服务端' : '真实态 · 只读服务端任务状态' }}</span></div><div class="scene-controls"><div v-if="!demoOnly" class="source-switch" role="group" aria-label="选择数据来源"><button :aria-pressed="mode === 'real'" @click="setMode('real')">真实任务</button><button :aria-pressed="mode === 'advice'" @click="setMode('advice')">饮食建议</button><button :aria-pressed="mode === 'diet'" @click="setMode('diet')">饮食任务</button><button :aria-pressed="mode === 'demo'" @click="setMode('demo')">交互演示</button></div><label class="motion-toggle"><input v-model="motionEnabled" type="checkbox" /><span class="switch-track"><i /></span>桌宠动态</label></div></div>
        <OfficeScene :selected-id="selectedId" :active-id="effectiveActiveId" :animated="motionEnabled" :positions="positions" :source-mode="mode" :status-labels="statusLabels" :status-tones="statusTones" @select="selectAgent" @room-change="roomOpen = Boolean($event)" />
        <section v-if="mode === 'demo'" class="flow-panel"><div class="flow-heading"><div><span class="demo-label">演示流程</span><strong>早餐科普文章候选</strong><span>研究 → 写作 → 核查 → 待审</span></div><div class="play-controls"><button class="reset-control" @click="reset" aria-label="重置演示"><RotateCcw :size="13" /></button><button class="play-control" @click="togglePlay"><CirclePause v-if="playing" :size="14" /><CirclePlay v-else :size="14" />{{ playing ? '暂停演示' : stage === 4 ? '重新演示' : '播放演示' }}</button><button class="next-control" :disabled="stage === 4" @click="advance">下一步 <MoveRight :size="13" /></button></div></div><div class="flow-track"><button v-for="(step, index) in DEMO_STAGES" :key="step.title" :class="{ complete: index < stage, current: index === stage }" @click="selectAgent(step.role)"><span><Check v-if="index < stage" :size="11" /><template v-else>{{ String(index + 1).padStart(2, '0') }}</template></span>{{ step.title }}</button></div><p class="flow-note"><i />{{ currentStage.note }}<span>仅改变本地演示，不提交真实任务</span></p></section>
        <section v-else-if="mode === 'real'" class="flow-panel"><div class="flow-heading"><div><span class="real-label">真实 run</span><strong>{{ workflow?.workflow_id || REAL_WORKFLOW_ID }}</strong><span>服务端只读投影</span></div><div class="play-controls"><button class="play-control" :disabled="loadingCatalog || loadingRun" @click="refreshReal"><RotateCcw :size="13" />{{ loadingCatalog || loadingRun ? '读取中' : '刷新状态' }}</button></div></div>
          <div v-if="catalogError" class="real-notice error" role="alert"><b>读取工作流目录失败</b><p>{{ catalogError.code }} · {{ catalogError.message }}</p><small>页面保持真实失败态，不用演示数据替代。</small></div>
          <div v-else-if="loadingCatalog && !catalog" class="real-notice">正在读取服务端工作流目录…</div>
          <template v-else>
            <div v-if="workflow && !workflowEnabled" class="real-notice disabled"><b>工作流未启用</b><p><code>WORKFLOW_DISABLED</code> · 服务端目录返回 enabled=false<template v-if="catalog?.source">（来源：{{ catalog.source }}）</template></p><small>不会执行真实任务，也不会用演示数据填充。这里不提供开启开关。</small></div>
            <div v-else-if="!workflow" class="real-notice error"><b>目录中没有 {{ REAL_WORKFLOW_ID }}</b><p>WORKFLOW_UNKNOWN · 服务端未注册该工作流。</p></div>
            <template v-else>
              <form class="run-lookup" @submit.prevent="readRunId"><label for="agent-office-run-id">按 run_id 读取</label><input id="agent-office-run-id" v-model="runIdInput" autocomplete="off" placeholder="run_id（刷新后自动恢复）" /><button type="submit" :disabled="loadingRun">{{ loadingRun ? '读取中' : '读取' }}</button></form>
              <div v-if="effectiveRunError" class="real-notice error" role="alert"><b>读取真实 run 失败</b><p>{{ effectiveRunError.code }} · {{ effectiveRunError.message }}</p></div>
              <div v-else-if="!activeRunId" class="real-notice"><b>还没有读取真实 run</b><p>未提供 run_id。空白就是空白，不会用演示任务填满。</p></div>
              <template v-else-if="run">
                <div class="real-state" :class="'tone-' + displayState.tone"><span>{{ displayState.label }}</span><b class="state-short">{{ displayState.short }}</b><small>{{ run.status }} · {{ run.run_id }}</small></div>
                <div class="flow-track real-track" :style="{ gridTemplateColumns: `repeat(${realSteps.length},minmax(0,1fr))` }"><button v-for="(step, index) in realSteps" :key="step.step_id" :class="'tone-' + step.visual.tone" @click="selectAgent(STEP_ROLE_TO_AGENT[step.role_id] || 'chief')"><span><Check v-if="step.visual.tone === 'done'" :size="11" /><template v-else>{{ String(index + 1).padStart(2, '0') }}</template></span>{{ step.title }}<em>{{ step.visual.short }}</em></button></div>
                <p class="flow-note"><i />{{ realFlowNote }}<span>只读投影 · 不提交、不确认、不恢复</span></p>
              </template>
            </template>
          </template>
        </section>
        <section v-else-if="mode === 'diet'" class="flow-panel"><div class="flow-heading"><div><span class="real-label">真实饮食任务</span><strong>{{ dietRun?.workflow_id || DIET_WORKFLOW_ID }}</strong><span>服务端任务状态 · 食记不直接写库</span></div><div class="play-controls"><button class="play-control" :disabled="dietLoading" @click="refreshDiet"><RotateCcw :size="13" />{{ dietLoading ? '读取中' : '刷新状态' }}</button><button v-if="dietCanCancel" class="play-control" :disabled="Boolean(dietBusy)" @click="runDietAction('cancel')">{{ dietBusy === 'cancel' ? '取消中' : '取消任务' }}</button><button v-if="dietCanRetry" class="play-control" :disabled="Boolean(dietBusy)" @click="runDietAction('retry')">{{ dietBusy === 'retry' ? '读取中' : '重试读取营养' }}</button><button v-if="dietCanRecover" class="play-control" :disabled="Boolean(dietBusy)" @click="runDietAction('recover')">{{ dietBusy === 'recover' ? '恢复中' : '恢复执行' }}</button></div></div>
          <div v-if="dietError" class="real-notice error" role="alert"><b>饮食任务读取失败</b><p>{{ dietError.code }} · {{ dietError.message }}</p><small>页面保持真实失败态，不用演示数据替代。</small><button v-if="dietTargetRunId" class="play-control" @click="showLatestDiet">查看最新任务</button></div>
          <div v-else-if="dietLoading && !dietRun" class="real-notice">{{ dietTargetRunId ? '正在读取指定 run_id 的饮食任务…' : '正在读取当前账号最近的饮食任务…' }}</div>
          <div v-else-if="!dietRun" class="real-notice"><b>当前账号还没有饮食任务</b><p>在 AI 咨询里说"帮我记一下早餐吃了两个鸡蛋"，食记解析后这里会出现任务。</p><RouterLink to="/dashboard/ai-consult">去 AI 咨询</RouterLink></div>
          <template v-else>
            <div class="real-state" :class="'tone-' + dietState.tone"><span>{{ dietState.label }}</span><b class="state-short">{{ dietState.short }}</b><small>{{ dietRun.status }} · {{ dietRun.run_id }}</small></div>
            <div v-if="dietTargetRunId" class="real-notice"><b>已按 run_id 定位历史任务</b><p>{{ dietTargetRunId }} · 刷新或返回本页仍读取该任务，不自动切到最新。</p><button class="play-control" @click="showLatestDiet">查看最新任务</button></div>
            <div v-if="dietNotice" class="real-notice"><b>{{ dietNotice }}</b></div>
            <div class="flow-track real-track" :style="{ gridTemplateColumns: `repeat(${dietStepsView.length},minmax(0,1fr))` }"><button v-for="(step, index) in dietStepsView" :key="step.step_id" :class="'tone-' + step.visual.tone" @click="selectAgent(step.role_id)"><span><Check v-if="step.visual.tone === 'done'" :size="11" /><template v-else>{{ String(index + 1).padStart(2, '0') }}</template></span>{{ step.title }}<em>{{ step.visual.short }}</em></button></div>
            <p class="flow-note"><i />{{ dietRun.message || dietState.label }}<span>未参与本次任务的角色不会被点亮</span></p>
          </template>
        </section>
        <section v-else class="flow-panel advice-panel">
          <div class="flow-heading"><div><span class="real-label advice-label">真实饮食建议</span><strong>{{ adviceRun?.workflow_id || ADVICE_WORKFLOW_ID }}</strong><span>候选 ≠ 采纳 ≠ 写入记录 ≠ 判定有效</span></div><div class="play-controls"><button class="play-control" :disabled="adviceLoading" @click="refreshAdvice"><RotateCcw :size="13" />{{ adviceLoading ? '读取中' : '刷新状态' }}</button><button v-if="adviceCanCancel" class="play-control" :disabled="Boolean(adviceBusy)" @click="runAdviceAction('cancel')">{{ adviceBusy === 'cancel' ? '取消中' : '取消任务' }}</button><button v-if="adviceCanRecover" class="play-control" :disabled="Boolean(adviceBusy)" @click="runAdviceAction('recover')">{{ adviceBusy === 'recover' ? '恢复中' : '恢复执行' }}</button></div></div>
          <form class="advice-form" @submit.prevent="submitAdvice">
            <label for="advice-message">想要哪方面的建议</label>
            <textarea id="advice-message" v-model="adviceMessage" rows="3" placeholder="例如：午餐想吃清淡一点，帮我看几个候选" />
            <div class="advice-form-row"><input v-model="adviceGoal" placeholder="目标（选填，如减脂 / 控糖）" /><button type="submit" :disabled="adviceSubmitting">{{ adviceSubmitting ? '生成中' : '生成候选建议' }}</button></div>
            <small>只生成候选，不会写成“已吃”，也不会替换你已选的食物；采纳仍走“饮食任务”的记录链。</small>
          </form>
          <div v-if="adviceError" class="real-notice error" role="alert"><b>饮食建议读取失败</b><p>{{ adviceError.code }} · {{ adviceError.message }}</p><small>页面保持真实失败态，不用演示数据替代。</small><button v-if="adviceTargetRunId" class="play-control" @click="showLatestAdvice">查看最新建议</button></div>
          <div v-else-if="adviceLoading && !adviceRun" class="real-notice">{{ adviceTargetRunId ? '正在读取指定 run_id 的建议任务…' : '正在读取当前账号最近的建议任务…' }}</div>
          <div v-else-if="!adviceRun" class="real-notice"><b>还没有建议任务</b><p>在上面写清需求即可生成候选。候选只是候选：未采纳前不会产生任何饮食记录，也不会覆盖你已经选好的食物。</p></div>
          <template v-else>
            <div class="real-state" :class="'tone-' + adviceState.tone"><span>{{ adviceState.label }}</span><b class="state-short">{{ adviceState.short }}</b><small>{{ adviceRun.status }} · {{ adviceRun.run_id }}</small></div>
            <div v-if="adviceTargetRunId" class="real-notice"><b>已按 run_id 定位历史建议</b><p>{{ adviceTargetRunId }} · 刷新或返回本页仍读取该任务，不自动切到最新。</p><button class="play-control" @click="showLatestAdvice">查看最新建议</button></div>
            <div v-if="adviceNotice" class="real-notice"><b>{{ adviceNotice }}</b></div>
            <div class="flow-track real-track" :style="{ gridTemplateColumns: `repeat(${adviceStepsView.length},minmax(0,1fr))` }"><button v-for="(step, index) in adviceStepsView" :key="step.step_id" :class="'tone-' + step.visual.tone" @click="selectAgent(step.role_id)"><span><Check v-if="step.visual.tone === 'done'" :size="11" /><template v-else>{{ String(index + 1).padStart(2, '0') }}</template></span>{{ step.title }}<em>{{ step.visual.short }}</em></button></div>
            <p class="flow-note"><i />{{ adviceRun.message || adviceState.label }}<span>未参与本次任务的角色不会被点亮</span></p>
          </template>
        </section>
        <section v-if="mode === 'diet' && dietRun" class="review-panel">
          <div class="review-heading"><div><span class="review-label">角色详情</span><strong>{{ selectedAgent.name }} · {{ selectedAgent.job }}</strong><span>{{ dietSelectedVisual.label }}</span></div><div class="play-controls"><button class="play-control" :disabled="dietContextLoading || !selectedDietStepId" @click="reloadDietContext"><RotateCcw :size="13" />{{ dietContextLoading ? '读取中' : '刷新上下文' }}</button></div></div>
          <template v-if="selectedAgent.id === 'chief'">
            <div class="review-meta"><span>任务 <b>{{ dietRun.run_id }}</b></span><span>状态 <b>{{ dietState.short }}</b></span><span v-if="dietRun.meal?.meal_id != null">餐次 <b>#{{ dietRun.meal.meal_id }}</b></span><span v-if="dietRun.meal?.snapshot_digest">快照 <b>{{ shortSha(dietRun.meal.snapshot_digest) }}</b></span><span v-if="dietRun.meal?.item_count != null">条目 <b>{{ dietRun.meal.item_count }}</b></span></div>
            <div v-if="dietRun.proposal?.summary" class="claim-card"><p class="claim-text">{{ dietRun.proposal.summary }}</p><div v-if="dietRun.proposal.items?.length" class="claim-locator"><span v-for="(item, i) in dietRun.proposal.items" :key="i">{{ item.food_name || '未命名食物' }}<template v-if="item.eat_weight != null"> {{ item.weight_source === 'estimated' && item.amount_text ? item.amount_text + '≈' : '' }}{{ item.eat_weight }}g<template v-if="item.weight_source === 'estimated'">（估算）</template></template> · {{ item.match_label || item.match || '待确认' }}</span></div></div>
            <div v-if="dietRun.pending?.length" class="real-notice"><b>待确认 / 待补充</b><p v-for="(item, i) in dietRun.pending" :key="i">{{ dietPendingText(item) }}</p></div>
            <div v-if="dietRun.blockers?.length" class="real-notice error"><b>阻断原因</b><p v-for="(item, i) in dietRun.blockers" :key="i">{{ dietPendingText(item) }}</p></div>
            <!-- 部分完成时点名没读到的营养项：不只给一个"部分完成"的结论 -->
            <div v-if="dietRun.nutrition && dietRun.missing?.length" class="real-notice"><b>未读到的营养项</b><p v-for="(item, i) in dietRun.missing" :key="i">{{ dietPendingText(item) }}</p></div>
            <div v-if="dietNutritionHeadline.length" class="review-meta"><span v-for="row in dietNutritionHeadline" :key="row.key">{{ row.key }} <b>{{ row.value }}</b></span></div>
            <div v-if="dietRun.nutrition?.daily_comparison_performed === false" class="real-notice"><b>分析范围</b><p>只解释这一餐已保存的记录；没有据此判断全天摄入是否不足，缺失营养素不补零。</p></div>
            <div v-if="dietRun.notes?.length" class="real-notice"><b>知衡说明</b><p v-for="(note, i) in dietRun.notes" :key="i">{{ note }}</p></div>
          </template>
          <template v-else-if="!selectedDietStepId">
            <div class="real-notice"><b>未参与本次任务</b><p>{{ selectedAgent.name }} 没有分配到本次饮食任务的步骤，页面不假装它在工作。</p></div>
          </template>
          <template v-else>
            <div v-if="dietContextError" class="real-notice error" role="alert"><b>上下文读取失败</b><p>{{ dietContextError.code }} · {{ dietContextError.message }}</p><small>未用本地缓存或演示上下文替代。</small></div>
            <div v-else-if="dietContextLoading && !dietContext" class="real-notice">正在读取该步骤的真实上下文…</div>
            <template v-else-if="dietContext">
              <div class="review-meta"><span>步骤 <b>{{ dietContext.step_id }}</b></span><span>状态 <b>{{ dietContext.status || '未返回' }}</b></span><span>attempt <b>{{ dietContext.attempt ?? 1 }}</b></span><span v-if="dietContext.task_id">task <b>{{ shortSha(dietContext.task_id) }}</b></span></div>
              <div v-if="dietContext.message" class="real-notice"><b>说明</b><p>{{ dietContext.message }}</p></div>
              <div class="claim-card"><p class="claim-text">实际输入摘要</p><div class="claim-locator"><span>{{ dietInputText }}</span></div></div>
              <div v-if="dietContext.upstream?.length" class="claim-card"><p class="claim-text">上游产物版本</p><div class="claim-locator"><span v-for="(up, i) in dietContext.upstream" :key="i">{{ up.step_id }} · {{ up.status || '未返回' }} · {{ up.artifact_digest ? shortSha(up.artifact_digest) : '无摘要' }}</span></div></div>
              <div v-if="dietContext.confirmed?.length" class="claim-card"><p class="claim-text">已确认信息</p><div class="claim-locator"><span v-for="(row, i) in dietContext.confirmed" :key="i">{{ row.food_name || row.food_id }}<template v-if="row.eat_weight_g != null"> {{ row.eat_weight_g }}g</template><template v-if="row.weight_source === 'estimated'">（估算）</template><template v-else-if="row.weight_source === 'user'">（你填）</template></span></div></div>
              <div v-if="dietContext.pending?.length" class="real-notice"><b>待确认信息</b><p v-for="(item, i) in dietContext.pending" :key="i">{{ dietPendingText(item) }}</p></div>
              <div v-if="dietContext.missing?.length" class="real-notice"><b>缺失项</b><p v-for="(item, i) in dietContext.missing" :key="i">{{ dietPendingText(item) }}</p></div>
              <div v-if="dietContext.blockers?.length" class="real-notice error"><b>阻断原因</b><p v-for="(item, i) in dietContext.blockers" :key="i">{{ dietPendingText(item) }}</p></div>
              <div v-if="dietContext.degraded" class="real-notice"><b>降级状态</b><p>服务端标记本步骤为降级执行。</p></div>
              <div class="claim-card"><p class="claim-text">输出结果</p><div class="claim-locator"><span>{{ dietOutputText }}</span></div></div>
            </template>
            <div v-else class="real-notice">该步骤暂无上下文。</div>
          </template>
        </section>
        <section v-if="mode === 'advice'" class="review-panel advice-review">
          <div class="review-heading"><div><span class="review-label">角色详情</span><strong>{{ selectedAgent.name }} · {{ selectedAgent.job }}</strong><span>{{ adviceSelectedVisual.label }}</span></div><div class="play-controls"><button class="play-control" :disabled="adviceContextLoading || !selectedAdviceStepId" @click="reloadAdviceContext"><RotateCcw :size="13" />{{ adviceContextLoading ? '读取中' : '刷新上下文' }}</button></div></div>
          <template v-if="!adviceRun">
            <div class="real-notice"><b>尚未读取建议任务</b><p>先生成候选，或按 run_id 读取历史建议任务。</p></div>
          </template>
          <template v-else-if="selectedAgent.id === 'chief'">
            <div class="review-meta"><span>任务 <b>{{ adviceRun.run_id }}</b></span><span>状态 <b>{{ adviceState.short }}</b></span><span>候选 <b>{{ adviceRun.candidate_count ?? (adviceRun.candidates?.length || 0) }}</b></span><span>安全结论 <b>{{ adviceRun.safety?.verdict || '未返回' }}</b></span></div>
            <div class="claim-card"><p class="claim-text">状态分层</p><div class="claim-locator"><span v-for="row in adviceLayers" :key="row.key">{{ row.label }}：{{ row.state === 'yes' ? '是' : '否' }}</span></div></div>
            <div class="real-notice"><b>候选不是记录</b><p>服务端 layers 中 user_adopted / record_written / validated 均为“否”。采纳要走“饮食任务”的记录链，由你确认后才可能写入。</p></div>
            <!-- 资料不足时直接点名缺什么，不用中性文案盖过去 -->
            <div v-if="adviceGaps.length" class="real-notice error"><b>资料不足，缺这些</b><p v-for="(gap, i) in adviceGaps" :key="i">{{ gap }}</p><small>未填写不等于没有；缺失数据不能解释成没有过敏或没有疾病。</small></div>
            <div v-if="adviceRun.safety?.personalized === false" class="real-notice"><b>不是个性化方案</b><p>档案不足：以下候选只作通用参考，不能声称贴合你的过敏、忌口或疾病情况。</p></div>
            <div v-if="adviceRun.limitations?.length" class="real-notice"><b>本次限制</b><p v-for="(item, i) in adviceRun.limitations" :key="i">{{ item }}</p></div>
            <div v-if="adviceHighRisk && adviceHighRisk.level && adviceHighRisk.level !== 'none'" class="real-notice error risk-card"><b>高风险边界</b><p v-for="(item, i) in adviceHighRisk.boundaries || []" :key="'b' + i">{{ item }}</p><p v-for="(item, i) in adviceHighRisk.seek_care || []" :key="'c' + i">{{ item }}</p><small>未生成治疗处方：prescription_generated={{ String(adviceHighRisk.prescription_generated) }}；药物剂量={{ adviceHighRisk.medication_dosage ?? '未给' }}。</small></div>
            <div v-if="adviceSignoff?.required" class="real-notice"><b>需专业方签字</b><p>状态：{{ adviceSignoff.status === 'not_signed' ? '未签字' : adviceSignoff.status || '未返回' }} · 程序不能代替签字（program_can_sign={{ String(adviceSignoff.program_can_sign) }}）。</p></div>
            <div v-if="adviceRun.notes?.length" class="real-notice"><b>知衡说明</b><p v-for="(note, i) in adviceRun.notes" :key="i">{{ note }}</p></div>
          </template>
          <template v-else-if="!selectedAdviceStepId">
            <div class="real-notice"><b>未参与本次任务</b><p>{{ selectedAgent.name }} 没有分配到本次建议任务的步骤，页面不假装它在工作。</p></div>
          </template>
          <template v-else>
            <div v-if="adviceContextError" class="real-notice error" role="alert"><b>上下文读取失败</b><p>{{ adviceContextError.code }} · {{ adviceContextError.message }}</p><small>未用本地缓存或演示上下文替代。</small></div>
            <div v-else-if="adviceContextLoading && !adviceContext" class="real-notice">正在读取该步骤的真实上下文…</div>
            <template v-else-if="adviceContext">
              <div class="review-meta"><span>步骤 <b>{{ adviceContext.step_id }}</b></span><span>状态 <b>{{ adviceContext.status || '未返回' }}</b></span><span>attempt <b>{{ adviceContext.attempt ?? 1 }}</b></span></div>
              <div v-if="adviceContext.message" class="real-notice"><b>说明</b><p>{{ adviceContext.message }}</p></div>
              <div v-if="adviceContext.missing?.length" class="real-notice"><b>缺失项</b><p v-for="(item, i) in adviceContext.missing" :key="i">{{ formatValue(item) }}</p></div>
              <div class="real-notice"><b>上下文范围</b><p>该端点只返回步骤状态与缺失项，不返回原始输入/输出；页面不补造内容。</p></div>
            </template>
            <div v-else class="real-notice">该步骤暂无上下文。</div>
          </template>
          <!-- 候选与安全始终可核对；有冲突也保留候选，不自动替换 -->
          <div v-if="adviceRun" class="advice-results">
            <div v-if="['succeeded', 'partial'].includes(String(adviceRun.status))" class="claim-card advice-adopt">
              <p class="claim-text">采纳这条建议时，补充一条长期偏好</p>
              <div class="advice-adopt-row">
                <input v-model="adviceNote" class="advice-note-input" placeholder="例如：我以后不吃香菜（只记你明确说的话）" />
                <button type="button" class="advice-adopt-btn" :disabled="adviceAdopting" @click="adoptAdvice">{{ adviceAdopting ? '提交中' : '采纳并提交补充' }}</button>
              </div>
              <small>只生成待确认候选，不写正式记忆、不写餐次；到 AI 咨询右侧「AI 记住的我」确认后才生效。</small>
            </div>
            <div v-if="!adviceCandidates.length" class="real-notice"><b>服务端未返回候选</b><p>没有候选时不生成替代内容，也不声称已给出方案。</p></div>
            <div v-for="group in adviceCandidates" :key="group.meal" class="candidate-group">
              <p class="claim-text">{{ group.meal }}</p>
              <div v-for="(candidate, candidateIndex) in group.items" :key="candidate.candidate_id || candidate.food || `candidate-${candidateIndex}`" class="claim-card" :class="{ blocked: candidate.blocked }">
                <p class="claim-text">{{ candidate.food || '未命名食物' }} · {{ candidate.portion || '份量未返回' }}<template v-if="candidate.weight_g != null"> · {{ candidate.weight_g }}g</template></p>
                <div class="claim-locator"><span v-for="row in candidateNutrients(candidate)" :key="row.key">{{ row.label }} {{ row.value }}</span></div>
                <small><template v-if="candidate.basis">依据：{{ candidate.basis }}</template><template v-if="candidate.blocked"> · 已被安全规则标记，保留候选但不建议采纳</template></small>
              </div>
            </div>
            <div v-if="adviceRun.safety" class="claim-card">
              <p class="claim-text">安全结论：{{ verdictLabel(adviceRun.safety.verdict) }}</p>
              <div class="claim-locator"><span>规则版本 {{ adviceRun.safety.rule_version || '未返回' }}</span><span>已检查 {{ adviceRun.safety.checked ? '是' : '否' }}</span><span>个性化 {{ adviceRun.safety.personalized ? '是' : '否' }}</span></div>
              <small v-if="adviceRun.safety.profile_evidence">档案来源：{{ adviceRun.safety.profile_evidence.source || '未返回' }} · read_ok={{ String(adviceRun.safety.profile_evidence.read_ok) }}</small>
            </div>
            <div v-if="adviceRun.safety?.conflicts?.length" class="real-notice error"><b>具体冲突项</b><p v-for="(conflict, i) in adviceRun.safety.conflicts" :key="conflict.conflict_id || i">{{ conflictText(conflict) }}</p><small>冲突候选已标记，未被删除，也未被自动替换。</small></div>
          </div>
        </section>
        <section v-if="mode === 'real' && run" class="review-panel">
          <div class="review-heading">
            <div><span class="review-label">候选审核</span><strong>逐论断支持核查</strong><span>确定性词面对齐 · 不是医学审核</span></div>
            <div class="play-controls"><button class="play-control" :disabled="reviewLoading" @click="loadReviewPacket(activeRunId)"><RotateCcw :size="13" />{{ reviewLoading ? '读取中' : '刷新审核' }}</button></div>
          </div>
          <div v-if="reviewError" class="real-notice error" role="alert"><b>审核视图读取失败</b><p>{{ reviewError.code }} · {{ reviewError.message }}</p><small>未用本地缓存或演示结论替代。</small></div>
          <div v-else-if="reviewLoading && !reviewPacket" class="real-notice">正在读取逐论断审核视图…</div>
          <template v-else-if="reviewPacket">
            <div class="review-meta">
              <span>正文 <b>{{ shortSha(reviewPacket.identity?.article_sha256) }}</b> · {{ reviewPacket.identity?.article_chars ?? 0 }} 字</span>
              <span>内容版本 <b>{{ reviewPacket.identity?.content_version || '—' }}</b></span>
              <span>证据版本 <b>{{ reviewPacket.identity?.evidence_version || '未提供' }}</b></span>
              <span>证据包 <b>{{ reviewPacket.identity?.evidence_pack_id || '无' }}</b></span>
              <span>来源 <b>{{ (reviewPacket.identity?.source_refs || []).length }} 条</b></span>
            </div>
            <div v-if="reviewIdentityIssues.length" class="real-notice error"><b>证据身份不可用</b><p>{{ reviewIdentityIssues.join(' · ') }}</p><small>批准有效性与发布门禁按不可用处理，不猜测补全。</small></div>
            <div class="approval-row" :class="'approval-' + (reviewPacket.approval?.status || 'none')">
              <b>协调方整篇复核：{{ approvalLabel(reviewPacket.approval?.status) }}</b>
              <span v-if="reviewPacket.approval?.review">由 actor {{ reviewPacket.approval.review.actor_id }} 于 {{ formatTime(reviewPacket.approval.review.created_at) }} 记录 · 正文 {{ shortSha(reviewPacket.approval.review.content_sha256) }} · 证据 {{ reviewPacket.approval.review.evidence_version || '无' }}</span>
              <span v-if="reviewPacket.approval?.reasons?.length" class="approval-warn">失效原因：{{ reviewPacket.approval.reasons.map(reasonText).join('、') }}</span>
              <span v-if="reviewPacket.approval?.review?.invalidated_reason" class="approval-warn">已持久化失效：{{ reviewPacket.approval.review.invalidated_reason }}</span>
            </div>
            <div class="gate-row">
              <span class="gate-chip" :class="reviewPacket.publication_gate?.program_gate ? 'on' : 'off'">程序门禁 {{ reviewPacket.publication_gate?.program_gate ? '通过' : '未通过' }}</span>
              <span class="gate-chip" :class="reviewPacket.publication_gate?.human_adoption_valid ? 'on' : 'off'">协调方采用 {{ reviewPacket.publication_gate?.human_adoption_valid ? '有效' : '无效' }}</span>
              <span class="gate-chip" :class="reviewPacket.publication_gate?.all_claims_adopted ? 'on' : 'off'">逐论断 {{ reviewPacket.counts?.adopted ?? 0 }}/{{ reviewPacket.counts?.total ?? 0 }}</span>
              <span class="gate-chip" :class="reviewPacket.publication_gate?.professional_review_complete ? 'on' : 'off'">专业审核 {{ reviewPacket.publication_gate?.professional_review_complete ? '已记录' : '待专业审核' }}</span>
              <span class="gate-status">{{ publicationLabel(reviewPacket.publication_status) }}</span>
            </div>
            <p v-if="reviewPacket.publication_gate?.reasons?.length" class="gate-reasons">未通过原因：{{ reviewPacket.publication_gate.reasons.map(reasonText).join('、') }}</p>
            <p class="gate-note">本轮不实际发布。没有真实具名专业审核人时停在“待专业审核”，协调方采用不替代专业签字。</p>

            <div v-if="!reviewClaims.length" class="real-notice"><b>没有可审核的论断</b><p>服务端未返回论断；不在这里生成或补写。</p></div>
            <div v-for="claim in reviewClaims" :key="claim.claim_id" class="claim-card" :class="{ stale: claim.decision?.status === 'stale' }">
              <div class="claim-top">
                <span class="claim-id">{{ claim.claim_id }}</span>
                <span class="chip" :class="'support-' + (claim.sentence_support?.status || 'not_evaluated')">{{ supportLabel(claim.sentence_support?.status) }}</span>
                <span v-for="code in claim.hard_finding_codes || []" :key="code" class="chip hard">{{ code }}</span>
                <span v-for="code in claim.finding_codes || []" :key="code" class="chip">{{ code }}</span>
                <span class="claim-decision" :class="'decision-' + (claim.decision?.status || 'pending')">{{ decisionLabel(claim.decision) }}</span>
              </div>
              <p class="claim-text">{{ claim.text || '（服务端未返回论断文本）' }}</p>
              <div class="claim-locator">
                <span v-if="claim.locator?.available">来源 {{ claim.locator.source_file || '—' }} · {{ claim.locator.locator || '无定位符' }}<template v-if="claim.locator.page"> · 第 {{ claim.locator.page }} 页</template><template v-if="claim.locator.tier_label"> · {{ claim.locator.tier_label }}</template></span>
                <span v-else class="muted">{{ claim.locator?.note || '无可定位来源，不编造页码' }}</span>
                <span class="claim-pos">正文位置 {{ claim.article_start ?? '—' }}–{{ claim.article_end ?? '—' }}</span>
              </div>
              <div v-if="claim.sentence_support?.issues?.length" class="claim-issues">比对问题：{{ claim.sentence_support.issues.join('、') }}</div>
              <div v-if="claim.decision?.reasons?.length" class="claim-reasons">决定失效原因：{{ claim.decision.reasons.map(reasonText).join('、') }}</div>
              <div v-if="claim.decision && claim.decision.status !== 'pending'" class="claim-history">
                <span>{{ claim.decision.decision === 'adopt' ? '已采用' : '已驳回' }}</span>
                <span>actor {{ claim.decision.actor_id }}</span>
                <span>{{ formatTime(claim.decision.created_at) }}</span>
                <span v-if="claim.decision.content_sha256">依据正文 {{ shortSha(claim.decision.content_sha256) }} · 证据 {{ claim.decision.evidence_version || '无' }}</span>
                <span v-if="claim.decision.reason">理由：{{ claim.decision.reason }}</span>
              </div>
              <div class="claim-actions">
                <input :value="reviewReason(claim.claim_id)" :disabled="Boolean(claimBusyId)" maxlength="2000" placeholder="采用/驳回理由（必填，写清依据）" @input="setReviewReason(claim.claim_id, ($event.target as HTMLInputElement).value)" />
                <button type="button" :disabled="Boolean(claimBusyId) || !reviewReason(claim.claim_id).trim()" @click="submitClaimDecision(claim, 'adopt')">{{ claimBusyId === claim.claim_id ? '提交中' : '采用' }}</button>
                <button type="button" class="reject" :disabled="Boolean(claimBusyId) || !reviewReason(claim.claim_id).trim()" @click="submitClaimDecision(claim, 'reject')">驳回</button>
              </div>
            </div>
            <p v-if="claimNotice" class="claim-notice">{{ claimNotice }}</p>
            <p class="review-boundary">{{ reviewPacket.capability_boundary }}</p>
          </template>
        </section>
        <section class="roster-panel"><div class="roster-heading"><h2>团队名册 <span>{{ roster.length }}</span></h2><div class="roster-search"><Search :size="12" /><input v-model="search" aria-label="搜索 Agent" placeholder="搜索名字或职责" /></div></div><div class="filter-tabs"><button v-for="filter in filters" :key="filter.id" :aria-pressed="teamFilter === filter.id" @click="teamFilter = filter.id">{{ filter.name }}</button></div><div class="roster-grid"><button v-for="agent in roster" :key="agent.id" :class="{ chosen: selectedId === agent.id }" @click="selectAgent(agent.id)"><i :style="{ background: TEAM_COLORS[agent.team] }" /><strong>{{ agent.name }}</strong><span>{{ agent.job }}</span><ChevronRight :size="11" /></button></div><p v-if="!roster.length" class="no-members">没有找到匹配的成员</p></section>
      </div><AgentInspector v-if="mode !== 'diet' && mode !== 'advice'" :agent="selectedAgent" :stage="stage" :active-id="effectiveActiveId" :real="realInspectorContext" :show-avatar="roomOpen || selectedId === 'chief'" /></div>
      <footer class="page-footer"><span><Leaf :size="12" /> 让协作可见，让判断有据。</span><span>鲸娘素材：MeteorNOX · 本地设计预览 · 桌面端</span></footer>
    </main>
  </div>
</template>

<style scoped>
.agent-office-page{--ink:#354e48;--muted:#8b9a8e;background:#fafbf7;color:var(--ink);min-height:100vh;font-family:Inter,'PingFang SC','Microsoft YaHei',sans-serif;min-width:1024px}.office-header{height:75px;border-bottom:1px solid #e5ebe1;background:#fffefa;display:flex;align-items:center;padding:0 3.5%;gap:55px}.office-brand{display:flex;gap:11px;align-items:center;color:#366a66;text-decoration:none}.brand-icon{background:#e6f0e9;border:1px solid #dce7de;padding:7px;border-radius:10px}.office-brand strong{font-size:19px;letter-spacing:2px}.office-brand strong>span{display:block;font-size:7px;letter-spacing:2.6px;color:#9baaa0;margin-top:2px}.office-header nav{height:100%;display:flex;gap:30px;align-items:center}.office-header nav>span,.office-header nav>a{font-size:11px;color:#99a699;text-decoration:none;display:flex;align-items:center;gap:5px;height:100%;position:relative}.office-header nav .nav-active{color:#4a7e71;font-weight:600}.nav-active:after{content:'';position:absolute;height:2px;background:#7aa18d;left:0;right:0;bottom:0}.header-right{margin-left:auto;display:flex;align-items:center;gap:25px;font-size:10px}.header-right>span{color:#9ca68f;display:flex;gap:6px;align-items:center}.header-right i{width:5px;height:5px;border-radius:50%;background:#b4bc8c}.header-right a{display:flex;gap:6px;align-items:center;text-decoration:none;color:#91a08e}.office-main{max-width:1740px;margin:auto;padding:22px 3.5% 0}.breadcrumb{display:flex;align-items:center;gap:8px;font-size:9px;color:#b0b9a9}.breadcrumb>span{color:#7f9280}.page-intro{display:flex;justify-content:space-between;margin:30px 0 28px;align-items:center}.eyebrow{font-size:8px;letter-spacing:2px;color:#86a391;display:flex;gap:6px;align-items:center}h1{font-size:29px;font-weight:600;margin:12px 0 11px;letter-spacing:1px;line-height:1.6}h1>span{font-weight:400;color:#76927e}.page-intro p{font-size:11px;color:#9aaa98;margin:0;line-height:1.8}.intro-note{display:flex;flex-direction:column;gap:7px;text-align:center;padding:0 10px;color:#a4b096;font-size:10px;transform:rotate(-3deg)}.intro-note .note-dots{font-size:21px;color:#b6c2a5;letter-spacing:12px}.intro-note small{font-size:6px;letter-spacing:1.8px;color:#bdc6b1}.overview{display:grid;grid-template-columns:1fr 1fr 1fr 1.2fr;background:#fffefa;border:1px solid #e4e9df;border-radius:13px;margin-bottom:29px;overflow:hidden}.overview>div{display:flex;align-items:center;gap:14px;padding:20px 22px;position:relative}.overview>div:not(:last-child):after{content:'';position:absolute;right:0;top:24%;height:52%;border-right:1px solid #e9ede4}.stat-icon{background:#f0f5eb;border:1px solid #e7ede1;width:36px;height:36px;display:flex;align-items:center;justify-content:center;color:#96ab8b;border-radius:10px}.overview section{display:flex;flex-direction:column;gap:6px}.overview section>span{font-size:9px;color:#a5af9c}.overview section>b{font-family:Georgia,serif;color:#577557;font-weight:400;font-size:24px;line-height:1}.overview small{font-family:inherit;font-size:9px;color:#a2af98;margin-left:5px}.overview>div>i{font-style:normal;font-size:8px;color:#a7b39b;margin-left:auto;align-self:end}.overview .state-overview{background:#f6f8ed;gap:14px}.state-badge{white-space:nowrap;display:flex;align-items:center;gap:6px;padding:7px 10px;background:#edf0de;color:#8c9c67;border:1px solid #e2e7ce;border-radius:6px;font-size:10px}.state-badge i{width:5px;height:5px;background:#a5b474;border-radius:50%}.state-overview p{color:#a1ad92;font-size:9px;line-height:1.8;margin:0}.state-overview b{font-weight:400}.workspace-grid{display:grid;grid-template-columns:minmax(0,1fr) 310px;gap:23px;align-items:start}.office-left{min-width:0}.workspace-grid :deep(.inspector){position:sticky;top:96px;max-height:calc(100vh - 120px);overflow-y:auto;scrollbar-width:thin}.scene-heading{display:flex;justify-content:space-between;align-items:center;margin-bottom:13px}.scene-heading>div{display:flex;align-items:center;gap:10px}.heading-marker{width:3px;height:13px;background:#83a896;border-radius:2px}h2{font-size:13px;font-weight:600;letter-spacing:.7px;margin:0}.subtle{font-size:9px;color:#a2b09a}.motion-toggle{display:flex;gap:7px;align-items:center;color:#8f9f88;font-size:9px;cursor:pointer}.motion-toggle input{position:absolute;opacity:0}.switch-track{width:25px;height:14px;background:#d8e0cf;border-radius:9px;position:relative}.switch-track i{position:absolute;top:2px;left:2px;width:10px;height:10px;border-radius:50%;background:white;transition:transform .2s}.motion-toggle input:checked+.switch-track{background:#89a797}.motion-toggle input:checked+.switch-track i{transform:translateX(11px)}.motion-toggle input:focus-visible+.switch-track{outline:2px solid #3f827b;outline-offset:3px}.flow-panel{background:#fffefa;border:1px solid #e4e9de;border-radius:13px;margin-top:19px;padding:17px 18px}.flow-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}.flow-heading>div:first-child{display:flex;gap:9px;align-items:center;flex-wrap:wrap}.demo-label{font-size:8px;color:#b49c6e;padding:4px 6px;background:#fbf5e7;border-radius:4px}.flow-heading strong{font-size:11px;font-weight:500}.flow-heading>div>span:last-child{font-size:8px;color:#a4ae9a}.play-controls{display:flex;align-items:center;gap:7px;flex-shrink:0}.play-controls button{display:flex;align-items:center;gap:5px;border:1px solid #e2e9d9;border-radius:5px;padding:6px 8px;cursor:pointer;font-size:9px;background:#fffefa;color:#8a9b7e}.play-controls button:disabled{opacity:.4;cursor:default}.play-controls .play-control{background:#edf4e9;color:#779166}.play-controls .reset-control{border:0;background:none;padding:5px}.flow-track{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;margin:19px 0 15px}.flow-track button{position:relative;display:flex;align-items:center;gap:6px;border:0;background:none;color:#a7b39c;font-size:9px;padding:0;text-align:left;cursor:pointer}.flow-track button:after{content:'';height:1px;background:#e4eadb;flex:1;min-width:3px;margin-left:2px}.flow-track button:last-child:after{display:none}.flow-track button>span{width:20px;height:20px;flex-shrink:0;border:1px solid #e1e8d9;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:7px}.flow-track .complete{color:#859e7b}.flow-track .complete>span{background:#e7efdf;border-color:#e7efdf}.flow-track .current{color:#50887a;font-weight:600}.flow-track .current>span{background:#6e9f8f;border-color:#6e9f8f;color:white;box-shadow:0 0 0 3px #edf3e5}.flow-note{display:flex;align-items:center;gap:6px;font-size:9px;margin:0;padding-top:12px;border-top:1px solid #edf0e7;color:#90a286}.flow-note>i{width:4px;height:4px;border-radius:50%;background:#9cb68e}.flow-note>span{margin-left:auto;color:#b4bca9;font-size:8px}.roster-panel{margin-top:24px}.roster-heading{display:flex;justify-content:space-between;align-items:center}.roster-heading h2>span{font-family:Georgia,serif;font-size:11px;background:#edf1e7;padding:2px 6px;margin-left:5px;color:#8e9e80;border-radius:4px}.roster-search{display:flex;align-items:center;gap:6px;background:#f3f6ee;border:1px solid #e7ecdf;padding:6px 9px;border-radius:6px;color:#a8b49b}.roster-search input{font-size:9px;width:125px;background:none;border:0;outline:none;color:#7b8c6b}.filter-tabs{display:flex;gap:15px;padding:14px 0}.filter-tabs button{font-size:9px;border:0;background:none;padding:5px 8px;color:#a8b29d;cursor:pointer;border-radius:5px}.filter-tabs button[aria-pressed=true]{background:#e8f0e1;color:#789165}.roster-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:7px}.roster-grid button{display:flex;align-items:center;gap:7px;border:1px solid #e4eade;background:#fffefa;padding:10px;border-radius:7px;text-align:left;cursor:pointer;min-width:0}.roster-grid button.chosen{border-color:#94b8a6;background:#f1f7ed}.roster-grid i{height:5px;width:5px;border-radius:50%;flex-shrink:0}.roster-grid strong{font-size:10px;color:#71866c;font-weight:500;white-space:nowrap}.roster-grid span{font-size:8px;color:#a2b094;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.roster-grid svg{margin-left:auto;color:#bdc8b0;flex-shrink:0}.no-members{padding:30px;text-align:center;font-size:11px;color:#a0af94}.page-footer{display:flex;justify-content:space-between;padding:28px 0 20px;color:#b1bba7;font-size:8px}.page-footer>span:first-child{display:flex;gap:6px;align-items:center}.page-footer>span:last-child{font-size:7px;letter-spacing:1px}.scene-controls{display:flex;align-items:center;gap:14px}.source-switch{display:flex;border:1px solid #e2e9d9;border-radius:6px;overflow:hidden}.source-switch button{border:0;background:#fffefa;color:#9aa993;font-size:9px;padding:6px 9px;cursor:pointer}.source-switch button[aria-pressed=true]{background:#e8f0e1;color:#5f826d;font-weight:700}.state-badge.real{background:#eaf3e6;color:#5e8874;border-color:#d7e6d8}.real-label{font-size:8px;color:#3f7a70;padding:4px 6px;background:#edf6f0;border:1px solid #d6e8dd;border-radius:4px}.real-notice{display:flex;flex-direction:column;gap:7px;padding:14px 15px;margin-top:14px;border:1px dashed #dfe7d9;border-radius:9px;background:#f8faf4;font-size:10px;color:#7f9080;line-height:1.8}.real-notice b{font-size:11px;color:#5f7a68}.real-notice p{margin:0;overflow-wrap:anywhere}.real-notice small{font-size:8px;color:#a3b09f}.real-notice code{background:#eef3e7;padding:1px 4px;border-radius:3px;color:#718a60}.real-notice.disabled{border-color:#e6dcc4;background:#fbf7ee}.real-notice.disabled b{color:#927b4f}.real-notice.error{border-color:#ecd2cd;background:#fcf4f2}.real-notice.error b{color:#a2635c}.run-lookup{display:flex;align-items:center;gap:8px;margin-top:14px}.run-lookup label{font-size:9px;color:#8c9d87;white-space:nowrap}.run-lookup input{flex:1;min-width:0;border:1px solid #e1e8d9;background:#fbfcf6;border-radius:6px;padding:7px 9px;font-size:9px;color:#627663;outline:none}.run-lookup input:focus{border-color:#9cb8a4}.run-lookup button{border:1px solid #dbe5d6;background:#edf4e9;color:#6f8a70;border-radius:6px;padding:7px 11px;font-size:9px;cursor:pointer}.real-state{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:13px;padding:11px 13px;border-radius:9px;border:1px solid #e3e9dc;background:#f7f9f2;font-size:11px;color:#5b775f}.real-state small{font-size:8px;color:#9caa98;overflow-wrap:anywhere;text-align:right}.state-short{font-size:8px;font-weight:400;padding:2px 6px;border-radius:4px;background:#eef3e8;color:#7d9277;white-space:nowrap}.real-state.tone-pending{border-color:#ecdfc1;background:#fcf8ef;color:#927b4f}.real-state.tone-partial{border-color:#d9e3ea;background:#f4f8fa;color:#5d7c95}.real-state.tone-failed{border-color:#ecd2cd;background:#fcf4f2;color:#a2635c}.real-state.tone-interrupted{border-color:#e3daec;background:#f8f4fb;color:#7b6b8d}.real-state.tone-candidate{border-color:#d5e8db;background:#f2f9f3;color:#4c8a7a}.real-track button>em{font-style:normal;font-size:8px;padding:2px 5px;border-radius:4px;background:#f1f4ec;color:#8b9a86;margin-left:auto}.real-track button.tone-done,.real-track button.tone-candidate{color:#7d9a79}.real-track button.tone-running,.real-track button.tone-done>span{border-color:#9dbfa8}.real-track button.tone-running{color:#4f8976}.real-track button.tone-pending{color:#9a7734}.real-track button.tone-partial{color:#5d7c95}.real-track button.tone-failed{color:#a15b56}.real-track button.tone-interrupted{color:#7b6b8d}.real-track button.tone-unknown{color:#9aa794}button:focus-visible,a:focus-visible{outline:2px solid #4c8f87;outline-offset:3px}.review-panel{background:#fffefa;border:1px solid #e4e9de;border-radius:13px;margin-top:16px;padding:17px 18px}.review-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}.review-heading>div:first-child{display:flex;gap:9px;align-items:center;flex-wrap:wrap}.review-label{font-size:8px;color:#3f7a70;padding:4px 6px;background:#edf6f0;border:1px solid #d6e8dd;border-radius:4px}.review-heading strong{font-size:11px;font-weight:500}.review-heading>div>span:last-child{font-size:8px;color:#a4ae9a}.review-meta{display:flex;flex-wrap:wrap;gap:7px 14px;margin-top:13px;padding:10px 12px;border:1px solid #e6ecdf;background:#f7f9f2;border-radius:8px;font-size:9px;color:#8b9a86}.review-meta b{font-weight:500;color:#5f7a68;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}.approval-row{display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:11px;padding:10px 12px;border-radius:8px;border:1px solid #e3e9dc;background:#f7f9f2;font-size:9px;color:#7f9080}.approval-row b{font-size:10px;color:#5b775f}.approval-row.approval-invalidated,.approval-row.approval-superseded{border-color:#e6dcc4;background:#fbf7ee}.approval-row.approval-invalidated b,.approval-row.approval-superseded b{color:#927b4f}.approval-warn{color:#a2635c}.gate-row{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin-top:11px}.gate-chip{font-size:8px;padding:4px 7px;border-radius:4px;border:1px solid #e2e9d9;background:#f2f5ec;color:#8a9b7e}.gate-chip.on{border-color:#cfe4d3;background:#eef7ef;color:#4c8a70}.gate-chip.off{border-color:#ecdfc1;background:#fcf8ef;color:#927b4f}.gate-status{margin-left:auto;font-size:9px;font-weight:600;color:#5f7a68;padding:4px 8px;border-radius:4px;background:#edf4e9}.gate-reasons{margin:8px 0 0;font-size:8px;color:#a2635c;line-height:1.8}.gate-note{margin:8px 0 0;font-size:8px;color:#a3b09f;line-height:1.8}.claim-card{margin-top:11px;padding:11px 12px;border:1px solid #e6ecdf;border-radius:9px;background:#fbfcf7}.claim-card.stale{border-color:#e6dcc4;background:#fbf7ee}.claim-top{display:flex;flex-wrap:wrap;align-items:center;gap:5px}.claim-id{font-size:8px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:#8b9a86;padding:2px 5px;background:#eef3e7;border-radius:3px}.chip{font-size:7px;padding:2px 5px;border-radius:3px;background:#f1f4ec;color:#8b9a86;border:1px solid #e6ecdf}.chip.hard{background:#fcf4f2;border-color:#ecd2cd;color:#a2635c}.chip.support-supported_surface{background:#eef7ef;border-color:#cfe4d3;color:#4c8a70}.chip.support-contradicted,.chip.support-insufficient{background:#fcf4f2;border-color:#ecd2cd;color:#a2635c}.chip.support-undetermined,.chip.support-not_evaluated{background:#fcf8ef;border-color:#ecdfc1;color:#927b4f}.claim-decision{margin-left:auto;font-size:8px;padding:2px 6px;border-radius:3px;background:#eef3e8;color:#7d9277;white-space:nowrap}.claim-decision.decision-stale{background:#fbf2e4;color:#927b4f}.claim-decision.decision-active{background:#e9f4ec;color:#4c8a70}.claim-text{margin:8px 0 0;font-size:10px;line-height:1.85;color:#55695a}.claim-locator{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:7px;font-size:8px;color:#8b9a86;line-height:1.8}.claim-locator .muted{color:#a3b09f}.claim-pos{margin-left:auto;color:#a3b09f;white-space:nowrap}.claim-issues,.claim-reasons{margin-top:6px;font-size:8px;line-height:1.8;color:#927b4f;overflow-wrap:anywhere}.claim-reasons{color:#a2635c}.claim-history{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:6px;padding-top:6px;border-top:1px dashed #e6ecdf;font-size:8px;color:#8b9a86}.claim-actions{display:flex;align-items:center;gap:6px;margin-top:8px}.claim-actions input{flex:1;min-width:0;border:1px solid #e1e8d9;background:#fffefa;border-radius:5px;padding:6px 8px;font-size:9px;color:#627663;outline:none}.claim-actions input:focus{border-color:#9cb8a4}.claim-actions button{border:1px solid #cfe4d3;background:#eef7ef;color:#4c8a70;border-radius:5px;padding:6px 10px;font-size:9px;cursor:pointer;white-space:nowrap}.claim-actions button.reject{border-color:#ecd2cd;background:#fcf4f2;color:#a2635c}.claim-actions button:disabled{opacity:.45;cursor:default}.claim-notice{margin:9px 0 0;font-size:9px;color:#4c8a70}.review-boundary{margin:10px 0 0;font-size:8px;color:#a3b09f;line-height:1.8}@media(min-width:1650px){.workspace-grid{grid-template-columns:minmax(0,1fr) 350px;gap:28px}.office-main{padding-left:4%;padding-right:4%}.roster-grid{grid-template-columns:repeat(5,minmax(0,1fr))}}
</style>

<style scoped>
/* 饮食任务模式：详情回到左栏，保留四房围绕知衡的桌面布局，不做移动端适配。 */
.workspace-grid.diet-mode{grid-template-columns:minmax(0,1fr)}
.real-state.tone-blocked{border-color:#ecdfc1;background:#fdf6e8;color:#927b4f}
.real-state.tone-cancelled{border-color:#e3e7df;background:#f6f7f3;color:#7b8a7c}
.real-track button.tone-blocked{color:#9a7734}
.real-track button.tone-cancelled{color:#7b8a7c}
/* 饮食建议模式：只出候选，蓝青色系与记录模式的绿色系区分；不提供任何写入按钮。 */
.state-badge.advice{background:#e9f4f7;color:#3f7d87;border-color:#d3e7ec}
.state-badge.advice i{background:#5b9aa6}
.advice-label{font-size:8px;color:#2f6f7a;padding:4px 6px;background:#ecf7f9;border:1px solid #d2e8ed;border-radius:4px}
.advice-panel .real-state.tone-candidate{border-color:#d2e8ed;background:#f1f9fb;color:#3f7d87}
.advice-form{display:flex;flex-direction:column;gap:7px;margin-top:14px;padding:13px 14px;border:1px solid #dfe9e3;border-radius:9px;background:#f8fbf7}
.advice-form label{font-size:9px;color:#6d857a;font-weight:600}
.advice-form textarea{border:1px solid #dfe8dd;background:#fffefa;border-radius:6px;padding:8px 9px;font-size:9px;color:#55695a;line-height:1.7;resize:vertical;outline:none}
.advice-form textarea:focus{border-color:#9cbdc2}
.advice-form-row{display:flex;gap:7px}
.advice-form-row input{flex:1;min-width:0;border:1px solid #dfe8dd;background:#fffefa;border-radius:6px;padding:7px 9px;font-size:9px;color:#55695a;outline:none}
.advice-form-row input:focus{border-color:#9cbdc2}
.advice-form-row button{border:1px solid #cbe2e6;background:#eaf5f7;color:#3f7d87;border-radius:6px;padding:7px 12px;font-size:9px;cursor:pointer;white-space:nowrap}
.advice-form-row button:disabled{opacity:.45;cursor:default}
.advice-form small{font-size:8px;color:#9aa9a0;line-height:1.7}
.advice-results{margin-top:4px;padding-top:4px;border-top:1px dashed #e6ecdf}
.advice-adopt{margin-bottom:10px;border-color:#d9e7dc;background:#fbfff9}
.advice-adopt-row{display:flex;gap:7px;margin:6px 0}
.advice-adopt-row input{flex:1;min-width:0;border:1px solid #dfe8dd;background:#fffefa;border-radius:6px;padding:7px 9px;font-size:9px;color:#55695a;outline:none}
.advice-adopt-row input:focus{border-color:#9cbdc2}
.advice-adopt-btn{border:1px solid #cbe2e6;background:#eaf5f7;color:#3f7d87;border-radius:6px;padding:7px 12px;font-size:9px;cursor:pointer;white-space:nowrap}
.advice-adopt-btn:disabled{opacity:.45;cursor:default}
.candidate-group{margin-top:12px}
.candidate-group>.claim-text{font-weight:600;color:#4f7d80}
.candidate-group .claim-card{background:#f8fbfa;border-color:#e0eae6}
.candidate-group .claim-card.blocked{border-color:#ecd2cd;background:#fcf4f2}
.candidate-group .claim-card.blocked .claim-text{color:#a2635c}
.candidate-group .claim-card small{display:block;margin-top:5px;font-size:8px;color:#9aa9a0;line-height:1.7}
.risk-card{border-style:solid}
@media(min-width:1650px){.workspace-grid.diet-mode{grid-template-columns:minmax(0,1fr)}}
</style>
