import { describe, it, expect } from 'vitest'
import {
  ATWATER,
  atwaterKcal,
  macroKcal,
  scalePer100g,
} from '@/utils/nutrition'

/**
 * 营养折算口径的测试。
 *
 * 这些断言同时是**前后端口径契约**：后端的 calorie/protein/carb/fat 一律为
 * 「每 100 克」值，前端任何页面要展示"实际摄入了多少"，都必须走 scalePer100g。
 * 一旦后端改口径，这里能第一时间发现（而不是线上数字集体错掉）。
 */
describe('scalePer100g', () => {
  it('按克数折算每 100 克值', () => {
    // 菠菜 28 kcal/100g，吃 200g → 56 kcal
    expect(scalePer100g(28, 200)).toBe(56)
  })

  it('100g 时等于原值', () => {
    expect(scalePer100g(139, 100)).toBe(139)
  })

  it('支持小数克数', () => {
    expect(scalePer100g(65, 150.5)).toBeCloseTo(97.825, 3)
  })

  it('克数为 0 / 负 / 非数返回 0', () => {
    expect(scalePer100g(28, 0)).toBe(0)
    expect(scalePer100g(28, -50)).toBe(0)
    expect(scalePer100g(28, NaN)).toBe(0)
  })

  it('营养值为 null/undefined 返回 0', () => {
    expect(scalePer100g(null, 200)).toBe(0)
    expect(scalePer100g(undefined, 200)).toBe(0)
  })
})

describe('atwaterKcal', () => {
  it('按 4/4/9 反算热量', () => {
    expect(atwaterKcal(10, 20, 5)).toBe(10 * 4 + 20 * 4 + 5 * 9)
  })

  it('鸡蛋：139 kcal 与 13.1/2.4/8.6 自洽', () => {
    // 后端《中国食物成分表》的代表值；反算 139.4 ≈ 标称 139
    expect(atwaterKcal(13.1, 2.4, 8.6)).toBeCloseTo(139.4, 1)
  })

  it('纯牛奶：65 kcal 与 3.3/4.9/3.6 自洽', () => {
    expect(atwaterKcal(3.3, 4.9, 3.6)).toBeCloseTo(65, 0)
  })

  it('缺失字段按 0 计', () => {
    expect(atwaterKcal(null, undefined, 10)).toBe(90)
  })
})

describe('macroKcal', () => {
  it('蛋白/碳水 4，脂肪 9', () => {
    expect(macroKcal(10, 'protein')).toBe(40)
    expect(macroKcal(10, 'carb')).toBe(40)
    expect(macroKcal(10, 'fat')).toBe(90)
  })

  it('与 ATWATER 常量一致', () => {
    expect(ATWATER).toEqual({ protein: 4, carb: 4, fat: 9 })
    expect(macroKcal(5, 'protein')).toBe(5 * ATWATER.protein)
    expect(macroKcal(5, 'fat')).toBe(5 * ATWATER.fat)
  })

  it('非数值返回 0', () => {
    expect(macroKcal(NaN, 'protein')).toBe(0)
    expect(macroKcal(null, 'fat')).toBe(0)
  })
})
