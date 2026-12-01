import { describe, expect, it } from 'vitest'
import {
  explainAudienceError,
  formatAudienceError
} from '@/utils/articleAudienceError'

/**
 * 人群门禁的提示口径（与 Java ErrorCode / AI 原因码对齐）。
 *
 * 重点盯三条：
 *   1. 三个码必须给出**不同的用户动作**，不能都退化成"生成失败"；
 *   2. 认不出的码不能编造动作，只显示后端原文；
 *   3. 后端原文要附在后面，便于核对具体人群。
 */
describe('explainAudienceError', () => {
  it('冲突码 → 改人群或改题目', () => {
    const hint = explainAudienceError(
      'ARTICLE_AUDIENCE_CONFLICT',
      '题目指向的人（孕妇）与文章声明的目标人群（普通成人）不一致'
    )
    expect(hint.kind).toBe('conflict')
    expect(hint.title).toBe('人群冲突')
    expect(hint.hint).toContain('目标人群')
    expect(hint.message).toContain('孕妇')
  })

  it('需要澄清码 → 明确按哪一个人群写', () => {
    const hint = explainAudienceError('ARTICLE_AUDIENCE_UNCLEAR', '题目涉及糖尿病')
    expect(hint.kind).toBe('unclear')
    expect(hint.title).toBe('需要确认人群')
    expect(hint.hint).toContain('明确按哪一个人群')
  })

  it('未声明码 → 先选目标人群，不默认普通成人', () => {
    const hint = explainAudienceError('ARTICLE_AUDIENCE_NOT_DECLARED', '未声明文章目标人群')
    expect(hint.kind).toBe('not_declared')
    expect(hint.hint).toContain('不会默认按普通成人写')
  })

  it('未知码 → 不编造动作，只显示原文', () => {
    const hint = explainAudienceError('SOMETHING_ELSE', '网关超时')
    expect(hint.kind).toBe('unknown')
    expect(hint.hint).toBe('')
    expect(hint.message).toBe('网关超时')
  })

  it('没有 message 时兜底为"操作失败"，不留空白', () => {
    expect(explainAudienceError(undefined, undefined).message).toBe('操作失败')
    expect(explainAudienceError('', '').message).toBe('操作失败')
  })

  it('三种码互不重叠（防止复制粘贴导致同一个动作）', () => {
    const kinds = [
      explainAudienceError('ARTICLE_AUDIENCE_CONFLICT').kind,
      explainAudienceError('ARTICLE_AUDIENCE_UNCLEAR').kind,
      explainAudienceError('ARTICLE_AUDIENCE_NOT_DECLARED').kind
    ]
    expect(new Set(kinds).size).toBe(3)
  })
})

describe('formatAudienceError', () => {
  it('已知码：标题 + 动作 +（后端原文）', () => {
    const text = formatAudienceError(
      explainAudienceError('ARTICLE_AUDIENCE_CONFLICT', '人群不一致')
    )
    expect(text).toMatch(/^人群冲突：/)
    expect(text).toContain('人群不一致')
    expect(text).toMatch(/）$/)
  })

  it('未知码：原样返回，不拼空括号', () => {
    expect(formatAudienceError(explainAudienceError('X', 'boom'))).toBe('boom')
  })

  it('已知码但没有原文：不留空括号', () => {
    const text = formatAudienceError(explainAudienceError('ARTICLE_AUDIENCE_UNCLEAR'))
    expect(text).not.toContain('（）')
    expect(text).toMatch(/^需要确认人群：/)
  })
})
