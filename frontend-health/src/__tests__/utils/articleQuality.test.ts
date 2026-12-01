import { describe, expect, it } from 'vitest'
import {
  articleScoreMeta,
  articleStatusMeta,
  formatCheckValue,
  generationSourceLabel,
  parseJsonArray,
  parseJsonObject
} from '@/utils/articleQuality'

/**
 * 发布状态展示口径（与后端 ArticlePublishGate 对齐）。
 * 重点盯两条容易漂移的线：
 *   1. null / 未知状态不能被静默显示成"已发布"——那等于闸门没装；
 *   2. 分数分档要跨过 60 这条线（后端 MIN_SCORE），<60 必须是红色。
 */
describe('articleStatusMeta', () => {
  it('published → 已发布/绿', () => {
    expect(articleStatusMeta('published')).toEqual({ label: '已发布', cls: 'green' })
  })

  it('pending_review → 待复核/黄', () => {
    expect(articleStatusMeta('pending_review')).toEqual({ label: '待复核', cls: 'warn' })
  })

  it('rejected → 已阻断/红', () => {
    expect(articleStatusMeta('rejected')).toEqual({ label: '已阻断', cls: 'red' })
  })

  it('withdrawn → 已下线，正常终态不用报警红', () => {
    expect(articleStatusMeta('withdrawn')).toEqual({ label: '已下线', cls: 'warn' })
  })

  it('null/undefined 不当成已发布', () => {
    expect(articleStatusMeta(null).cls).toBe('warn')
    expect(articleStatusMeta(undefined).label).toBe('未知')
    expect(articleStatusMeta(null).label).not.toBe('已发布')
  })

  it('历史脏值原样透传但按待处理配色', () => {
    expect(articleStatusMeta('approved')).toEqual({ label: 'approved', cls: 'warn' })
  })
})

describe('articleScoreMeta', () => {
  it('>=90 绿', () => {
    expect(articleScoreMeta(95)).toEqual({ label: '95', cls: 'green' })
  })

  it('75-89 金', () => {
    expect(articleScoreMeta(80)).toEqual({ label: '80', cls: 'gold' })
  })

  it('60-74 黄', () => {
    expect(articleScoreMeta(60)).toEqual({ label: '60', cls: 'warn' })
  })

  it('<60 红（跨过闸门通过线）', () => {
    expect(articleScoreMeta(59).cls).toBe('red')
    expect(articleScoreMeta(0).cls).toBe('red')
  })

  it('null 不抛异常', () => {
    expect(articleScoreMeta(null).label).toBe('-')
    expect(articleScoreMeta(undefined).cls).toBe('warn')
  })
})

describe('generationSourceLabel', () => {
  it('三种来源都有中文名', () => {
    expect(generationSourceLabel('pipeline_v32')).toContain('流水线')
    expect(generationSourceLabel('import-mother')).toBe('外部母稿导入')
    expect(generationSourceLabel('regenerate-correction')).toBe('纠错重生成')
  })

  it('未知来源透传', () => {
    expect(generationSourceLabel('x')).toBe('x')
    expect(generationSourceLabel(null)).toBe('-')
  })
})

describe('JSON 字段解析', () => {
  it('合法数组字符串 → 数组', () => {
    expect(parseJsonArray('["a","b"]')).toEqual(['a', 'b'])
  })

  it('坏 JSON 不当异常抛出，包成单元素', () => {
    expect(parseJsonArray('not-json')).toEqual(['not-json'])
  })

  it('空串 → 空数组', () => {
    expect(parseJsonArray('')).toEqual([])
    expect(parseJsonArray(null)).toEqual([])
  })

  it('对象解析同理', () => {
    expect(parseJsonObject('{"a":1}')).toEqual({ a: 1 })
    expect(parseJsonObject('{bad')).toEqual({})
    expect(parseJsonObject(null)).toEqual({})
  })
})

describe('formatCheckValue', () => {
  it('数组顿号化', () => {
    expect(formatCheckValue(['字数异常', '图表提醒'])).toBe('字数异常；图表提醒')
  })

  it('空数组显示"无"', () => {
    expect(formatCheckValue([])).toBe('无')
  })

  it('对象转 JSON，标量转字符串', () => {
    expect(formatCheckValue({ a: 1 })).toBe('{"a":1}')
    expect(formatCheckValue(1024)).toBe('1024')
    expect(formatCheckValue(null)).toBe('-')
  })
})
