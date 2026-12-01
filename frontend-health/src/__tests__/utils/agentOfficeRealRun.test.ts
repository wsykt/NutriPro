import { describe, expect, it } from 'vitest'
import {
  blockersOf,
  formatEvidenceRef,
  formatLimits,
  formatTimestamp,
  latestStepsById,
  realStateForAgent,
  runStateVisual,
  stepStateVisual,
} from '@/features/agent-office/realRun'
import type { WorkflowRunStepView, WorkflowRunView } from '@/api/teamWorkflow'

function run(overrides: Partial<WorkflowRunView>): WorkflowRunView {
  return {
    run_id: 'run-1',
    workflow_id: 'article_candidate_v1',
    status: 'succeeded',
    display_state: 'candidate',
    ...overrides,
  }
}

function step(overrides: Partial<WorkflowRunStepView>): WorkflowRunStepView {
  return {
    step_id: 'research',
    role_id: 'research',
    revision: 1,
    status: 'succeeded',
    state: 'completed',
    ...overrides,
  }
}

describe('办公室真实状态映射', () => {
  it('四态与 interrupted 各自有不同标签和色调', () => {
    const visuals = ['candidate', 'pending_review', 'partial', 'failed', 'interrupted'].map(state => runStateVisual(run({ display_state: state })))
    expect(visuals.map(item => item.label)).toHaveLength(5)
    expect(new Set(visuals.map(item => item.label)).size).toBe(5)
    expect(new Set(visuals.map(item => item.tone)).size).toBe(5)
    expect(visuals.some(item => item.label.includes('成功'))).toBe(false)
  })

  it('缺 display_state 时不把 succeeded 猜成候选或成功', () => {
    const visual = runStateVisual(run({ display_state: '', status: 'succeeded' }))
    expect(visual.key).toBe('unknown')
    expect(visual.label).toBe('状态未知')
  })

  it('步骤 succeeded 也要按 state 区分，不一律当成功', () => {
    expect(stepStateVisual(step({ state: 'completed_with_blockers' }))).toMatchObject({ short: '有阻断', tone: 'pending' })
    expect(stepStateVisual(step({ state: 'partial' }))).toMatchObject({ short: '部分完成', tone: 'partial' })
    expect(stepStateVisual(step({ state: 'completed' }))).toMatchObject({ short: '已完成', tone: 'done' })
    expect(stepStateVisual(step({ status: 'failed', state: null }))).toMatchObject({ short: '失败', tone: 'failed' })
    expect(stepStateVisual(null)).toMatchObject({ short: '未开始', tone: 'unknown' })
  })

  it('同一步骤多条记录取 revision 最大的一条', () => {
    const latest = latestStepsById(run({
      steps: [
        step({ revision: 1, state: 'partial' }),
        step({ revision: 3, state: 'completed' }),
        step({ step_id: 'writing', role_id: 'writing', revision: 2, state: 'completed' }),
      ],
    }))
    expect(latest.research.revision).toBe(3)
    expect(latest.research.state).toBe('completed')
    expect(latest.writing.revision).toBe(2)
  })

  it('非内容角色明确无真实记录，预算与证据不编造', () => {
    const visual = realStateForAgent(run({ steps: [] }), 'personal.nutrition')
    expect(visual.short).toBe('无真实记录')
    expect(formatLimits(null)).toBe('服务端未返回预算上限')
    expect(formatLimits({ workflow_id: 'w', steps: [], enabled: true, limits: { max_calls: 20, max_tokens: 216000 } }))
      .toBe('调用 ≤ 20 · token ≤ 216000')
    expect(formatEvidenceRef({ ref_id: 'src-9' })).toBe('src-9')
    expect(blockersOf(run({ blockers: [{ code: 'HARD', message: '缺证据' }, 'raw'] })))
      .toEqual([{ code: 'HARD', message: '缺证据' }, { code: 'BLOCKER', message: 'raw' }])
  })

  it('Unix 秒时间戳转成可读 UTC，缺失或非法时不猜时间', () => {
    expect(formatTimestamp(1794837691.4369655)).toBe('2026-11-16 14:01:31 UTC')
    expect(formatTimestamp('1794837691.4369655')).toBe('2026-11-16 14:01:31 UTC')
    expect(formatTimestamp(1794837691436)).toBe('2026-11-16 14:01:31 UTC')
    expect(formatTimestamp('2026-11-16T13:21:31Z')).toBe('2026-11-16 13:21:31 UTC')
    expect(formatTimestamp(null)).toBe('未返回')
    expect(formatTimestamp('not-a-time')).toBe('无法解析：not-a-time')
  })
})
