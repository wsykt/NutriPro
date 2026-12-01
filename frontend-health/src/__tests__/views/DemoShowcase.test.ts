import { mount, flushPromises } from '@vue/test-utils'
import { describe, it, expect, vi, afterEach } from 'vitest'
import DemoShowcase from '@/views/DemoShowcase.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
afterEach(() => vi.unstubAllGlobals())

describe('真实数据展厅', () => {
  it('菜谱失败时保留可用文章，刷新后恢复', async () => {
    let failed = true
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url === '/api/recipes' && failed) throw new Error('offline')
      const data = url === '/api/articles' ? [{ id: 74, topic: '蛋白质试点', title: '蛋白质试点', topicGroupId: 'pilot', lengthType: 'medium', category: '运动营养', audience: '健身人群' }] : []
      return { ok: true, json: async () => data }
    }))
    const wrapper = mount(DemoShowcase)
    await flushPromises()
    expect(wrapper.text()).toContain('蛋白质试点')
    expect(wrapper.text()).toContain('菜谱读取失败')
    failed = false
    await wrapper.get('.connection-strip button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('菜谱读取失败')
    expect(wrapper.text()).toContain('数据已同步')
    wrapper.unmount()
  })
})
