import type {
  WorkflowCatalogEntry,
  WorkflowRequestError,
  WorkflowRunStepView,
  WorkflowRunView,
  WorkflowStepContextView,
} from '@/api/teamWorkflow'

/** 办公室页面唯一接入的真实工作流（docs/268）。 */
export const REAL_WORKFLOW_ID = 'article_candidate_v1'

/** 真实步骤 role_id → 办公室角色 id。 */
export const STEP_ROLE_TO_AGENT: Record<string, string> = {
  research: 'content.research',
  writing: 'content.writing',
  verification: 'content.verification',
}

export const STEP_ROLE_LABELS: Record<string, string> = {
  research: '证据研究',
  writing: '母稿写作',
  verification: '论断核查',
}

export type SourceMode = 'demo' | 'real' | 'advice' | 'diet'

export type StateTone =
  | 'candidate'
  | 'pending'
  | 'partial'
  | 'failed'
  | 'blocked'
  | 'cancelled'
  | 'interrupted'
  | 'running'
  | 'done'
  | 'unknown'

export interface StateVisual {
  key: string
  label: string
  short: string
  tone: StateTone
}

export interface RealInspectorContext {
  workflowId: string
  workflowEnabled: boolean
  catalogSource?: string
  catalogError?: WorkflowRequestError | null
  run: WorkflowRunView | null
  step: WorkflowRunStepView | null
  state: StateVisual
  runError?: WorkflowRequestError | null
  hasRunId: boolean
  limits: string
  /** 当前角色对应的真实步骤 id；没有映射时为 null。 */
  stepId?: string | null
  /** 该步骤的真实上下文投影；未读取/读取失败时为 null，不补造。 */
  stepContext?: WorkflowStepContextView | null
  stepContextError?: WorkflowRequestError | null
  loadingStepContext?: boolean
}

const UNKNOWN_STATE: StateVisual = {
  key: 'unknown',
  label: '状态未知',
  short: '未知',
  tone: 'unknown',
}

const RUN_STATES: Record<string, StateVisual> = {
  candidate: {
    key: 'candidate',
    label: '候选已生成，等待人工复核后才能发布',
    short: '候选待审',
    tone: 'candidate',
  },
  pending_review: {
    key: 'pending_review',
    label: '核查存在硬阻断，已保留候选并转人工复核',
    short: '待人工复核',
    tone: 'pending',
  },
  partial: {
    key: 'partial',
    label: '部分内容已交付，存在未补齐的缺口',
    short: '部分完成',
    tone: 'partial',
  },
  failed: {
    key: 'failed',
    label: '工作流执行失败，未产出可交付候选',
    short: '执行失败',
    tone: 'failed',
  },
  interrupted: {
    key: 'interrupted',
    label: '工作流执行中断，可恢复后继续',
    short: '已中断',
    tone: 'interrupted',
  },
  running: {
    key: 'running',
    label: '工作流正在执行',
    short: '执行中',
    tone: 'running',
  },
}

/**
 * 真实 run 状态映射。
 *
 * <p>只有服务端明确返回 display_state 才映射四态 + interrupted；
 * 缺失时绝不用 status=succeeded 猜成"成功"。</p>
 */
export function runStateVisual(run: WorkflowRunView | null | undefined): StateVisual {
  if (!run) {
    return UNKNOWN_STATE
  }
  const state = RUN_STATES[String(run.display_state || '')]
  if (state) {
    return state
  }
  if (run.status === 'interrupted') {
    return RUN_STATES.interrupted
  }
  if (run.status === 'failed') {
    return RUN_STATES.failed
  }
  if (run.status === 'running') {
    return RUN_STATES.running
  }
  return UNKNOWN_STATE
}

/** 单步骤状态映射：succeeded 也要看 state，不能一律当成功。 */
export function stepStateVisual(step: WorkflowRunStepView | null | undefined): StateVisual {
  if (!step) {
    return { key: 'not_started', label: '该步骤尚无真实记录', short: '未开始', tone: 'unknown' }
  }
  if (step.status === 'pending') {
    return { key: 'running', label: '步骤执行中', short: '执行中', tone: 'running' }
  }
  if (step.status === 'failed') {
    return {
      key: 'failed',
      label: `步骤执行失败${step.error_code ? `（${step.error_code}）` : ''}`,
      short: '失败',
      tone: 'failed',
    }
  }
  if (step.status === 'interrupted') {
    return { key: 'interrupted', label: '步骤执行中断', short: '已中断', tone: 'interrupted' }
  }
  if (step.status !== 'succeeded') {
    return { key: 'unknown', label: `步骤状态：${step.status || '未返回'}`, short: '未知', tone: 'unknown' }
  }
  switch (step.state) {
    case 'completed':
      return { key: 'completed', label: '步骤已完成', short: '已完成', tone: 'done' }
    case 'completed_with_blockers':
      return { key: 'completed_with_blockers', label: '步骤完成但有硬阻断', short: '有阻断', tone: 'pending' }
    case 'partial':
      return { key: 'partial', label: '步骤部分完成', short: '部分完成', tone: 'partial' }
    case 'waiting':
      return { key: 'waiting', label: '步骤等待人工处理', short: '待人工', tone: 'pending' }
    default:
      return { key: 'completed_unknown', label: '步骤完成，但服务端未返回细分状态', short: '完成·状态未知', tone: 'unknown' }
  }
}

/** 把最新步骤按 step_id 聚合；同一步骤多条记录时取 revision 最大的一条。 */
export function latestStepsById(run: WorkflowRunView | null | undefined): Record<string, WorkflowRunStepView> {
  const latest: Record<string, WorkflowRunStepView> = {}
  for (const step of run?.steps || []) {
    const current = latest[step.step_id]
    if (!current || Number(step.revision || 0) >= Number(current.revision || 0)) {
      latest[step.step_id] = step
    }
  }
  return latest
}

/** 角色 → 真实步骤。非内容团队角色返回 null。 */
export function stepForAgent(
  run: WorkflowRunView | null | undefined,
  agentId: string,
): WorkflowRunStepView | null {
  const role = Object.keys(STEP_ROLE_TO_AGENT).find(key => STEP_ROLE_TO_AGENT[key] === agentId)
  if (!role || !run) {
    return null
  }
  return (run.steps || []).find(step => step.role_id === role || step.step_id === role) || null
}

/** 工位/检查器使用的真实状态；非内容角色明确标注没有真实记录。 */
export function realStateForAgent(
  run: WorkflowRunView | null | undefined,
  agentId: string,
): StateVisual {
  if (!run) {
    return UNKNOWN_STATE
  }
  if (agentId === 'chief') {
    return runStateVisual(run)
  }
  const role = Object.keys(STEP_ROLE_TO_AGENT).find(key => STEP_ROLE_TO_AGENT[key] === agentId)
  if (!role) {
    return {
      key: 'unmapped_role',
      label: '该角色没有对应的真实工作流步骤',
      short: '无真实记录',
      tone: 'unknown',
    }
  }
  return stepStateVisual(stepForAgent(run, agentId))
}

/** 真实 run 中有明确待执行步骤时让对应桌宠进入工作态，否则由知衡代表整体状态。 */
export function realActiveAgentId(run: WorkflowRunView | null | undefined): string {
  if (!run) {
    return 'chief'
  }
  if (['candidate', 'pending_review', 'partial', 'failed', 'interrupted'].includes(run.display_state)) {
    return 'chief'
  }
  const pending = (run.steps || []).find(step => step.status === 'pending')
  if (!pending) {
    return 'chief'
  }
  return STEP_ROLE_TO_AGENT[pending.role_id] || STEP_ROLE_TO_AGENT[pending.step_id] || 'chief'
}

/** catalog.limits → 可读预算文本；字段名以真实接口为准（max_calls / max_tokens）。 */
export function formatLimits(entry: WorkflowCatalogEntry | null | undefined): string {
  const limits = entry?.limits
  if (!limits || typeof limits !== 'object') {
    return '服务端未返回预算上限'
  }
  const parts: string[] = []
  const calls = limits.max_calls ?? limits.max_model_calls
  const tokens = limits.max_tokens ?? limits.max_total_tokens
  if (calls != null) {
    parts.push(`调用 ≤ ${String(calls)}`)
  }
  if (tokens != null) {
    parts.push(`token ≤ ${String(tokens)}`)
  }
  if (limits.max_cost_cny != null) {
    parts.push(`费用 ≤ ¥${String(limits.max_cost_cny)}`)
  }
  return parts.length ? parts.join(' · ') : '服务端未返回可读预算字段'
}

/** 证据引用可能是字符串或对象；只做展示，不补造来源。 */
export function formatEvidenceRef(value: unknown): string {
  if (value == null) {
    return '未命名引用'
  }
  if (typeof value === 'string' || typeof value === 'number') {
    return String(value)
  }
  if (typeof value === 'object') {
    const row = value as Record<string, unknown>
    const label = row.ref_id ?? row.id ?? row.source ?? row.title
    if (label != null) {
      return String(label)
    }
    try {
      return JSON.stringify(value)
    } catch {
      return '无法展示的引用对象'
    }
  }
  return String(value)
}

/** 阻断项统一成可读文本，不隐藏 code。 */
export function blockersOf(run: WorkflowRunView | null | undefined): { code: string; message: string }[] {
  return (run?.blockers || []).map(item => {
    if (item == null) {
      return { code: 'BLOCKER', message: '服务端返回空阻断项' }
    }
    if (typeof item === 'string' || typeof item === 'number') {
      return { code: 'BLOCKER', message: String(item) }
    }
    const row = item as Record<string, unknown>
    return {
      code: row.code != null ? String(row.code) : 'BLOCKER',
      message: row.message != null
        ? String(row.message)
        : row.summary != null ? String(row.summary) : '服务端未提供阻断说明',
    }
  })
}

/**
 * 时间戳格式化。
 *
 * <p>真实接口返回的是 Unix 秒浮点数（如 1794837691.4369655），不是 ISO 字符串；
 * 原样渲染对用户不可读，这里统一转成 UTC 文本并显式标注时区，避免本地时区歧义。</p>
 * <p>秒/毫秒通过量级区分（1e12 以下按秒），无法解析时返回原文而不是猜一个时间。</p>
 */
export function formatTimestamp(value: unknown): string {
  if (value == null || value === '') {
    return '未返回'
  }
  let ms: number | null = null
  if (typeof value === 'number' && Number.isFinite(value)) {
    ms = Math.abs(value) < 1e12 ? value * 1000 : value
  } else if (typeof value === 'string') {
    const text = value.trim()
    if (/^-?\d+(\.\d+)?$/.test(text)) {
      const seconds = Number(text)
      ms = Math.abs(seconds) < 1e12 ? seconds * 1000 : seconds
    } else {
      const parsed = Date.parse(text)
      if (!Number.isNaN(parsed)) {
        ms = parsed
      }
    }
  }
  if (ms == null) {
    return `无法解析：${String(value)}`
  }
  const date = new Date(ms)
  if (Number.isNaN(date.getTime())) {
    return `无法解析：${String(value)}`
  }
  return `${date.toISOString().slice(0, 19).replace('T', ' ')} UTC`
}

/** 任意服务端摘要值转文本；对象保留 JSON，不假装已理解。 */
export function formatValue(value: unknown): string {
  if (value == null || value === '') {
    return '未提供'
  }
  if (typeof value === 'string') {
    return value
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}
