import { describe, it, expect, beforeEach } from 'vitest'
import {
  setDataSource, getDataSource, isFixture, dataSourceLabel,
  assertWritable, handleRealFailure, isDegraded,
} from '@/utils/dataSource'

/**
 * 数据来源标识（T9 / 契约 C09）。
 *
 * 三条要求：
 * 1. 明示 api/fixture —— 用户能看出现在看的是真数据还是演示数据
 * 2. fixture 只读 —— 演示数据不能被当成真实记录写回去
 * 3. **真实失败不得伪装演示成功**
 *
 * 第 3 条最要紧：失败伪装成功会让用户停止补救。
 * 真实的失败还能重试，伪装的成功让人以为事情已经办完。
 */

beforeEach(() => {
  setDataSource('api')
})

describe('来源标识', () => {
  it('默认是实时数据', () => {
    expect(getDataSource()).toBe('api')
    expect(isFixture()).toBe(false)
    expect(dataSourceLabel()).toBe('实时数据')
  })

  it('切到演示后标签变化', () => {
    setDataSource('fixture')
    expect(isFixture()).toBe(true)
    expect(dataSourceLabel()).toBe('演示数据')
  })
})

describe('fixture 只读', () => {
  it('演示模式禁止写', () => {
    setDataSource('fixture')
    expect(() => assertWritable()).toThrow('演示模式不支持保存操作')
  })

  it('实时模式允许写', () => {
    expect(() => assertWritable()).not.toThrow()
  })

  it('错误带可识别的标记', () => {
    setDataSource('fixture')
    try {
      assertWritable()
    } catch (e: any) {
      expect(e.__fixtureReadonly).toBe(true)
    }
  })
})

describe('失败不伪装成功', () => {
  it('无降级数据时 ok=false', () => {
    const r = handleRealFailure(new Error('网络超时'))
    expect(r.ok).toBe(false)
    expect(r.degraded).toBe(false)
    expect(r.reason).toBe('网络超时')
  })

  it('有降级数据时明确标 degraded', () => {
    const r = handleRealFailure(new Error('超时'), { data: [{ id: 1 }] })
    expect(r.ok).toBe(false)
    expect(r.degraded).toBe(true)
    expect(r.data).toEqual([{ id: 1 }])
  })

  it('**绝不返回 ok=true**', () => {
    // 这是契约的核心：真实失败不能因为"有兜底数据"就变成成功
    const r1 = handleRealFailure(new Error('x'))
    const r2 = handleRealFailure(new Error('x'), { data: [] })
    expect(r1.ok).toBe(false)
    expect(r2.ok).toBe(false)
  })

  it('优先用后端 message', () => {
    const r = handleRealFailure({ response: { data: { message: '无权访问' } } })
    expect(r.reason).toBe('无权访问')
  })

  it('isDegraded 识别降级结果', () => {
    expect(isDegraded(handleRealFailure(new Error('x'), { data: 1 }))).toBe(true)
    expect(isDegraded(handleRealFailure(new Error('x')))).toBe(false)
    expect(isDegraded(null)).toBe(false)
  })
})
