import { describe, it, expect, beforeEach, vi } from 'vitest'

/**
 * 在途操作与结果归属（T2 / 契约 C03）。
 *
 * 这组用例钉住一个容易搞错的区分：
 *
 * **abort 只中止客户端等待，不等于服务端回滚。**
 *
 * 所以读请求和写请求在身份切换时的处理必须不同：
 * - 读：静默丢弃，不打扰用户
 * - 写：标成"结果待确认"，留住 operationId 供事后查证
 *
 * 如果把写也静默丢弃，用户会以为没保存成功而重复提交；
 * 如果告诉用户"已取消"，那是在撒谎 —— 数据可能已经写进去了。
 */

// storage 依赖 localStorage，先给一个最小实现
const store = new Map<string, string>()
vi.stubGlobal('localStorage', {
  getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
  setItem: (k: string, v: string) => { store.set(k, v) },
  removeItem: (k: string) => { store.delete(k) },
  clear: () => { store.clear() },
  key: (i: number) => Array.from(store.keys())[i] ?? null,
  get length() { return store.size },
})

const {
  createOperation, markSent, markConfirmed, markFailed, markUnknown,
  isStale, isWriteMethod, track, forget, pendingForCurrentIdentity,
  allUnsettled, resetPendingOperations,
} = await import('@/utils/identityGuard')

const { setCurrentUserId, setActAsUserId, bumpIdentityGeneration } = await import('@/utils/storage')

beforeEach(() => {
  store.clear()
  resetPendingOperations()
  setCurrentUserId(null)
  setActAsUserId(null)
})

describe('isWriteMethod', () => {
  it('把 POST/PUT/PATCH/DELETE 视为写', () => {
    expect(isWriteMethod('POST')).toBe(true)
    expect(isWriteMethod('put')).toBe(true)
    expect(isWriteMethod('PATCH')).toBe(true)
    expect(isWriteMethod('DELETE')).toBe(true)
  })

  it('GET/HEAD 不是写', () => {
    expect(isWriteMethod('GET')).toBe(false)
    expect(isWriteMethod('head')).toBe(false)
    expect(isWriteMethod(undefined)).toBe(false)
  })
})

describe('createOperation', () => {
  it('记录发起时的身份作用域与代次', () => {
    setCurrentUserId(12)
    const op = createOperation('POST', '/diet/add')
    expect(op.ownerScope).toBe('u12')
    expect(op.state).toBe('not_sent')
    expect(op.operationId).toBeTruthy()
    expect(op.method).toBe('POST')
  })

  it('代管时 scope 带操作对象', () => {
    setCurrentUserId(12)
    setActAsUserId(34)
    const op = createOperation('POST', '/diet/add')
    expect(op.ownerScope).toBe('u12-a34')
  })

  it('每次创建得到不同 operationId', () => {
    const a = createOperation('POST')
    const b = createOperation('POST')
    expect(a.operationId).not.toBe(b.operationId)
  })
})

describe('isStale', () => {
  it('身份没变 → 不算过期', () => {
    setCurrentUserId(12)
    const op = createOperation('GET')
    expect(isStale(op)).toBe(false)
  })

  it('换了账号 → 过期', () => {
    setCurrentUserId(12)
    const op = createOperation('GET')
    setCurrentUserId(99)
    expect(isStale(op)).toBe(true)
  })

  it('只是切换代管对象也算过期（数据归属变了）', () => {
    setCurrentUserId(12)
    const op = createOperation('GET')
    setActAsUserId(34)
    expect(isStale(op)).toBe(true)
  })
})

describe('状态机', () => {
  it('not_sent → in_flight', () => {
    const op = createOperation('POST')
    markSent(op)
    expect(op.state).toBe('in_flight')
  })

  it('已完成的不会被 markSent 改回 in_flight', () => {
    const op = createOperation('POST')
    markConfirmed(op)
    markSent(op)
    expect(op.state).toBe('confirmed')
  })

  it('markUnknown 记录结束时间', () => {
    const op = createOperation('POST')
    markUnknown(op)
    expect(op.state).toBe('unknown')
    expect(op.settledAt).toBeTypeOf('number')
  })
})

describe('未决操作登记', () => {
  it('unknown 的写操作可被当前身份查到', () => {
    setCurrentUserId(12)
    const op = createOperation('POST', '/diet/add')
    markUnknown(op)
    track(op)
    const pending = pendingForCurrentIdentity()
    expect(pending).toHaveLength(1)
    expect(pending[0].operationId).toBe(op.operationId)
  })

  it('别的身份的未决操作不出现在当前身份列表里', () => {
    setCurrentUserId(12)
    const op = createOperation('POST')
    markUnknown(op)
    track(op)

    setCurrentUserId(99)
    expect(pendingForCurrentIdentity()).toHaveLength(0)
    // 但仍然在全局未决里，供诊断
    expect(allUnsettled()).toHaveLength(1)
  })

  it('confirmed 的不算未决', () => {
    setCurrentUserId(12)
    const op = createOperation('POST')
    markConfirmed(op)
    track(op)
    expect(pendingForCurrentIdentity()).toHaveLength(0)
  })

  it('forget 后查不到', () => {
    setCurrentUserId(12)
    const op = createOperation('POST')
    markUnknown(op)
    track(op)
    forget(op.operationId)
    expect(pendingForCurrentIdentity()).toHaveLength(0)
  })

  it('markFailed 的也不算未决（明确失败了，不用查）', () => {
    setCurrentUserId(12)
    const op = createOperation('POST')
    markFailed(op)
    track(op)
    expect(pendingForCurrentIdentity()).toHaveLength(0)
  })
})

describe('代次变化', () => {
  it('bumpIdentityGeneration 后旧操作全部过期', () => {
    setCurrentUserId(12)
    const op = createOperation('POST')
    bumpIdentityGeneration()
    expect(isStale(op)).toBe(true)
  })
})
