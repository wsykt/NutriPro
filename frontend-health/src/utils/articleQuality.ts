/**
 * 文章质量与发布状态的展示口径。
 *
 * 为什么单独一个文件：发布闸门（后端 ArticlePublishGate）把文章分成
 * published / pending_review / rejected 三态，撤回（下线）后还有终态
 * withdrawn。管理端列表、质量报告弹窗都要把这些状态翻译成"人话 + 颜色"。
 * 散在组件里就会出现"这里叫草稿、那里叫待审"的口径漂移，所以收敛到一处并配单测。
 *
 * 与后端契约一一对应，改口径时两边一起改。
 */

/** 发布闸门三态（string 兜底兼容历史脏数据） */
export type ArticleStatus = 'published' | 'pending_review' | 'rejected' | (string & {}) | null | undefined

export interface StatusMeta {
  /** 给人看的文案 */
  label: string
  /** admin-theme 的 ad-chip 修饰类：green / gold / warn / red */
  cls: string
}

/** 三态 → 徽标。null/未知按"待处理"展示，不静默当成已发布。 */
export function articleStatusMeta(status: ArticleStatus): StatusMeta {
  if (status === 'published') return { label: '已发布', cls: 'green' }
  if (status === 'pending_review') return { label: '待复核', cls: 'warn' }
  if (status === 'rejected') return { label: '已阻断', cls: 'red' }
  // 撤回是正常终态（主动下线），不是异常：文案要说清"不可见"，配色不能用报警红
  if (status === 'withdrawn') return { label: '已下线', cls: 'warn' }
  return { label: status ? String(status) : '未知', cls: 'warn' }
}

/**
 * 质量分 → 徽标颜色。
 * 分档与后端闸门 MIN_SCORE=60 对齐：低于 60 的文章根本进不了 published，
 * 所以 <60 一律红，60-75 黄，75-90 金，>=90 绿。
 */
export function articleScoreMeta(score: number | null | undefined): StatusMeta {
  if (score == null || Number.isNaN(score)) return { label: '-', cls: 'warn' }
  const s = Math.round(score)
  if (s >= 90) return { label: String(s), cls: 'green' }
  if (s >= 75) return { label: String(s), cls: 'gold' }
  if (s >= 60) return { label: String(s), cls: 'warn' }
  return { label: String(s), cls: 'red' }
}

/** 生成记录来源 → 人话（对应 article_generation_run.source） */
export function generationSourceLabel(source: any): string {
  if (source === 'pipeline_v32') return '流水线生成（pipeline_v32）'
  if (source === 'import-mother') return '外部母稿导入'
  if (source === 'regenerate-correction') return '纠错重生成'
  return source ? String(source) : '-'
}

/** 后端 JSON 字符串字段（blockers/warnings/checks）→ 可直接渲染的结构 */
export function parseJsonArray(raw: any): any[] {
  if (Array.isArray(raw)) return raw
  if (typeof raw !== 'string' || !raw.trim()) return []
  try {
    const v = JSON.parse(raw)
    return Array.isArray(v) ? v : [v]
  } catch {
    return [raw]
  }
}

export function parseJsonObject(raw: any): Record<string, any> {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) return raw as Record<string, any>
  if (typeof raw !== 'string' || !raw.trim()) return {}
  try {
    const v = JSON.parse(raw)
    return v && typeof v === 'object' && !Array.isArray(v) ? v : {}
  } catch {
    return {}
  }
}

/** 检查明细的值 → 一行文本（数组用顿号连接，对象转 JSON） */
export function formatCheckValue(v: any): string {
  if (Array.isArray(v)) return v.length ? v.join('；') : '无'
  if (v && typeof v === 'object') return JSON.stringify(v)
  return v == null ? '-' : String(v)
}
