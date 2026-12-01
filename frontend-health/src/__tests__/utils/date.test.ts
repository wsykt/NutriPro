import { describe, it, expect } from 'vitest'
import { formatDateOnly, formatDateTimeCN, localDateString } from '../../utils/date'

describe('localDateString（本地日期，docs/201 D1）', () => {
  it('北京时间 00:30 算当天，而不是 UTC 前一天', () => {
    const prevTz = process.env.TZ
    process.env.TZ = 'Asia/Shanghai'
    try {
      const at0030 = new Date('2026-11-14T00:30:00+08:00')
      // 旧写法：UTC 切片 → 2026-11-13，这正是凌晨 0–8 点显示昨天的根因
      expect(at0030.toISOString().slice(0, 10)).toBe('2026-11-13')
      // 新写法：按本地年月日拼 → 2026-11-14
      expect(localDateString(at0030)).toBe('2026-11-14')
    } finally {
      if (prevTz === undefined) delete process.env.TZ
      else process.env.TZ = prevTz
    }
  })

  it('按本地日历取日期，月/日补零', () => {
    expect(localDateString(new Date(2026, 0, 5, 0, 0))).toBe('2026-01-05')
    expect(localDateString(new Date(2026, 11, 31, 23, 59))).toBe('2026-12-31')
  })

  it('缺省参数取当前本地日期', () => {
    const now = new Date()
    const expected = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
    expect(localDateString()).toBe(expected)
  })
})

describe('formatDateOnly', () => {
  it('ISO 字符串只保留日期部分', () => {
    expect(formatDateOnly('2026-10-17T09:30:00')).toBe('2026-10-17')
    expect(formatDateOnly('2026-10-17')).toBe('2026-10-17')
  })

  it('空值返回空串', () => {
    expect(formatDateOnly('')).toBe('')
    expect(formatDateOnly(null)).toBe('')
    expect(formatDateOnly(undefined)).toBe('')
    expect(formatDateOnly(0)).toBe('') // 与原实现的 !d 判断一致
  })

  it('非日期字符串原样透传（去掉 T 之后的内容）', () => {
    expect(formatDateOnly('not-a-date')).toBe('not-a-date')
  })
})

describe('formatDateTimeCN', () => {
  it('合法日期格式化为中文月-日 时:分', () => {
    // 用固定 UTC 时间，避免时区漂移
    const out = formatDateTimeCN('2026-10-17T09:30:00')
    expect(out).toMatch(/^\d{2}\/\d{2} \d{2}:\d{2}$/)
  })

  it('空值显示"刚刚"（FamilyRelation 原行为）', () => {
    expect(formatDateTimeCN('')).toBe('刚刚')
    expect(formatDateTimeCN(null)).toBe('刚刚')
    expect(formatDateTimeCN(undefined)).toBe('刚刚')
  })

  it('非法日期原样返回，不抛异常', () => {
    expect(formatDateTimeCN('garbage')).toBe('garbage')
    expect(formatDateTimeCN({})).toBe('[object Object]')
  })
})
