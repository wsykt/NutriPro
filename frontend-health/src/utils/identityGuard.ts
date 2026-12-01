/**
 * 在途操作与结果归属（T2 / 契约 C03）。
 *
 * 要解决的问题
 * ------------
 * 用户 A 点了「保存」，请求发出，还没回来就切成了用户 B。
 *
 * 直觉做法是"切账号时取消请求"，但这里有个关键区别（契约 C03 明确纠正过）：
 *
 * **abort 只中止客户端等待，服务端可能已经提交了。**
 *
 * 所以读和写必须分开处理：
 *
 * | 情况 | 处理 | 用户提示 |
 * |---|---|---|
 * | 读请求，已发送，身份变了 | abort + 丢弃 | 静默，不弹提示 |
 * | 写请求，已发送，身份变了 | 不能当撤销；记 operationId，进"结果待确认" | 提示「操作结果待确认」 |
 *
 * 如果对写请求也静默丢弃，用户会以为没保存成功而重复提交；
 * 如果告诉用户"已取消"，那是在撒谎 —— 数据可能已经写进去了。
 *
 * 唯一诚实的说法是：**不知道，可以去查**。所以要把 operationId 留住，
 * 之后按它向服务端确认（且必须经过授权，不能跨身份查）。
 */

import { getIdentityScope, getIdentityGeneration } from './storage'

export type OperationState = 'not_sent' | 'in_flight' | 'confirmed' | 'failed' | 'unknown'

export interface PendingOperation {
  /** 本次操作的唯一标识，服务端也要按它落库，才能事后查证 */
  operationId: string
  /** 发起时的身份作用域（`u12` / `u12-a34` / `anon`） */
  ownerScope: string
  /** 发起时的身份代次 */
  epoch: number
  state: OperationState
  /** 写请求：方法 + 路径，用于事后定位 */
  method?: string
  url?: string
  /** 发起时间（毫秒） */
  startedAt: number
  /** 结束时间（毫秒） */
  settledAt?: number
}

/** 生成 operationId。优先用 crypto.randomUUID，老浏览器降级。 */
function newOperationId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    // 忽略，走降级
  }
  return `op-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/**
 * 生成一次饮食写操作的幂等令牌（docs/221）。
 *
 * 同一次修改/删除在重试时必须复用同一个令牌：服务端据此判断"这是同一次操作"，
 * 回放首次结果，而不是把重试当成第二次写入或报 404/409。
 */
export function newClientToken(): string {
  return newOperationId()
}

/** 是否写操作（只有写才需要"结果待确认"语义） */
export function isWriteMethod(method?: string): boolean {
  const m = (method || 'GET').toUpperCase()
  return m === 'POST' || m === 'PUT' || m === 'PATCH' || m === 'DELETE'
}

/** 创建一个待跟踪的操作 */
export function createOperation(method?: string, url?: string): PendingOperation {
  return {
    operationId: newOperationId(),
    ownerScope: getIdentityScope(),
    epoch: getIdentityGeneration(),
    state: 'not_sent',
    method,
    url,
    startedAt: Date.now(),
  }
}

/** 请求真正发出去了 */
export function markSent(op: PendingOperation): void {
  if (op.state === 'not_sent') op.state = 'in_flight'
}

export function markConfirmed(op: PendingOperation): void {
  op.state = 'confirmed'
  op.settledAt = Date.now()
}

export function markFailed(op: PendingOperation): void {
  op.state = 'failed'
  op.settledAt = Date.now()
}

/**
 * 标记为「结果未知」。
 *
 * 进入条件：写请求已发出，但客户端没拿到结果（abort、断网、超时）。
 * 这时候既不能说成功也不能说失败 —— 服务端可能已经提交了。
 */
export function markUnknown(op: PendingOperation): void {
  op.state = 'unknown'
  op.settledAt = Date.now()
}

/** 响应回来时，发起它的身份还在不在 */
export function isStale(op: PendingOperation): boolean {
  return op.epoch !== getIdentityGeneration() || op.ownerScope !== getIdentityScope()
}

// ---------------- 未决操作登记 ----------------

/**
 * 结果未知的写操作。内存里留一份，用于：
 * 1. 切换身份后提示用户"有 N 个操作结果待确认"
 * 2. 用户回到原身份时按 operationId 查证
 *
 * **不持久化到 localStorage**：operationId 本身不敏感，但"谁在什么时候写了什么"
 * 属于行为记录，落在共享存储里可能被同设备的下一个用户看到。
 */
const unsettled = new Map<string, PendingOperation>()

export function track(op: PendingOperation): void {
  unsettled.set(op.operationId, op)
}

export function forget(operationId: string): void {
  unsettled.delete(operationId)
}

/** 当前身份下、结果待确认的操作 */
export function pendingForCurrentIdentity(): PendingOperation[] {
  const scope = getIdentityScope()
  return Array.from(unsettled.values()).filter(op => op.state === 'unknown' && op.ownerScope === scope)
}

/** 全部未决（含其他身份的），仅用于诊断展示，不直接给用户 */
export function allUnsettled(): PendingOperation[] {
  return Array.from(unsettled.values()).filter(op => op.state === 'unknown')
}

/** 清空（登出/测试用） */
export function resetPendingOperations(): void {
  unsettled.clear()
}
