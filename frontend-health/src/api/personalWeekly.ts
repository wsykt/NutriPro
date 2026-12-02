import { instance } from './index'

/**
 * 个人独立饮食周报（真实 run）。
 *
 * <p>与文章工作流分开一套类型：周报没有证据包、发布门禁与修订，只有
 * "固定区间取数 → 逐源产物 → 确定性摘要"。字段名与 Java 白名单投影一一对应
 * （`WeeklyRunHttpSupport`），页面不再自行推断状态。</p>
 *
 * <p>两个入口：本人在 `/ai/team/personal/weekly/runs`，代管在
 * `/delegation/{relationId}/weekly/runs`。代管入口每次调用都会重新判定关系，
 * 撤权/过期/动作越界在触达 ai_service 之前就失败。</p>
 */

export interface WeeklyPeriod {
  since?: string | null
  until?: string | null
  window_days?: number | null
  timezone?: string | null
}

export interface WeeklyStepView {
  step_id: string
  status?: string | null
  error_code?: string | null
}

export interface WeeklyCoverage {
  window_days?: number | null
  recorded_days?: number | null
  recorded_dates?: string[]
  unrecorded_dates?: string[]
  calorie_known_days?: number | null
  minimum_recorded_days?: number | null
  coverage_ratio?: number | null
  scope?: string | null
  statement?: string | null
}

export interface WeeklyReportView {
  report_type?: string | null
  summary?: string | null
  highlights?: string[]
  tips?: string[]
  suggestions?: string[]
  health_score?: number | null
  scope?: string | null
  data_quality?: string | null
  limitations?: string[]
}

export interface WeeklyResultView {
  report?: WeeklyReportView | null
  coverage?: WeeklyCoverage | null
  data_quality?: string | null
}

export interface WeeklyRunView {
  run_id: string
  workflow_id?: string
  status?: string
  period?: WeeklyPeriod | null
  steps?: WeeklyStepView[]
  result?: WeeklyResultView | null
}

export interface WeeklyStartPayload {
  timezone?: string
  end_date?: string
}

/** 周报补充说明只落记忆候选；候选仍需用户在记忆面板确认。 */
export interface WeeklyMemoryCandidates {
  offered?: number
  stored?: number
  candidate_ids?: string[]
  refused?: string
  auto_write?: boolean
}

export interface WeeklyNoteResult {
  run_id?: string
  workflow_id?: string
  memory_candidates?: WeeklyMemoryCandidates | null
}

/** 请求体只允许 timezone / end_date；actor/subject 一律由服务端授权提供。 */
function body(payload: WeeklyStartPayload): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  if (payload.timezone) out.timezone = payload.timezone
  if (payload.end_date) out.end_date = payload.end_date
  return out
}

function base(relationId?: number | null): string {
  return relationId != null
    ? `/delegation/${encodeURIComponent(String(relationId))}/weekly/runs`
    : '/ai/team/personal/weekly/runs'
}

// 周报入口的 actor/subject 只来自登录态或 relationId；显式 skipActAs，
// 避免代管态被拦截器补上 targetUserId（旧入口语义，服务端会忽略但口径不干净）。
export function startWeeklyRun(
  payload: WeeklyStartPayload = {},
  relationId?: number | null,
): Promise<WeeklyRunView> {
  return instance.post<WeeklyRunView, WeeklyRunView>(base(relationId), body(payload), { skipActAs: true } as any)
}

export function fetchWeeklyRun(
  runId: string,
  relationId?: number | null,
): Promise<WeeklyRunView> {
  return instance.get<WeeklyRunView, WeeklyRunView>(
    `${base(relationId)}/${encodeURIComponent(runId)}`,
    { skipActAs: true } as any,
  )
}

/** 恢复沿用原 run_id：服务端只补失败/未执行的步骤，不会新建第二个任务。 */
export function recoverWeeklyRun(
  runId: string,
  relationId?: number | null,
): Promise<WeeklyRunView> {
  return instance.post<WeeklyRunView, WeeklyRunView>(
    `${base(relationId)}/${encodeURIComponent(runId)}/recover`,
    {},
    { skipActAs: true } as any,
  )
}

/**
 * 周报补充说明：只把明确陈述落成 pending 记忆候选，不直接写记忆事实。
 * 返回的 candidate_ids 用于前端提示"已进入待确认"，确认仍走记忆候选接口。
 */
export function addWeeklyNote(
  runId: string,
  text: string,
  relationId?: number | null,
): Promise<WeeklyNoteResult> {
  return instance.post<WeeklyNoteResult, WeeklyNoteResult>(
    `${base(relationId)}/${encodeURIComponent(runId)}/notes`,
    { text },
    { skipActAs: true } as any,
  )
}
