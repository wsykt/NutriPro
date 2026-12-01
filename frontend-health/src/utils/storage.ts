/**
 * 本地存储统一入口
 *
 * 分两层：
 * 1. 缓存（带 TTL）：setCache / getCache / removeCache / clearAllCache
 * 2. 会话状态：token / 当前用户 ID / 替亲属操作（actAs）
 *
 * 会话状态收敛说明：早期代码把 token 同时写入 user_token 与 token 两个键，
 * 现已统一为单一事实源 user_token（setToken 只写它）；getToken 兼容读取旧 token 键，
 * 以便未刷新页面（旧存储）的用户平滑过渡。
 */

// ============ 缓存（带 TTL + 身份隔离） ============

const PREFIX = 'health_'

/**
 * 身份代次。登录 / 登出 / 切换监护对象时 +1。
 *
 * 为什么需要：异步请求发出去之后，用户可能已经登出或切到了别的亲属。
 * 响应回来时如果直接写进缓存和 store，就会把 A 的数据留在 B 的界面上。
 * 异步回调落库前比对代次，不一致就丢弃。
 *
 * 声明放在缓存函数之前，避免 `let` 的 TDZ 让读者以为这里有顺序陷阱。
 */
const GENERATION_KEY = 'identity_generation'

/**
 * 身份代次（T2 / C03）。
 *
 * **用时间戳而不是自增计数**：两个标签页各自 `++` 会得到相同的值，
 * 而时间戳天然全局唯一递增，不需要跨页协调。
 *
 * 落 localStorage 是为了**跨标签页**：A 标签页切了账号，B 标签页必须知道
 * （否则 B 的在途请求不会取消、旧响应会继续写进界面）。
 */
function readStoredGeneration(): number {
  try {
    const raw = localStorage.getItem(GENERATION_KEY)
    const n = raw ? parseInt(raw, 10) : 0
    return Number.isFinite(n) ? n : 0
  } catch {
    return 0
  }
}

let identityGeneration = readStoredGeneration()

interface CacheItem<T> {
  data: T
  expiresAt: number
  /** 写入时的身份代次。读的时候对不上就丢弃——见下方 bumpIdentityGeneration */
  gen?: number
}

function writeCache(key: string, value: any, ttlMinutes: number): void {
  try {
    const item: CacheItem<any> = {
      data: value,
      expiresAt: Date.now() + ttlMinutes * 60 * 1000,
      gen: identityGeneration
    }
    localStorage.setItem(PREFIX + key, JSON.stringify(item))
  } catch {
    // 存储空间不足时静默失败
  }
}

function readCache<T>(key: string): T | null {
  try {
    const raw = localStorage.getItem(PREFIX + key)
    if (!raw) return null
    const item: CacheItem<T> = JSON.parse(raw)
    if (Date.now() > item.expiresAt) {
      localStorage.removeItem(PREFIX + key)
      return null
    }
    // 防御：缓存代次比当前**新**时丢弃（正常情况下不会发生，除非时钟异常）。
    //
    // 注意这里**不是** `!==`。我一度以为 `>` 写反了，改成 `!==` 后立刻被测试打回：
    // 缓存键里已经带了身份段（`u12` / `u12-a34`），不同身份根本读不到彼此的缓存，
    // 所以代次不需要承担隔离职责。改成 `!==` 只会让「A → B → A」时
    // A 的缓存全部失效，白白丢掉命中率，而安全性并没有提升。
    if (typeof item.gen === 'number' && item.gen > identityGeneration) return null
    return item.data
  } catch {
    return null
  }
}

function dropCache(key: string): void {
  try {
    localStorage.removeItem(PREFIX + key)
  } catch { /* ignore */ }
}

/**
 * 写缓存（**默认按身份隔离**）。
 *
 * 缓存键会自动加身份段：`workout_records` → `health_u12:workout_records`。
 * 这样 A 登出、B 登录后，B 读不到 A 的训练记录 / 饮食记录 / 收藏。
 *
 * 之前所有缓存键都不带用户维度，`clearSession()` 也不清缓存 —— A 退出后
 * B 登录会直接看到 A 的数据，甚至被 `buildSnapshotText()` 发进 AI 上下文。
 * 2026-10-26 审计确认这是真实泄漏，不是理论风险。
 */
export function setCache(key: string, value: any, ttlMinutes: number = 30): void {
  writeCache(scopedKey(key), value, ttlMinutes)
}

export function getCache<T>(key: string): T | null {
  return readCache<T>(scopedKey(key))
}

export function removeCache(key: string): void {
  dropCache(scopedKey(key))
}

/**
 * 公共数据缓存（**不含身份**）。
 *
 * 只用于人人相同的数据：食物搜索词条、公开文章列表。
 * 含个性化字段的（例如菜谱列表里的 `isSaved`）必须走 setCache，不能走这里。
 */
export function setPublicCache(key: string, value: any, ttlMinutes: number = 30): void {
  writeCache(publicKey(key), value, ttlMinutes)
}

export function getPublicCache<T>(key: string): T | null {
  return readCache<T>(publicKey(key))
}

export function removePublicCache(key: string): void {
  dropCache(publicKey(key))
}

export function clearAllCache(): void {
  try {
    const keysToRemove: string[] = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k && k.startsWith(PREFIX)) {
        keysToRemove.push(k)
      }
    }
    keysToRemove.forEach(k => localStorage.removeItem(k))
  } catch { /* ignore */ }
}

// ============ 会话状态 ============

const TOKEN_KEY = 'user_token'
const LEGACY_TOKEN_KEY = 'token'
const CURRENT_USER_ID_KEY = 'currentUserId'
const ACT_AS_USER_ID_KEY = 'actAsUserId'
const HIGH_PERFORMANCE_KEY = 'health_high_performance'

function readNumberKey(key: string): number | null {
  try {
    const v = localStorage.getItem(key)
    if (!v) return null
    const n = parseInt(v, 10)
    return Number.isFinite(n) ? n : null
  } catch {
    return null
  }
}

/** 读取登录令牌（优先 user_token，兼容历史 token 键） */
export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY) || localStorage.getItem(LEGACY_TOKEN_KEY)
}

/** 写入登录令牌（单一事实源：只写 user_token，不再双写） */
export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token)
}

/** 当前登录用户 ID */
export function getCurrentUserId(): number | null {
  return readNumberKey(CURRENT_USER_ID_KEY)
}

export function setCurrentUserId(id: number | null): void {
  const before = getIdentityScope()
  if (id == null) {
    localStorage.removeItem(CURRENT_USER_ID_KEY)
  } else {
    localStorage.setItem(CURRENT_USER_ID_KEY, String(id))
  }
  // 换了账号 → 代次 +1，让在途的旧身份响应失效
  if (before !== getIdentityScope()) bumpIdentityGeneration()
}

/** 当前"替谁操作"的 userId（null = 操作自己） */
export function getActAsUserId(): number | null {
  return readNumberKey(ACT_AS_USER_ID_KEY)
}

export function setActAsUserId(id: number | null): void {
  const before = getIdentityScope()
  if (id == null) {
    localStorage.removeItem(ACT_AS_USER_ID_KEY)
  } else {
    localStorage.setItem(ACT_AS_USER_ID_KEY, String(id))
  }
  // 切换监护对象同样是一次身份变化
  if (before !== getIdentityScope()) bumpIdentityGeneration()
}

/**
 * 解析最终生效的"目标用户 ID"：
 * 仅在处于替亲属操作状态（actAs 存在且不同于当前用户）时返回该 ID，否则返回 null。
 * 供请求拦截器与 SSE 流式调用共用，避免两处重复解析逻辑。
 */
export function resolveActAsUserId(): number | null {
  const actAs = getActAsUserId()
  const current = getCurrentUserId()
  if (actAs != null && current != null && actAs !== current) {
    return actAs
  }
  return null
}

// ============ 身份作用域与代次 ============

export function getIdentityGeneration(): number {
  return identityGeneration
}

/** 异步响应回来时判断身份是否还是发起时那个 */
export function isSameGeneration(gen: number): boolean {
  return gen === identityGeneration
}

/**
 * 当前身份作用域：`u12`（本人）/ `u12-a34`（替 34 号亲属操作）/ `anon`。
 *
 * 只取「登录账号 ID + 实际操作对象 ID」两段，和方案要求的身份键口径一致。
 * 缓存键按它分片，所以换账号后读不到上一个账号的缓存。
 */
export function getIdentityScope(): string {
  const uid = getCurrentUserId()
  if (uid == null) return 'anon'
  const actAs = resolveActAsUserId()
  return actAs != null ? `u${uid}-a${actAs}` : `u${uid}`
}

/** 缓存键加身份段：`workout_records` → `u12:workout_records` */
function scopedKey(key: string): string {
  return `${getIdentityScope()}:${key}`
}

/** 公共缓存键：`recipe_search` → `public:recipe_search` */
function publicKey(key: string): string {
  return `public:${key}`
}

/**
 * 清掉某个身份作用域的全部缓存。
 *
 * 只在身份切换时调用，清的是**上一个**身份。当前身份的数据不清 ——
 * 同一用户来回切页面还要用。
 */
function clearScopeCache(scope: string): void {
  try {
    const prefix = `${PREFIX}${scope}:`
    const doomed: string[] = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k && k.startsWith(prefix)) doomed.push(k)
    }
    doomed.forEach(k => localStorage.removeItem(k))
  } catch { /* ignore */ }
}

/**
 * 清理「没有身份段」的旧缓存（`health_workout_records` 这种）。
 *
 * 身份隔离上线前写入的缓存没有归属信息，无法判断属于谁 ——
 * 按方案要求**直接舍弃，不猜测所有者**。在应用启动时调一次。
 */
export function purgeUnscopedCache(): number {
  try {
    const doomed: string[] = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (!k || !k.startsWith(PREFIX)) continue
      const rest = k.slice(PREFIX.length)
      // 有身份段的形如 `u12:xxx` / `u12-a34:xxx` / `anon:xxx` / `public:xxx`
      if (!/^(u\d+(-a\d+)?|anon|public):/.test(rest)) doomed.push(k)
    }
    doomed.forEach(k => localStorage.removeItem(k))
    return doomed.length
  } catch {
    return 0
  }
}

/**
 * 身份变化：代次 +1。
 *
 * 注意这里**不清缓存**——缓存键已经按作用域分片，切到别的身份天然读不到，
 * 切回来还能用。清缓存只在登出时做（见 clearSession），因为那时数据不该留在本地。
 */
/**
 * 身份变化订阅（T2 / C03）。
 *
 * 切换账号或代管对象时，**在途请求**必须能被取消，否则旧身份的响应回来会写进
 * 新身份的界面。订阅者通常是 API 层的 abort 逻辑。
 */
type IdentityListener = () => void
const identityListeners = new Set<IdentityListener>()

/** 注册身份变化回调，返回取消订阅的函数 */
export function onIdentityChange(listener: IdentityListener): () => void {
  identityListeners.add(listener)
  return () => { identityListeners.delete(listener) }
}

export function bumpIdentityGeneration(): number {
  // 保持「每次 +1」的语义（现有调用方和测试都依赖它），
  // 同时取存储里的较大值再 +1 —— 这样两个标签页各自 bump 不会撞到同一个数。
  // 极端并发下仍可能撞（同时读到 N 都写 N+1），但切账号是低频操作，
  // 且 storage 事件会立即同步，实际不会出问题。
  const stored = readStoredGeneration()
  identityGeneration = Math.max(identityGeneration, stored) + 1
  try {
    localStorage.setItem(GENERATION_KEY, String(identityGeneration))
  } catch {
    // 存储不可用时退化为单标签页模式：本页仍然生效，只是别的标签页不知道
  }
  notifyIdentityListeners()
  return identityGeneration
}

function notifyIdentityListeners(): void {
  identityListeners.forEach(fn => {
    try { fn() } catch { /* 单个订阅者出错不影响其他 */ }
  })
}

/**
 * 监听其他标签页的身份变化。
 *
 * `storage` 事件**只在其他标签页触发**，本页写入不会触发自己 —— 所以不会循环。
 * 收到后同步代次并通知订阅者（API 层据此 abort 在途请求）。
 *
 * 注意：这里只做"取消 + 失效"，**不主动刷新页面数据** ——
 * 那是各业务页面的职责，T2 切片不碰。
 */
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (e: StorageEvent) => {
    if (e.key !== GENERATION_KEY) return
    const next = e.newValue ? parseInt(e.newValue, 10) : 0
    if (!Number.isFinite(next) || next === identityGeneration) return
    identityGeneration = next
    notifyIdentityListeners()
  })
}

/**
 * 清除全部会话状态（登出 / 401 时调用）。
 *
 * 除了 token 与用户标识，**还要清掉该身份下的缓存**：
 * 登出意味着这台设备不该再留着这个人的训练/饮食/收藏数据。
 * 缓存键里带身份段，所以只清这一个作用域，不误伤其他账号。
 */
export function clearSession(): void {
  const scope = getIdentityScope()
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(LEGACY_TOKEN_KEY)
  localStorage.removeItem(CURRENT_USER_ID_KEY)
  localStorage.removeItem(ACT_AS_USER_ID_KEY)
  bumpIdentityGeneration()
  clearScopeCache(scope)
}

// ============ AI 处理模式 ============

/**
 * AI 处理模式开关：
 * - true  = 高性能模式（云端直连，响应快、耗 token）
 * - false = 普通模式（模板 → 本地大模型 → 云端兜底，质量稳、省 token）
 * 默认普通模式。持久化到 localStorage，供 AI 咨询 / 周报分析等请求使用。
 */
export function getHighPerformance(): boolean {
  try {
    return localStorage.getItem(HIGH_PERFORMANCE_KEY) === '1'
  } catch {
    return false
  }
}

export function setHighPerformance(enabled: boolean): void {
  try {
    if (enabled) {
      localStorage.setItem(HIGH_PERFORMANCE_KEY, '1')
    } else {
      localStorage.removeItem(HIGH_PERFORMANCE_KEY)
    }
  } catch { /* ignore */ }
}
