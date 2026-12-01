/**
 * 匿名会话凭证的本地保存（docs/116）。
 *
 * 为什么单独存、按 conversation_id 索引
 * ------------------------------------
 * 匿名会话的访问控制靠 `anon_token`（与 conversation_id 分开的 bearer token），
 * 服务端只存 hash，**明文只在创建时下发一次**。丢了就再也拿不回来
 * （服务端会回 403「缺少匿名会话凭证」）。
 *
 * 所以前端必须在收到的那一刻存下来，并且**按会话分开存** ——
 * 只存一个全局 token 的话，切到另一个匿名会话就会把 A 的凭证发给 B，
 * 表现为"打开历史面板莫名其妙 403"。
 *
 * 为什么用 sessionStorage 而不是 localStorage
 * ------------------------------------------
 * 匿名会话是"这次浏览"的产物：关掉标签页就该失效。localStorage 会把它
 * 长期留在磁盘上，共享电脑上等于把会话留给下一个人。
 *
 * 清理时机
 * --------
 * - 切账号 / 退出登录：`onIdentityChange` 里清空（身份变了，旧凭证不该继续用）
 * - 删除会话：`forgetAnonToken(convId)`
 * - 会话被服务端判定失效（403 且原因是凭证问题）：`forgetAnonToken(convId)`
 */

const STORAGE_KEY = 'nutripro.anonTokens.v1'

type TokenMap = Record<string, string>

function readAll(): TokenMap {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const out: TokenMap = {}
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof v === 'string' && v) out[k] = v
    }
    return out
  } catch {
    // 存了坏数据不该让整个面板崩掉，按"没有凭证"处理
    return {}
  }
}

function writeAll(map: TokenMap): void {
  try {
    if (!Object.keys(map).length) sessionStorage.removeItem(STORAGE_KEY)
    else sessionStorage.setItem(STORAGE_KEY, JSON.stringify(map))
  } catch {
    // 隐私模式/配额满：内存里还能用，不抛
  }
}

/** 记下某会话的凭证。同一会话重复写入以最后一次为准（服务端只在创建时下发一次）。 */
export function rememberAnonToken(conversationId: string, token: string): void {
  if (!conversationId || !token) return
  const map = readAll()
  map[conversationId] = token
  writeAll(map)
}

/** 取某会话的凭证；没有就返回 null（调用方据此决定是否提示"请新建会话"）。 */
export function getAnonToken(conversationId: string): string | null {
  if (!conversationId) return null
  return readAll()[conversationId] || null
}

/** 忘掉某会话的凭证（删除会话 / 服务端判定失效时）。 */
export function forgetAnonToken(conversationId: string): void {
  const map = readAll()
  if (!(conversationId in map)) return
  delete map[conversationId]
  writeAll(map)
}

/** 清空全部（切账号 / 退出登录）。 */
export function clearAnonTokens(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    /* 忽略 */
  }
}

/** 从 URL / body 里猜出这次请求针对哪个会话，用于挑对应的凭证。 */
export function conversationIdOf(url?: string, data?: unknown): string | null {
  if (typeof url === 'string') {
    const m = url.match(/conversation_id=([^&]+)/)
    if (m) return decodeURIComponent(m[1])
  }
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    const v = (data as Record<string, unknown>).conversation_id
    if (typeof v === 'string' && v) return v
  }
  return null
}
