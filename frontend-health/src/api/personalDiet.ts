import { instance } from './index'

/**
 * 个人饮食多 Agent（真实 run）只读/受控接口。
 *
 * 与文章工作流分开一套类型：饮食没有证据包、发布门禁与修订，只有
 * "食记提议 → 用户确认保存 → 量衡读快照"。字段名与后端投影保持一一对应，
 * 页面不再自行推断状态。
 */

export type DietRunStatus =
  | 'running'
  | 'waiting_user'
  | 'succeeded'
  | 'partial'
  | 'blocked'
  | 'failed'
  | 'cancelled'

export type DietDisplayState =
  | 'processing'
  | 'waiting_user_confirm'
  | 'saving'
  | 'saved_pending_nutrition'
  | 'nutrition_ready'
  | 'partial'
  | 'blocked'
  | 'failed'
  | 'cancelled'
  | 'no_write_intent'

export interface DietPendingItem {
  kind?: string
  reason?: string
  food_name?: string | null
  eat_weight_g?: number | null
  unit?: string | null
  amount_text?: string | null
  weight_basis?: string | null
  variants?: DietFoodVariant[]
  /** 仅 nutrient_coverage 等按营养素聚合的项有 */
  key?: string | null
}

export interface DietFoodVariant {
  food_id: number
  food_name: string
  state?: string | null
}

export interface DietPortionOption {
  grams: number
  label: string
}

export interface DietProposalItem {
  food_name?: string | null
  /** 用户选定的具体食物名（候选/变体），展示与确认审计优先用它 */
  matched_name?: string | null
  eat_weight?: number | null
  food_id?: number | null
  match?: string | null
  match_label?: string | null
  candidates?: Array<{ food_id: number; food_name: string; calorie?: number | null }>
  /** 原始数量（如 "2个"）与折算依据，用于显示"2个≈100g（估算）" */
  amount_text?: string | null
  unit?: string | null
  /** estimated=按份量折算 / stated=句中有克重 / user=用户改过 / unspecified=未知 */
  weight_source?: 'estimated' | 'stated' | 'user' | 'unspecified' | string | null
  weight_basis?: string | null
  variants?: DietFoodVariant[]
  /** 自然份量无法唯一折算：等用户在卡上选口径或填克重 */
  needs_portion_confirm?: boolean
  portion_options?: DietPortionOption[]
}

export interface DietConfirmItem {
  food_id?: number | null
  food_name?: string | null
  matched_name?: string | null
  eat_weight?: number | null
  weight_source?: string | null
}

export interface DietProposalView {
  summary?: string | null
  impact?: string | null
  items?: DietProposalItem[]
  params?: Record<string, unknown>
  client_token?: string | null
  requires_user_confirm?: boolean
}

export interface DietStepView {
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

export interface DietAgentState {
  state?: string
  label?: string
}

export interface DietMealView {
  meal_id?: number | null
  eat_date?: string | null
  meal_type?: string | null
  revision?: number | null
  snapshot_digest?: string | null
  item_count?: number | null
}

export interface DietNutritionView {
  headline?: Record<string, number | null>
  nutrient_sum?: {
    totals?: Record<string, number | null>
    coverage?: Record<string, unknown>
    complete?: boolean
    rule?: string
  }
  scope?: string
  daily_comparison_performed?: boolean
  rule?: string
}

export interface DietRunView {
  run_id: string
  workflow_id: string
  status: DietRunStatus | string
  display_state: DietDisplayState | string
  stage?: string | null
  entry?: string | null
  subject_id?: number | null
  message?: string | null
  error_code?: string | null
  replayed?: boolean
  created_at?: number | null
  updated_at?: number | null
  finished_at?: number | null
  coordinator?: { agent?: string; state?: string; label?: string } | null
  steps?: DietStepView[]
  agent_states?: Record<string, DietAgentState>
  proposal?: DietProposalView | null
  pending?: DietPendingItem[]
  blockers?: DietPendingItem[]
  meal?: DietMealView | null
  nutrition?: DietNutritionView | null
  missing?: DietPendingItem[]
  /** 用户在确认卡上最终确认的明细（含估算/用户指定来源），来自任务审计 */
  confirmed_items?: DietConfirmItem[]
  notes?: string[]
}

export interface DietStepContextView {
  run_id: string
  step_id: string
  role_id?: string | null
  status?: string | null
  state?: string | null
  attempt?: number
  task_id?: string | null
  inputs?: Record<string, unknown>
  upstream?: Array<{
    step_id?: string
    role_id?: string
    task_id?: string | null
    status?: string | null
    artifact_digest?: string | null
    summary?: Record<string, unknown>
  }>
  confirmed?: Array<{
    food_id?: number | null
    food_name?: string | null
    eat_weight_g?: number | null
    weight_source?: string | null
  }>
  pending?: DietPendingItem[]
  output?: Record<string, unknown>
  missing?: DietPendingItem[]
  blockers?: DietPendingItem[]
  degraded?: boolean
  error_code?: string | null
  message?: string | null
}

function runPath(runId: string): string {
  return `/ai/team/personal/diet/runs/${encodeURIComponent(runId)}`
}

/** 发起一次真实饮食 run（食记会真的执行；不会写库）。 */
export function startDietRun(payload: {
  message: string
  client_token?: string
}): Promise<DietRunView> {
  return instance.post<DietRunView, DietRunView>('/ai/team/personal/diet/runs', payload)
}

/** 当前账号最近一条饮食任务；没有时返回 null（不是空对象）。 */
export function fetchLatestDietRun(): Promise<DietRunView | null> {
  return instance.get<DietRunView | null, DietRunView | null>(
    '/ai/team/personal/diet/runs/latest',
  )
}

export function fetchDietRun(runId: string): Promise<DietRunView> {
  return instance.get<DietRunView, DietRunView>(runPath(runId))
}

/** 从已保存餐次定位对应任务；不存在与越权同为 404。 */
export function fetchDietRunByMeal(mealId: number): Promise<DietRunView> {
  return instance.get<DietRunView, DietRunView>(
    `/ai/team/personal/diet/runs/by-meal/${encodeURIComponent(String(mealId))}`,
  )
}

export function fetchDietStepContext(
  runId: string,
  stepId: string,
): Promise<DietStepContextView> {
  return instance.get<DietStepContextView, DietStepContextView>(
    `${runPath(runId)}/steps/${encodeURIComponent(stepId)}/context`,
  )
}

/**
 * 用户已保存成功后回传 meal_id；只读快照，不会重复写库。
 * ``items`` 是卡上最终确认值，只写入任务审计（区分估算/用户指定），不参与写库。
 */
export function attachDietMeal(
  runId: string,
  mealId: number,
  items?: DietConfirmItem[],
): Promise<DietRunView> {
  return instance.post<DietRunView, DietRunView>(`${runPath(runId)}/meal`, {
    meal_id: mealId,
    ...(items && items.length ? { items } : {}),
  })
}

export function retryDietNutrition(runId: string): Promise<DietRunView> {
  return instance.post<DietRunView, DietRunView>(`${runPath(runId)}/retry-nutrition`)
}

export function cancelDietRun(runId: string): Promise<DietRunView> {
  return instance.post<DietRunView, DietRunView>(`${runPath(runId)}/cancel`)
}

export function recoverDietRun(runId: string): Promise<DietRunView> {
  return instance.post<DietRunView, DietRunView>(`${runPath(runId)}/recover`)
}
