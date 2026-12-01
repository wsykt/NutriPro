import { describe, it, expect, beforeEach } from 'vitest'
import { instance } from '@/api'
import { setToken, getToken } from '@/utils/storage'
import { errorCodeOf } from '@/utils/apiError'

/**
 * 响应拦截器的登录态策略（docs/352）。
 *
 * 判据只有一条：**只有 401（登录态失效）才清会话**。
 * 403 是"已登录但没有权限 / 功能未开启"，清登录态属于误判 ——
 * 用户会被踢到登录页，看不到真正的原因（如"提醒功能未启用"）。
 *
 * 这些用例直接调拦截器的 rejected 回调，不经过网络：
 * 断言的是"拦截器做了什么"，不是"axios 会不会抛"。
 */
const rejected = (instance as any).interceptors.response.handlers[0].rejected

function httpError(status: number, body?: any, url = '/ai/reminders') {
  return {
    config: { url, method: 'post', headers: {} },
    response: { status, data: body === undefined ? '' : body }
  }
}

describe('响应拦截器：401 才清登录态，403 就地提示', () => {
  beforeEach(() => {
    setToken('session-token-347')
    window.location.hash = '#/dashboard/health-report'
  })

  it('403 FEATURE_DISABLED（提醒功能未开启）保留登录态，不跳登录页', async () => {
    const err = httpError(403, {
      code: 403,
      message: '提醒功能未启用（REMINDER_SCHEDULE_ENABLED=false）',
      errorCode: 'FEATURE_DISABLED'
    })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBe('session-token-347')
    expect(window.location.hash).toBe('#/dashboard/health-report')
    // 机器码仍然提到顶层：页面可以据此给"去开启功能"的提示
    expect(errorCodeOf(err)).toBe('FEATURE_DISABLED')
  })

  it('403 FORBIDDEN（权限不足）保留登录态，不跳登录页', async () => {
    const err = httpError(403, { code: 403, message: '无权操作该用户的数据', errorCode: 'FORBIDDEN' })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBe('session-token-347')
    expect(window.location.hash).toBe('#/dashboard/health-report')
  })

  it('403 不带 errorCode（老形态，但有业务错误体）同样保留登录态', async () => {
    const err = httpError(403, { code: 403, message: '无权访问该资源' })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBe('session-token-347')
    expect(window.location.hash).toBe('#/dashboard/health-report')
  })

  it('403 空 body（token 失效 / 未携带凭证的真实形态）仍然清登录态并跳登录页', async () => {
    // 实测：Spring Security 对未认证请求回 403 且 body 为空（不是 401），
    // 见 docs/352 §2.2。这一类必须继续踢，否则用户会卡在满屏失败的页面里。
    const err = httpError(403, '')

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBeNull()
    expect(window.location.hash).toBe('#/login')
  })

  it('401（后端未登录形态：无 errorCode）仍然清登录态并跳登录页', async () => {
    const err = httpError(401, { code: 401, message: '请先登录' })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBeNull()
    expect(window.location.hash).toBe('#/login')
  })

  it('401 + errorCode=UNAUTHORIZED 仍然清登录态并跳登录页', async () => {
    const err = httpError(401, { code: 401, message: '请先登录', errorCode: 'UNAUTHORIZED' })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBeNull()
    expect(window.location.hash).toBe('#/login')
  })

  it('401 但带的是非登录类码（如 FORBIDDEN）不清登录态：响应的码说这不是登录问题', async () => {
    const err = httpError(401, { code: 401, message: '无权查看', errorCode: 'FORBIDDEN' })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(getToken()).toBe('session-token-347')
    expect(window.location.hash).toBe('#/dashboard/health-report')
  })

  it('docs/331 的 6 个代管拒绝码行为不变：保留登录态、不跳登录页', async () => {
    for (const code of [
      'RELATION_REVOKED',
      'RELATION_PENDING',
      'DELEGATION_EXPIRED',
      'DELEGATION_NOT_YET_EFFECTIVE',
      'ACTION_NOT_IN_SCOPE',
      'DELEGATION_REQUIRED'
    ]) {
      setToken('session-token-347')
      window.location.hash = '#/dashboard/health-report'
      const err = httpError(403, { code: 403, message: '代管关系已失效', errorCode: code }, `/delegation/1/diet/2026-12-01`)

      await expect(rejected(err)).rejects.toBeTruthy()

      expect(getToken()).toBe('session-token-347')
      expect(window.location.hash).toBe('#/dashboard/health-report')
    }
  })

  it('已在登录页时不再改写 hash（避免重复跳转）', async () => {
    window.location.hash = '#/login'
    const err = httpError(401, { code: 401, message: '请先登录' })

    await expect(rejected(err)).rejects.toBeTruthy()

    expect(window.location.hash).toBe('#/login')
  })
})
