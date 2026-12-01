import { readonly, ref } from 'vue'

/**
 * 未完成的生成任务（docs/142）。
 *
 * <p>解决的问题：后端的"重试不重新调用模型"只在**带上原 generationId** 时成立。
 * 如果前端点重试时又发一个"新生成"请求，后端会老老实实再跑一次模型 ——
 * 用户以为在重试，实际在重复付费。</p>
 *
 * <p>所以前端必须自己记住"这个任务还没收尾"，并在重试时把同一个 id 送回去。
 * 记忆放在 sessionStorage：刷新页面不该让一个已经花过钱的任务凭空消失
 * （关掉标签页才算放弃，那时用户已经主动离开，重新生成是可接受的）。</p>
 *
 * <p>为什么是 composable 而不是模块级可变导出：见 vue-best-practices 的
 * "Avoid Exporting Mutable Module State" —— 对外只给只读快照和明确的写入口。</p>
 */

export interface PendingGeneration {
  generationId: string
  articleId: number
  /** 发起这次生成时选中的食物。重试必须用它，不能用界面上"现在"的选择。 */
  foodIds: number[]
  createdAt: number
}

const STORAGE_KEY = 'health.pending-generation.v1'

function newGenerationId(): string {
  const c = globalThis.crypto as Crypto | undefined
  if (c && typeof c.randomUUID === 'function') return c.randomUUID()
  // 兜底：只要求唯一，不需要密码学强度（它只是幂等键，不是凭证）
  return `gen-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/** 顺序无关的比较：用户先勾牛奶还是先勾酸奶，是同一个任务。 */
function sameFoods(a: number[], b: number[]): boolean {
  if (a.length !== b.length) return false
  const sa = [...a].sort((x, y) => x - y)
  const sb = [...b].sort((x, y) => x - y)
  return sa.every((v, i) => v === sb[i])
}

function load(): Record<number, PendingGeneration> {
  try {
    const raw = globalThis.sessionStorage?.getItem(STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    // 存储不可用（隐私模式/被禁用）不该让整个页面崩：退化成"只在内存里记"
    return {}
  }
}

const pending = ref<Record<number, PendingGeneration>>(load())

function persist() {
  try {
    globalThis.sessionStorage?.setItem(STORAGE_KEY, JSON.stringify(pending.value))
  } catch {
    /* 存不下就算了，内存里还有 */
  }
}

export function useGenerationTask() {
  function begin(articleId: number, foodIds: number[]): PendingGeneration {
    const task: PendingGeneration = {
      generationId: newGenerationId(),
      articleId,
      foodIds: [...foodIds],
      createdAt: Date.now(),
    }
    pending.value = { ...pending.value, [articleId]: task }
    persist()
    return task
  }

  /**
   * 采用服务端返回的任务 ID。
   *
   * 正常情况下用不上（ID 由前端生成并随请求发出）；留着是因为
   * 万一将来有调用方不带 ID，后端会自己生成一个 —— 那时前端必须以后端为准，
   * 否则重试会打到一个"服务端不认识"的 ID 上。
   */
  function adopt(articleId: number, generationId: string, foodIds: number[]) {
    pending.value = {
      ...pending.value,
      [articleId]: { generationId, articleId, foodIds: [...foodIds], createdAt: Date.now() },
    }
    persist()
  }

  function get(articleId: number): PendingGeneration | null {
    return pending.value[articleId] ?? null
  }

  function matches(articleId: number, foodIds: number[]): boolean {
    const task = get(articleId)
    return !!task && sameFoods(task.foodIds, foodIds)
  }

  function clear(articleId: number) {
    const next = { ...pending.value }
    delete next[articleId]
    pending.value = next
    persist()
  }

  return { pending: readonly(pending), begin, adopt, get, matches, clear, newGenerationId, sameFoods }
}
