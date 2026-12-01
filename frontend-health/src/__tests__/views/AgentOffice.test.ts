import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import AgentOffice from '@/views/dashboard/AgentOffice.vue'
import OfficeScene from '@/components/agent-office/OfficeScene.vue'
import { OFFICE_AGENTS } from '@/features/agent-office/catalog'
import { fetchStepContext, fetchWorkflowCatalog, fetchWorkflowRun, type WorkflowCatalogView, type WorkflowRunView, type WorkflowStepContextView } from '@/api/teamWorkflow'
import { setCurrentUserId } from '@/utils/storage'

vi.mock('@/api/teamWorkflow', async importOriginal => {
  const actual = await importOriginal<typeof import('@/api/teamWorkflow')>()
  return { ...actual, fetchWorkflowCatalog: vi.fn(), fetchWorkflowRun: vi.fn(), fetchStepContext: vi.fn() }
})

let wrapper: VueWrapper | undefined
beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('matchMedia', () => ({ matches: false }))
  vi.mocked(fetchWorkflowCatalog).mockReset()
  vi.mocked(fetchWorkflowRun).mockReset()
  vi.mocked(fetchStepContext).mockReset()
  vi.mocked(fetchStepContext).mockResolvedValue(stepContextFixture('verification'))
  sessionStorage.clear()
  localStorage.clear()
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; vi.useRealTimers(); vi.unstubAllGlobals() })
function create() { wrapper = mount(AgentOffice, { global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } } }); return wrapper }
function createReal(runId = 'run-1') {
  wrapper = mount(AgentOffice, {
    props: { demoOnly: false, runId },
    global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
  })
  return wrapper
}

describe('桌面 Agent 办公室', () => {
  it('总览只显示中央知衡桌宠，四房不显示成员，并明确演示状态', () => {
    const view = create()
    expect(OFFICE_AGENTS).toHaveLength(21)
    expect(view.findAll('.room-portal')).toHaveLength(4)
    expect(view.findAll('.central-chief')).toHaveLength(1)
    expect(view.findAll('.pet')).toHaveLength(1)
    expect(view.findAll('.desk')).toHaveLength(1)
    expect(view.findAll('.room-portal img')).toHaveLength(0)
    expect(view.text()).toContain('动作与任务状态均为演示')
    expect(view.text()).toContain('生产角色与任务尚未连接')
  })
  it('点击桌宠后切换该角色上下文，资料不是隐藏推理', async () => {
    const view = create()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await view.get('button[aria-label="织文，科普写作，查看任务上下文"]').trigger('click')
    expect(view.get('.identity-name').text()).toContain('织文')
    expect(view.get('.inspector').text()).toContain('固定交互夹具')
    expect(view.get('.inspector').text()).toContain('不展示隐藏推理')
  })
  it('下一步仅推进演示并让目标角色走到工作状态', async () => {
    const view = create()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await view.get('.next-control').trigger('click')
    expect(view.get('.identity-name').text()).toContain('织文')
    expect(view.get('button[aria-label="织文，科普写作，查看任务上下文"]').classes()).toContain('walking')
    await vi.advanceTimersByTimeAsync(1801)
    expect(view.get('button[aria-label="织文，科普写作，查看任务上下文"]').classes()).toContain('working')
  })
  it('演示到待审即停止，重置回到知衡，不显示发布成功', async () => {
    const view = create()
    await view.get('.next-control').trigger('click')
    await view.get('.next-control').trigger('click')
    await view.get('.next-control').trigger('click')
    expect(view.get('.next-control').attributes('disabled')).toBeDefined()
    expect(view.get('.inspector').text()).toContain('等待人工审阅')
    await view.get('.reset-control').trigger('click')
    expect(view.get('.identity-name').text()).toContain('知衡')
    expect(view.text()).not.toContain('发布成功')
  })
  it('播放可暂停，卸载后清理全部定时器', async () => {
    const view = create()
    await view.get('.play-control').trigger('click')
    expect(view.get('.play-control').text()).toContain('暂停')
    await view.get('.play-control').trigger('click')
    const before = view.get('.flow-note').text()
    await vi.advanceTimersByTimeAsync(7000)
    expect(view.get('.flow-note').text()).toBe(before)
    view.unmount(); wrapper = undefined
    expect(vi.getTimerCount()).toBe(0)
  })
  it('分组与搜索不改动场景任务，找不到成员时显示空态', async () => {
    const view = create()
    const personal = view.findAll('.filter-tabs button').find(b => b.text() === '个人')!
    await personal.trigger('click')
    expect(view.findAll('.roster-grid button')).toHaveLength(9)
    await view.get('input[aria-label="搜索 Agent"]').setValue('不存在的成员')
    expect(view.text()).toContain('没有找到匹配的成员')
    expect(view.findAll('.pet')).toHaveLength(1)
  })
  it('证据页如实显示未连接，不编造来源页码', async () => {
    const view = create()
    await view.findAll('[role="tab"]').find(b => b.text() === '证据')!.trigger('click')
    expect(view.get('.inspector').text()).toContain('还没有连接真实证据包')
    expect(view.get('.inspector').text()).not.toMatch(/#p\d|PMID:\s*\d/)
  })
  it('系统减少动态效果时默认关闭桌宠动态', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    const view = create()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await nextTick()
    expect((view.get('.motion-toggle input').element as HTMLInputElement).checked).toBe(false)
    expect(view.get('.pet').classes()).toContain('still')
  })
})

// ---------------- 真实任务接线（只读） ----------------

function catalogFixture(enabled: boolean): WorkflowCatalogView {
  return {
    workflows: [{
      workflow_id: 'article_candidate_v1',
      group: 'content',
      steps: [
        { step_id: 'research', role_id: 'research' },
        { step_id: 'writing', role_id: 'writing' },
        { step_id: 'verification', role_id: 'verification' },
      ],
      limits: { max_model_calls: 6, max_cost_cny: 0.5 },
      enabled,
    }],
    enabled: enabled ? ['article_candidate_v1'] : [],
    source: 'NUTRIPRO_WORKFLOWS_ENABLED',
  }
}

function runFixture(displayState: string): WorkflowRunView {
  const status = displayState === 'pending_review'
    ? 'waiting_review'
    : displayState === 'interrupted' || displayState === 'failed' ? displayState : 'succeeded'
  return {
    run_id: 'run-1',
    workflow_id: 'article_candidate_v1',
    status,
    display_state: displayState,
    stage: 'verification',
    revision_count: 1,
    evidence_refs: ['src-1'],
    blockers: [{ code: 'HARD_CLAIM', message: '结论缺少直接证据' }],
    updated_at: '2026-11-16T10:00:00Z',
    steps: [
      { step_id: 'research', role_id: 'research', revision: 1, status: 'succeeded', state: 'completed' },
      { step_id: 'writing', role_id: 'writing', revision: 1, status: 'succeeded', state: 'completed' },
      {
        step_id: 'verification',
        role_id: 'verification',
        revision: 1,
        status: displayState === 'failed' ? 'failed' : 'succeeded',
        state: displayState === 'pending_review' ? 'completed_with_blockers' : 'completed',
        task_id: 'task-v',
        error_code: displayState === 'failed' ? 'TASK_FAILED' : null,
      },
    ],
    candidate: { chars: 1200, verification: { state: 'completed_with_blockers', artifact_valid: false, summary: '存在 1 条硬阻断' } },
    review: null,
  }
}

function stepContextFixture(stepId: string, fingerprint = 'fp-verification'): WorkflowStepContextView {
  return {
    schema: 'team_step_context_v1',
    run_id: 'run-1',
    workflow_id: 'article_candidate_v1',
    step_id: stepId,
    role_id: stepId,
    revision: 1,
    revision_count: 1,
    status: 'succeeded',
    state: 'completed_with_blockers',
    projected_at: '2026-11-16T10:00:05Z',
    input: {
      fingerprint,
      goal: { topic: '早餐蛋白', group: '成年人', persona: '温和' },
      subject: { subject_id: 7, profile_version: 'p-2', access: 'owner' },
      versions: { workflow_version: 'w-1', profile_version: 'p-2', rule_version: 'r-3', plan_digest: 'digest-1' },
    },
    evidence: {
      pack_id: 'pack-1',
      evidence_version: 'v1',
      chart_digest: 'chart-abc',
      status: 'ready',
      expected_version: 'v1',
      version_mismatch: false,
      counts: { items: 0 },
      items: [],
      items_available: true,
      plan_refs: [],
      revoked_refs: [],
      visibility: 'resolved',
      source: 'pack_file',
    },
    missing: [{ code: 'CLAIM_UNSUPPORTED', message: '结论缺少直接证据', stage: null }],
    dependencies: [{ step_id: 'writing', status: 'succeeded', state: 'completed', revision: 1, task_id: 'task-w', summary: { chars: 1200 } }],
    budget: {
      limits: { max_tokens: 4000, max_calls: 3 },
      declared_step_tokens: 800,
      chain: {},
      usage: { status: 'unavailable', tokens: null, reason: '账本无该 task 记录' },
    },
  }
}

async function openVerification(view: VueWrapper): Promise<void> {
  await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
  await view.get('button[aria-label="明察，论断核查，查看任务上下文"]').trigger('click')
  await flushPromises()
}

describe('Agent 办公室 · 真实任务只读接线', () => {
  beforeEach(() => { vi.useRealTimers() })

  it('公开演示页不请求真实接口，仍标注为演示', () => {
    const view = create()
    expect(fetchWorkflowCatalog).not.toHaveBeenCalled()
    expect(fetchWorkflowRun).not.toHaveBeenCalled()
    expect(view.text()).toContain('动作与任务状态均为演示')
    expect(view.find('.source-switch').exists()).toBe(false)
  })

  it('工作流关闭时显示未启用与 WORKFLOW_DISABLED，不拉 run 也不填演示', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(false))
    const view = createReal()
    await flushPromises()
    expect(fetchWorkflowCatalog).toHaveBeenCalledTimes(1)
    expect(fetchWorkflowRun).not.toHaveBeenCalled()
    expect(view.text()).toContain('工作流未启用')
    expect(view.text()).toContain('WORKFLOW_DISABLED')
    expect(view.text()).not.toContain('早餐科普文章候选')
    expect(view.text()).not.toContain('动作与任务状态均为演示')
    expect(view.text()).toContain('真实模型调用')
    expect(view.text()).toContain('服务端未返回调用数')
  })

  it('目录读取失败时保留真实错误码，不用演示数据兜底', async () => {
    vi.mocked(fetchWorkflowCatalog).mockRejectedValue({
      errorCode: 'AI_SERVICE_UNAVAILABLE',
      message: '工作流服务暂不可用',
      response: { status: 503 },
    })
    const view = createReal()
    await flushPromises()
    expect(view.text()).toContain('读取工作流目录失败')
    expect(view.text()).toContain('AI_SERVICE_UNAVAILABLE')
    expect(view.text()).not.toContain('早餐科普文章候选')
  })

  it('没有 run_id 时如实空白，不展示演示任务', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    const view = createReal('')
    await flushPromises()
    expect(fetchWorkflowRun).not.toHaveBeenCalled()
    expect(view.text()).toContain('还没有读取真实 run')
    expect(view.text()).toContain('未提供 run_id')
    expect(view.text()).not.toContain('早餐科普文章候选')
  })

  it('run 读取失败时显示服务端错误码', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockRejectedValue({
      biz: { errorCode: 'RUN_NOT_FOUND', message: '工作流不存在或无权访问' },
      response: { status: 404 },
    })
    const view = createReal()
    await flushPromises()
    expect(view.text()).toContain('读取真实 run 失败')
    expect(view.text()).toContain('RUN_NOT_FOUND')
    expect(view.text()).not.toContain('早餐科普文章候选')
  })

  it.each([
    ['candidate', '候选已生成', '候选待审', 'candidate'],
    ['pending_review', '核查存在硬阻断', '待人工复核', 'pending'],
    ['partial', '部分内容已交付', '部分完成', 'partial'],
    ['failed', '工作流执行失败', '执行失败', 'failed'],
    ['interrupted', '工作流执行中断', '已中断', 'interrupted'],
  ])('真实状态 %s 单独渲染为 %s', async (displayState, fullLabel, shortLabel, tone) => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture(displayState))
    const view = createReal()
    await flushPromises()
    expect(fetchWorkflowRun).toHaveBeenCalledWith('run-1')
    expect(view.get('.real-state').text()).toContain(fullLabel)
    expect(view.get('.real-state').text()).toContain(shortLabel)
    expect(view.get('.real-state').classes()).toContain(`tone-${tone}`)
    expect(view.text()).not.toContain('发布成功')
  })

  it('刷新后按持久化的 run_id 重新读取，而不是只靠内存', async () => {
    setCurrentUserId(7)
    sessionStorage.setItem('agent-office:last-run-id:7', 'run-saved')
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('candidate'))
    const view = createReal('')
    await flushPromises()
    expect(fetchWorkflowRun).toHaveBeenCalledWith('run-saved')
    expect(view.get('.real-state').text()).toContain('候选已生成')
  })

  it('真实模式不出现提交、确认、恢复等写入口', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('candidate'))
    const view = createReal()
    await flushPromises()
    const labels = view.findAll('button').map(button => button.text().trim())
    expect(labels.some(label => ['提交', '确认', '恢复', '批准', '发布'].includes(label))).toBe(false)
    expect(view.text()).toContain('只读投影 · 不提交、不确认、不恢复')
  })

  it('检查器标注真实 run，并区分未映射角色与真实证据', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('pending_review'))
    const view = createReal()
    await flushPromises()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await view.get('button[aria-label="明察，论断核查，查看任务上下文"]').trigger('click')
    expect(view.get('.inspector').text()).toContain('真实 run')
    expect(view.get('.inspector').text()).toContain('数据来自服务端工作流的只读投影')
    expect(view.get('.inspector').text()).not.toContain('固定交互夹具')
    await view.findAll('[role="tab"]').find(button => button.text() === '证据')!.trigger('click')
    expect(view.get('.inspector').text()).toContain('src-1')
    expect(view.get('.inspector').text()).toContain('HARD_CLAIM')
    expect(view.get('.inspector').text()).toContain('存在 1 条硬阻断')
    await view.findAll('.room-nav button').find(b => b.text().includes('个人服务站'))!.trigger('click')
    await view.get('button[aria-label="量衡，营养分析，查看任务上下文"]').trigger('click')
    expect(view.get('.inspector').text()).toContain('没有对应的真实工作流步骤')
  })

  it('选中角色读取该步骤真实上下文：输入版本、证据版本、缺失项与未返回用量', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('pending_review'))
    const view = createReal()
    await flushPromises()
    await openVerification(view)
    expect(fetchStepContext).toHaveBeenCalledWith('run-1', 'verification')
    const text = view.get('.inspector').text()
    expect(text).toContain('team_step_context_v1')
    expect(text).toContain('fp-verification')
    expect(text).toContain('早餐蛋白')
    expect(text).toContain('pack-1')
    expect(text).toContain('chart-abc')
    expect(text).toContain('证据条目为空')
    expect(text).toContain('CLAIM_UNSUPPORTED')
    expect(text).toContain('结论缺少直接证据')
    expect(text).toContain('task-w')
    expect(text).toContain('服务端未返回')
    expect(text).not.toContain('0 tokens')
  })

  it('证据撤回与版本失效在页面上明确可见，并显示读取时间', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('pending_review'))
    const fixture = stepContextFixture('verification')
    fixture.evidence = {
      ...fixture.evidence!,
      expected_version: 'v1',
      evidence_version: 'v2',
      version_mismatch: true,
      revoked_refs: ['src-9'],
    }
    vi.mocked(fetchStepContext).mockResolvedValue(fixture)
    const view = createReal()
    await flushPromises()
    await openVerification(view)
    const text = view.get('.inspector').text()
    expect(text).toContain('与期望版本不一致')
    expect(text).toContain('src-9')
    expect(text).toContain('当前授权不可见')
    expect(text).toContain('2026-11-16 10:00:05')
  })

  it('步骤上下文读取失败时显示服务端错误码，不用演示上下文补齐', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('candidate'))
    vi.mocked(fetchStepContext).mockRejectedValue({
      biz: { errorCode: 'RUN_NOT_FOUND', message: '工作流不存在或无权访问' },
      response: { status: 404 },
    })
    const view = createReal()
    await flushPromises()
    await openVerification(view)
    const text = view.get('.inspector').text()
    expect(text).toContain('步骤上下文读取失败')
    expect(text).toContain('RUN_NOT_FOUND')
    expect(text).not.toContain('fp-verification')
    expect(text).not.toContain('固定交互夹具')
  })

  it.each(['failed', 'partial'])('run 为 %s 时仍可读取并展示步骤上下文', async displayState => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture(displayState))
    vi.mocked(fetchStepContext).mockResolvedValue(stepContextFixture('verification', `fp-${displayState}`))
    const view = createReal()
    await flushPromises()
    await openVerification(view)
    expect(fetchStepContext).toHaveBeenCalledWith('run-1', 'verification')
    expect(view.get('.inspector').text()).toContain(`fp-${displayState}`)
  })

  it('切换角色后旧步骤上下文响应不会覆盖新选择', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('pending_review'))
    let resolveWriting: (value: WorkflowStepContextView) => void = () => {}
    const writingPending = new Promise<WorkflowStepContextView>(resolve => { resolveWriting = resolve })
    vi.mocked(fetchStepContext).mockImplementation((_runId, stepId) => (
      stepId === 'writing' ? writingPending : Promise.resolve(stepContextFixture('verification', 'fp-verification'))
    ))
    const view = createReal()
    await flushPromises()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await view.get('button[aria-label="织文，科普写作，查看任务上下文"]').trigger('click')
    await flushPromises()
    await view.get('button[aria-label="明察，论断核查，查看任务上下文"]').trigger('click')
    await flushPromises()
    expect(view.get('.inspector').text()).toContain('fp-verification')
    resolveWriting(stepContextFixture('writing', 'fp-writing'))
    await flushPromises()
    expect(view.get('.inspector').text()).toContain('fp-verification')
    expect(view.get('.inspector').text()).not.toContain('fp-writing')
  })

  it('切换账号后清空步骤上下文，旧响应不能回填', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('pending_review'))
    let resolveLate: (value: WorkflowStepContextView) => void = () => {}
    vi.mocked(fetchStepContext).mockReturnValue(new Promise(resolve => { resolveLate = resolve }))
    const view = createReal()
    await flushPromises()
    await openVerification(view)
    vi.mocked(fetchWorkflowRun).mockRejectedValue({
      biz: { errorCode: 'RUN_NOT_FOUND', message: '工作流不存在或无权访问' },
      response: { status: 404 },
    })
    setCurrentUserId(202)
    await flushPromises()
    resolveLate(stepContextFixture('verification', 'fp-late'))
    await flushPromises()
    expect(view.get('.inspector').text()).not.toContain('fp-late')
  })

  it('没有步骤记录的角色不请求上下文，明确标注接口未提供', async () => {
    vi.mocked(fetchWorkflowCatalog).mockResolvedValue(catalogFixture(true))
    vi.mocked(fetchWorkflowRun).mockResolvedValue(runFixture('candidate'))
    const view = createReal()
    await flushPromises()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await flushPromises()
    const before = vi.mocked(fetchStepContext).mock.calls.length
    await view.findAll('.room-nav button').find(b => b.text().includes('个人服务站'))!.trigger('click')
    await view.get('button[aria-label="量衡，营养分析，查看任务上下文"]').trigger('click')
    await flushPromises()
    expect(vi.mocked(fetchStepContext).mock.calls.length).toBe(before)
    expect(view.get('.inspector').text()).toContain('接口未提供')
  })
})

// Overview has no character images: enter a room to render its desktop pets.
describe('中央知衡与四房总览', () => {
  it('四房环绕中央知衡，仅中央显示桌宠', () => {
    const view = create()
    expect(view.findAll('.overview-map .room-portal')).toHaveLength(4)
    expect(view.get('.central-chief').text()).toContain('知衡')
    expect(view.findAll('.overview-map .room-portal img')).toHaveLength(0)
    expect(view.findAll('.pet')).toHaveLength(1)
    expect(view.findAll('.hub-link')).toHaveLength(4)
    expect(view.findAll('.flow-arrow')).toHaveLength(8)
    expect(view.findAll('.hub-link.is-working')).toHaveLength(1)
    expect(view.get('.hub-link.is-working').attributes('data-room')).toBe('content')
  })
  it('进入房间才显示大尺寸桌宠，返回总览后移除图片', async () => {
    const view = create()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    expect(view.findAll('.room')).toHaveLength(1)
    expect(view.findAll('.pet')).toHaveLength(3)
    expect(view.get('.room .pet').attributes('style')).toContain('--pet-width: 202px')
    expect(view.get('.pet img').attributes('src')).toBe('/agent-office/upstream/DSniang1.png')
    await view.get('.return-overview').trigger('click')
    expect(view.findAll('.room-portal')).toHaveLength(4)
    expect(view.findAll('.pet')).toHaveLength(1)
    expect(view.findAll('.room-portal img')).toHaveLength(0)
  })
  it('单房间查看时从名册选择别组角色，自动转到其所在房间', async () => {
    const view = create()
    await view.get('button[aria-label="进入内容工坊放大查看"]').trigger('click')
    await view.findAll('.roster-grid button').find(b => b.text().includes('周笺'))!.trigger('click')
    expect(view.findAll('.room')).toHaveLength(1)
    expect(view.get('.room').attributes('aria-label')).toBe('个人服务站')
    expect(view.get('.identity-name').text()).toContain('周笺')
  })
  it('中心知衡可查看上下文，关掉动态后连线停止动画', async () => {
    const view = create()
    await view.get('.central-chief .pet').trigger('click')
    expect(view.get('.identity-name').text()).toContain('知衡')
    await view.get('.motion-toggle input').setValue(false)
    expect(view.get('.overview-map').classes()).toContain('motion-off')
  })
  it('真实模式只为running点亮箭头，不把待审或完成显示成工作中', async () => {
    wrapper = mount(OfficeScene, { props: { selectedId: 'chief', activeId: 'content.research', animated: true, positions: {}, sourceMode: 'real', statusTones: { 'content.research': 'pending' } } })
    expect(wrapper.findAll('.hub-link.is-working')).toHaveLength(0)
    await wrapper.setProps({ statusTones: { 'content.research': 'running' } })
    expect(wrapper.findAll('.hub-link.is-working')).toHaveLength(1)
    await wrapper.setProps({ statusTones: { 'content.research': 'done' } })
    expect(wrapper.findAll('.hub-link.is-working')).toHaveLength(0)
  })
})
