import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DietRunDrawer from '@/components/agent-office/DietRunDrawer.vue'
import { fetchDietRun, recoverDietRun, type DietRunView } from '@/api/personalDiet'
import { bumpIdentityGeneration } from '@/utils/storage'

vi.mock('@/api/personalDiet', () => ({ fetchDietRun: vi.fn(), recoverDietRun: vi.fn() }))

function runView(run_id: string, status: string): DietRunView {
  return {
    run_id, status, workflow_id: 'personal_diet_record_v1',
    display_state: status === 'failed' ? 'failed' : 'nutrition_ready',
    message: run_id,
    steps: [{ step_id: 'nutrition', status: status === 'failed' ? 'failed' : 'completed' }],
  }
}

function mountDrawer(runId: string) {
  return mount(DietRunDrawer, {
    props: { runId },
    global: { stubs: { ElDrawer: { template: '<div><slot /></div>' }, RouterLink: true } },
  })
}

describe('DietRunDrawer', () => {
  beforeEach(() => vi.resetAllMocks())

  it('reads and recovers the selected run only', async () => {
    vi.mocked(fetchDietRun).mockResolvedValue(runView('selected', 'failed'))
    vi.mocked(recoverDietRun).mockResolvedValue(runView('selected', 'succeeded'))
    const wrapper = mountDrawer('selected')
    try {
      await flushPromises()
      expect(fetchDietRun).toHaveBeenCalledWith('selected')
      expect(wrapper.text()).toContain('量衡')
      const recover = wrapper.findAll('button').find(b => b.text() === '恢复任务')
      expect(recover).toBeDefined()
      await recover!.trigger('click')
      await flushPromises()
      expect(recoverDietRun).toHaveBeenCalledWith('selected')
      expect(wrapper.text()).toContain('已完成')
    } finally {
      wrapper.unmount()
    }
  })

  it('discards a late response after the active identity changes', async () => {
    let resolve!: (value: DietRunView) => void
    vi.mocked(fetchDietRun).mockReturnValue(new Promise(done => { resolve = done }))
    const wrapper = mountDrawer('old-account-run')
    try {
      bumpIdentityGeneration()
      resolve(runView('old-account-run', 'succeeded'))
      await flushPromises()
      expect(wrapper.emitted('close')).toHaveLength(1)
      expect(wrapper.text()).not.toContain('old-account-run')
    } finally {
      wrapper.unmount()
    }
  })
})
