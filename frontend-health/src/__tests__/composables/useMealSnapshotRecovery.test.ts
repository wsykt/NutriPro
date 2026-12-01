import { effectScope, reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useMealSnapshotRecovery, type MealResultTarget, type MealSnapshot } from '@/composables/useMealSnapshotRecovery'
import { setCurrentUserId } from '@/utils/storage'

const scopes: ReturnType<typeof effectScope>[] = []
const snapshot = (id = 12): MealSnapshot => ({ meal_id: id, eat_date: '2026-11-17', meal_type: '午餐', nutrition: { totals: { protein: 8, calcium: null }, coverage: { complete: false } } })
const target = () => reactive<MealResultTarget & { state: string }>({ state: 'done', mealId: 12 })
function setup(read: (id: number) => Promise<MealSnapshot>) {
  const scope = effectScope()
  scopes.push(scope)
  return scope.run(() => useMealSnapshotRecovery(read))!
}
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(r => { resolve = r })
  return { promise, resolve }
}
beforeEach(() => { localStorage.clear(); setCurrentUserId(7) })
afterEach(() => { scopes.splice(0).forEach(scope => scope.stop()) })

describe('已记录的一餐：营养读取恢复', () => {
  it('读取失败保留已保存状态，重试只再读同一个meal_id', async () => {
    const read = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(snapshot())
    const api = setup(read), p = target()
    expect(await api.load(p)).toBe(false)
    expect(p.state).toBe('done')
    expect(p.mealId).toBe(12)
    expect(p.resultError).toContain('不会再次记录')
    expect(await api.load(p)).toBe(true)
    expect(read.mock.calls).toEqual([[12], [12]])
    expect(p.result?.nutrition?.totals?.calcium).toBeNull()
    expect(p.result?.nutrition?.coverage?.complete).toBe(false)
  })
  it('连续点击只发一个读取请求', async () => {
    const pending = deferred<MealSnapshot>(), read = vi.fn(() => pending.promise)
    const api = setup(read), p = target(), first = api.load(p)
    expect(await api.load(p)).toBe(false)
    pending.resolve(snapshot()); await first
    expect(read).toHaveBeenCalledTimes(1)
    expect(p.resultLoading).toBe(false)
  })
  it('切账号后迟到快照不落地', async () => {
    const pending = deferred<MealSnapshot>(), api = setup(() => pending.promise), p = target()
    const request = api.load(p)
    setCurrentUserId(8)
    pending.resolve(snapshot()); expect(await request).toBe(false)
    expect(p.result).toBeUndefined()
    expect(p.resultLoading).toBe(false)
  })
  it('同一对象发新读取时，旧响应不能覆盖新meal', async () => {
    const pending = deferred<MealSnapshot>(), api = setup(() => pending.promise), p = target()
    const request = api.load(p)
    p.mealId = 99
    pending.resolve(snapshot()); expect(await request).toBe(false)
    expect(p.result).toBeUndefined()
  })
  it('已删除餐次与无meal_id不读取', async () => {
    const read = vi.fn(), api = setup(read), p = target()
    p.deleted = true
    expect(await api.load(p)).toBe(false)
    expect(await api.load({})).toBe(false)
    expect(read).not.toHaveBeenCalled()
  })
  it('读取期间删餐后不复活营养快照', async () => {
    const pending = deferred<MealSnapshot>(), api = setup(() => pending.promise), p = target()
    const request = api.load(p)
    p.deleted = true
    pending.resolve(snapshot()); await request
    expect(p.result).toBeUndefined()
  })
  it('服务端返回其他餐次时拒绝展示', async () => {
    const api = setup(async () => snapshot(99)), p = target()
    expect(await api.load(p)).toBe(false)
    expect(p.result).toBeUndefined()
    expect(p.resultError).toBeTruthy()
  })
  it('组件离开后迟到结果不落地', async () => {
    const pending = deferred<MealSnapshot>(), api = setup(() => pending.promise), p = target()
    const request = api.load(p)
    scopes[scopes.length - 1].stop()
    pending.resolve(snapshot()); await request
    expect(p.result).toBeUndefined()
    expect(p.resultLoading).toBe(false)
  })
  it('同一餐编辑成功后，旧读取不能覆盖新revision', async () => {
    const pending = deferred<MealSnapshot>(), api = setup(() => pending.promise), p = target()
    p.result = { ...snapshot(), revision: 1 }
    const request = api.load(p)
    p.result = { ...snapshot(), revision: 2 }
    pending.resolve({ ...snapshot(), revision: 1 }); await request
    expect(p.result.revision).toBe(2)
  })
})
