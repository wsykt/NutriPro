import { describe, expect, it } from 'vitest'
import {
  canRecover,
  coverageText,
  dataQualityVisual,
  failedSteps,
  missingSources,
  periodText,
  pendingSteps,
  statementText,
  weeklyFailure,
  weeklyStatusVisual,
  weeklyStepStatusText,
} from '@/features/agent-office/weeklyRun'
import type { WeeklyRunView } from '@/api/personalWeekly'

function run(overrides: Partial<WeeklyRunView> = {}): WeeklyRunView {
  return {
    run_id: 'r1',
    workflow_id: 'personal_weekly_report',
    status: 'succeeded',
    period: { since: '2026-11-23', until: '2026-11-29', window_days: 7, timezone: 'Asia/Shanghai' },
    steps: [
      { step_id: 'diet_recent', status: 'succeeded', error_code: null },
      { step_id: 'exercise_recent', status: 'succeeded', error_code: null },
      { step_id: 'body_trend', status: 'succeeded', error_code: null },
      { step_id: 'verify_period', status: 'succeeded', error_code: null },
      { step_id: 'summarize', status: 'succeeded', error_code: null },
    ],
    result: {
      data_quality: 'no_records',
      coverage: { window_days: 7, recorded_days: 0, calorie_known_days: 0, statement: '7 天均无饮食记录' },
      report: { summary: '报告正文', limitations: ['未记录日未按 0 计入。'] },
    },
    ...overrides,
  }
}

function errorWith(status: number, errorCode: string, message = '') {
  return { response: { status, data: { errorCode, message } } }
}

describe('weeklyRun 状态映射', () => {
  it('needs_retry 与 succeeded 分开，未返回时不猜成功', () => {
    expect(weeklyStatusVisual('succeeded')).toMatchObject({ label: '已完成', tone: 'done' })
    expect(weeklyStatusVisual('needs_retry').tone).toBe('retry')
    expect(weeklyStatusVisual(undefined)).toMatchObject({ label: '状态未返回', tone: 'unknown' })
    expect(weeklyStatusVisual('something_new')).toMatchObject({ label: '状态：something_new', tone: 'unknown' })
  })

  it('数据源失败与确认无记录文案不同', () => {
    const failed = dataQualityVisual('fetch_failed')
    const none = dataQualityVisual('no_records')
    expect(failed?.label).toBe('数据源失败')
    expect(failed?.note).toContain('不等于没有记录')
    expect(none?.label).toBe('确认无记录')
    expect(none?.note).toContain('不等于未进食')
    expect(dataQualityVisual(null)).toBeNull()
  })

  it('缺项只算取数来源，不把区间核验/摘要当成数据源', () => {
    const r = run({
      steps: [
        { step_id: 'diet_recent', status: 'failed', error_code: 'fetch_failed' },
        { step_id: 'exercise_recent', status: 'failed', error_code: 'window_mismatch' },
        { step_id: 'body_trend', status: 'pending' },
        { step_id: 'verify_period', status: 'pending' },
        { step_id: 'summarize', status: 'failed', error_code: 'fetch_failed' },
      ],
    })
    expect(failedSteps(r).map(s => s.step_id)).toEqual(['diet_recent', 'exercise_recent', 'summarize'])
    expect(missingSources(r).map(s => s.step_id)).toEqual(['diet_recent', 'exercise_recent'])
    expect(pendingSteps(r).map(s => s.step_id)).toEqual(['body_trend', 'verify_period'])
    expect(weeklyStepStatusText(r.steps![0])).toBe('失败（取数失败）')
  })

  it('覆盖天数未知不写成 0', () => {
    expect(coverageText({ window_days: 7, recorded_days: null })).toBe('覆盖天数未知（窗口 7 天）')
    expect(coverageText({ window_days: 7, recorded_days: 4, calorie_known_days: 3 })).toBe('4/7 天有饮食记录 · 热量完整 3 天')
    expect(coverageText(null)).toBe('覆盖天数未返回')
  })

  it('区间与声明文本原样来自服务端', () => {
    expect(periodText(run().period)).toBe('2026-11-23 至 2026-11-29 · 7 天 · Asia/Shanghai')
    expect(periodText(null)).toBe('区间未返回')
    expect(statementText(run())).toBe('7 天均无饮食记录')
    expect(statementText(null)).toBe('')
  })

  it('只有服务端明确给出可恢复状态才允许继续处理', () => {
    expect(canRecover(run({ status: 'needs_retry' }))).toBe(true)
    expect(canRecover(run({ status: 'succeeded' }))).toBe(false)
    expect(canRecover(null)).toBe(false)
  })
})

describe('weeklyFailure 失败归类', () => {
  it('撤权与越权都要清掉旧结果', () => {
    const revoked = weeklyFailure(errorWith(403, 'RELATION_REVOKED'))
    expect(revoked.kind).toBe('revoked')
    expect(revoked.clearResult).toBe(true)
    expect(revoked.text).toContain('撤销')

    const notFound = weeklyFailure(errorWith(404, 'RUN_NOT_FOUND'))
    expect(notFound.kind).toBe('not_found')
    expect(notFound.clearResult).toBe(true)

    const foreignRelation = weeklyFailure(errorWith(404, 'DELEGATION_NOT_FOUND'))
    expect(foreignRelation.clearResult).toBe(true)
  })

  it('服务不可用不清结果，并说明任务未被删除', () => {
    const unavailable = weeklyFailure(errorWith(503, 'AI_SERVICE_UNAVAILABLE'))
    expect(unavailable.kind).toBe('unavailable')
    expect(unavailable.clearResult).toBe(false)
    expect(unavailable.text).toContain('没有被删除')
  })

  it('参数被拒时用服务端原文，不自己编原因', () => {
    const invalid = weeklyFailure(errorWith(400, 'WEEKLY_PERIOD_INVALID', '统计截止日必须是过去的日期，并能覆盖完整七天'))
    expect(invalid.kind).toBe('invalid')
    expect(invalid.text).toBe('统计截止日必须是过去的日期，并能覆盖完整七天')
    expect(invalid.clearResult).toBe(false)
  })
})
