/**
 * 执行状态（降级标记）的持有者（docs/121）。
 *
 * 为什么要有这个 composable
 * ------------------------
 * 之前 `api/index.ts` 里是：
 *
 *     let lastExecution: ExecutionState | null = null
 *     export function getLastExecution() { return lastExecution }
 *
 * 这是 `vue-best-practices` 明确点名的反模式（references/state-management.md
 * "Avoid Exporting Mutable Module State"）：**一个模块级单例，后一个请求覆盖前一个**。
 * 具体后果：
 *   - 并发两个请求，先回来的被后回来的覆盖 → 提示显示错
 *   - 切会话后仍读到上一个会话的降级状态 → 串状态
 *   - 历史重新打开时没有"当时的执行方式" → 只能靠正文里那句话猜
 *
 * 改法按 skill 的建议：
 *   - 用 **singleton composable**（SPA 无 SSR，不需要 Pinia）
 *   - 状态**按 conversationId 分键**，不是一个全局值
 *   - 对外只读（`readonly`），改只能走 `record()` / `clear()`
 *
 * 仍然是模块级状态 —— 单例 composable 本来就是这么实现的。区别在于
 * **键是会话 id**，不同会话互不覆盖。
 *
 * 还没做的：绑定到**每条消息**。当前是"每个会话存最近一次"，
 * 够用于"当前回答显示提示"，但历史里多条降级回答无法逐条标注。
 * 那需要消息模型带 `execution` 字段，是下一步。
 */

import { readonly, ref } from 'vue'
import type { ExecutionState } from '@/types/execution'
import { NORMAL_EXECUTION } from '@/types/execution'

const states = ref<Record<string, ExecutionState>>({})

/** 对外只读视图：消费方拿到的是快照，改不了内部状态。 */
const readonlyStates = readonly(states)

function record(conversationId: string, state: ExecutionState): void {
  if (!conversationId) return
  states.value = { ...states.value, [conversationId]: state }
}

/** 取某会话最近一次的执行状态；没有就返回正常态（不返回 null，避免调用方到处判空）。 */
function forConversation(conversationId: string): ExecutionState {
  if (!conversationId) return NORMAL_EXECUTION
  return states.value[conversationId] || NORMAL_EXECUTION
}

/** 某会话是否降级。 */
function isDegraded(conversationId: string): boolean {
  return forConversation(conversationId).degraded
}

/** 清空（切账号 / 退出登录时调用，避免新身份继承旧状态）。 */
function clear(): void {
  states.value = {}
}

/** 只清某个会话（删除会话时）。 */
function forget(conversationId: string): void {
  if (!(conversationId in states.value)) return
  const next = { ...states.value }
  delete next[conversationId]
  states.value = next
}

export function useExecutionStates() {
  return {
    /** 只读：所有会话的执行状态 */
    states: readonlyStates,
    record,
    forConversation,
    isDegraded,
    clear,
    forget,
  }
}
