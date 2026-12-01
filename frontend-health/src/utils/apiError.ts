/**
 * API 错误的分类处理（T2 / 契约 C03）。
 *
 * 为什么需要
 * ----------
 * 切换账号时，在途请求会得到两种"不该打扰用户"的结果：
 *
 * 1. **读请求被丢弃**（`__stale`）—— 用户切了账号，旧账号的数据不该再显示。
 *    这是正常行为，不是错误，弹提示只会让人困惑"为什么报错"。
 *
 * 2. **写请求结果未知**（`__unknownResult`）—— 不能当失败，也不能当成功。
 *    要告诉用户"去原账号确认"，而不是笼统的"操作失败"。
 *
 * 如果所有页面都用 `ElMessage.error(e.message)` 统一处理，这两种情况会被
 * 当成普通错误弹出来 —— 前者是噪音，后者是误导。
 */

/** 是否应该完全静默（不弹任何提示） */
export function isSilentError(e: any): boolean {
  return !!(e?.silent || e?.__stale)
}

/** 是否是"结果待确认"的写操作 */
export function isUnknownResult(e: any): boolean {
  return !!e?.__unknownResult
}

/**
 * 从错误里取一句可展示的话。
 *
 * 优先级：后端 message → 错误自身 message → 兜底文案。
 * 后端已经在 `{code, message}` 里给了中文原因，优先用它。
 */
export function errorText(e: any, fallback = '操作失败，请稍后重试'): string {
  return e?.response?.data?.message || e?.biz?.message || e?.message || fallback
}

/**
 * 统一处理 API 错误。
 *
 * @param e 捕获到的异常
 * @param notify 提示函数（通常是 ElMessage.error）
 * @param fallback 兜底文案
 * @returns 'silent' | 'unknown' | 'notified' —— 调用方可据此决定后续动作
 */
export function handleApiError(
  e: any,
  notify: (msg: string) => void,
  fallback = '操作失败，请稍后重试',
): 'silent' | 'unknown' | 'notified' {
  if (isSilentError(e)) return 'silent'

  if (isUnknownResult(e)) {
    // 写操作在切账号时被中断：服务端可能已经提交，不能说失败也不能说成功
    notify(e?.message || '操作结果待确认，请回到原账号查看')
    return 'unknown'
  }

  notify(errorText(e, fallback))
  return 'notified'
}


// ---------------------------------------------------------------- 业务错误码

/**
 * 后端在 `{code, message, errorCode}` 里给了机器可读的 errorCode。
 *
 * 之前前端只用 `message` 做提示，等于把协议信息丢了 —— 用户看到
 * 「原稿已被修改（当前版本 5，你看到的 4）」这种话，不知道该干什么。
 * 有 errorCode 就能直接给出动作：刷新、重试、还是改输入。
 */
export type ErrorAction = 'refresh' | 'retry' | 'fix_input' | 'login' | 'none'

const CODE_ACTIONS: Record<string, ErrorAction> = {
  // 写回确认：同一 clientToken 已用于不同内容 → 只能改内容/重新发起（docs/198）
  IDEMPOTENCY_CONTENT_CONFLICT: 'fix_input',
  // 状态冲突：数据变了，刷新后重来
  ARTICLE_CHANGED: 'refresh',
  CANDIDATE_CHANGED: 'refresh',
  REVIEW_STALE: 'refresh',
  STATE_CONFLICT: 'refresh',
  NOT_FOUND: 'refresh',
  // 可重试：系统繁忙 / 检查没跑成
  RETRY_LATER: 'retry',
  CHECK_NOT_COMPLETED: 'retry',
  // 输入问题：改完再提交
  INVALID_CANDIDATE_PAYLOAD: 'fix_input',
  IDEMPOTENCY_CONFLICT: 'fix_input',
  // 饮食记录并发/批量（docs/221）
  DIET_MEAL_CHANGED: 'refresh',
  DIET_MEAL_REVISION_REQUIRED: 'refresh',
  DIET_ITEMS_LIMIT_EXCEEDED: 'fix_input',
  // 身份问题
  UNAUTHORIZED: 'login',
  FORBIDDEN: 'none',
}

/** 取业务错误码。兼容三种位置：拦截器塞的、后端 body 里的、axios error.response.data 里的 */
export function errorCodeOf(e: any): string | null {
  return e?.errorCode || e?.biz?.errorCode || e?.response?.data?.errorCode || null
}

/** 根据错误码建议用户该做什么 */
export function suggestedAction(e: any): ErrorAction {
  const code = errorCodeOf(e)
  if (!code) return 'none'
  return CODE_ACTIONS[code] || 'none'
}

// ---------------------------------------------------------------- 写回确认冲突（docs/198）

/** 同一 clientToken 已写入过不同内容时给用户看的话：明确"不一致"，不含"成功"。 */
export const WRITE_CONFLICT_MESSAGE =
  '这次提交的内容和上次不一致，未写入任何记录。请核对内容后重新发起提议。'

/**
 * 是否"同 token 内容冲突"。
 *
 * 兼容三处来源：Python 的 409 + detail=WRITE_CONFLICT、Java 的 errorCode、
 * 以及 axios 直接暴露的 response.status。只有 409 且带冲突标记才算，
 * 避免把"并发进行中"的 409 误判成内容不一致。
 */
export function isWriteConflict(e: any): boolean {
  const status = e?.response?.status ?? e?.status
  const detail = e?.response?.data?.detail
  const bodyCode = e?.response?.data?.code
  const errorCode = errorCodeOf(e)
  return (
    detail === 'WRITE_CONFLICT' ||
    errorCode === 'IDEMPOTENCY_CONTENT_CONFLICT' ||
    bodyCode === 'IDEMPOTENCY_CONTENT_CONFLICT' ||
    (status === 409 && bodyCode === 409)
  )
}

/**
 * 代管授权类 403：是"这条关系不能用"，不是"登录态失效"。
 *
 * <p>撤权、过期、动作越界、待确认都返回 403，但登录账号本身仍然有效。
 * 拦截器不能因为这些码清登录态并跳登录页，否则用户刚撤权就被踢出登录。</p>
 */
const DELEGATION_DENIED_CODES = new Set([
  'RELATION_REVOKED',
  'RELATION_PENDING',
  'DELEGATION_EXPIRED',
  'DELEGATION_NOT_YET_EFFECTIVE',
  'ACTION_NOT_IN_SCOPE',
  'DELEGATION_REQUIRED',
])

/** 403 是否是代管授权拒绝（保留登录态，由页面就地提示）。 */
export function isDelegationDenied(e: any): boolean {
  const code = errorCodeOf(e)
  return !!code && DELEGATION_DENIED_CODES.has(code)
}

// ---------------------------------------------------------------- 登录态失效判定（docs/352）

/**
 * 响应体是不是服务端给的业务错误体。
 *
 * 本仓库所有**业务** 403 都带 `{code, message}`（`GlobalExceptionHandler`、`AuthUtil`、
 * `AccessDenialHttp` 统一构造）。而"没带凭证 / 凭证无效"被 Spring Security 的默认
 * `Http403ForbiddenEntryPoint` 拒掉时，**body 是空的** —— 实测见 docs/352 §2.2。
 */
function hasBusinessBody(e: any): boolean {
  const body = e?.response?.data
  return !!body && typeof body === 'object' && typeof (body as any).code === 'number'
}

/**
 * 这次失败是否意味着"登录态已不可用"，需要清会话并回登录页。
 *
 * 判据（docs/352）：
 *
 * - **401**：后端明确说"未登录"。带非登录类码时不清 —— 那是业务拒绝借用了 401，
 *   不是凭证问题。
 * - **403 + 业务错误体**：已登录但无权限 / 功能未开启（如 `FEATURE_DISABLED`）。
 *   清会话属于误判：用户会被踢到登录页，看不到"提醒功能未启用""授权已撤销"这类
 *   真正原因。这类一律留在页面就地提示。
 * - **403 + 空 body**：Spring Security 的"未认证"默认响应。实测 token 失效、缺失
 *   都是这一种形态（不是 401）。必须继续踢回登录页，否则用户会卡在满屏失败的页面里。
 */
export function isSessionInvalid(e: any): boolean {
  const status = e?.response?.status ?? e?.status
  const code = errorCodeOf(e)
  if (status === 401) return !code || code === 'UNAUTHORIZED'
  if (status === 403) return !hasBusinessBody(e)
  return false
}

/** 动作对应的按钮文案（没有动作时返回 null） */
export function actionLabel(action: ErrorAction): string | null {
  switch (action) {
    case 'refresh': return '刷新后重试'
    case 'retry': return '稍后重试'
    case 'fix_input': return '修改后重新提交'
    case 'login': return '重新登录'
    default: return null
  }
}

// ---------------------------------------------------------------- 写回失败文案（docs/201 D5）

/**
 * 写回确认失败时给用户看的话：原因 + 是否写入 + 下一步。
 *
 * 原来直接展示 axios 的 `Request failed with status code 500`，用户看不懂，
 * 也不知道记录到底写没写、要不要再点一次。这里按 HTTP 状态分别说明；
 * 4xx 如果服务端给了中文 message，优先用它。
 *
 * 网络类失败（无响应 / 超时）不能断言"没写入"——请求可能已到服务端。
 * 卡片保留同一份 client_token，重试按 token 去重，不会产生重复记录，
 * 所以文案里明确告诉用户可以安全重试。
 */
export function writeFailureText(e: any): string {
  // 前端本地拦截（如代管关系缺失）没有 HTTP 响应，不能落到"网络连接失败"误导用户
  if (e?.localMessage) return String(e.localMessage)
  const status = e?.response?.status ?? e?.status
  const serverMsg = e?.response?.data?.message || e?.biz?.message
  if (status === 401) return '登录状态已失效，本次记录没有写入。请重新登录后再试。'
  if (status === 403) return '当前账号没有记录权限，本次记录没有写入。请确认账号或联系管理员。'
  if (status === 409) return '提交内容与服务端已有记录冲突，本次记录没有写入。请刷新后重新发起。'
  if (typeof status === 'number' && status >= 500) {
    return `服务暂时不可用（HTTP ${status}），本次记录可能没有写入。请稍后点「重试」，同一内容不会重复记录。`
  }
  if (typeof status === 'number') {
    if (serverMsg && !/^Request failed/i.test(serverMsg)) {
      return `${serverMsg}。本次记录没有写入，请修改后重试。`
    }
    return `提交未通过（HTTP ${status}），本次记录没有写入。请检查内容后重试。`
  }
  if (e?.code === 'ECONNABORTED' || /timeout/i.test(String(e?.message || ''))) {
    return '请求超时，写入结果未确认。请点「重试」，同一内容不会重复记录。'
  }
  return '网络连接失败，写入结果未确认。请检查网络后点「重试」，同一内容不会重复记录。'
}

// ---------------------------------------------------------------- 读失败文案（docs/198 前端状态）

/**
 * 读请求失败时给用户看的话：原因 + 下一步。
 *
 * `errorText()` 会落到 `e.message`，读失败时那就是
 * `Request failed with status code 404` 这类英文原文 —— 用户看不懂，
 * 也不知道该刷新、换账号还是等一会儿。这里按状态码把「下一步」写出来。
 *
 * 与 `writeFailureText` 的区别：读失败不涉及「有没有写入」，
 * 因此不承诺任何写入结果，只说明能不能看到数据。
 */
export function readFailureText(e: any, what = '数据'): string {
  const status = e?.response?.status ?? e?.status
  const serverMsg = e?.response?.data?.message || e?.biz?.message
  if (status === 401) return `${what}加载失败：登录状态已失效，请重新登录后再试。`
  if (status === 403) return `${what}加载失败：当前账号没有查看权限，请切换账号或联系管理员。`
  if (status === 404) return `${what}不存在或已下线，请刷新页面，或返回上一级重新进入。`
  if (typeof status === 'number' && status >= 500) {
    return `${what}加载失败：服务暂时不可用（HTTP ${status}），请稍后点「重新加载」。`
  }
  if (typeof status === 'number') {
    if (serverMsg && !/^Request failed/i.test(serverMsg)) {
      return `${what}加载失败：${serverMsg}。请点「重新加载」重试。`
    }
    return `${what}加载失败（HTTP ${status}），请点「重新加载」重试。`
  }
  if (e?.code === 'ECONNABORTED' || /timeout/i.test(String(e?.message || ''))) {
    return `${what}加载超时，请检查网络后点「重新加载」。`
  }
  return `${what}加载失败：网络连接失败，请检查网络后点「重新加载」。`
}

// ---------------------------------------------------------------- 饮食记录并发/批量（docs/221）

/** 这一餐已被别的客户端改过：不覆盖，让用户刷新后基于最新版本再改。 */
export const MEAL_CHANGED_MESSAGE = '这一餐已被修改，请刷新后重试'

/** 是否是"这一餐已被修改"类冲突（含旧客户端缺版本号的情况）。 */
export function isMealChanged(e: any): boolean {
  const code = errorCodeOf(e)
  return code === 'DIET_MEAL_CHANGED' || code === 'DIET_MEAL_REVISION_REQUIRED'
}

/**
 * 一餐修改/删除失败时的提示文案。
 *
 * 409「已被修改」不能走通用冲突文案：用户需要知道"不是我没保存，是别人先改了"，
 * 并且刷新后基于新版本重试就能成功。超限则直接给出上限，不说"网络错误"。
 */
export function mealWriteFailureText(e: any): string {
  if (isMealChanged(e)) return MEAL_CHANGED_MESSAGE
  const code = errorCodeOf(e)
  if (code === 'DIET_ITEMS_LIMIT_EXCEEDED') {
    return `${errorText(e, '一次最多记录 20 条食物')}。本次没有保存任何改动。`
  }
  if (code === 'IDEMPOTENCY_CONFLICT') return WRITE_CONFLICT_MESSAGE
  if (code === 'RETRY_LATER') return '同一操作正在处理中，请稍后重试。'
  return writeFailureText(e)
}
