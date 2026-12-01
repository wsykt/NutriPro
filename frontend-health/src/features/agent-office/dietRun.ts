import type {
  DietPendingItem,
  DietRunView,
  DietStepContextView,
  DietStepView,
} from '@/api/personalDiet'
import type { StateVisual } from './realRun'

/**
 * 个人饮食工作流在办公室页面的投影。
 *
 * 状态只认服务端返回的 `display_state` / `agent_states`；没有记录的角色
 * 明确显示"未参与本次任务"，不按骨架或演示动画补一个"正在工作"。
 */
export const DIET_WORKFLOW_ID = 'personal_diet_record_v1'

export const DIET_STEP_TO_AGENT: Record<string, string> = {
  intake: 'personal.intake',
  nutrition: 'personal.nutrition',
}

export const DIET_AGENT_TO_STEP: Record<string, string> = {
  'personal.intake': 'intake',
  'personal.nutrition': 'nutrition',
}

export const DIET_STEP_LABELS: Record<string, string> = {
  intake: '记录解析',
  nutrition: '营养分析',
}

export const DIET_STEP_ORDER = ['intake', 'nutrition'] as const

const UNKNOWN_STATE: StateVisual = {
  key: 'unknown',
  label: '尚未读取饮食任务',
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
  processing: {
    key: 'processing',
    label: '知衡正在协调：食记解析你吃了什么',
    short: '处理中',
    tone: 'running',
  },
  waiting_user_confirm: {
    key: 'waiting_user_confirm',
    label: '等待你确认食物、数量与生熟后再保存',
    short: '等待确认',
    tone: 'pending',
  },
  saving: {
    key: 'saving',
    label: '你已确认，正在保存这一餐',
    short: '保存中',
    tone: 'running',
  },
  saved_pending_nutrition: {
    key: 'saved_pending_nutrition',
    label: '这一餐已保存，量衡正在读取营养快照',
    short: '营养待读取',
    tone: 'pending',
  },
  nutrition_ready: {
    key: 'nutrition_ready',
    label: '这一餐已记录，营养结果已读取',
    short: '分析完成',
    tone: 'done',
  },
  partial: {
    key: 'partial',
    label: '部分完成：缺口与未读到的结果已如实列出',
    short: '部分完成',
    tone: 'partial',
  },
  blocked: {
    key: 'blocked',
    label: '任务被阻断，未继续下游步骤',
    short: '已阻断',
    tone: 'blocked',
  },
  failed: {
    key: 'failed',
    label: '本次饮食任务失败',
    short: '失败',
    tone: 'failed',
  },
  cancelled: {
    key: 'cancelled',
    label: '本次饮食任务已取消',
    short: '已取消',
    tone: 'cancelled',
  },
  no_write_intent: {
    key: 'no_write_intent',
    label: '没有识别到需要写入的饮食记录',
    short: '无记录意图',
    tone: 'unknown',
  },
}

const ROLE_STATES: Record<string, Record<string, StateVisual>> = {
  'personal.intake': {
    working: { key: 'working', label: '食记正在解析你吃了什么', short: '解析中', tone: 'running' },
    waiting: { key: 'waiting', label: '等待你确认食物、数量与生熟', short: '等待确认', tone: 'pending' },
    done: { key: 'done', label: '食记已完成解析，提议等待你确认', short: '已解析', tone: 'done' },
    partial: { key: 'partial', label: '食记只解析出部分内容', short: '部分解析', tone: 'partial' },
    blocked: { key: 'blocked', label: '食记解析被阻断', short: '已阻断', tone: 'blocked' },
    failed: { key: 'failed', label: '食记解析失败', short: '失败', tone: 'failed' },
    cancelled: { key: 'cancelled', label: '食记步骤已取消', short: '已取消', tone: 'cancelled' },
  },
  'personal.nutrition': {
    working: { key: 'working', label: '量衡正在读取已保存餐次的营养快照', short: '读取分析中', tone: 'running' },
    waiting: { key: 'waiting', label: '量衡等待有效餐次后再读取', short: '等待餐次', tone: 'pending' },
    done: { key: 'done', label: '营养结果已读取', short: '分析完成', tone: 'done' },
    partial: { key: 'partial', label: '营养结果部分可读，缺失项未补零', short: '部分完成', tone: 'partial' },
    blocked: { key: 'blocked', label: '营养读取被阻断', short: '已阻断', tone: 'blocked' },
    failed: { key: 'failed', label: '营养快照读取失败', short: '读取失败', tone: 'failed' },
    cancelled: { key: 'cancelled', label: '营养步骤已取消', short: '已取消', tone: 'cancelled' },
  },
}

const CHIEF_STATES: Record<string, StateVisual> = {
  working: { key: 'working', label: '知衡正在协调本次饮食任务', short: '协调中', tone: 'running' },
  waiting: { key: 'waiting', label: '知衡在等待你确认后再继续', short: '等待确认', tone: 'pending' },
  done: { key: 'done', label: '本次饮食任务已完成', short: '已完成', tone: 'done' },
  partial: { key: 'partial', label: '部分完成，缺口已列出', short: '部分完成', tone: 'partial' },
  blocked: { key: 'blocked', label: '任务被阻断，未继续下游', short: '已阻断', tone: 'blocked' },
  failed: { key: 'failed', label: '本次饮食任务失败', short: '失败', tone: 'failed' },
  cancelled: { key: 'cancelled', label: '本次任务已取消', short: '已取消', tone: 'cancelled' },
}

/** run 级状态：只认服务端 display_state，缺失时按 status 兜底，绝不猜成功。 */
export function dietRunStateVisual(run: DietRunView | null | undefined): StateVisual {
  if (!run) {
    return UNKNOWN_STATE
  }
  const byDisplay = RUN_STATES[String(run.display_state || '')]
  if (byDisplay) {
    return byDisplay
  }
  switch (run.status) {
    case 'running':
      return RUN_STATES.processing
    case 'waiting_user':
      return RUN_STATES.waiting_user_confirm
    case 'succeeded':
      return RUN_STATES.nutrition_ready
    case 'partial':
      return RUN_STATES.partial
    case 'blocked':
      return RUN_STATES.blocked
    case 'failed':
      return RUN_STATES.failed
    case 'cancelled':
      return RUN_STATES.cancelled
    default:
      return { key: 'unknown_state', label: `服务端返回状态：${run.status || '未返回'}`, short: '状态未知', tone: 'unknown' }
  }
}

/** 角色状态优先取服务端 agent_states；未出现的角色就是未参与。 */
export function dietStateForAgent(
  run: DietRunView | null | undefined,
  agentId: string,
): StateVisual {
  if (!run) {
    return UNKNOWN_STATE
  }
  if (agentId === 'chief') {
    const state = String(run.agent_states?.chief?.state || run.coordinator?.state || '')
    return CHIEF_STATES[state] || dietRunStateVisual(run)
  }
  const stepId = DIET_AGENT_TO_STEP[agentId]
  if (!stepId) {
    return NOT_PARTICIPATED
  }
  const roleState = String(run.agent_states?.[agentId]?.state || '')
  if (!roleState || roleState === 'not_participated' || roleState === 'idle') {
    return NOT_PARTICIPATED
  }
  return ROLE_STATES[agentId]?.[roleState] || NOT_PARTICIPATED
}

/** 当前真正处于执行态的桌宠；等待确认时停在食记，其余交给知衡。 */
export function dietActiveAgentId(run: DietRunView | null | undefined): string {
  if (!run) {
    return 'chief'
  }
  if (run.status === 'running') {
    const running = DIET_STEP_ORDER.find(stepId => {
      const step = dietStepById(run, stepId)
      return step?.status === 'running'
    })
    if (running) {
      return DIET_STEP_TO_AGENT[running]
    }
  }
  return 'chief'
}

export function dietStepById(
  run: DietRunView | null | undefined,
  stepId: string,
): DietStepView | null {
  return (run?.steps || []).find(step => step.step_id === stepId) || null
}

export function dietStepForAgent(
  run: DietRunView | null | undefined,
  agentId: string,
): DietStepView | null {
  const stepId = DIET_AGENT_TO_STEP[agentId]
  return stepId ? dietStepById(run, stepId) : null
}

/** 步骤状态：waiting_confirm 不是"完成"，页面不能显示成绿色已完成。 */
export function dietStepVisual(step: DietStepView | null | undefined): StateVisual {
  if (!step) {
    return { key: 'not_started', label: '该步骤尚未开始', short: '未开始', tone: 'unknown' }
  }
  if (step.state === 'waiting_confirm') {
    return { key: 'waiting_confirm', label: '步骤等待你确认', short: '等待确认', tone: 'pending' }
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
  if (step.status === 'waiting') {
    return { key: 'waiting', label: '步骤等待用户处理', short: '等待中', tone: 'pending' }
  }
  if (step.status === 'completed') {
    return { key: 'completed', label: '步骤已完成', short: '已完成', tone: 'done' }
  }
  if (step.status === 'partial') {
    return { key: 'partial', label: '步骤部分完成', short: '部分完成', tone: 'partial' }
  }
  return { key: 'unknown', label: `步骤状态：${step.status || '未返回'}`, short: '未知', tone: 'unknown' }
}

/** 未读到的营养素字段 → 中文名：partial 时必须点名缺了什么，不能只说"部分完成"。 */
const NUTRIENT_LABELS: Record<string, string> = {
  calorie: '热量',
  protein: '蛋白质',
  fat: '脂肪',
  carb: '碳水',
  dietFiber: '膳食纤维',
  sugar: '糖',
  sodium: '钠',
  calcium: '钙',
  iron: '铁',
  vitaminC: '维生素C',
  dha: 'DHA',
  folicAcid: '叶酸',
  cholesterol: '胆固醇',
}

const MISSING_KIND_LABELS: Record<string, string> = {
  nutrient_coverage: '营养项未读到',
  unresolved_items: '食物无法解析',
  nutrient_totals: '总量不可用',
  meal_items: '餐次明细为空',
  quantity_review: '份量待确认',
  candidate_review: '食物待选择',
}

/** 待确认/阻断项的可读文本；字段缺失时显示服务端原因码而不是猜内容。 */
export function dietPendingText(item: DietPendingItem | null | undefined): string {
  if (!item) {
    return '服务端返回空条目'
  }
  const rawKind = item.kind ? String(item.kind) : ''
  const kind = MISSING_KIND_LABELS[rawKind] || rawKind || '待处理'
  const name = item.food_name ? String(item.food_name) : ''
  const key = item.key ? NUTRIENT_LABELS[String(item.key)] || String(item.key) : ''
  let weight = ''
  if (item.eat_weight_g != null) {
    weight = item.amount_text
      ? `${item.amount_text}≈${item.eat_weight_g}g`
      : `${item.eat_weight_g}g`
  } else if (item.unit) {
    weight = String(item.unit)
  }
  const reason = item.reason ? String(item.reason) : ''
  return [kind, name, key, weight, reason].filter(Boolean).join(' · ')
}

/** 上下文面板的复用类型别名，避免页面重复声明。 */
export type DietContextView = DietStepContextView
