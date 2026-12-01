import { DemoHttpError, fetchDemoData, fetchDemoList } from './demo'

export interface CatalogFood { foodId: number; foodName: string; foodCategory: string; calorie?: number | null; [key: string]: unknown }
const basis = '每100克可食部'
const sourceLabel = '食物成分数据库；原始来源记录待补齐'
const numeric = (value: unknown): number | null => {
  if (value === null || value === undefined || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) && number >= 0 ? number : null
}
const legacyAvailable = (error: unknown) => error instanceof DemoHttpError && [401, 403, 404].includes(error.status)

/** Rolling-upgrade adapter: read only the already-public approved list on older Java servers. */
export async function fetchFoodCatalog<T>(params: URLSearchParams): Promise<T> {
  try { return await fetchDemoData<T>(`/api/food/catalog?${params}`) }
  catch (error) {
    if (!legacyAvailable(error)) throw error
    const rows = await fetchDemoList<CatalogFood>('/api/food/list')
    const keyword = (params.get('keyword') || '').toLocaleLowerCase()
    const category = params.get('category') || ''
    const page = Number(params.get('page') || 0), size = Number(params.get('size') || 24)
    if (!Number.isInteger(page) || page < 0 || !Number.isInteger(size) || size < 1 || size > 100) throw new Error('分页参数无效')
    const filtered = rows.filter(food => (!category || food.foodCategory === category) && food.foodName.toLocaleLowerCase().includes(keyword))
    console.info('食物服务使用已公开列表兼容查询')
    return { items: filtered.slice(page * size, (page + 1) * size), page, size, total: filtered.length,
      totalPages: Math.ceil(filtered.length / size), categories: [...new Set(rows.map(food => food.foodCategory).filter(Boolean))].sort(), basis } as T
  }
}

export async function fetchFoodDetail<T>(id: number): Promise<T> {
  try { return await fetchDemoData<T>(`/api/food/catalog/${id}`) }
  catch (error) {
    if (!legacyAvailable(error)) throw error
    const rows = await fetchDemoList<CatalogFood>('/api/food/list')
    const food = rows.find(row => row.foodId === id)
    if (!food) throw new Error('食材不存在或尚未公开')
    const category = rows.filter(row => row.foodCategory === food.foodCategory)
    const values = category.map(row => numeric(row.calorie)).filter((v): v is number => v !== null).sort((a, b) => a - b)
    const current = numeric(food.calorie), middle = Math.floor(values.length / 2)
    const categoryStats = { totalCount: category.length, validCalorieCount: values.length,
      rank: current === null ? null : values.filter(v => v > current).length + 1,
      min: values[0] ?? null, max: values[values.length - 1] ?? null,
      median: values.length ? (values.length % 2 ? values[middle] : (values[middle - 1] + values[middle]) / 2) : null,
      average: values.length ? Math.round(values.reduce((a, b) => a + b, 0) / values.length * 100) / 100 : null }
    console.info('食物详情使用已公开列表兼容查询')
    return { food, categoryStats, neighbors: category.filter(row => row.foodId !== id).slice(0, 6), basis, sourceLabel } as T
  }
}
