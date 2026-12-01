import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, afterEach, it, expect, vi } from 'vitest'
import AdminArticleManager from '@/views/admin/AdminArticleManager.vue'
import { api } from '@/api'
import { useGenerationTask } from '@/composables/useGenerationTask'

/**
 * 管理端长任务状态/取消接线（docs/215 缺口 2）。
 *
 * 读超时只说明"Java 没收到响应"，不等于"AI 没执行"。
 * 前端必须能按同一个 generationId 查真实状态、必要时取消，
 * 而不是把超时直接当失败让用户重新生成（会重复付费）。
 */

vi.mock('@/api/demoFood', () => ({
  fetchFoodCatalog: vi.fn(async () => ({ total: 0, items: [] })),
}))

vi.mock('@/api', () => ({
  api: {
    article: {
      list: vi.fn(async () => [{ id: 74, title: '已发布文章', status: 'published' }]),
      candidates: vi.fn(async () => []),
      generateCandidate: vi.fn(),
      generationStatus: vi.fn(),
      cancelGeneration: vi.fn(),
    },
  },
}))

const ARTICLE_ID = 74

function timeoutFailure() {
  return {
    response: {
      data: {
        code: 504,
        errorCode: 'GENERATION_TIMEOUT',
        message: 'AI 生成超过等待上限，任务可能仍在执行',
      },
    },
  }
}

function audienceFailure(errorCode = 'ARTICLE_AUDIENCE_CONFLICT') {
  return { response: { data: { errorCode, message: '题目与原文受众需要核对' } } }
}

async function openPanelAndGenerate() {
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  useGenerationTask().clear(ARTICLE_ID)
})

afterEach(() => {
  useGenerationTask().clear(ARTICLE_ID)
})

it('读超时后保留任务，可查到 AI 已完成并提示重试保存', async () => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce(timeoutFailure())
  vi.mocked(api.article.generationStatus).mockResolvedValueOnce({ status: 'succeeded' })

  const wrapper = await openPanelAndGenerate()
  expect(wrapper.find('[data-test="generation-status"]').exists()).toBe(true)
  expect(wrapper.text()).toContain('服务端可能仍在处理或已保存结果')

  await wrapper.findAll('button').find((b) => b.text() === '查询状态')!.trigger('click')
  await flushPromises()

  expect(vi.mocked(api.article.generationStatus)).toHaveBeenCalledWith(ARTICLE_ID, expect.any(String))
  expect(wrapper.text()).toContain('AI 已完成')
  wrapper.unmount()
})

it('浏览器断线时保留原任务，并提示可查证保存结果', async () => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce(
    Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' }),
  )
  const wrapper = await openPanelAndGenerate()
  try {
    expect(useGenerationTask().get(ARTICLE_ID)).not.toBeNull()
    expect(wrapper.find('[data-test="generation-status"]').text()).toContain('服务端可能仍在处理或已保存结果')
    expect(wrapper.find('[role="alert"]').text()).toContain('未收到服务端响应')
    expect(wrapper.find('[role="alert"]').text()).not.toContain('Network Error')
  } finally {
    wrapper.unmount()
  }
})

it('取消成功后才清任务，并提示结果不会写回', async () => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce(timeoutFailure())
  vi.mocked(api.article.cancelGeneration).mockResolvedValueOnce({ status: 'cancelled' })

  const wrapper = await openPanelAndGenerate()
  await wrapper.findAll('button').find((b) => b.text() === '取消生成')!.trigger('click')
  await flushPromises()

  expect(wrapper.find('[data-test="pending-generation"]').exists()).toBe(false)
  expect(useGenerationTask().get(ARTICLE_ID)).toBeNull()
  expect(wrapper.text()).toContain('已取消本次生成')
  wrapper.unmount()
})

it('AI 已完成时取消不生效，保留任务供重试保存', async () => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce(timeoutFailure())
  vi.mocked(api.article.cancelGeneration).mockResolvedValueOnce({ status: 'succeeded' })

  const wrapper = await openPanelAndGenerate()
  await wrapper.findAll('button').find((b) => b.text() === '取消生成')!.trigger('click')
  await flushPromises()

  expect(wrapper.find('[data-test="pending-generation"]').exists()).toBe(true)
  expect(useGenerationTask().get(ARTICLE_ID)).not.toBeNull()
  expect(wrapper.text()).toContain('取消未生效')
  wrapper.unmount()
})

it.each([
  ['ARTICLE_AUDIENCE_CONFLICT', '人群冲突'],
  ['ARTICLE_AUDIENCE_UNCLEAR', '需要确认人群'],
  ['ARTICLE_AUDIENCE_NOT_DECLARED', '缺少目标人群'],
])('候选遇到 %s 时保留原稿并清除待重试任务', async (code, label) => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce(audienceFailure(code))
  const wrapper = await openPanelAndGenerate()
  try {
    expect(wrapper.text()).toContain(label)
    expect(wrapper.text()).toContain('请先核对原文的题目和目标人群')
    expect(wrapper.find('[data-test="pending-generation"]').exists()).toBe(false)
    expect(useGenerationTask().get(ARTICLE_ID)).toBeNull()
    expect(vi.mocked(api.article.generateCandidate)).toHaveBeenCalledTimes(1)
  } finally {
    wrapper.unmount()
  }
})

it('人群门禁已拒绝后，迟到的进行中状态不会重启轮询', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  let rejectGeneration!: (reason: unknown) => void
  let resolveStatus!: (status: { status: string }) => void
  vi.mocked(api.article.generateCandidate).mockReturnValueOnce(
    new Promise((_resolve, reject) => { rejectGeneration = reject }),
  )
  vi.mocked(api.article.generationStatus).mockReturnValueOnce(
    new Promise(resolve => { resolveStatus = resolve }),
  )
  const wrapper = await openPanelAndGenerate()
  try {
    await vi.advanceTimersByTimeAsync(5000)
    expect(vi.mocked(api.article.generationStatus)).toHaveBeenCalledTimes(1)
    rejectGeneration(audienceFailure())
    await flushPromises()
    resolveStatus({ status: 'running' })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(5000)
    expect(wrapper.text()).not.toContain('AI 仍在生成')
    expect(useGenerationTask().get(ARTICLE_ID)).toBeNull()
    expect(vi.mocked(api.article.generationStatus)).toHaveBeenCalledTimes(1)
  } finally {
    wrapper.unmount()
    vi.useRealTimers()
  }
})
