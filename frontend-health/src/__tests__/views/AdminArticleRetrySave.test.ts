import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, afterEach, it, expect, vi } from 'vitest'
import AdminArticleManager from '@/views/admin/AdminArticleManager.vue'
import { api } from '@/api'
import { fetchFoodCatalog } from '@/api/demoFood'
import { useGenerationTask } from '@/composables/useGenerationTask'

/**
 * 前端"重试保存"接线（docs/142）。
 *
 * 后端能做到"重试不重新调模型"，前提是**请求带着原 generationId**。
 * 前端如果不带，后端只会当成一次新生成，老老实实再跑一遍模型 ——
 * 用户以为在重试，实际在重复付费。
 *
 * 这组用例钉的就是这件事：按钮背后发的到底是哪个 id。
 */

vi.mock('@/api/demoFood', () => ({
  fetchFoodCatalog: vi.fn(async () => ({
    total: 1,
    items: [{ foodId: 4, foodName: '牛奶（生鲜）', foodCategory: '乳类' }],
  })),
}))

vi.mock('@/api', () => ({
  api: {
    article: {
      list: vi.fn(async () => [{ id: 74, title: '已发布文章', status: 'published' }]),
      candidates: vi.fn(async () => []),
      reviewCandidate: vi.fn(),
      update: vi.fn(),
      stageCandidate: vi.fn(),
  candidateChart: vi.fn(async () => ({ charts: [], chartCount: 0 })), 
      publishCandidate: vi.fn(),
      generateCandidate: vi.fn(),
    },
  },
}))

const ARTICLE_ID = 74

function saveFailure() {
  return {
    response: {
      data: {
        code: 500,
        errorCode: 'CANDIDATE_SAVE_FAILED',
        message: '候选保存失败，生成产物已保留',
      },
    },
  }
}

async function openPanel() {
  const wrapper = mount(AdminArticleManager)
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === '候选稿')!.trigger('click')
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  // 组件之间共享同一个 composable 单例，逐个清掉，避免用例互相影响
  useGenerationTask().clear(ARTICLE_ID)
})

afterEach(() => {
  useGenerationTask().clear(ARTICLE_ID)
})

it('保存失败后出现「重试保存」，重试带的是同一个 generationId', async () => {
  vi.mocked(api.article.generateCandidate)
    .mockRejectedValueOnce(saveFailure())
    .mockResolvedValueOnce({ id: 9, status: 'pending_review' } as any)

  const wrapper = await openPanel()
  await wrapper.findAll('button').find((b) => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()

  // 失败后必须给出"可以复用产物"的入口
  const retryBlock = wrapper.find('[data-test="pending-generation"]')
  expect(retryBlock.exists()).toBe(true)
  expect(retryBlock.text()).toContain('已有产物时，同一任务会复用该产物')

  const firstCall = vi.mocked(api.article.generateCandidate).mock.calls[0]
  const secondGenId = firstCall[2]
  expect(secondGenId, '前端必须自己生成任务 ID').toBeTruthy()

  await wrapper.findAll('button').find((b) => b.text() === '使用同一任务重试')!.trigger('click')
  await flushPromises()

  const calls = vi.mocked(api.article.generateCandidate).mock.calls
  expect(calls).toHaveLength(2)
  // 核心断言：重试用**同一个 id**，且**同一组食物**
  expect(calls[1][2]).toBe(secondGenId)
  expect(calls[1][1]).toEqual(calls[0][1])
  wrapper.unmount()
})

it('成功后清掉未收尾任务，重试入口消失', async () => {
  vi.mocked(api.article.generateCandidate)
    .mockRejectedValueOnce(saveFailure())
    .mockResolvedValueOnce({ id: 9, status: 'pending_review' } as any)

  const wrapper = await openPanel()
  await wrapper.findAll('button').find((b) => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === '使用同一任务重试')!.trigger('click')
  await flushPromises()

  expect(wrapper.find('[data-test="pending-generation"]').exists()).toBe(false)
  expect(useGenerationTask().get(ARTICLE_ID)).toBeNull()
  wrapper.unmount()
})

it('食物选择变了就不给重试入口，只允许重新生成', async () => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce(saveFailure())

  const wrapper = await openPanel()
  await wrapper.findAll('button').find((b) => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()
  expect(wrapper.find('[data-test="pending-generation"]').exists()).toBe(true)

  // 改选择：选一个食物，旧任务的输入就对不上了
  await wrapper.get('[aria-label="搜索图表食物"]').setValue('牛奶')
  await wrapper.get('.candidate-food-search').trigger('submit')
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text().startsWith('+ 牛奶'))!.trigger('click')
  await flushPromises()

  expect(wrapper.findAll('button').some((b) => b.text() === '使用同一任务重试')).toBe(false)
  expect(wrapper.find('[data-test="pending-generation"]').text()).toContain('食物选择已变化')
  wrapper.unmount()
})

it('输入冲突类错误直接清掉任务，不让人反复撞同一个错', async () => {
  vi.mocked(api.article.generateCandidate).mockRejectedValueOnce({
    response: {
      data: {
        code: 409,
        errorCode: 'GENERATION_CONFLICT',
        message: '同一 generationId 的生成输入已变化',
      },
    },
  })

  const wrapper = await openPanel()
  await wrapper.findAll('button').find((b) => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()

  expect(wrapper.find('[data-test="pending-generation"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('输入已变化')
  wrapper.unmount()
})

it('重新生成会换一个新的 generationId（不是复用旧的）', async () => {
  vi.mocked(api.article.generateCandidate)
    .mockRejectedValueOnce(saveFailure())
    .mockRejectedValueOnce(saveFailure())

  const wrapper = await openPanel()
  await wrapper.findAll('button').find((b) => b.text() === '生成这篇的待审候选')!.trigger('click')
  await flushPromises()
  await wrapper
    .findAll('button')
    .find((b) => b.text() === '重新生成（新任务，会再次调用模型）')!
    .trigger('click')
  await flushPromises()

  const calls = vi.mocked(api.article.generateCandidate).mock.calls
  expect(calls).toHaveLength(2)
  expect(calls[1][2]).toBeTruthy()
  expect(calls[1][2]).not.toBe(calls[0][2])
  wrapper.unmount()
})
