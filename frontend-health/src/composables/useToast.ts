import { onUnmounted, ref } from 'vue'

/**
 * 轻提示（Toast）—— 逻辑单一事实源
 * =================================
 *
 * 为什么只抽逻辑、不抽外观
 * ------------------------
 * 改造前，6 个视图各自内联了整块 Toast（ref + showToast + setTimeout + 模板 div + CSS），
 * 且 CSS 类名各不相同（``db-toast`` / ``fa-toast`` / ``ff-toast`` / ``kr-toast`` …）。
 *
 * 这些类名不是随手起的——每个页面有自己的配色主题，提示条跟着主题走。
 * 若强行统一成一个组件，等于把 6 套视觉压成 1 套，会引入**视觉回归**；
 * 而真正重复的其实只有那 4 行状态逻辑。
 *
 * 因此收敛策略是：**逻辑共用（本文件），外观保留（各页 CSS 与 class 不变）**。
 * 这样既消除了重复，又不改动任何一帧画面。
 *
 * 顺带修掉的一个缺陷
 * ------------------
 * 旧实现里有一部分**没有清定时器**：连点两次提示，前一个 setTimeout 到期会把
 * 后一条消息一起清掉（后一条只显示到前一条的剩余时间）。本实现统一在设置新消息前
 * ``clearTimeout``，保证每条消息都拿到完整的显示时长。
 *
 * 用法（各视图只需两行）：
 *
 * .. code-block:: ts
 *
 *     const { toastMsg, toastErr, showToast } = useToast()
 *     // 模板里保持原有 class：
 *     <div v-if="toastMsg" class="db-toast" :class="{ err: toastErr }">{{ toastMsg }}</div>
 */

export interface UseToastReturn {
  /** 当前提示文案；为空表示不显示 */
  toastMsg: ReturnType<typeof ref<string>>
  /** 是否为错误样式（各页 CSS 里用 `.err` 之类承接） */
  toastErr: ReturnType<typeof ref<boolean>>
  /** 弹出一条提示 */
  showToast: (msg: string, isErr?: boolean) => void
}

/** 默认显示时长（ms）；MuscleChart 等页面原本用 2600，统一取其一，视觉无感差异 */
const DEFAULT_DURATION = 3000

export function useToast(duration: number = DEFAULT_DURATION): UseToastReturn {
  const toastMsg = ref('')
  const toastErr = ref(false)
  let timer: ReturnType<typeof setTimeout> | null = null

  function showToast(msg: string, isErr = false): void {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    toastMsg.value = msg
    toastErr.value = isErr
    timer = setTimeout(() => {
      toastMsg.value = ''
      toastErr.value = false
      timer = null
    }, duration)
  }

  // 组件卸载时自动清定时器 —— 调用方不必各自在 onUnmounted 里记得清
  // （旧实现有的清了有的没清，正是这类"靠记性"的约定最容易漏）。
  onUnmounted(() => {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
  })

  return { toastMsg, toastErr, showToast }
}
