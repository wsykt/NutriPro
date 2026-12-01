import { describe, it, expect, vi } from 'vitest'
import { parseSSEBlock, extractSSEEvents, parseSSEPayload, dispatchSSEEvent } from '@/utils/sse'

describe('parseSSEBlock', () => {
  it('解析 event + data', () => {
    expect(parseSSEBlock('event: delta\ndata: 你好')).toEqual({ event: 'delta', data: '你好' })
  })

  it('未声明 event 时默认为 message', () => {
    expect(parseSSEBlock('data: {"a":1}')).toEqual({ event: 'message', data: '{"a":1}' })
  })

  it('无 data 内容时返回 null', () => {
    expect(parseSSEBlock('event: ping')).toBeNull()
  })

  it('多行 data 拼接', () => {
    expect(parseSSEBlock('data: {"a":1}\ndata: {"b":2}')).toEqual({
      event: 'message',
      data: '{"a":1}{"b":2}'
    })
  })
})

describe('extractSSEEvents', () => {
  it('提取多个完整事件并返回剩余缓冲', () => {
    const buffer = 'event: delta\ndata: 好\n\nevent: done\ndata: {"ok":true}\n\nevent: delta\ndata: 未完成'
    const { events, rest } = extractSSEEvents(buffer)
    expect(events).toHaveLength(2)
    expect(events[0]).toEqual({ event: 'delta', data: '好' })
    expect(events[1]).toEqual({ event: 'done', data: '{"ok":true}' })
    expect(rest).toBe('event: delta\ndata: 未完成')
  })

  it('无完整事件时 events 为空、rest 原样保留', () => {
    const { events, rest } = extractSSEEvents('event: delta\ndata: 半')
    expect(events).toEqual([])
    expect(rest).toBe('event: delta\ndata: 半')
  })

  it('空缓冲返回空', () => {
    const { events, rest } = extractSSEEvents('')
    expect(events).toEqual([])
    expect(rest).toBe('')
  })

  it('空行（无 data）不产生事件', () => {
    const { events } = extractSSEEvents('event: ping\n\nevent: delta\ndata: x\n\n')
    expect(events).toHaveLength(1)
    expect(events[0].event).toBe('delta')
  })
})

describe('parseSSEPayload', () => {
  it('JSON 字符串解析为对象', () => {
    expect(parseSSEPayload('{"content":"hi","mode":"full"}')).toEqual({ content: 'hi', mode: 'full' })
  })

  it('非 JSON 文本回退为 content 对象', () => {
    expect(parseSSEPayload('纯文本内容')).toEqual({ content: '纯文本内容' })
  })
})

// ---- D3 容错：分隔符兼容 + 心跳注释 + 未知事件 ----

describe('parseSSEBlock · CRLF 与注释行（D3）', () => {
  it('CRLF 行尾正确解析', () => {
    expect(parseSSEBlock('event: delta\r\ndata: 你好')).toEqual({ event: 'delta', data: '你好' })
  })

  it('忽略以 : 开头的注释行（心跳 keep-alive）', () => {
    expect(parseSSEBlock('event: delta\n: keep-alive\ndata: hi')).toEqual({ event: 'delta', data: 'hi' })
  })

  it('仅含注释的块返回 null（心跳不产生事件）', () => {
    expect(parseSSEBlock(': keep-alive')).toBeNull()
  })
})

describe('extractSSEEvents · 分隔符兼容（D3）', () => {
  it('识别 CRLF 空行 \\r\\n\\r\\n 分隔', () => {
    const buffer = 'event: delta\r\ndata: 好\r\n\r\nevent: done\r\ndata: {"ok":true}\r\n\r\n'
    const { events, rest } = extractSSEEvents(buffer)
    expect(events).toHaveLength(2)
    expect(events[0]).toEqual({ event: 'delta', data: '好' })
    expect(events[1]).toEqual({ event: 'done', data: '{"ok":true}' })
    expect(rest).toBe('')
  })

  it('LF 与 CRLF 混用也能全部切出', () => {
    const buffer = 'event: a\ndata: 1\n\nevent: b\r\ndata: 2\r\n\r\nevent: c\r\ndata: 3\n\n'
    const { events, rest } = extractSSEEvents(buffer)
    expect(events.map(e => e.event)).toEqual(['a', 'b', 'c'])
    expect(events.map(e => e.data)).toEqual(['1', '2', '3'])
    expect(rest).toBe('')
  })

  it('CRLF 跨包残包正确保留', () => {
    const { events, rest } = extractSSEEvents('event: delta\r\ndata: 半')
    expect(events).toEqual([])
    expect(rest).toBe('event: delta\r\ndata: 半')
  })
})

describe('dispatchSSEEvent（D3）', () => {
  it('thinking/delta/done/error 分发到对应回调', () => {
    const onThinking = vi.fn()
    const onDelta = vi.fn()
    const onDone = vi.fn()
    const onError = vi.fn()
    const h = { onThinking, onDelta, onDone, onError }

    expect(dispatchSSEEvent({ event: 'thinking', data: '{}' }, h)).toBe(true)
    expect(dispatchSSEEvent({ event: 'delta', data: '{"content":"你好"}' }, h)).toBe(true)
    expect(dispatchSSEEvent({ event: 'done', data: '{"ok":true}' }, h)).toBe(true)
    expect(dispatchSSEEvent({ event: 'error', data: '{"message":"炸了"}' }, h)).toBe(true)

    expect(onThinking).toHaveBeenCalled()
    expect(onDelta).toHaveBeenCalledWith('你好')
    expect(onDone).toHaveBeenCalledWith({ ok: true })
    expect(onError).toHaveBeenCalledWith('炸了')
  })

  it('未知事件：不抛错、返回 false、并 debug 记名', () => {
    const dbg = vi.spyOn(console, 'debug').mockImplementation(() => {})
    const onDelta = vi.fn()
    const handled = dispatchSSEEvent({ event: 'task_card', data: '{"id":1}' }, { onDelta })
    expect(handled).toBe(false)
    expect(onDelta).not.toHaveBeenCalled()
    expect(dbg).toHaveBeenCalledWith('[SSE] 未知事件', 'task_card', { id: 1 })
    dbg.mockRestore()
  })

  it('缺少可选回调时不崩（安全调用）', () => {
    expect(() => dispatchSSEEvent({ event: 'delta', data: '{"content":"x"}' }, {})).not.toThrow()
  })
})

describe('dispatchSSEEvent · thinking 文案透传', () => {
  it('把后端 thinking 的 message 交给回调', () => {
    const onThinking = vi.fn()
    dispatchSSEEvent(
      { event: 'thinking', data: JSON.stringify({ message: '正在识别图片内容...' }) },
      { onThinking }
    )
    expect(onThinking).toHaveBeenCalledWith('正在识别图片内容...')
  })

  it('没有 message 时传 undefined，回调仍会触发', () => {
    const onThinking = vi.fn()
    dispatchSSEEvent({ event: 'thinking', data: '{}' }, { onThinking })
    expect(onThinking).toHaveBeenCalledTimes(1)
    expect(onThinking.mock.calls[0][0]).toBeUndefined()
  })

  it('message 不是字符串时安全转字符串', () => {
    const onThinking = vi.fn()
    dispatchSSEEvent({ event: 'thinking', data: '{"message":123}' }, { onThinking })
    expect(onThinking).toHaveBeenCalledWith('123')
  })
})
