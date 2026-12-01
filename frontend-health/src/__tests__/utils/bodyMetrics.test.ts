import { describe, it, expect } from 'vitest'
import {
  calcBmi, calcBmr, bmiBand, bmiBandPair, normalizeGender,
} from '@/utils/bodyMetrics'

describe('BMI 计算', () => {
  it('60kg / 165cm ≈ 22.0', () => {
    expect(calcBmi(60, 165)).toBeCloseTo(22.0, 1)
  })

  it('参数缺失或非正数返回 null（不猜）', () => {
    expect(calcBmi(null, 165)).toBeNull()
    expect(calcBmi(60, null)).toBeNull()
    expect(calcBmi(0, 165)).toBeNull()
    expect(calcBmi(60, 0)).toBeNull()
    expect(calcBmi(undefined, undefined)).toBeNull()
  })
})

describe('BMI 分级（与后端 BMI_BANDS 同口径）', () => {
  it('五档标签', () => {
    expect(bmiBand(17.0)).toBe('过低')
    expect(bmiBand(19.0)).toBe('偏低')
    expect(bmiBand(22.0)).toBe('正常')
    expect(bmiBand(26.0)).toBe('偏高')
    expect(bmiBand(30.0)).toBe('超高')
  })

  it('档位 id 与知识库硬过滤键一致', () => {
    expect(bmiBandPair(17.0).id).toBe('very_low')
    expect(bmiBandPair(19.0).id).toBe('low')
    expect(bmiBandPair(22.0).id).toBe('normal')
    expect(bmiBandPair(26.0).id).toBe('high')
    expect(bmiBandPair(30.0).id).toBe('very_high')
  })

  it('边界取半开区间：24.0 属偏高、28.0 属超高', () => {
    expect(bmiBand(23.9)).toBe('正常')
    expect(bmiBand(24.0)).toBe('偏高')
    expect(bmiBand(27.9)).toBe('偏高')
    expect(bmiBand(28.0)).toBe('超高')
  })

  it('非法输入返回 null', () => {
    expect(bmiBand(null)).toBeNull()
    expect(bmiBand(0)).toBeNull()
    expect(bmiBand(-1)).toBeNull()
  })
})

describe('BMR 计算（Mifflin-St Jeor）', () => {
  it('男：10*70 + 6.25*175 - 5*30 + 5 = 1649', () => {
    expect(calcBmr(70, 175, 30, '男')).toBe(1649)
    expect(calcBmr(70, 175, 30, 'male')).toBe(1649)
  })

  it('女：10*60 + 6.25*165 - 5*30 - 161 = 1320', () => {
    expect(calcBmr(60, 165, 30, '女')).toBe(1320)
    expect(calcBmr(60, 165, 30, 'female')).toBe(1320)
  })

  it('中英文与常见别名等价', () => {
    expect(calcBmr(70, 175, 30, '男性')).toBe(calcBmr(70, 175, 30, 'm'))
    expect(calcBmr(60, 165, 30, '女性')).toBe(calcBmr(60, 165, 30, 'F'))
  })

  it('性别认不出返回 null —— 不默认按男性（两处旧实现口径相反）', () => {
    expect(calcBmr(70, 175, 30, 'unknown')).toBeNull()
    expect(calcBmr(70, 175, 30, null)).toBeNull()
    expect(calcBmr(70, 175, 30, '')).toBeNull()
  })

  it('身高体重年龄非法返回 null', () => {
    expect(calcBmr(0, 175, 30, '男')).toBeNull()
    expect(calcBmr(70, 0, 30, '男')).toBeNull()
    expect(calcBmr(70, 175, 0, '男')).toBeNull()
  })
})

describe('性别归一化', () => {
  it('认得出', () => {
    expect(normalizeGender('男')).toBe('male')
    expect(normalizeGender('Male')).toBe('male')
    expect(normalizeGender(' 女 ')).toBe('female')
    expect(normalizeGender('FEMALE')).toBe('female')
  })

  it('认不出返回 null', () => {
    expect(normalizeGender('未知')).toBeNull()
    expect(normalizeGender(undefined)).toBeNull()
    expect(normalizeGender('')).toBeNull()
  })
})
