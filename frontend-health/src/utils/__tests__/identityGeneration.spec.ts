import { describe, it, expect, beforeEach, vi } from 'vitest'

/**
 * 身份代次的跨标签页同步（T2 / C03）。
 *
 * 背景：`identityGeneration` 原本是模块级内存变量。两个标签页各自计数，
 * A 标签页切了账号，B 标签页毫不知情 —— B 的在途请求不会取消，
 * 旧响应会继续写进 B 的界面。
 *
 * 修法是把代次落 localStorage，并监听 `storage` 事件。
 * 这组用例钉住三件事：
 * 1. bump 会写进 localStorage（别的标签页才看得到）
 * 2. 收到 storage 事件后同步代次并通知订阅者（API 层据此 abort）
 * 3. 本页自己的写入**不**触发自己的监听（storage 事件的语义，否则会循环）
 */

const store = new Map<string, string>()
vi.stubGlobal('localStorage', {
  getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
  setItem: (k: string, v: string) => { store.set(k, v) },
  removeItem: (k: string) => { store.delete(k) },
  clear: () => { store.clear() },
  key: (i: number) => Array.from(store.keys())[i] ?? null,
  get length() { return store.size },
})

const GEN_KEY = 'identity_generation'

async function freshModule() {
  vi.resetModules()
  return await import('@/utils/storage')
}

beforeEach(() => {
  store.clear()
})

describe('代次持久化', () => {
  it('bump 后代次写进 localStorage（其他标签页才看得到）', async () => {
    const storage = await freshModule()
    const gen = storage.bumpIdentityGeneration()
    expect(store.get(GEN_KEY)).toBe(String(gen))
  })

  it('每次 bump 递增 1', async () => {
    const storage = await freshModule()
    const a = storage.bumpIdentityGeneration()
    const b = storage.bumpIdentityGeneration()
    expect(b).toBe(a + 1)
  })

  it('模块加载时从 localStorage 恢复代次（刷新页面不重置）', async () => {
    store.set(GEN_KEY, '42')
    const storage = await freshModule()
    expect(storage.getIdentityGeneration()).toBe(42)
  })

  it('取存储里的较大值再 +1，两个标签页不会撞到同一个数', async () => {
    const storage = await freshModule()
    // 模拟另一个标签页已经把代次推到 10
    store.set(GEN_KEY, '10')
    const next = storage.bumpIdentityGeneration()
    expect(next).toBe(11)
  })
})

describe('跨标签页同步', () => {
  it('收到 storage 事件后同步代次', async () => {
    const storage = await freshModule()
    expect(storage.getIdentityGeneration()).toBe(0)

    window.dispatchEvent(new StorageEvent('storage', { key: GEN_KEY, newValue: '7' }))

    expect(storage.getIdentityGeneration()).toBe(7)
  })

  it('收到 storage 事件后通知订阅者（API 层据此 abort 在途请求）', async () => {
    const storage = await freshModule()
    const listener = vi.fn()
    storage.onIdentityChange(listener)

    window.dispatchEvent(new StorageEvent('storage', { key: GEN_KEY, newValue: '9' }))

    expect(listener).toHaveBeenCalledTimes(1)
  })

  it('其他 key 的变化不触发身份回调', async () => {
    const storage = await freshModule()
    const listener = vi.fn()
    storage.onIdentityChange(listener)

    window.dispatchEvent(new StorageEvent('storage', { key: 'something_else', newValue: 'x' }))

    expect(listener).not.toHaveBeenCalled()
  })

  it('新值与当前值相同 → 不重复通知', async () => {
    const storage = await freshModule()
    const gen = storage.bumpIdentityGeneration()
    const listener = vi.fn()
    storage.onIdentityChange(listener)

    window.dispatchEvent(new StorageEvent('storage', { key: GEN_KEY, newValue: String(gen) }))

    expect(listener).not.toHaveBeenCalled()
  })

  it('本页 bump 也会通知自己的订阅者', async () => {
    const storage = await freshModule()
    const listener = vi.fn()
    storage.onIdentityChange(listener)

    storage.bumpIdentityGeneration()

    expect(listener).toHaveBeenCalledTimes(1)
  })

  it('取消订阅后不再收到通知', async () => {
    const storage = await freshModule()
    const listener = vi.fn()
    const off = storage.onIdentityChange(listener)
    off()

    storage.bumpIdentityGeneration()

    expect(listener).not.toHaveBeenCalled()
  })

  it('单个订阅者抛错不影响其他订阅者', async () => {
    const storage = await freshModule()
    const bad = vi.fn(() => { throw new Error('boom') })
    const good = vi.fn()
    storage.onIdentityChange(bad)
    storage.onIdentityChange(good)

    expect(() => storage.bumpIdentityGeneration()).not.toThrow()
    expect(good).toHaveBeenCalledTimes(1)
  })
})
