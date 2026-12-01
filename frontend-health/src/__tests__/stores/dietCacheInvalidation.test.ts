import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { setCache, getCache } from '@/utils/storage'
import { localDateString } from '@/utils/date'
import { useDietStore } from '@/stores/diet'

/**
 * 饮食缓存失效（docs/201 D2）。
 *
 * 现场：AI 写回成功 → 跳回饮食页 → 早餐仍 0 项，F5 也一样，清掉
 * `diet_meals_<date>` 后才出现。根因是 fetchTodayMeals 先读 5 分钟 TTL 缓存，
 * 而写回路径从未失效它。
 */
const mocks = vi.hoisted(() => ({ getByDate: vi.fn(), updateMeal: vi.fn() }))

vi.mock('@/api', () => ({
  api: {
    diet: {
      getByDate: mocks.getByDate,
      add: vi.fn(),
      deleteMeal: vi.fn(),
      analyze: vi.fn(),
      updateMeal: mocks.updateMeal,
      analyzeMeal: vi.fn()
    }
  }
}))

describe('饮食写回后缓存失效（D2）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mocks.getByDate.mockReset()
    mocks.updateMeal.mockReset()
  })

  it('不失效时会命中旧缓存（复现 D2）', async () => {
    setCache('diet_meals_2026-11-14', [{ mealId: 1, mealType: '早餐', items: [] }])
    mocks.getByDate.mockResolvedValue([{ mealId: 2, mealType: '早餐', items: [{ foodName: '牛奶' }] }])

    const store = useDietStore()
    await store.fetchTodayMeals('2026-11-14')

    // 缓存命中，根本没发请求：新写入的牛奶看不到
    expect(mocks.getByDate).not.toHaveBeenCalled()
    expect(store.currentMeals).toEqual([{ mealId: 1, mealType: '早餐', items: [] }])
  })

  it('失效后重新拉取到新数据，不会读到旧记录', async () => {
    setCache('diet_meals_2026-11-14', [{ mealId: 1, mealType: '早餐', items: [] }])
    const fresh = [{ mealId: 2, mealType: '早餐', items: [{ foodName: '牛奶' }] }]
    mocks.getByDate.mockResolvedValue(fresh)

    const store = useDietStore()
    // 写回成功后 AiConsult 调用的就是这个入口
    store.invalidateDietCache('2026-11-14')
    await store.fetchTodayMeals('2026-11-14')

    expect(mocks.getByDate).toHaveBeenCalledWith('2026-11-14')
    expect(store.currentMeals).toEqual(fresh)
    // 新结果已回写缓存，下一次进入仍是新数据
    expect(getCache('diet_meals_2026-11-14')).toEqual(fresh)
  })

  it('同时失效营养分析缓存与所在月份缓存，不误删其他日期', () => {
    setCache('diet_meals_2026-11-14', [])
    setCache('diet_nutrition_2026-11-14', { total: { calorie: 0 } })
    setCache('diet_meals_2026-11', [])
    setCache('diet_nutrition_2026-11', {})
    setCache('diet_meals_2026-11-15', [{ mealId: 9 }])

    const store = useDietStore()
    store.invalidateDietCache('2026-11-14')

    expect(getCache('diet_meals_2026-11-14')).toBeNull()
    expect(getCache('diet_nutrition_2026-11-14')).toBeNull()
    expect(getCache('diet_meals_2026-11')).toBeNull()
    expect(getCache('diet_nutrition_2026-11')).toBeNull()
    expect(getCache('diet_meals_2026-11-15')).toEqual([{ mealId: 9 }])
  })

  it('凌晨 00:30 默认取本地今天，而不是 UTC 昨天（D1）', async () => {
    const prevTz = process.env.TZ
    process.env.TZ = 'Asia/Shanghai'
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-14T00:30:00+08:00'))
    try {
      mocks.getByDate.mockResolvedValue([])
      const store = useDietStore()
      await store.fetchTodayMeals()
      expect(mocks.getByDate).toHaveBeenCalledWith('2026-11-14')
    } finally {
      vi.useRealTimers()
      if (prevTz === undefined) delete process.env.TZ
      else process.env.TZ = prevTz
    }
  })

  it('日期缺失/非法时按本地今天失效', () => {
    const today = localDateString()
    setCache(`diet_meals_${today}`, [{ mealId: 1 }])

    const store = useDietStore()
    store.invalidateDietCache('')
    store.invalidateDietCache('not-a-date')

    expect(getCache(`diet_meals_${today}`)).toBeNull()
  })

  it('修改份量后失效缓存，饮食页重新拉取到改后的餐', async () => {
    setCache('diet_meals_2026-11-14', [{ mealId: 3, mealType: '午餐', items: [{ foodName: '米饭', eatWeight: 100 }] }])
    const snapshot = {
      meal_id: 3,
      eat_date: '2026-11-14',
      meal_type: '午餐',
      items: [{ food_id: 9, food_name: '米饭', eat_weight_g: 200 }],
      nutrition: { totals: { calorie: 232 }, coverage: { complete: true }, calculation: { calc_version: 'nc-1' } }
    }
    mocks.updateMeal.mockResolvedValue(snapshot)
    mocks.getByDate.mockResolvedValue([{ mealId: 3, mealType: '午餐', items: [{ foodName: '米饭', eatWeight: 200 }] }])

    const store = useDietStore()
    const result = await store.updateMeal(3, {
      eatDate: '2026-11-14',
      mealType: '午餐',
      items: [{ foodId: 9, eatWeight: 200 }]
    })

    expect(result).toEqual(snapshot)
    expect(getCache('diet_meals_2026-11-14')).toBeNull()
    // 不刷新页面，下一次读取就是改后的份量
    await store.fetchTodayMeals('2026-11-14')
    expect(mocks.getByDate).toHaveBeenCalledWith('2026-11-14')
    expect(store.currentMeals[0].items[0].eatWeight).toBe(200)
  })

  it('修改失败时不失效缓存，旧数据仍然可用且不会误报成功', async () => {
    setCache('diet_nutrition_2026-11-14', { total: { calorie: 500 } })
    mocks.updateMeal.mockRejectedValue(new Error('boom'))

    const store = useDietStore()
    await expect(store.updateMeal(3, {
      eatDate: '2026-11-14',
      mealType: '午餐',
      items: [{ foodId: 9, eatWeight: 200 }]
    })).rejects.toThrow('boom')

    expect(getCache('diet_nutrition_2026-11-14')).toEqual({ total: { calorie: 500 } })
  })

  it('删除后失效缓存，并把这一餐从当前列表移除（不刷新即可反映）', async () => {
    setCache('diet_meals_2026-11-14', [{ mealId: 3 }, { mealId: 4 }])
    setCache('diet_nutrition_2026-11-14', { total: { calorie: 500 } })

    const store = useDietStore()
    store.currentMeals = [{ mealId: 3 }, { mealId: 4 }]
    await store.deleteMeal(3, '2026-11-14')

    expect(getCache('diet_meals_2026-11-14')).toBeNull()
    expect(getCache('diet_nutrition_2026-11-14')).toBeNull()
    expect(store.currentMeals.map((m: any) => m.mealId)).toEqual([4])
  })
})
