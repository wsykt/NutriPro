import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

/**
 * T 线（2026-10-18）SSE 链路加固测试。
 *
 * 审计 `src/api/index.ts` 的 consultStream 时发现三个缺口，逐一钉住：
 *
 * 1. **无超时**：AI 服务挂起（不报错也不吐数据）时前端 fetch 一直挂着，
 *    UI 永远转圈。已加 120s AbortController 超时，且区分"用户主动停止"
 *    （静默，保留半截回答）与"超时取消"（明确告知）。
 * 2. **decoder 不 flush**：最后一块是不完整多字节序列（中文被网络分包
 *    拦腰截断）时，那几个字永久丢失。收尾必须 `decoder.decode()`。
 * 3. **无空流检测**：连接正常关闭但一个事件都没收到（上游静默断开），
 *    调用方看不到任何回调，UI 显示空回答。
 *
 * 这里用假的 fetch + ReadableStream 复刻这三种场景。
 */

/** 构造一个 SSE 响应（分块可指定，用于模拟分包） */
function makeStreamResponse(chunks: string[], init?: { status?: number }) {
  const encoder = new TextEncoder()
  const body = new ReadableStream({
    start(ctrl) {
      for (const c of chunks) ctrl.enqueue(encoder.encode(c))
      ctrl.close()
    }
  })
  return { ok: (init?.status ?? 200) === 200, status: init?.status ?? 200, body }
}

/**
 * 构造"永远不结束"的流（模拟服务挂起）。
 * 必须响应 signal 的 abort——真实 fetch 取消时会让 read() reject，
 * 而裸 ReadableStream 不会，不接这个信号超时测试永远挂起。
 */
function makeHangingResponse(signal?: AbortSignal) {
  const body = new ReadableStream({
    start(ctrl) {
      signal?.addEventListener('abort', () => {
        ctrl.error(new DOMException('Aborted', 'AbortError'))
      })
      // 永不 enqueue、永不 close
    }
  })
  return { ok: true, status: 200, body }
}

/** 把字符串按字节切开，模拟中文被网络分包截断 */
function splitUtf8(s: string, at: number): [Uint8Array, Uint8Array] {
  const bytes = new TextEncoder().encode(s)
  return [bytes.slice(0, at), bytes.slice(at)]
}

function makeChunkedResponse(parts: Uint8Array[]) {
  const body = new ReadableStream({
    start(ctrl) {
      for (const p of parts) ctrl.enqueue(p)
      ctrl.close()
    }
  })
  return { ok: true, status: 200, body }
}

/** 动态 import api（它依赖 localStorage/token，mock 掉） */
async function loadApi() {
  const mod = await import('@/api/index')
  return mod.api
}

describe('SSE 流式链路加固（T 线）', () => {
  const realFetch = globalThis.fetch

  beforeEach(() => {
    localStorage.setItem('token', 'test-token')
  })
  afterEach(() => {
    globalThis.fetch = realFetch
    vi.useRealTimers()
  })

  it('空流：连接正常关闭但无任何事件 → onError 提示重试', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(makeStreamResponse([]))
    const api = await loadApi()
    const onError = vi.fn()
    const onDone = vi.fn()
    await new Promise<void>((resolve) => {
      api.ai.consultStream('问题', {
        onError: (m: string) => { onError(m); resolve() },
        onDone: () => { onDone(); resolve() }
      })
    })
    expect(onError).toHaveBeenCalledWith('服务没有返回任何内容，请重试')
  })

  it('正常流：事件全部分发，不触发空流告警', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      makeStreamResponse(['event: delta\ndata: 你\n\n', 'event: done\ndata: {"ok":true}\n\n'])
    )
    const api = await loadApi()
    const deltas: string[] = []
    const onError = vi.fn()
    await new Promise<void>((resolve) => {
      api.ai.consultStream('问题', {
        onDelta: (c: string) => deltas.push(c),
        onError,
        onDone: () => resolve()
      })
    })
    expect(deltas).toEqual(['你'])
    expect(onError).not.toHaveBeenCalled()
  })

  it('★ 多字节截断：中文被分包拦腰切断也不丢字（decoder flush）', async () => {
    // "你好" = e4bda0 e5a5bd；"data: " 占 19 字节，从第 20 字节切开，
    // 第一块以不完整序列 e4 结尾 —— 不 flush 的话"你"永久丢失。
    const full = 'event: delta\ndata: 你好\n\nevent: done\ndata: {"ok":true}\n\n'
    const [head, tail] = splitUtf8(full, 20)
    globalThis.fetch = vi.fn().mockResolvedValue(makeChunkedResponse([head, tail]))
    const api = await loadApi()
    const deltas: string[] = []
    await new Promise<void>((resolve) => {
      api.ai.consultStream('问题', {
        onDelta: (c: string) => deltas.push(c),
        onDone: () => resolve()
      })
    })
    expect(deltas.join('')).toBe('你好')
  })

  it('HTTP 错误：非 2xx → onError 带上游 message', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 500,
      body: null,
      json: async () => ({ message: 'AI 服务暂时不可用' })
    })
    const api = await loadApi()
    const onError = vi.fn()
    await new Promise<void>((resolve) => {
      api.ai.consultStream('问题', { onError: (m: string) => { onError(m); resolve() } })
    })
    expect(onError).toHaveBeenCalledWith('AI 服务暂时不可用')
  })

  it('★ 超时：服务挂起不吐数据 → 120s 后 onError 告知已保留部分内容', async () => {
    vi.useFakeTimers()
    globalThis.fetch = vi.fn().mockImplementation((_url: string, opts: any) =>
      Promise.resolve(makeHangingResponse(opts?.signal)))
    const api = await loadApi()
    const onError = vi.fn()
    api.ai.consultStream('问题', { onError })
    // 推进到超时点（AbortController.abort 会让 read() reject）
    await vi.advanceTimersByTimeAsync(130_000)
    expect(onError).toHaveBeenCalledWith('生成超时，已保留部分内容，请重试或换个问法')
  })

  it('网络异常：fetch reject → onError 提示', async () => {
    globalThis.fetch = vi.fn().mockRejectedValue(new Error('connection reset'))
    const api = await loadApi()
    const onError = vi.fn()
    await new Promise<void>((resolve) => {
      api.ai.consultStream('问题', { onError: (m: string) => { onError(m); resolve() } })
    })
    expect(onError).toHaveBeenCalledWith('connection reset')
  })
})
