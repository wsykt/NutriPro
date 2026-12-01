/**
 * 文章标签规范化（2026-10-20）
 *
 * 库里 42/72 篇的 `category` 是 `/` 拼接的复合值，最长是全部 6 个分类。
 * 若直接当字符串用：筛选条会出现读不懂的长串、星轨节点数爆炸。
 * 这组测试钉住拆分与"取主分类"的语义。
 */
import { describe, it, expect } from 'vitest'
import { splitTags, primaryTag } from '@/utils/articleTags'

describe('articleTags', () => {
  it('单值原样返回', () => {
    expect(splitTags('慢病管理')).toEqual(['慢病管理'])
    expect(primaryTag('慢病管理')).toBe('慢病管理')
  })

  it('复合值按 / 拆分并去空白', () => {
    expect(splitTags('慢病管理/ 运动营养 /消化健康'))
      .toEqual(['慢病管理', '运动营养', '消化健康'])
  })

  it('主分类取第一段（复合值不再整串当标签）', () => {
    const full = '慢病管理/运动营养/消化健康/母婴营养/老年营养/青少年营养'
    expect(primaryTag(full)).toBe('慢病管理')
    expect(splitTags(full)).toHaveLength(6)
  })

  it('空值/空串/纯斜杠返回空数组，不产生空标签', () => {
    expect(splitTags('')).toEqual([])
    expect(splitTags(undefined)).toEqual([])
    expect(splitTags(null)).toEqual([])
    expect(splitTags('//')).toEqual([])
    expect(primaryTag(undefined)).toBe('')
  })
})
