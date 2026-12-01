import { reactive } from 'vue'
import { api } from '@/api'

/** 生成物记录（AI 服务 /api/v1/generations 的返回结构） */
export type GenRec = {
  generation_id: string
  type?: string
  content: string
  status: 'active' | 'replaced' | 'recalled' | string
  version?: string
  created_at?: string
  meta?: any
}

export type ViewKey = 'today' | 'chat' | 'canvas'

export const session = reactive({
  user: null as null | { userId: number; username: string },
  view: 'today' as ViewKey,
  drawer: '' as '' | 'mem' | 'cite',
  gens: [] as GenRec[],
  currentId: '',
  viewingId: '',
  loadingGens: false,
  lastTrace: '',
  lastCitations: [] as Array<{ source?: string; category?: string; snippet?: string; score?: number; score_kind?: string }>,
  lastQuestion: '',
  lastAnswer: '',
  chatPrefill: ''
})

export const toastState = reactive({ text: '' })
let timer: ReturnType<typeof setTimeout> | undefined

export function toast(text: string) {
  toastState.text = text
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => { toastState.text = '' }, 2200)
}

function metaOf(rec: GenRec | null): any {
  if (!rec || !rec.meta) return {}
  if (typeof rec.meta === 'string') {
    try { return JSON.parse(rec.meta) } catch { return {} }
  }
  return rec.meta
}

/** 当前 active 工件（最新的那条） */
export function currentGen(): GenRec | null {
  return session.gens.find(g => g.generation_id === session.currentId) || null
}

/** 正在查看的版本（可能是历史版本） */
export function viewingGen(): GenRec | null {
  return session.gens.find(g => g.generation_id === session.viewingId) || currentGen()
}

/**
 * 版本链：从当前工件沿 `meta.replaces` 往回追溯。
 * 服务端 replace 时会给新记录写 `meta.replaces = 旧id`，所以链是天然的。
 */
export function chain(): GenRec[] {
  const out: GenRec[] = []
  const seen = new Set<string>()
  let cur = currentGen()
  while (cur && !seen.has(cur.generation_id)) {
    out.push(cur)
    seen.add(cur.generation_id)
    const parentId = metaOf(cur).replaces
    cur = parentId ? session.gens.find(g => g.generation_id === parentId) || null : null
  }
  return out
}

/** 拉取当前用户的工件（type=artifact），并把「当前」指向最新 active */
export async function loadGens() {
  session.loadingGens = true
  try {
    const data: any = await api.ai.generations({ type: 'artifact', limit: 200 })
    const items: GenRec[] = Array.isArray(data?.items) ? data.items : []
    session.gens = items
    const active = items.find(g => g.status === 'active')
    session.currentId = active?.generation_id || ''
    if (!session.viewingId || !items.some(g => g.generation_id === session.viewingId)) {
      session.viewingId = session.currentId
    }
  } finally {
    session.loadingGens = false
  }
}

/** 新生成一个工件（对话里每次回答都会落一条） */
export async function createGen(question: string, content: string, traceId: string) {
  await api.ai.createGeneration({
    type: 'artifact',
    content,
    meta: { question, trace_id: traceId, source: 'chat' }
  })
  await loadGens()
}

/** 在当前工件上迭代：服务端把旧记录标 replaced，新记录 active */
export async function replaceGen(id: string, question: string, content: string) {
  await api.ai.replaceGeneration(id, {
    content,
    meta: { question, source: 'canvas' }
  })
  await loadGens()
}

/** 撤回（回滚门）：状态转 recalled，前端不再展示为当前工件 */
export async function recallGen(id: string, reason: string) {
  await api.ai.recallGeneration(id, { reason })
  await loadGens()
}
