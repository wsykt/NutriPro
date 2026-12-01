import { describe, expect, it } from 'vitest'
import { isDelegationDenied } from '@/utils/apiError'

function deny(errorCode: string, status = 403) {
  return { response: { status, data: { errorCode, message: 'x' } } }
}

describe('isDelegationDenied', () => {
  it('代管授权类 403 保留登录态', () => {
    for (const code of [
      'RELATION_REVOKED',
      'RELATION_PENDING',
      'DELEGATION_EXPIRED',
      'DELEGATION_NOT_YET_EFFECTIVE',
      'ACTION_NOT_IN_SCOPE',
      'DELEGATION_REQUIRED',
    ]) {
      expect(isDelegationDenied(deny(code))).toBe(true)
    }
  })

  it('只做分类：不是代管码的 403 / 401 都不算代管拒绝', () => {
    // docs/352 之后拦截器不再按这 6 个码做例外（所有带业务体的 403 都保留登录态），
    // 但 isDelegationDenied 仍用于页面按码给文案，判据本身不变。
    expect(isDelegationDenied(deny('FORBIDDEN'))).toBe(false)
    expect(isDelegationDenied(deny('UNAUTHORIZED', 401))).toBe(false)
    expect(isDelegationDenied({})).toBe(false)
    expect(isDelegationDenied(null)).toBe(false)
  })
})
