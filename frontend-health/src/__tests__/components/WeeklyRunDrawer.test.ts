import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WeeklyRunDrawer from '@/components/agent-office/WeeklyRunDrawer.vue'
import {
  addWeeklyNote,
  fetchWeeklyRun,
  recoverWeeklyRun,
  type WeeklyNoteResult,
  type WeeklyRunView,
} from '@/api/personalWeekly'
import { bumpIdentityGeneration } from '@/utils/storage'

vi.mock('@/api/personalWeekly', () => ({
  addWeeklyNote: vi.fn(),
  fetchWeeklyRun: vi.fn(),
  recoverWeeklyRun: vi.fn(),
}))

function runView(overrides: Partial<WeeklyRunView> = {}): WeeklyRunView {
  return {
    run_id: 'weekly-run-1',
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
      coverage: { window_days: 7, recorded_days: 0, calorie_known_days: 0, statement: '本周 7 天均无饮食记录' },
      report: { summary: '确定性模板报告正文', limitations: ['未记录日未按 0 计入。'] },
    },
    ...overrides,
  }
}

function errorWith(status: number, errorCode: string, message = '') {
  return { response: { status, data: { errorCode, message } } }
}

function mountDrawer(props: { runId: string; relationId?: number | null }) {
  return mount(WeeklyRunDrawer, {
    props,
    global: {
      stubs: { ElDrawer: { template: '<div><slot /></div>' }, RouterLink: true },
    },
  })
}

describe('WeeklyRunDrawer', () => {
  beforeEach(() => vi.resetAllMocks())

  it('按 run_id 读取，展示区间/覆盖天数/缺项/阶段/报告入口', async () => {
    vi.mocked(fetchWeeklyRun).mockResolvedValue(runView())
    const wrapper = mountDrawer({ runId: 'weekly-run-1' })
    try {
      await flushPromises()
      expect(fetchWeeklyRun).toHaveBeenCalledWith('weekly-run-1', null)
      const text = wrapper.text()
      expect(text).toContain('weekly-run-1')
      expect(text).toContain('2026-11-23 至 2026-11-29')
      expect(text).toContain('0/7 天有饮食记录')
      expect(text).toContain('确认无记录')
      expect(text).toContain('服务端未返回取数失败的来源')
      expect(text).toContain('周期摘要')
      expect(text).toContain('确定性模板报告正文')
      expect(text).toContain('未记录日未按 0 计入。')
    } finally {
      wrapper.unmount()
    }
  })

  it('数据源失败时列出缺项，继续处理沿用原 run_id', async () => {
    vi.mocked(fetchWeeklyRun).mockResolvedValue(runView({
      status: 'needs_retry',
      steps: [
        { step_id: 'diet_recent', status: 'succeeded', error_code: null },
        { step_id: 'exercise_recent', status: 'failed', error_code: 'fetch_failed' },
        { step_id: 'body_trend', status: 'succeeded', error_code: null },
        { step_id: 'verify_period', status: 'pending', error_code: null },
        { step_id: 'summarize', status: 'pending', error_code: null },
      ],
      result: { data_quality: 'fetch_failed', coverage: null, report: null },
    }))
    vi.mocked(recoverWeeklyRun).mockResolvedValue(runView({ status: 'succeeded' }))
    const wrapper = mountDrawer({ runId: 'weekly-run-1' })
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('需继续处理')
      expect(wrapper.text()).toContain('取数失败')
      expect(wrapper.text()).toContain('数据源失败')
      expect(wrapper.text()).not.toContain('确认无记录')

      const recover = wrapper.findAll('button').find(b => b.text() === '继续处理')
      expect(recover).toBeDefined()
      await recover!.trigger('click')
      await flushPromises()
      expect(recoverWeeklyRun).toHaveBeenCalledWith('weekly-run-1', null)
      expect(wrapper.text()).toContain('已完成')
      expect(wrapper.emitted('updated')).toBeTruthy()
    } finally {
      wrapper.unmount()
    }
  })

  it('代管入口带 relationId 读取', async () => {
    vi.mocked(fetchWeeklyRun).mockResolvedValue(runView())
    const wrapper = mountDrawer({ runId: 'ward-run', relationId: 7 })
    try {
      await flushPromises()
      expect(fetchWeeklyRun).toHaveBeenCalledWith('ward-run', 7)
    } finally {
      wrapper.unmount()
    }
  })

  it('无权限时提示并清掉旧结果', async () => {
    vi.mocked(fetchWeeklyRun).mockRejectedValue(errorWith(404, 'RUN_NOT_FOUND'))
    const wrapper = mountDrawer({ runId: 'other-account-run' })
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('任务不存在或无权访问')
      expect(wrapper.text()).not.toContain('确定性模板报告正文')
    } finally {
      wrapper.unmount()
    }
  })

  it('撤权后提示并清掉不可访问的旧结果', async () => {
    vi.mocked(fetchWeeklyRun).mockResolvedValueOnce(runView({ run_id: 'ward-run' }))
    const wrapper = mountDrawer({ runId: 'ward-run', relationId: 3 })
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('确定性模板报告正文')

      vi.mocked(fetchWeeklyRun).mockRejectedValueOnce(errorWith(403, 'RELATION_REVOKED'))
      const refresh = wrapper.findAll('button').find(b => b.text() === '刷新状态')
      await refresh!.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('代管授权已撤销')
      expect(wrapper.text()).not.toContain('确定性模板报告正文')
      expect(wrapper.text()).not.toContain('ward-run')
    } finally {
      wrapper.unmount()
    }
  })

  it('周报补充提交后展示待确认候选与来源 run_id', async () => {
    vi.mocked(fetchWeeklyRun).mockResolvedValue(runView())
    const noted: WeeklyNoteResult = {
      run_id: 'weekly-run-1',
      workflow_id: 'personal_weekly_report',
      memory_candidates: { stored: 1, candidate_ids: ['cand-1'], refused: '' },
    }
    vi.mocked(addWeeklyNote).mockResolvedValue(noted)
    const wrapper = mountDrawer({ runId: 'weekly-run-1' })
    try {
      await flushPromises()
      const textarea = wrapper.find('textarea')
      expect(textarea.exists()).toBe(true)
      await textarea.setValue('最近改成晚上不吃主食')
      const submit = wrapper.findAll('button').find(b => b.text() === '提交补充')
      await submit!.trigger('click')
      await flushPromises()

      expect(addWeeklyNote).toHaveBeenCalledWith(
        'weekly-run-1', '最近改成晚上不吃主食', null)
      const text = wrapper.text()
      expect(text).toContain('已生成 1 条待确认记忆候选')
      expect(text).toContain('周报任务 weekly-run-1（周报编辑）')
      expect(text).toContain('cand-1')
      expect(wrapper.emitted('noted')?.[0]?.[0]).toEqual(noted)
    } finally {
      wrapper.unmount()
    }
  })

  it('未完成/需继续处理的周报不显示补充入口', async () => {
    vi.mocked(fetchWeeklyRun).mockResolvedValue(runView({
      status: 'needs_retry',
      result: null,
      steps: [
        { step_id: 'diet_recent', status: 'failed', error_code: 'fetch_failed' },
      ],
    }))
    const wrapper = mountDrawer({ runId: 'weekly-run-1' })
    try {
      await flushPromises()
      expect(wrapper.find('textarea').exists()).toBe(false)
      expect(wrapper.text()).not.toContain('提交补充')
    } finally {
      wrapper.unmount()
    }
  })

  it('切换身份时丢弃迟到响应并关闭抽屉', async () => {
    let resolve!: (value: WeeklyRunView) => void
    vi.mocked(fetchWeeklyRun).mockReturnValue(new Promise(done => { resolve = done }))
    const wrapper = mountDrawer({ runId: 'old-identity-run' })
    try {
      bumpIdentityGeneration()
      resolve(runView({ run_id: 'old-identity-run' }))
      await flushPromises()
      expect(wrapper.emitted('close')).toHaveLength(1)
      expect(wrapper.text()).not.toContain('old-identity-run')
    } finally {
      wrapper.unmount()
    }
  })
})
