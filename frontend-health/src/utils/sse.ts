/**
 * SSE（Server-Sent Events）解析工具
 *
 * 从 api/index.ts 的 consultStream 中抽取，消除流式循环与尾部处理的重复解析逻辑，
 * 并使其可独立单测。协议：事件块以空行分隔，块内为 "event: X" / "data: Y" 行，
 * 允许多行 data 拼接。
 *
 * D3 容错要点：
 * - 块分隔同时认 `\n\n` 与 `\r\n\r\n`（换代理/网关时上游可能用 CRLF）；
 * - 以 `:` 开头的注释行（心跳 keep-alive）忽略；
 * - 未知事件只 debug 记名、不抛错（后端加新事件前端不崩，且能排障）。
 */

export interface SSEParsedEvent {
  /** 事件类型：thinking / delta / done / error / message（默认） */
  event: string
  /** 原始 data 文本（JSON 字符串或纯文本） */
  data: string
}

/** SSE 事件回调集合（与 consultStream 的 handlers 对齐） */
export interface SSEHandlers {
  /** 后端 thinking 事件携带的提示文案（如「正在识别图片内容…」），可能为空 */
  onThinking?: (message?: string) => void
  onDelta?: (content: string) => void
  onDone?: (payload: Record<string, unknown>) => void
  onError?: (message: string) => void
}

/** 解析单个事件块；无 data 内容时返回 null */
export function parseSSEBlock(block: string): SSEParsedEvent | null {
  let event = 'message'
  let dataStr = ''
  // 按 CRLF/LF 兼容切行；空行与 `:` 开头的注释行（心跳）忽略
  for (const raw of block.split(/\r?\n/)) {
    const line = raw.trim()
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('event:')) {
      event = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataStr += line.slice(5).trim()
    }
  }
  if (!dataStr) return null
  return { event, data: dataStr }
}

/**
 * 从累积缓冲中提取所有完整事件（以空行分隔，兼容 \n\n 与 \r\n\r\n）。
 *
 * @param buffer 累积的原始文本
 * @returns { events, rest }：完整事件列表 + 尚未完整的剩余文本（需拼入下一次读取）
 */
export function extractSSEEvents(buffer: string): { events: SSEParsedEvent[]; rest: string } {
  const events: SSEParsedEvent[] = []
  let rest = buffer
  // 分隔符：\n\n / \r\n\r\n / \n\r\n 都算一个空行边界
  for (;;) {
    const m = rest.match(/\r?\n\r?\n/)
    if (!m || m.index === undefined) break
    const block = rest.slice(0, m.index)
    rest = rest.slice(m.index + m[0].length)
    const parsed = parseSSEBlock(block)
    if (parsed) events.push(parsed)
  }
  return { events, rest }
}

/** 将 SSE 事件 data 解析为 JSON（失败时回退为原始文本对象） */
export function parseSSEPayload(data: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(data)
    return typeof parsed === 'object' && parsed !== null
      ? (parsed as Record<string, unknown>)
      : { content: data }
  } catch {
    return { content: data }
  }
}

/**
 * 按事件名把事件分发到对应回调。
 *
 * 抽成独立函数有两个好处：
 * 1. 主循环与"尾部补 \n\n"循环共用同一套分发，消除重复 if-else；
 * 2. 未知事件分支可单测（此前无 else 分支，后端新增事件会**静默丢弃**、
 *    排障无从下手）。
 *
 * @returns 是否为已知事件；未知事件返回 false（已 debug 记名，不抛错，向后兼容）。
 */
export function dispatchSSEEvent(ev: SSEParsedEvent, handlers: SSEHandlers): boolean {
  const payload = parseSSEPayload(ev.data)
  switch (ev.event) {
    case 'thinking':
      // 后端会带 message（"正在生成健康分析报告…"），原来整条丢掉，
      // 用户只能看到固定的「正在生成…」——20 秒的等待里一个字都不变。
      handlers.onThinking?.(String(payload.message ?? '') || undefined)
      return true
    case 'delta':
      handlers.onDelta?.(String(payload.content ?? ''))
      return true
    case 'done':
      handlers.onDone?.(payload)
      return true
    case 'error':
      handlers.onError?.(String(payload.message ?? '未知错误'))
      return true
    default:
      // 未知事件（如将来的 task_card / citation）：debug 记名便于排障，保持兼容不抛错
      console.debug('[SSE] 未知事件', ev.event, payload)
      return false
  }
}