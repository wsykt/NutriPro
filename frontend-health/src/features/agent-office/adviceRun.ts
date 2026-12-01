import type {
  AdviceCandidate,
  AdviceConflict,
  AdviceLayers,
  AdviceRunView,
  AdviceSafety,
  AdviceStepView,
} from '@/api/personalAdvice'
import type { StateVisual } from './realRun'

/**
 * 个人饮食建议（第二阶段）在办公室页面的投影。
 *
 * 状态只认服务端 `display_state` / `agent_states`。建议链没有采纳与写入：
 * 页面不得出现"已加入饮食记录""已采纳"之类的暗示。
 */
export const ADVICE_WORKFLOW_ID = 'personal_diet_advice_v1'

export const ADVICE_STEP_TO_AGENT: Record<string, string> = {
  context: 'personal.context',
  diet_plan: 'personal.diet_plan',
}

export const ADVICE_AGENT_TO_STEP: Record<string, string> = {
  'personal.context': 'context',
  'personal.diet_plan': 'diet_plan',
}

export const ADVICE_STEP_LABELS: Record<string, string> = {
  context: '档案读取',
  diet_plan: '候选生成',
}

export const ADVICE_STEP_ORDER = ['context', 'diet_plan'] as const

const UNKNOWN_STATE: StateVisual = {
  key: 'unknown',
  label: '尚未读取建议任务',
  short: '未读取',
  tone: 'unknown',
}

const NOT_PARTICIPATED: StateVisual = {
  key: 'not_participated',
  label: '未参与本次任务',
  short: '未参与',
  tone: 'unknown',
}

const RUN_STATES: Record<string, StateVisual> = {
  advice_processing: {
    key: 'advice_processing',
    label: '知衡正在协调：按需读取档案并生成候选',
    short: '处理中',
    tone: 'running',
  },
  advice_candidates: {
    key: 'advice_candidates',
    label: '候选已生成，安全规则已检查；采纳与写入仍走既有记录链',
    short: '候选已生成',
    tone: 'candidate',
  },
  advice_candidates_partial: {
    key: 'advice_candidates_partial',
    label: '候选已生成，但档案不完整或属高风险情形：请阅读缺项与边界',
    short: '有限制',
    tone: 'partial',
  },
  advice_blocked: {
    key: 'advice_blocked',
    label: '服务端安全规则拦下候选，未进入采纳，也未做自动替换',
    short: '已拦下',
    tone: 'blocked',
  },
  advice_profile_unavailable: {
    key: 'advice_profile_unavailable',
    label: '档案不可用：候选只能作为通用参考，无法确认安全或个性化',
    short: '档案不可用',
    tone: 'partial',
  },
  advice_not_applicable: {
    key: 'advice_not_applicable',
    label: '这条请求不构成饮食建议需求，未派发任何角色',
    short: '不适用',
    tone: 'unknown',
  },
  advice_cancelled: {
    key: 'advice_cancelled',
    label: '本次建议任务已取消；没有写入任何饮食记录',
    short: '已取消',
    tone: 'cancelled',
  },
  advice_failed: {
    key: 'advice_failed',
    label: '本次建议任务失败',
    short: '失败',
    tone: 'failed',
  },
}

const ROLE_STATES: Record<string, Record<string, StateVisual>> = {
  'personal.context': {
    working: { key: 'working', label: '档案角色正在读取必要字段', short: '读取档案', tone: 'running' },
    done: { key: 'done', label: '档案字段已读取', short: '已读取', tone: 'done' },
    partial: { key: 'partial', label: '档案只读到部分字段', short: '部分读取', tone: 'partial' },
    failed: { key: 'failed', label: '档案读取失败', short: '读取失败', tone: 'failed' },
    idle: NOT_PARTICIPATED,
    not_participated: NOT_PARTICIPATED,
  },
  'personal.diet_plan': {
    working: { key: 'working', label: '膳计正在生成候选', short: '生成候选', tone: 'running' },
    done: { key: 'done', label: '候选已生成，等待查看', short: '候选已生成', tone: 'done' },
    partial: { key: 'partial', label: '候选生成有缺口', short: '部分候选', tone: 'partial' },
    failed: { key: 'failed', label: '候选生成失败', short: '生成失败', tone: 'failed' },
    idle: NOT_PARTICIPATED,
    not_participated: NOT_PARTICIPATED,
  },
}

const CHIEF_STATES: Record<string, StateVisual> = {
  working: { key: 'working', label: '知衡正在协调本次饮食建议', short: '协调中', tone: 'running' },
  done: { key: 'done', label: '候选已生成，安全规则已检查', short: '已完成', tone: 'done' },
  partial: { key: 'partial', label: '候选已生成，但存在限制或高风险边界', short: '有限制', tone: 'partial' },
  blocked: { key: 'blocked', label: '服务端安全规则拦下候选，未进入采纳', short: '已拦下', tone: 'blocked' },
  failed: { key: 'failed', label: '本次建议失败', short: '失败', tone: 'failed' },
  cancelled: { key: 'cancelled', label: '本次建议已取消', short: '已取消', tone: 'cancelled' },
}

/** run 级状态：只认 display_state，缺失才按 status 兜底，绝不猜成功。 */
export function adviceRunStateVisual(run: AdviceRunView | null | undefined): StateVisual {
  if (!run) {
    return UNKNOWN_STATE
  }
  const byDisplay = RUN_STATES[String(run.display_state || '')]
  if (byDisplay) {
    return byDisplay
  }
  switch (run.status) {
    case 'running':
      return RUN_STATES.advice_processing
    case 'succeeded':
      return RUN_STATES.advice_candidates
    case 'partial':
      return RUN_STATES.advice_candidates_partial
    case 'blocked':
      return RUN_STATES.advice_blocked
    case 'failed':
      return RUN_STATES.advice_failed
    case 'cancelled':
      return RUN_STATES.advice_cancelled
    default:
      return {
        key: 'unknown_state',
        label: `服务端返回状态：${run.status || '未返回'}`,
        short: '状态未知',
        tone: 'unknown',
      }
  }
}

/** 角色状态优先取服务端 agent_states；未出现的角色就是未参与。 */
export function adviceStateForAgent(
  run: AdviceRunView | null | undefined,
  agentId: string,
): StateVisual {
  if (!run) {
    return UNKNOWN_STATE
  }
  if (agentId === 'chief') {
    const state = String(run.agent_states?.chief?.state || run.coordinator?.state || '')
    return CHIEF_STATES[state] || adviceRunStateVisual(run)
  }
  if (!ADVICE_AGENT_TO_STEP[agentId]) {
    return NOT_PARTICIPATED
  }
  const roleState = String(run.agent_states?.[agentId]?.state || '')
  if (!roleState || roleState === 'not_participated' || roleState === 'idle') {
    return NOT_PARTICIPATED
  }
  return ROLE_STATES[agentId]?.[roleState] || NOT_PARTICIPATED
}

/** 当前真正处于执行态的桌宠；其余交给知衡。 */
export function adviceActiveAgentId(run: AdviceRunView | null | undefined): string {
  if (!run) {
    return 'chief'
  }
  if (run.status === 'running') {
    const running = ADVICE_STEP_ORDER.find(stepId => adviceStepById(run, stepId)?.status === 'running')
    if (running) {
      return ADVICE_STEP_TO_AGENT[running]
    }
  }
  return 'chief'
}

export function adviceStepById(
  run: AdviceRunView | null | undefined,
  stepId: string,
): AdviceStepView | null {
  return (run?.steps || []).find(step => step.step_id === stepId) || null
}

export function adviceStepForAgent(
  run: AdviceRunView | null | undefined,
  agentId: string,
): AdviceStepView | null {
  const stepId = ADVICE_AGENT_TO_STEP[agentId]
  return stepId ? adviceStepById(run, stepId) : null
}

export function adviceStepVisual(step: AdviceStepView | null | undefined): StateVisual {
  if (!step) {
    return { key: 'not_started', label: '该步骤尚未开始', short: '未开始', tone: 'unknown' }
  }
  if (step.status === 'running') {
    return { key: 'running', label: '步骤执行中', short: '执行中', tone: 'running' }
  }
  if (step.status === 'failed') {
    return {
      key: 'failed',
      label: `步骤失败${step.error_code ? `（${step.error_code}）` : ''}`,
      short: '失败',
      tone: 'failed',
    }
  }
  if (step.status === 'partial') {
    return { key: 'partial', label: '步骤部分完成', short: '部分完成', tone: 'partial' }
  }
  if (step.status === 'completed') {
    return { key: 'completed', label: '步骤已完成', short: '已完成', tone: 'done' }
  }
  if (step.status === 'not_participated') {
    return NOT_PARTICIPATED
  }
  return { key: 'unknown', label: `步骤状态：${step.status || '未返回'}`, short: '未知', tone: 'unknown' }
}

const VERDICT_LABELS: Record<string, string> = {
  pass: '通过：档案内未命中过敏/禁忌',
  conflict: '冲突：服务端规则已拦下',
  unverified: '未验证：档案字段为空，不能声称安全',
  unavailable: '不可用：档案读取失败，只能给通用参考',
}

export function verdictLabel(verdict: string | null | undefined): string {
  return VERDICT_LABELS[String(verdict || '')] || `服务端结论：${verdict || '未返回'}`
}

const CONFLICT_KIND_LABELS: Record<string, string> = {
  allergy: '过敏',
  restriction: '饮食禁忌',
  disease: '疾病限制',
}

/** 冲突项必须点名"哪个候选、命中什么、来自哪条档案"，不用中性文案盖过去。 */
export function conflictText(conflict: AdviceConflict): string {
  const kind = CONFLICT_KIND_LABELS[String(conflict.kind || '')] || String(conflict.kind || '限制')
  const candidate = conflict.candidate_id ? `${conflict.candidate_id} ` : ''
  const food = conflict.food || '未返回食物'
  const constraint = conflict.constraint ? `命中「${conflict.constraint}」` : '命中档案限制'
  const ingredient = conflict.ingredient ? `（${conflict.ingredient}）` : ''
  const source = conflict.source_text ? ` · 依据：${conflict.source_text}` : ''
  return `${kind} · ${candidate}${food} ${constraint}${ingredient}${source}`
}

/** 候选营养的固定展示顺序；缺失显示"未返回"，不补零。 */
const NUTRIENT_LABELS: Record<string, string> = {
  calorie: '热量 kcal',
  protein: '蛋白 g',
  fat: '脂肪 g',
  carb: '碳水 g',
}

export function candidateNutrients(candidate: AdviceCandidate): Array<{ key: string; label: string; value: string }> {
  const nutrients = candidate.nutrients || {}
  return Object.keys(NUTRIENT_LABELS).map(key => ({
    key,
    label: NUTRIENT_LABELS[key],
    value: nutrients[key] == null ? '未返回' : String(nutrients[key]),
  }))
}

/** 按餐次分组；服务端没给 meal 时归到"未标注餐次"，不猜。 */
export function candidatesByMeal(candidates: AdviceCandidate[] | null | undefined): Array<{
  meal: string
  items: AdviceCandidate[]
}> {
  const groups = new Map<string, AdviceCandidate[]>()
  for (const candidate of candidates || []) {
    const meal = String(candidate.meal || '未标注餐次')
    const list = groups.get(meal) || []
    list.push(candidate)
    groups.set(meal, list)
  }
  return Array.from(groups.entries()).map(([meal, items]) => ({ meal, items }))
}

/** 状态分层：四项都展示，采纳/写入/有效恒为"否"直到用户真的走了记录链。 */
export function layersRows(layers: AdviceLayers | null | undefined): Array<{
  key: string
  label: string
  state: 'yes' | 'no'
}> {
  return [
    { key: 'candidate_generated', label: '候选已生成', state: layers?.candidate_generated ? 'yes' : 'no' },
    { key: 'user_adopted', label: '用户已采纳', state: layers?.user_adopted ? 'yes' : 'no' },
    { key: 'record_written', label: '已写入记录', state: layers?.record_written ? 'yes' : 'no' },
    { key: 'validated', label: '判定有效', state: layers?.validated ? 'yes' : 'no' },
  ]
}

/** 档案缺项的直白说明：缺什么就写什么。 */
export function safetyGaps(safety: AdviceSafety | null | undefined): string[] {
  if (!safety) {
    return ['服务端未返回安全结论']
  }
  const gaps: string[] = []
  for (const item of safety.missing_fields || []) {
    const label = item.label || item.key || '档案字段'
    gaps.push(`${label}：${item.note || '未填写，不能解释成没有'}`)
  }
  for (const item of safety.unverified_reasons || []) {
    gaps.push(`${item.key || '档案字段'}：${item.note || '未填写，不能确认安全'}`)
  }
  return gaps
}
