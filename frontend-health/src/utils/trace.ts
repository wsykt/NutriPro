/**
 * 全链路 TraceId（前端侧）。
 *
 * 为什么前端也要生成 traceId
 * --------------------------
 * 后端（TraceIdFilter）与 AI 服务（trace_id_middleware）都能各自生成一个 ID，
 * 但那样只能覆盖「后端收到请求之后」的链路。一旦用户投诉「刚才那次回答不对」，
 * 你无法把「浏览器点了什么、带了什么参数」与后端日志对上。
 *
 * 由前端生成、并沿 HTTP 头一路传下去（浏览器 → 后端 → AI 服务），
 * 三段日志才能用同一个 ID 串起来。任一段没带时，下游会自动补一个，
 * 因此这里是「尽力贯通」而非强依赖。
 *
 * 头名必须与后端一致：`X-Trace-Id`（后端 TraceIdFilter.TRACE_ID_HEADER）。
 */

export const TRACE_ID_HEADER = 'X-Trace-Id'

/** 生成 16 位十六进制 traceId，与后端 `UUID.substring(0,16)` 的格式保持一致。 */
export function createTraceId(): string {
  const bytes = new Uint8Array(8)
  const cryptoObj: Crypto | undefined =
    typeof globalThis !== 'undefined' ? (globalThis.crypto as Crypto | undefined) : undefined

  if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
    cryptoObj.getRandomValues(bytes)
  } else {
    // 兜底：极老环境无 crypto，用 Math.random（traceId 不用于安全场景，可接受）
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256)
    }
  }

  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

/**
 * 生成一组请求头（含 traceId）。
 *
 * SSE 走原生 fetch（axios 无法处理流式响应），因此需要一个不依赖 axios 的入口，
 * 避免「axios 请求有 traceId、流式请求没有」这种半吊子贯通。
 */
export function traceHeaders(extra?: Record<string, string>): Record<string, string> {
  return { [TRACE_ID_HEADER]: createTraceId(), ...(extra || {}) }
}

/**
 * 从响应头里取出 traceId。
 *
 * 用途：把 traceId 附加到错误对象上，出错时可以直接告诉用户/运维
 * 「报这个编号」，而不是让双方对着时间戳猜。
 */
export function readTraceId(source: { headers?: any } | null | undefined): string | null {
  const headers = source?.headers
  if (!headers) return null
  const getter = typeof headers.get === 'function' ? (name: string) => headers.get(name) : null
  if (getter) {
    return getter(TRACE_ID_HEADER) || getter(TRACE_ID_HEADER.toLowerCase()) || null
  }
  return headers[TRACE_ID_HEADER] || headers[TRACE_ID_HEADER.toLowerCase()] || null
}
