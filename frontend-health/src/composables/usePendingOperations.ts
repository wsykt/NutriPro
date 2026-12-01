/**
 * 「结果待确认」的界面提示（T2 / 契约 C03）。
 *
 * 场景：用户在保存饮食记录时切了账号，写请求被 abort。服务端可能已经提交，
 * 也可能没有 —— 前端只能诚实地告诉用户"不知道，请回原账号确认"。
 *
 * 这里做两件事：
 * 1. 身份变化后，如果留下了未决的写操作，提示用户
 * 2. 提供 `checkOperation()`，按 operationId 向服务端查证
 *
 * 为什么延迟 150ms
 * ----------------
 * `bumpIdentityGeneration()` 通知监听器后，abort 才真正触发；
 * 而 axios 的 reject 走微任务队列，`markUnknown` / `track` 发生在通知**之后**。
 * 同步检查会拿到空数组。用短延迟等这一轮事件循环走完。
 */

import { onMounted, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { onIdentityChange } from '@/utils/storage'
import { allUnsettled, forget, type PendingOperation } from '@/utils/identityGuard'
import { api } from '@/api'

/** 提示文案：不泄露旧身份的私人内容，只说"有操作待确认" */
function notifyUnsettled(count: number): void {
  if (count <= 0) return
  ElMessage.warning({
    message: `切换身份时有 ${count} 个操作的结果未确认，请回到原账号查看是否生效`,
    duration: 6000,
    showClose: true,
  })
}

export function usePendingOperations() {
  let off: (() => void) | null = null

  onMounted(() => {
    off = onIdentityChange(() => {
      // 等 abort 的 reject 与 track 走完
      setTimeout(() => notifyUnsettled(allUnsettled().length), 150)
    })
  })

  onBeforeUnmount(() => {
    off?.()
    off = null
  })
}

/**
 * 按 operationId 查证一次操作的结果。
 *
 * 只能查自己发起的 —— 服务端会校验 actorId，查别人的返回 403。
 * 查证成功后从待确认列表里移除。
 */
export async function checkOperation(operationId: string): Promise<
  { ok: true; success: boolean; statusCode: number | null } | { ok: false; reason: string }
> {
  try {
    const entry: any = await api.operation.get(operationId)
    forget(operationId)
    return { ok: true, success: !!entry?.success, statusCode: entry?.statusCode ?? null }
  } catch (e: any) {
    return { ok: false, reason: e?.response?.data?.message || e?.message || '查询失败' }
  }
}

/** 当前身份下待确认的操作（供界面渲染列表） */
export function listPendingOperations(): PendingOperation[] {
  return allUnsettled()
}
