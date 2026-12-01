import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import WhalePet from '@/components/agent-office/WhalePet.vue'
import { OFFICE_AGENTS } from '@/features/agent-office/catalog'

// sourceMode 必须显式声明：组件缺省（undefined）按"真实模式"处理，
// 避免演示态在没接线时伪造出"工作中/待命"。演示态测试要自己写明 demo。
const base = { agent: OFFICE_AGENTS[0], sourceMode: 'demo' as const, position: { x: 0, y: 0, motion: 'idle' as const, flip: false }, selected: false, active: false, animated: true }
describe('办公室工作气泡', () => {
  it('待命也显示气泡并标明演示', () => {
    const view = mount(WhalePet, { props: base })
    expect(view.get('.bubble-status').text()).toBe('待命')
    expect(view.get('.bubble-source').text()).toBe('演示')
    view.unmount()
  })
  it('闲逛动作不构成正在工作', () => {
    const view = mount(WhalePet, { props: { ...base, position: { ...base.position, motion: 'walking' } } })
    expect(view.get('.work-bubble').attributes('data-state')).toBe('idle')
    view.unmount()
  })
  it('关闭动画不改变等待人工审阅状态', async () => {
    const view = mount(WhalePet, { props: { ...base, active: true, statusTone: 'pending', statusLabel: '等待人工审阅' } })
    await view.setProps({ animated: false })
    expect(view.classes()).toContain('still')
    expect(view.get('.bubble-status').text()).toBe('等待人工审阅')
    view.unmount()
  })
  it('真实状态未读取时不能因中央角色 active 而显示工作中', () => {
    const view = mount(WhalePet, { props: { ...base, sourceMode: 'real', active: true } })
    expect(view.get('.bubble-source').text()).toBe('真实')
    expect(view.get('.work-bubble').attributes('data-state')).toBe('unknown')
    expect(view.text()).not.toContain('工作中')
    view.unmount()
  })
  it.each([['done', '已完成'], ['failed', '执行失败'], ['pending', '有阻断'], ['interrupted', '已中断'], ['candidate', '候选待审']])('保留真实 %s 的明确语义', (statusTone, statusLabel) => {
    const view = mount(WhalePet, { props: { ...base, sourceMode: 'real', statusTone, statusLabel } })
    expect(view.get('.bubble-status').text()).toBe(statusLabel)
    expect(view.find('.work-dots').exists()).toBe(false)
    view.unmount()
  })
  it('运行气泡有工作点，点击仍然打开角色上下文', async () => {
    const view = mount(WhalePet, { props: { ...base, sourceMode: 'real', statusTone: 'running', statusLabel: '运行中' } })
    expect(view.findAll('.work-dots b')).toHaveLength(3)
    await view.trigger('click')
    expect(view.emitted('select')).toEqual([[base.agent.id]])
    view.unmount()
  })
})
