/**
 * 缓存与异步响应的身份隔离（S1.2）
 *
 * 背景：2026-10-26 审计确认这是**真实泄漏**，不是理论风险。
 * 修复前所有缓存键都不带用户维度（`health_workout_records` 这种），
 * `clearSession()` 也不清缓存。于是：
 *   A 登录 → 写缓存 → A 登出 → B 登录 → B 直接读到 A 的训练/饮食/收藏数据。
 * 更糟的是 `useWorkoutRecords` 里 `loaded` / `remoteLoaded` 是永不重置的布尔，
 * 所以 B 不仅看到 A 的数据，还**永远拉不到自己的后端数据**。
 *
 * 这里把三条边界钉死：
 * 1. 缓存按「登录账号 + 实际操作对象」分片；
 * 2. 登出清掉该身份的缓存，但不误伤别的账号；
 * 3. 身份一变代次 +1，在途的异步响应不能再落地。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import {
  setCache, getCache,
  setPublicCache, getPublicCache,
  setCurrentUserId, setActAsUserId, clearSession,
  getIdentityScope, getIdentityGeneration, isSameGeneration,
  purgeUnscopedCache
} from '@/utils/storage'

const SAMPLE = {
  exerciseId: 7,
  exerciseName: '卧推',
  muscleGroup: 'chest',
  category: '力量',
  date: '2026-10-15',
  duration: 45,
  sets: 4,
  reps: 12,
  weight: 60,
  intensity: 'high' as const,
  calories: 320
}

const getRecordsMock = vi.fn(
  (..._args: unknown[]): Promise<Record<string, unknown>[]> => Promise.resolve([])
)
const addMock = vi.fn((..._args: unknown[]) => Promise.resolve({ id: 42 }))
const getByDateMock = vi.fn((..._args: unknown[]): Promise<unknown[]> => Promise.resolve([]))

vi.mock('@/api', () => ({
  api: {
    exercise: {
      getRecords: (...a: unknown[]) => getRecordsMock(...a),
      add: (...a: unknown[]) => addMock(...a),
      remove: (..._a: unknown[]) => Promise.resolve({}),
      recordsRange: vi.fn(),
      statsWeek: vi.fn(),
      statsToday: vi.fn()
    },
    diet: {
      getByDate: (...a: unknown[]) => getByDateMock(...a),
      add: vi.fn(() => Promise.resolve({})),
      deleteMeal: vi.fn(() => Promise.resolve({})),
      analyze: vi.fn(() => Promise.resolve({}))
    },
    food: { search: vi.fn(() => Promise.resolve([])) }
  }
}))

beforeEach(() => {
  localStorage.clear()
  setActAsUserId(null)
  setCurrentUserId(null)
  setActivePinia(createPinia())
  vi.clearAllMocks()
  getByDateMock.mockReset()
  getByDateMock.mockResolvedValue([])
})

describe('身份作用域', () => {
  it('未登录是 anon，登录后是 u<id>', () => {
    expect(getIdentityScope()).toBe('anon')
    setCurrentUserId(12)
    expect(getIdentityScope()).toBe('u12')
  })

  it('替亲属操作时带上目标 ID', () => {
    setCurrentUserId(12)
    setActAsUserId(34)
    expect(getIdentityScope()).toBe('u12-a34')
  })

  it('actAs 与本人相同视为操作自己', () => {
    setCurrentUserId(12)
    setActAsUserId(12)
    expect(getIdentityScope()).toBe('u12')
  })
})

describe('缓存按身份隔离', () => {
  it('A 写的缓存，B 读不到', () => {
    setCurrentUserId(1)
    setCache('workout_records', [{ id: 'a1' }])
    expect(getCache('workout_records')).toEqual([{ id: 'a1' }])

    setCurrentUserId(2)
    expect(getCache('workout_records')).toBeNull()
  })

  it('切回 A 仍能读到自己原来的缓存', () => {
    setCurrentUserId(1)
    setCache('workout_records', [{ id: 'a1' }])
    setCurrentUserId(2)
    setCurrentUserId(1)
    expect(getCache('workout_records')).toEqual([{ id: 'a1' }])
  })

  it('替亲属操作时读不到本人的缓存', () => {
    setCurrentUserId(1)
    setCache('diet_meals', ['本人三餐'])

    setActAsUserId(2)
    expect(getCache('diet_meals')).toBeNull()

    setActAsUserId(null)
    expect(getCache('diet_meals')).toEqual(['本人三餐'])
  })

  it('公共缓存（食物搜索）跨身份共享', () => {
    setCurrentUserId(1)
    setPublicCache('diet_search_牛奶', ['牛奶 54kcal'])
    setCurrentUserId(2)
    expect(getPublicCache('diet_search_牛奶')).toEqual(['牛奶 54kcal'])
  })

  it('公共缓存不会被当成个人缓存读到', () => {
    setCurrentUserId(1)
    setPublicCache('recipe_list', ['公共菜谱'])
    // 同名键走个人缓存应该读不到——两条通道互不干扰
    expect(getCache('recipe_list')).toBeNull()
  })
})

describe('登出清理', () => {
  it('clearSession 真删掉该身份的缓存键（不是靠换身份读不到）', () => {
    setCurrentUserId(1)
    setCache('workout_records', ['A 的数据'])
    clearSession()
    const left = Object.keys(localStorage).filter(k => k.includes('workout_records'))
    expect(left).toEqual([])
  })

  it('clearSession 不误删其他账号的缓存', () => {
    setCurrentUserId(1)
    setCache('workout_records', ['A 的'])
    setCurrentUserId(2)
    setCache('workout_records', ['B 的'])

    clearSession() // 登出 B

    setCurrentUserId(1)
    expect(getCache('workout_records')).toEqual(['A 的'])
  })
})

describe('身份代次（在途响应失效）', () => {
  it('换账号后代次 +1，旧代次判为失效', () => {
    setCurrentUserId(1)
    const gen = getIdentityGeneration()
    expect(isSameGeneration(gen)).toBe(true)

    setCurrentUserId(2)
    expect(isSameGeneration(gen)).toBe(false)
  })

  it('切换监护对象同样 +1', () => {
    setCurrentUserId(1)
    const gen = getIdentityGeneration()
    setActAsUserId(5)
    expect(isSameGeneration(gen)).toBe(false)
  })

  it('登出 +1', () => {
    setCurrentUserId(1)
    const gen = getIdentityGeneration()
    clearSession()
    expect(isSameGeneration(gen)).toBe(false)
  })

  it('重复设置同一个账号不 +1（避免无意义失效）', () => {
    setCurrentUserId(1)
    const gen = getIdentityGeneration()
    setCurrentUserId(1)
    expect(getIdentityGeneration()).toBe(gen)
  })
})

describe('旧的无身份缓存直接舍弃', () => {
  it('清掉没有身份段的旧键，保留新格式', () => {
    // 身份隔离上线前写下的键：没有 `u12:` / `public:` 段
    localStorage.setItem(
      'health_workout_records',
      JSON.stringify({ data: ['旧数据'], expiresAt: Date.now() + 1e6 })
    )
    setCurrentUserId(1)
    setCache('diet_meals', ['新数据'])
    setPublicCache('article_list', ['公共文章'])

    const removed = purgeUnscopedCache()

    expect(removed).toBe(1)
    expect(localStorage.getItem('health_workout_records')).toBeNull()
    // 新格式不受影响
    expect(getCache('diet_meals')).toEqual(['新数据'])
    expect(getPublicCache('article_list')).toEqual(['公共文章'])
  })
})

describe('迟到的异步响应不能写进新身份', () => {
  it('A 发起饮食请求 → 切到 B → A 的响应回来也不写入 store', async () => {
    // 手动控制响应时机，模拟"切账号之后旧请求才返回"
    let release: (v: unknown[]) => void = () => {}
    getByDateMock.mockReturnValueOnce(new Promise(res => { release = res }))

    setCurrentUserId(1)
    const { useDietStore } = await import('@/stores/diet')
    const store = useDietStore()

    const pending = store.fetchTodayMeals('2026-10-26')

    // 请求还没回来就切账号
    setCurrentUserId(2)

    release([{ mealId: 1, owner: 'A 的早餐' }])
    await pending

    // 修复前：A 的早餐会写进 store，B 看到别人吃了什么
    expect(store.currentMeals).toEqual([])
  })

  it('身份没变时正常写入（不能因为加了防护就全丢）', async () => {
    getByDateMock.mockResolvedValueOnce([{ mealId: 2, owner: '我自己的' }])

    setCurrentUserId(1)
    const { useDietStore } = await import('@/stores/diet')
    const store = useDietStore()

    await store.fetchTodayMeals('2026-10-27')
    expect(store.currentMeals).toEqual([{ mealId: 2, owner: '我自己的' }])
  })
})

describe('useWorkoutRecords 跨身份不串数据', () => {
  it('同一会话内切换账号后，旧记录被清空而不是继续显示', async () => {
    vi.resetModules()
    const mod = await import('@/composables/useWorkoutRecords')

    // A 登录并写入一条记录
    setCurrentUserId(1)
    const a = mod.useWorkoutRecords()
    a.add(SAMPLE)
    expect(a.records.value.length).toBe(1)

    // 切到 B —— 模块没重建，records 还是同一个 ref
    setCurrentUserId(2)
    const b = mod.useWorkoutRecords()

    // 修复前这里会是 1（B 看到 A 的记录）；现在必须被清空
    expect(b.records.value.length).toBe(0)
    expect(a.records.value.length).toBe(0) // 同一个 ref，A 的视图也不该再留着
  })

  it('切回 A 能重新读到自己的记录', async () => {
    vi.resetModules()
    const mod = await import('@/composables/useWorkoutRecords')

    setCurrentUserId(1)
    const a = mod.useWorkoutRecords()
    a.add(SAMPLE)

    setCurrentUserId(2)
    mod.useWorkoutRecords()

    setCurrentUserId(1)
    const back = mod.useWorkoutRecords()
    expect(back.records.value.length).toBe(1)
    expect(back.records.value[0].exerciseName).toBe('卧推')
  })

  it('resetWorkoutRecords 清空内存态，供登出流程显式调用', async () => {
    vi.resetModules()
    const mod = await import('@/composables/useWorkoutRecords')

    setCurrentUserId(1)
    const a = mod.useWorkoutRecords()
    a.add(SAMPLE)
    expect(a.records.value.length).toBe(1)

    mod.resetWorkoutRecords()
    expect(a.records.value.length).toBe(0)
  })
})
