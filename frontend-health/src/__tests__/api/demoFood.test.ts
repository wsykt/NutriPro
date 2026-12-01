import { afterEach, it, expect, vi } from 'vitest'
import { fetchFoodCatalog, fetchFoodDetail } from '@/api/demoFood'
afterEach(() => vi.unstubAllGlobals())

it.each([401, 403, 404])('旧服务%s只从已有公开列表读取，缺失与零值不混淆', async (status) => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.startsWith('/api/food/catalog')
    ? { ok: false, status }
    : { ok: true, json: async () => ({ data: [{ foodId: 1, foodName: 'A', foodCategory: '类', calorie: 0 },
      { foodId: 2, foodName: 'B', foodCategory: '类', calorie: 20 }, { foodId: 3, foodName: 'C', foodCategory: '类', calorie: null }] }) }))
  const detail = await fetchFoodDetail<any>(1)
  expect(detail.categoryStats).toMatchObject({ rank: 2, validCalorieCount: 2, median: 10, average: 10 })
  const catalog = await fetchFoodCatalog<any>(new URLSearchParams({ keyword: 'B', page: '0', size: '24' }))
  expect(catalog.items.map((row: any) => row.foodId)).toEqual([2])
})

it('公开列表也拒绝访问时保留错误', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 403 })))
  await expect(fetchFoodDetail(1)).rejects.toThrow('403')
})

it('服务500不降级以免掩盖故障', async () => {
  const fetch = vi.fn(async () => ({ ok: false, status: 500 }))
  vi.stubGlobal('fetch', fetch)
  await expect(fetchFoodDetail(1)).rejects.toThrow('500')
  expect(fetch).toHaveBeenCalledTimes(1)
})
