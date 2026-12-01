import { mount, flushPromises } from '@vue/test-utils'
import { describe, it, expect, vi, afterEach } from 'vitest'
import DemoFoods from '@/views/demo/DemoFoods.vue'

const state = vi.hoisted(() => ({ route: { query: {}, fullPath: '/demo/foods' }, replace: vi.fn() }))
vi.mock('vue-router', () => ({ useRoute: () => state.route, useRouter: () => ({ replace: state.replace }) }))
afterEach(() => vi.unstubAllGlobals())

describe('数据库食物目录', () => {
  it('按分页展示真实响应，缺失值不显示成零，筛选写入网址', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ code: 200, data: {
      items: [{ foodId: 8, foodName: '数据库食物', foodCategory: '奶类', calorie: null, protein: 3 }],
      categories: ['奶类'], total: 25, totalPages: 2, page: 0
    } }) })))
    const wrapper = mount(DemoFoods)
    await flushPromises()
    expect(wrapper.get('.card').attributes('href')).toBe('#/demo/food/8')
    expect(wrapper.get('.energy').text()).toContain('—')
    await wrapper.get('input[type="search"]').setValue(' 牛奶 ')
    await wrapper.get('form').trigger('submit')
    expect(state.replace).toHaveBeenCalledWith({ path: '/demo/foods', query: { q: '牛奶', category: undefined, page: undefined } })
    wrapper.unmount()
  })

  it('服务业务错误时显示重试，不生成占位食物', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ code: 503, message: '服务暂不可用' }) })))
    const wrapper = mount(DemoFoods)
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('服务暂不可用')
    expect(wrapper.findAll('.card')).toHaveLength(0)
    wrapper.unmount()
  })
  it('刷新失败清除旧数量，恢复后再展示当前数量', async () => {
    let fail = false
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => fail
      ? { code: 503, message: '服务中断' }
      : { code: 200, data: { items: [{ foodId: 8, foodName: '真实食物' }], categories: [], total: 25, totalPages: 2, page: 0 } } })))
    const wrapper = mount(DemoFoods)
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toContain('共 25 条')
    fail = true
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toBe('食物数量暂不可用')
    expect(wrapper.findAll('.card')).toHaveLength(0)
    fail = false
    await wrapper.get('[role="alert"] button').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toContain('共 25 条')
    wrapper.unmount()
  })

})
