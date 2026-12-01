import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createRouter, createWebHistory } from 'vue-router'
import StarCrumbs from '@/components/StarCrumbs.vue'
import { BookOpen, Newspaper } from 'lucide-vue-next'

/**
 * 星轨面包屑组件契约测试。
 *
 * 这个组件是 5 个视图（AiConsult/Articles/RecipeLibrary/FoodInput/FoodSearch）
 * 各自内联实现收敛后的唯一入口。收敛类改动最容易踩的坑是"统一时顺手改掉了
 * 某一处的原有行为"，所以这里把每处视图原本的差异全部钉成断言：
 *
 * - 默认不压缩（flex-shrink:0）、FoodInput/FoodSearch 传 allow-shrink 才压缩
 * - 默认无右边距、AiConsult 传 margin-right="6px" 才有
 * - 默认窄屏不隐藏、Articles/RecipeLibrary 传 hide-on-mobile 才隐藏
 * - hub-group 决定跳 /dashboard/hub 时带的 query
 */
type CrumbsProps = Record<string, unknown> & {
  hubLabel: string
  leafLabel: string
}

function mountCrumbs(props: CrumbsProps) {
  const router = createRouter({
    history: createWebHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div/>' } }],
  })
  const push = vi.spyOn(router, 'push')
  const wrapper = mount(StarCrumbs, {
    props,
    global: { plugins: [router] },
  })
  return { wrapper, push }
}

const BASE = { hubLabel: '知识中心', leafLabel: 'AI 咨询' }

describe('StarCrumbs 结构与路由', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('渲染三级节点：首页 / 中转站 / 当前页', () => {
    const { wrapper } = mountCrumbs(BASE)
    const nodes = wrapper.findAll('.crumb-node')
    expect(nodes).toHaveLength(3)
    expect(nodes[0].text()).toContain('首页')
    expect(nodes[1].text()).toContain('知识中心')
    expect(nodes[2].text()).toContain('AI 咨询')
  })

  it('只有前两级可点，当前页是纯文本（不可点的 hot 节点）', () => {
    const { wrapper } = mountCrumbs(BASE)
    const nodes = wrapper.findAll('.crumb-node')
    expect(nodes[0].element.tagName).toBe('BUTTON')
    expect(nodes[1].element.tagName).toBe('BUTTON')
    expect(nodes[2].element.tagName).toBe('SPAN')
    expect(nodes[2].classes()).toContain('hot')
  })

  it('点首页跳 /dashboard/home', async () => {
    const { wrapper, push } = mountCrumbs(BASE)
    await wrapper.findAll('.crumb-node')[0].trigger('click')
    expect(push).toHaveBeenCalledWith('/dashboard/home')
  })

  it('点中转站按 hub-group 跳 /dashboard/hub?group=xxx', async () => {
    const { wrapper, push } = mountCrumbs({ ...BASE, hubGroup: 'recipe' })
    await wrapper.findAll('.crumb-node')[1].trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/dashboard/hub', query: { group: 'recipe' } })
  })

  it('无 hub-group 时中转站跳 /dashboard/hub（不带 query）', async () => {
    const { wrapper, push } = mountCrumbs(BASE)
    await wrapper.findAll('.crumb-node')[1].trigger('click')
    expect(push).toHaveBeenCalledWith({ path: '/dashboard/hub' })
  })

  it('默认图标是 BookOpen，也可被覆盖', () => {
    const def = mountCrumbs(BASE).wrapper
    expect(def.findComponent(BookOpen).exists()).toBe(true)
    expect(def.html()).toContain('lucide-book-open')

    const custom = mountCrumbs({
      ...BASE,
      hubIcon: Newspaper,
      leafIcon: BookOpen,
    }).wrapper
    expect(custom.findComponent(Newspaper).exists()).toBe(true)
    expect(custom.findComponent(BookOpen).exists()).toBe(true)
  })
})

describe('StarCrumbs 布局变体（收敛时逐处保留的原有差异）', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('默认 flex-shrink:0（AiConsult/Articles/RecipeLibrary 原行为）', () => {
    const { wrapper } = mountCrumbs(BASE)
    expect(wrapper.find('.star-crumbs').attributes('style')).toContain('flex-shrink: 0')
    expect(wrapper.classes()).not.toContain('is-hidden-mobile')
  })

  it('allow-shrink 时改为可压缩（FoodInput/FoodSearch 原行为）', () => {
    const { wrapper } = mountCrumbs({ ...BASE, allowShrink: true })
    expect(wrapper.find('.star-crumbs').attributes('style')).toContain('flex-shrink: 1')
  })

  it('默认无右边距；margin-right 传值才生效（AiConsult 原本 6px）', () => {
    expect(mountCrumbs(BASE).wrapper.find('.star-crumbs').attributes('style'))
      .not.toContain('margin-right')
    expect(mountCrumbs({ ...BASE, marginRight: '6px' }).wrapper
      .find('.star-crumbs').attributes('style')).toContain('margin-right: 6px')
  })

  it('默认窄屏不隐藏；hide-on-mobile 才挂隐藏类（Articles/RecipeLibrary 原行为）', () => {
    expect(mountCrumbs(BASE).wrapper.classes()).not.toContain('is-hidden-mobile')
    expect(mountCrumbs({ ...BASE, hideOnMobile: true }).wrapper.classes())
      .toContain('is-hidden-mobile')
  })
})
