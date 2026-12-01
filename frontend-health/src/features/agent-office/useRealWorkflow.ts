import { shallowRef } from 'vue'
import {
  fetchStepContext,
  fetchWorkflowCatalog,
  fetchWorkflowRun,
  toWorkflowError,
  type WorkflowCatalogView,
  type WorkflowRequestError,
  type WorkflowRunView,
  type WorkflowStepContextView,
} from '@/api/teamWorkflow'

/**
 * 真实工作流只读状态。
 *
 * <p>只做 GET；不提供提交、确认、恢复。请求带序号，切换身份或重复刷新时
 * 旧响应不会覆盖新状态。</p>
 */
export function useRealWorkflow() {
  const catalog = shallowRef<WorkflowCatalogView | null>(null)
  const run = shallowRef<WorkflowRunView | null>(null)
  const catalogError = shallowRef<WorkflowRequestError | null>(null)
  const runError = shallowRef<WorkflowRequestError | null>(null)
  const loadingCatalog = shallowRef(false)
  const loadingRun = shallowRef(false)
  const stepContext = shallowRef<WorkflowStepContextView | null>(null)
  const stepContextError = shallowRef<WorkflowRequestError | null>(null)
  const loadingStepContext = shallowRef(false)

  let catalogSeq = 0
  let runSeq = 0
  let stepContextSeq = 0

  async function loadCatalog(): Promise<boolean> {
    const seq = ++catalogSeq
    loadingCatalog.value = true
    catalogError.value = null
    try {
      const data = await fetchWorkflowCatalog()
      if (seq !== catalogSeq) {
        return false
      }
      catalog.value = data
      return true
    } catch (error) {
      if (seq !== catalogSeq) {
        return false
      }
      catalog.value = null
      catalogError.value = toWorkflowError(error)
      return false
    } finally {
      if (seq === catalogSeq) {
        loadingCatalog.value = false
      }
    }
  }

  async function loadRun(runId: string): Promise<boolean> {
    if (!runId) {
      return false
    }
    const seq = ++runSeq
    loadingRun.value = true
    runError.value = null
    try {
      const data = await fetchWorkflowRun(runId)
      if (seq !== runSeq) {
        return false
      }
      run.value = data
      return true
    } catch (error) {
      if (seq !== runSeq) {
        return false
      }
      run.value = null
      runError.value = toWorkflowError(error)
      return false
    } finally {
      if (seq === runSeq) {
        loadingRun.value = false
      }
    }
  }

  /**
   * 读取单个步骤的真实上下文。
   *
   * <p>失败时保留错误码，不用空对象冒充"没有上下文"；run/step 不存在与无权访问
   * 都是同一个 404，页面显示服务端原因而不是自己猜。</p>
   */
  async function loadStepContext(runId: string, stepId: string): Promise<boolean> {
    if (!runId || !stepId) {
      return false
    }
    const seq = ++stepContextSeq
    loadingStepContext.value = true
    stepContextError.value = null
    stepContext.value = null
    try {
      const data = await fetchStepContext(runId, stepId)
      if (seq !== stepContextSeq) {
        return false
      }
      stepContext.value = data
      return true
    } catch (error) {
      if (seq !== stepContextSeq) {
        return false
      }
      stepContext.value = null
      stepContextError.value = toWorkflowError(error)
      return false
    } finally {
      if (seq === stepContextSeq) {
        loadingStepContext.value = false
      }
    }
  }

  /** 清空步骤上下文（切换角色/run/来源时调用），并让旧响应失效。 */
  function resetStepContext(): void {
    stepContextSeq++
    stepContext.value = null
    stepContextError.value = null
    loadingStepContext.value = false
  }

  /** 清空 run，但保留目录：工作流关闭时不能继续展示旧 run 冒充"正在跑"。 */
  function resetRun(): void {
    runSeq++
    resetStepContext()
    run.value = null
    runError.value = null
    loadingRun.value = false
  }

  /** 清空全部真实数据（切换来源或账号时使用）。 */
  function reset(): void {
    catalogSeq++
    resetRun()
    catalog.value = null
    catalogError.value = null
    loadingCatalog.value = false
  }

  return {
    catalog,
    run,
    catalogError,
    runError,
    loadingCatalog,
    loadingRun,
    stepContext,
    stepContextError,
    loadingStepContext,
    loadCatalog,
    loadRun,
    loadStepContext,
    resetStepContext,
    resetRun,
    reset,
  }
}
