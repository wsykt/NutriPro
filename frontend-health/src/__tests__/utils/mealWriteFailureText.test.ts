import { describe, expect, it } from 'vitest'
import {
  MEAL_CHANGED_MESSAGE,
  isMealChanged,
  mealWriteFailureText,
  suggestedAction,
} from '@/utils/apiError'

/** docs/221：一餐修改/删除的冲突、超限、处理中文案 */
describe('饮食记录并发与批量提示（docs/221）', () => {
  const axiosError = (status: number, errorCode: string, message: string) => ({
    response: { status, data: { errorCode, message } },
  })

  it('版本过期：明确说"已被修改"，不显示成普通保存失败', () => {
    const e = axiosError(409, 'DIET_MEAL_CHANGED', '这一餐已被修改，请刷新后重试')
    expect(isMealChanged(e)).toBe(true)
    expect(mealWriteFailureText(e)).toBe('这一餐已被修改，请刷新后重试')
    expect(MEAL_CHANGED_MESSAGE).toBe('这一餐已被修改，请刷新后重试')
    expect(suggestedAction(e)).toBe('refresh')
  })

  it('旧客户端缺版本号：同样走"刷新后重试"，不静默覆盖', () => {
    const e = axiosError(400, 'DIET_MEAL_REVISION_REQUIRED', '缺少记录版本号，请刷新后重试')
    expect(mealWriteFailureText(e)).toBe(MEAL_CHANGED_MESSAGE)
    expect(suggestedAction(e)).toBe('refresh')
  })

  it('超过条数上限：直接给出"一次最多记录 N 条"和当前条数', () => {
    const e = axiosError(400, 'DIET_ITEMS_LIMIT_EXCEEDED', '一次最多记录 20 条食物，当前 25 条')
    expect(mealWriteFailureText(e)).toBe(
      '一次最多记录 20 条食物，当前 25 条。本次没有保存任何改动。',
    )
    expect(suggestedAction(e)).toBe('fix_input')
  })

  it('同一操作正在处理：提示稍后重试，不谎称成功或失败', () => {
    const e = axiosError(409, 'RETRY_LATER', '同一操作正在处理中，请稍后重试')
    expect(mealWriteFailureText(e)).toBe('同一操作正在处理中，请稍后重试。')
    expect(suggestedAction(e)).toBe('retry')
  })

  it('普通 5xx 仍按"可能没写入"的通用文案兜底', () => {
    const e = axiosError(503, 'SOMETHING_ELSE', '服务异常')
    expect(mealWriteFailureText(e)).toContain('本次记录可能没有写入')
  })
})
