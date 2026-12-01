import { describe, it, expect, vi } from 'vitest'
import {
  isSilentError, isUnknownResult, errorText, handleApiError, errorCodeOf, suggestedAction,
  actionLabel, isWriteConflict, WRITE_CONFLICT_MESSAGE, writeFailureText, readFailureText,
} from '@/utils/apiError'

/**
 * API 错误的分类处理（T2 / 契约 C03）。
 *
 * 背景：切换账号时在途请求会得到两种"不该打扰用户"的结果 ——
 * 读请求被丢弃（正常行为）、写请求结果未知（不能当失败也不能当成功）。
 *
 * 如果所有页面都用 `ElMessage.error(e.message)` 统一处理：
 * - 读请求被丢弃会弹一句莫名其妙的错误（噪音）
 * - 写请求未知会说"操作失败"，诱导用户重复提交（误导）
 */

describe('isSilentError', () => {
  it('stale 读请求错误 → 静默', () => {
    expect(isSilentError({ __stale: true })).toBe(true)
  })

  it('带 silent 标记 → 静默', () => {
    expect(isSilentError({ silent: true })).toBe(true)
  })

  it('普通错误不静默', () => {
    expect(isSilentError(new Error('网络错误'))).toBe(false)
  })

  it('null/undefined 不崩', () => {
    expect(isSilentError(null)).toBe(false)
    expect(isSilentError(undefined)).toBe(false)
  })
})

describe('isUnknownResult', () => {
  it('识别结果待确认', () => {
    expect(isUnknownResult({ __unknownResult: true })).toBe(true)
  })

  it('普通错误不是', () => {
    expect(isUnknownResult(new Error('x'))).toBe(false)
  })
})

describe('errorText', () => {
  it('优先用后端 message', () => {
    expect(errorText({ response: { data: { message: '原稿已被修改' } } })).toBe('原稿已被修改')
  })

  it('退到 biz.message', () => {
    expect(errorText({ biz: { message: '业务错误' } })).toBe('业务错误')
  })

  it('退到 Error.message', () => {
    expect(errorText(new Error('网络超时'))).toBe('网络超时')
  })

  it('都没有时用兜底', () => {
    expect(errorText({}, '自定义兜底')).toBe('自定义兜底')
  })
})

describe('handleApiError', () => {
  it('静默错误不调用提示', () => {
    const notify = vi.fn()
    expect(handleApiError({ __stale: true }, notify)).toBe('silent')
    expect(notify).not.toHaveBeenCalled()
  })

  it('结果未知 → 提示"待确认"，不是"失败"', () => {
    const notify = vi.fn()
    const r = handleApiError({ __unknownResult: true, message: '操作结果待确认' }, notify)
    expect(r).toBe('unknown')
    expect(notify).toHaveBeenCalledWith('操作结果待确认')
    expect(notify.mock.calls[0][0]).not.toContain('失败')
  })

  it('普通错误 → 提示后端文案', () => {
    const notify = vi.fn()
    const r = handleApiError({ response: { data: { message: '无权访问' } } }, notify)
    expect(r).toBe('notified')
    expect(notify).toHaveBeenCalledWith('无权访问')
  })

  it('没有可用文案时用兜底', () => {
    const notify = vi.fn()
    handleApiError({}, notify, '保存失败')
    expect(notify).toHaveBeenCalledWith('保存失败')
  })
})


// ---------------------------------------------------------------- 业务错误码

describe('errorCodeOf', () => {
  it('从拦截器塞的顶层字段取', () => {
    expect(errorCodeOf({ errorCode: 'ARTICLE_CHANGED' })).toBe('ARTICLE_CHANGED')
  })

  it('从 biz 里取', () => {
    expect(errorCodeOf({ biz: { errorCode: 'STATE_CONFLICT' } })).toBe('STATE_CONFLICT')
  })

  it('从 response.data 里取', () => {
    expect(errorCodeOf({ response: { data: { errorCode: 'RETRY_LATER' } } })).toBe('RETRY_LATER')
  })

  it('没有时返回 null', () => {
    expect(errorCodeOf(new Error('x'))).toBeNull()
    expect(errorCodeOf(null)).toBeNull()
  })
})

describe('suggestedAction', () => {
  it('原稿变了 → 刷新', () => {
    expect(suggestedAction({ errorCode: 'ARTICLE_CHANGED' })).toBe('refresh')
  })

  it('系统繁忙 → 重试', () => {
    expect(suggestedAction({ errorCode: 'RETRY_LATER' })).toBe('retry')
  })

  it('载荷非法 → 改输入', () => {
    expect(suggestedAction({ errorCode: 'INVALID_CANDIDATE_PAYLOAD' })).toBe('fix_input')
  })

  it('未登录 → 重新登录', () => {
    expect(suggestedAction({ errorCode: 'UNAUTHORIZED' })).toBe('login')
  })

  it('无权限 → 没有可用动作', () => {
    expect(suggestedAction({ errorCode: 'FORBIDDEN' })).toBe('none')
  })

  it('未知码 → none（不瞎猜）', () => {
    expect(suggestedAction({ errorCode: 'SOMETHING_NEW' })).toBe('none')
  })

  it('没有码 → none', () => {
    expect(suggestedAction(new Error('x'))).toBe('none')
  })
})

// ---------------------------------------------------------------- 写回确认冲突（docs/198）

describe('isWriteConflict', () => {
  it('Python 409 + detail=WRITE_CONFLICT → 冲突', () => {
    expect(isWriteConflict({ response: { status: 409, data: { detail: 'WRITE_CONFLICT' } } })).toBe(true)
  })

  it('Java 转发 409 + errorCode → 冲突', () => {
    expect(isWriteConflict({
      response: { status: 409, data: { errorCode: 'IDEMPOTENCY_CONTENT_CONFLICT' } },
    })).toBe(true)
  })

  it('拦截器塞的顶层 errorCode → 冲突', () => {
    expect(isWriteConflict({ errorCode: 'IDEMPOTENCY_CONTENT_CONFLICT' })).toBe(true)
  })

  it('普通 409（并发进行中）不算内容冲突', () => {
    expect(isWriteConflict({ response: { status: 409, data: { error: 'duplicate write in progress' } } })).toBe(false)
  })

  it('502 写回失败不算内容冲突', () => {
    expect(isWriteConflict({ response: { status: 502, data: { detail: 'WRITE_FAILED' } } })).toBe(false)
  })

  it('null/undefined 不崩', () => {
    expect(isWriteConflict(null)).toBe(false)
    expect(isWriteConflict(undefined)).toBe(false)
  })

  it('文案明确说不一致，且不含"成功"', () => {
    expect(WRITE_CONFLICT_MESSAGE).toContain('不一致')
    expect(WRITE_CONFLICT_MESSAGE).not.toContain('成功')
  })
})

describe('actionLabel', () => {
  it('每种动作都有文案', () => {
    expect(actionLabel('refresh')).toBe('刷新后重试')
    expect(actionLabel('retry')).toBe('稍后重试')
    expect(actionLabel('fix_input')).toBe('修改后重新提交')
    expect(actionLabel('login')).toBe('重新登录')
  })

  it('none 没有按钮', () => {
    expect(actionLabel('none')).toBeNull()
  })
})

// ---------------------------------------------------------------- 写回失败文案（docs/201 D5）

describe('writeFailureText', () => {
  it('5xx 不暴露 axios 英文原文，说明原因与下一步', () => {
    const msg = writeFailureText({ message: 'Request failed with status code 500', response: { status: 500 } })
    expect(msg).not.toContain('Request failed')
    expect(msg).toContain('500')
    expect(msg).toContain('重试')
    expect(msg).toContain('不会重复记录')
  })

  it('网络不可达给出可执行提示', () => {
    const msg = writeFailureText(new Error('Network Error'))
    expect(msg).toContain('网络')
    expect(msg).toContain('重试')
    expect(msg).not.toContain('Network Error')
  })

  it('超时说"结果未确认"，不断言已失败', () => {
    const msg = writeFailureText({ code: 'ECONNABORTED', message: 'timeout of 30000ms exceeded' })
    expect(msg).toContain('超时')
    expect(msg).toContain('未确认')
  })

  it('401 提示重新登录', () => {
    expect(writeFailureText({ response: { status: 401 } })).toContain('重新登录')
  })

  it('4xx 优先用服务端中文原因', () => {
    const msg = writeFailureText({ response: { status: 400, data: { message: '份量必须大于 0' } } })
    expect(msg).toContain('份量必须大于 0')
    expect(msg).toContain('没有写入')
  })
})

/**
 * 读失败文案（T15）：原因 + 下一步，且不能把英文 axios 原文丢给用户。
 */
describe('readFailureText', () => {
  it('404 说明不存在，并给出刷新/返回的下一步', () => {
    const msg = readFailureText({ response: { status: 404 } }, '科普文章')
    expect(msg).toContain('科普文章')
    expect(msg).toContain('不存在或已下线')
    expect(msg).toContain('刷新')
  })

  it('403 说明无权限，并给出换账号/联系管理员', () => {
    const msg = readFailureText({ response: { status: 403 } }, '训练记录')
    expect(msg).toContain('没有查看权限')
    expect(msg).toContain('切换账号')
  })

  it('500 说明服务异常，提示稍后重新加载', () => {
    const msg = readFailureText({ response: { status: 500 } }, '周报')
    expect(msg).toContain('HTTP 500')
    expect(msg).toContain('重新加载')
  })

  it('断网提示检查网络后重试，不出现英文原文', () => {
    const msg = readFailureText(new Error('Network Error'), '数据')
    expect(msg).toContain('网络')
    expect(msg).toContain('重新加载')
    expect(msg).not.toMatch(/Network Error|Request failed/i)
  })

  it('4xx 优先用服务端中文原因', () => {
    const msg = readFailureText({ response: { status: 422, data: { message: '报表周期不合法' } } }, '周报')
    expect(msg).toContain('报表周期不合法')
    expect(msg).toContain('重新加载')
  })
})
