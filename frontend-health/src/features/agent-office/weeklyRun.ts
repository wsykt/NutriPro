import type { WeeklyCoverage, WeeklyPeriod, WeeklyRunView, WeeklyStepView } from '@/api/personalWeekly'
import { errorCodeOf } from '@/utils/apiError'

/**
 * 周报 run 的展示映射（纯函数，无副作用）。
 *
 * <p>只翻译服务端已经给出的字段：`status`、`steps[].status/error_code`、
 * `result.data_quality`、`result.coverage.*`。这里不补"看起来正常"的状态 ——
 * 服务端没给的一律显示"未返回"。</p>
 */

export type WeeklyTone = 'done' | 'retry' | 'running' | 'unknown'

export interface WeeklyStatusVisual {
  key: string
  label: string
  tone: WeeklyTone
}

const STATUS: Record<string, WeeklyStatusVisual> = {
  succeeded: { key: 'succeeded', label: '已完成', tone: 'done' },
  needs_retry: { key: 'needs_retry', label: '需继续处理（有数据源失败）', tone: 'retry' },
  running: { key: 'running', label: '执行中', tone: 'running' },
  pending: { key: 'running', label: '执行中', tone: 'running' },
  interrupted: { key: 'interrupted', label: '已中断（可继续处理）', tone: 'retry' },
  failed: { key: 'failed', label: '执行失败', tone: 'retry' },
}

export function weeklyStatusVisual(status?: string | null): WeeklyStatusVisual {
  if (!status) {
    return { key: 'unknown', label: '状态未返回', tone: 'unknown' }
  }
  return STATUS[status] || { key: status, label: `状态：${status}`, tone: 'unknown' }
}

export const WEEKLY_STEP_LABELS: Record<string, string> = {
  diet_recent: '饮食记录',
  exercise_recent: '运动记录',
  body_trend: '体征记录',
  verify_period: '区间核验',
  summarize: '周期摘要',
}

const STEP_STATUS: Record<string, string> = {
  succeeded: '已完成',
  failed: '失败',
  pending: '未执行',
}

const ERROR_CODE_TEXT: Record<string, string> = {
  fetch_failed: '取数失败',
  window_mismatch: '区间不一致',
}

export function weeklyStepLabel(stepId: string): string {
  return WEEKLY_STEP_LABELS[stepId] || stepId
}

export function weeklyStepStatusText(step: WeeklyStepView): string {
  const status = step.status || ''
  const base = STEP_STATUS[status] || (status ? `状态：${status}` : '状态未返回')
  if (step.error_code) {
    return `${base}（${ERROR_CODE_TEXT[step.error_code] || step.error_code}）`
  }
  return base
}

/** 取数真的失败（有 error_code 或 status=failed）；与"未执行"分开。 */
export function failedSteps(run: WeeklyRunView | null | undefined): WeeklyStepView[] {
  return (run?.steps || []).filter(step => step.status === 'failed' || !!step.error_code)
}

/** 还没跑到的步骤（服务端返回 pending），不是失败。 */
export function pendingSteps(run: WeeklyRunView | null | undefined): WeeklyStepView[] {
  return (run?.steps || []).filter(step => step.status === 'pending')
}

/**
 * 缺项：取数失败的来源。给出"是哪个源失败"而不是笼统"无记录"。
 */
export function missingSources(run: WeeklyRunView | null | undefined): WeeklyStepView[] {
  return failedSteps(run).filter(step => step.step_id !== 'verify_period' && step.step_id !== 'summarize')
}

/**
 * 数据质量：服务端 `result.data_quality` 的原值 → 展示文本。
 *
 * <p>"数据源失败"与"确认无记录"必须分开：前者是没取到数据（不等于没记录），
 * 后者是取到了、确实为 0 天记录（不等于没进食）。</p>
 */
export function dataQualityVisual(dataQuality?: string | null): { label: string; note: string } | null {
  switch (dataQuality) {
    case 'fetch_failed':
      return { label: '数据源失败', note: '未取到数据不等于没有记录；请继续处理，补齐后再看结论。' }
    case 'no_records':
      return { label: '确认无记录', note: '已取到数据，本期 0 天有记录；未记录不等于未进食。' }
    case 'partial':
      return { label: '部分记录', note: '只覆盖已记录的天数，未记录日不插值、不补 0。' }
    case 'complete':
      return { label: '完整周期', note: '本期记录覆盖完整周期。' }
    case 'unknown':
      return { label: '覆盖范围未知', note: '未取到可核对的覆盖范围，不做整周判断。' }
    default:
      return null
  }
}

/** 区间文本：只用服务端 period 字段。 */
export function periodText(period?: WeeklyPeriod | null): string {
  if (!period) {
    return '区间未返回'
  }
  const since = period.since || '未返回'
  const until = period.until || '未返回'
  const days = period.window_days != null ? ` · ${period.window_days} 天` : ''
  const tz = period.timezone ? ` · ${period.timezone}` : ''
  return `${since} 至 ${until}${days}${tz}`
}

/**
 * 覆盖天数：`recorded_days` 为 null 表示"未知"，不能写成 0。
 */
export function coverageText(coverage?: WeeklyCoverage | null): string {
  if (!coverage) {
    return '覆盖天数未返回'
  }
  const window = coverage.window_days
  if (coverage.recorded_days == null) {
    return `覆盖天数未知（窗口 ${window ?? '未返回'} 天）`
  }
  const known = coverage.calorie_known_days
  const head = `${coverage.recorded_days}/${window ?? '未返回'} 天有饮食记录`
  return known != null ? `${head} · 热量完整 ${known} 天` : head
}

/** 服务端给的覆盖说明优先；没有就明确说没有，不自己总结。 */
export function statementText(run: WeeklyRunView | null | undefined): string {
  return run?.result?.coverage?.statement || ''
}

export type WeeklyFailureKind = 'denied' | 'revoked' | 'expired' | 'not_found' | 'unavailable' | 'invalid' | 'other'

export interface WeeklyFailure {
  kind: WeeklyFailureKind
  text: string
  /** 撤权/无权时旧结果不可再用，调用方应清掉本地展示 */
  clearResult: boolean
}

/**
 * 周报请求失败 → 可展示原因 + 是否应清除旧结果。
 *
 * <p>用后端 errorCode 判别，不靠 HTTP 文案猜：
 * 404 `RUN_NOT_FOUND` / `DELEGATION_NOT_FOUND` 都是"不存在或无权"的同构响应；
 * 403 `RELATION_REVOKED` 是代管已撤权。</p>
 */
export function weeklyFailure(error: unknown): WeeklyFailure {
  const code = errorCodeOf(error) || ''
  const status = (error as { response?: { status?: number } } | null)?.response?.status
  if (code === 'RELATION_REVOKED') {
    return {
      kind: 'revoked',
      text: '代管授权已撤销，不再显示这个任务的结果。如需继续，请让本人重新确认授权。',
      clearResult: true,
    }
  }
  if (code === 'DELEGATION_EXPIRED') {
    return { kind: 'expired', text: '代管授权已过期，无法继续查看这个任务。', clearResult: true }
  }
  if (code === 'ACTION_NOT_IN_SCOPE') {
    return { kind: 'denied', text: '当前代管授权不包含该操作，无法查看这个任务。', clearResult: true }
  }
  if (code === 'RUN_NOT_FOUND' || code === 'DELEGATION_NOT_FOUND' || status === 404) {
    return {
      kind: 'not_found',
      text: '任务不存在或无权访问：切换账号或撤销代管后，旧任务不会继续展示。',
      clearResult: true,
    }
  }
  if (code === 'AI_SERVICE_UNAVAILABLE' || code === 'AUTH_CHECK_UNAVAILABLE' || status === 503) {
    return { kind: 'unavailable', text: '周报服务暂不可用，请稍后再试；任务本身没有被删除。', clearResult: false }
  }
  if (code === 'WEEKLY_PERIOD_INVALID' || code === 'WEEKLY_REQUEST_INVALID' || status === 400) {
    const message = (error as { response?: { data?: { message?: string } } } | null)?.response?.data?.message
    return { kind: 'invalid', text: message || '请求参数不被接受，请检查时区与截止日。', clearResult: false }
  }
  const message = (error as { response?: { data?: { message?: string } } } | null)?.response?.data?.message
    || (error as { message?: string } | null)?.message
  return { kind: 'other', text: message || '周报请求失败，请稍后重试。', clearResult: false }
}

/** "继续处理"只在服务端明确给出可恢复状态时出现。 */
export function canRecover(run: WeeklyRunView | null | undefined): boolean {
  if (!run) return false
  return run.status === 'needs_retry' || run.status === 'failed' || run.status === 'interrupted'
}
