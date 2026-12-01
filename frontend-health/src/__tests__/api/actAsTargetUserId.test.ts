import { describe, it, expect, beforeEach } from 'vitest'
import { instance } from '@/api'
import { setCurrentUserId, setActAsUserId, clearSession } from '@/utils/storage'

/**
 * 请求拦截器：代管态只对显式声明 skipActAs 的请求"闭嘴"，
 * 不能再把 targetUserId 悄悄附加到本人入口上（docs/333 SEC-02）。
 */
function applyRequestInterceptor(config: Record<string, any>) {
  const handler = (instance as any).interceptors.request.handlers[0]
  return handler.fulfilled({
    method: 'post',
    url: '/diet/add',
    headers: {},
    ...config
  })
}

function targetUserIdOf(config: any): string | null {
  const fromParams = config.params?.targetUserId
  if (fromParams != null) return String(fromParams)
  const m = String(config.url || '').match(/[?&]targetUserId=([^&]+)/)
  return m ? decodeURIComponent(m[1]) : null
}

describe('请求拦截器的 targetUserId 附加规则', () => {
  beforeEach(() => {
    clearSession()
    setCurrentUserId(1)
  })

  it('代管态 + 普通请求：仍按既有行为附加 targetUserId', () => {
    setActAsUserId(2)
    const cfg = applyRequestInterceptor({ method: 'get', url: '/profile/info' })
    expect(targetUserIdOf(cfg)).toBe('2')
  })

  it('代管态 + 饮食本人入口（skipActAs）：不附加 targetUserId', () => {
    setActAsUserId(2)
    const cfg = applyRequestInterceptor({ method: 'post', url: '/diet/add', skipActAs: true })
    expect(targetUserIdOf(cfg)).toBeNull()
    expect(cfg.url).toBe('/diet/add')
  })

  it('代管态 + 代管入口：URL 只带 relationId，不附加 targetUserId', () => {
    setActAsUserId(2)
    const cfg = applyRequestInterceptor({
      method: 'post',
      url: '/delegation/9/diet/meals',
      skipActAs: true
    })
    expect(targetUserIdOf(cfg)).toBeNull()
    expect(cfg.url).toBe('/delegation/9/diet/meals')
  })

  it('本人态：任何请求都不附加 targetUserId', () => {
    setActAsUserId(null)
    const cfg = applyRequestInterceptor({ method: 'get', url: '/diet/date/2026-12-01' })
    expect(targetUserIdOf(cfg)).toBeNull()
  })
})
