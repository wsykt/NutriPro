import { instance } from './index'

/**
 * 个人饮食建议（第二阶段）候选与采纳回流接口。
 *
 * 与 `personalDiet.ts` 分开：建议链没有保存餐次、没有写记忆事实的端点；
 * 采纳只把用户明确补充的长期偏好落成 pending 候选。
 * 字段名与服务端投影一一对应；页面只展示服务端结论，不自行推断"安全"。
 */

export type AdviceRunStatus =
  | 'running'
  | 'succeeded'
  | 'partial'
  | 'blocked'
  | 'failed'
  | 'cancelled'

export type AdviceDisplayState =
  | 'advice_processing'
  | 'advice_candidates'
  | 'advice_candidates_partial'
  | 'advice_blocked'
  | 'advice_profile_unavailable'
  | 'advice_not_applicable'
  | 'advice_cancelled'
  | 'advice_failed'

export type AdviceVerdict = 'pass' | 'conflict' | 'unverified' | 'unavailable'

export interface AdviceCandidate {
  candidate_id?: string
  meal?: string | null
  food?: string | null
  portion?: string | null
  weight_g?: number | null
  nutrients?: Record<string, number | null>
  basis?: string | null
  /** 服务端命中的冲突标记；候选保留，不自动替换 */
  blocked?: boolean
  conflict_ids?: string[]
}

export interface AdviceConflict {
  conflict_id?: string
  candidate_id?: string
  food?: string
  kind?: string
  constraint?: string
  ingredient?: string
  source?: string
  source_text?: string
}

export interface AdviceMissingField {
  key?: string
  label?: string
  state?: string
  note?: string
}

export interface AdviceUnverifiedReason {
  key?: string
  reason?: string
  note?: string
}

export interface AdviceRiskFlag {
  code?: string
  label?: string
  level?: string
}

export interface AdviceHighRisk {
  level?: 'none' | 'caution' | 'high' | string
  flags?: AdviceRiskFlag[]
  crowd_type?: string | null
  boundaries?: string[]
  seek_care?: string[]
  prescription_generated?: boolean
  medication_dosage?: number | string | null
  treatment_advice?: string | null
}

export interface AdviceSignoff {
  required?: boolean
  status?: string
  signed_by?: string | number | null
  note?: string
  program_can_sign?: boolean
}

export interface AdviceNutritionSummary {
  totals?: Record<string, number | null>
  coverage?: Record<string, unknown>
  complete?: boolean
  rule?: string
  basis?: string | null
  calculated_by?: string
  scope?: string
}

export interface AdviceSafety {
  rule_version?: string
  checked?: boolean
  verdict?: AdviceVerdict | string
  blocked?: boolean
  conflicts?: AdviceConflict[]
  unverified_reasons?: AdviceUnverifiedReason[]
  missing_fields?: AdviceMissingField[]
  personalized?: boolean
  personalized_reason?: string[]
  profile_evidence?: {
    source?: string
    read_ok?: boolean
    error?: string
    fields?: Record<string, string>
    rules?: string
  }
  high_risk?: AdviceHighRisk
  professional_signoff?: AdviceSignoff
  limitations?: string[]
  nutrition?: AdviceNutritionSummary
}

export interface AdviceLayers {
  candidate_generated?: boolean
  user_adopted?: boolean
  record_written?: boolean
  validated?: boolean
  note?: string
}

export interface AdviceProfileView {
  present?: boolean
  error?: string
  crowd_type?: string | null
  allergic_foods?: string | null
  dietary_restrictions?: string | null
  taste_preference?: string | null
}

export interface AdviceEvidence {
  profile?: {
    source?: string
    read_ok?: boolean
    error?: string
    fields?: Record<string, string>
    rules?: string
  }
  candidates?: {
    role_id?: string
    source?: string | null
    basis?: string | null
    model_usage?: Record<string, unknown> | null
  }
  safety?: { rule_version?: string }
}

export interface AdviceStepView {
  step_id: string
  role_id?: string | null
  status?: string | null
  state?: string | null
  attempt?: number
  task_id?: string | null
  error_code?: string | null
  error_message?: string | null
  summary?: Record<string, unknown>
  has_output?: boolean
}

export interface AdviceStepContextView {
  run_id: string
  step_id: string
  role_id?: string | null
  status?: string | null
  state?: string | null
  attempt?: number
  task_id?: string | null
  inputs?: Record<string, unknown>
  output?: Record<string, unknown>
  missing?: Array<Record<string, unknown>>
  error_code?: string | null
  message?: string | null
}

export interface AdviceAgentState {
  state?: string
  label?: string
}

export interface AdviceRunView {
  run_id: string
  workflow_id: string
  status: AdviceRunStatus | string
  display_state: AdviceDisplayState | string
  stage?: string | null
  entry?: string | null
  subject_id?: number | null
  created_at?: number | null
  updated_at?: number | null
  finished_at?: number | null
  message?: string | null
  error_code?: string | null
  replayed?: boolean
  coordinator?: { agent?: string; state?: string; label?: string } | null
  steps?: AdviceStepView[]
  agent_states?: Record<string, AdviceAgentState>
  candidates?: AdviceCandidate[]
  safety?: AdviceSafety | null
  high_risk?: AdviceHighRisk | null
  limitations?: string[]
  profile?: AdviceProfileView
  layers?: AdviceLayers
  notes?: string[]
  evidence?: AdviceEvidence
  goal?: string | null
  candidate_count?: number
  dispatched_roles?: string[]
  /** recover 时返回：哪些步骤复用持久化产物、哪些重跑 */
  recovery?: { reused?: string[]; rerun?: string[]; note?: string }
}

export interface AdviceAdoptResult {
  run_id: string
  workflow_id?: string
  subject_id?: number
  adopted?: boolean
  /** 同一建议/同一内容重复采纳：没有新增候选 */
  idempotent?: boolean
  source?: string
  memory_candidates?: {
    offered?: number
    stored?: number
    candidate_ids?: string[]
    refused?: string
    auto_write?: boolean
  }
}

function runPath(runId: string): string {
  return `/ai/team/personal/advice/runs/${encodeURIComponent(runId)}`
}

/** 发起一次建议任务；只生成候选，不写库、不自动采纳。 */
export function startAdviceRun(payload: {
  message: string
  goal?: string
  client_token?: string
}): Promise<AdviceRunView> {
  // 真实模型一次建议约 40s，高于全局 30s；不要在前端先断开、
  // 让用户看到"读取失败"而服务端其实已经生成成功。
  return instance.post<AdviceRunView, AdviceRunView>(
    '/ai/team/personal/advice/runs', payload, { timeout: 180000 },
  )
}

/** 当前账号最近一条建议任务；没有时返回 null。 */
export function fetchLatestAdviceRun(): Promise<AdviceRunView | null> {
  return instance.get<AdviceRunView | null, AdviceRunView | null>(
    '/ai/team/personal/advice/runs/latest',
  )
}

export function fetchAdviceRun(runId: string): Promise<AdviceRunView> {
  return instance.get<AdviceRunView, AdviceRunView>(runPath(runId))
}

export function fetchAdviceStepContext(
  runId: string,
  stepId: string,
): Promise<AdviceStepContextView> {
  return instance.get<AdviceStepContextView, AdviceStepContextView>(
    `${runPath(runId)}/steps/${encodeURIComponent(stepId)}/context`,
  )
}

/** 取消协调任务；建议链没有写库，取消不会撤销任何记录。 */
export function cancelAdviceRun(runId: string): Promise<AdviceRunView> {
  return instance.post<AdviceRunView, AdviceRunView>(`${runPath(runId)}/cancel`)
}

/**
 * 采纳建议时补充一条长期偏好：服务端只落 pending 记忆候选，
 * 不写记忆事实、不写餐次；需用户在记忆面板确认后才生效。
 */
export function adoptAdviceRun(
  runId: string,
  payload: { text: string; conversation_id?: string; turn_seq?: number },
): Promise<AdviceAdoptResult> {
  return instance.post<AdviceAdoptResult, AdviceAdoptResult>(
    `${runPath(runId)}/adopt`, payload,
  )
}

/** 恢复：复用已持久化的有效产物，只重跑缺失步骤。 */
export function recoverAdviceRun(runId: string): Promise<AdviceRunView> {
  // 恢复会重跑缺失步骤，同样可能走真实模型。
  return instance.post<AdviceRunView, AdviceRunView>(
    `${runPath(runId)}/recover`, undefined, { timeout: 180000 },
  )
}
