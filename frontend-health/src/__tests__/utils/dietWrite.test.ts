import { describe, expect, it } from 'vitest'
import { extractConfirmedMealId } from '@/utils/dietWrite'

describe('记录成功后拿到 meal_id（docs/209 闭环接缝）', () => {
  it('前端拦截器已拆一层：res.data 就是 Python 的 data 段', () => {
    expect(extractConfirmedMealId({ code: 200, data: { meal_id: 12, written: 1 } })).toBe(12)
  })

  it('未拆层时也能从 data.data 取到', () => {
    expect(extractConfirmedMealId({ data: { data: { meal_id: 12 } } })).toBe(12)
  })

  it('直接返回聚合对象时可用', () => {
    expect(extractConfirmedMealId({ meal_id: 8 })).toBe(8)
  })

  it('字符串 id 归一为数字', () => {
    expect(extractConfirmedMealId({ data: { meal_id: '7' } })).toBe(7)
  })

  it('缺失/非法时不臆造 id，记录卡改为"营养结果暂时取不到"', () => {
    expect(extractConfirmedMealId({ data: {} })).toBeNull()
    expect(extractConfirmedMealId({ data: { meal_id: 0 } })).toBeNull()
    expect(extractConfirmedMealId(null)).toBeNull()
  })
})
