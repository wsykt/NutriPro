/**
 * 数据来源标识（T9 / 契约 C09）。
 *
 * C09 的两条要求：
 *
 * 1. **明示 api/fixture** —— 用户和开发者都要能看出"现在看的是真数据还是演示数据"。
 * 2. **fixture 只读** —— 演示数据不能被当成真实记录写回去。
 * 3. **真实失败不得伪装演示成功** —— 这是最容易犯的错：
 *    接口挂了，前端 catch 住，返回一份 fixture 让页面看起来正常。
 *    用户以为保存成功了，实际上什么都没发生。
 *
 * 第 3 条为什么严重
 * -----------------
 * 失败伪装成功会让用户**停止补救**。真实的失败还能重试，
 * 伪装的成功让人以为事情已经办完 —— 等到发现时，数据已经丢了很久。
 */

export type DataSource = 'api' | 'fixture'

let currentSource: DataSource = 'api'

/** 切到演示数据源（进入演示模式时调用） */
export function setDataSource(source: DataSource): void {
  currentSource = source
}

export function getDataSource(): DataSource {
  return currentSource
}

/** 当前是否是演示数据 */
export function isFixture(): boolean {
  return currentSource === 'fixture'
}

/** 给界面用的标签 */
export function dataSourceLabel(): string {
  return currentSource === 'fixture' ? '演示数据' : '实时数据'
}

// ---------------------------------------------------------------- 只读保护

/**
 * fixture 模式下禁止写操作。
 *
 * 演示数据是"样本"，不是"用户的记录"。允许写会污染演示库，
 * 也可能让用户误以为自己的操作被保存了。
 */
export function assertWritable(): void {
  if (currentSource === 'fixture') {
    const err: any = new Error('演示模式不支持保存操作')
    err.__fixtureReadonly = true
    err.silent = false
    throw err
  }
}

// ---------------------------------------------------------------- 失败不伪装

/**
 * 真实请求失败时调用。
 *
 * **不允许**在 catch 里返回 fixture 数据来"让页面看起来正常" ——
 * 那会让用户以为操作成功。要显式标记失败，让上层决定怎么展示。
 *
 * @param error 原始错误
 * @param fallback 可选：仅在"只读展示"场景允许的降级数据。
 *                 传入时必须同时标记 `degraded`，界面要显示"数据可能不是最新"。
 */
export function handleRealFailure(
  error: any,
  fallback?: { data: any; reason?: string },
): { ok: false; degraded: boolean; data?: any; reason: string } {
  const reason = error?.response?.data?.message || error?.message || '请求失败'
  if (fallback) {
    return { ok: false, degraded: true, data: fallback.data, reason }
  }
  return { ok: false, degraded: false, reason }
}

/** 判断某个结果是否是"降级展示"（只读场景允许，写场景不允许） */
export function isDegraded(result: any): boolean {
  return !!result?.degraded
}
