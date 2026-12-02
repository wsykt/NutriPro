export function safeSourceUrl(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : undefined
  } catch { return undefined }
}
export const knowledgeStatusLabel = (status: string) => ({ pending_review: '待审核', approved: '已审核', rejected: '已退回', retired: '已停用' }[status] || '未知状态')
/**
 * 官网候选按发布机构分开核对（docs/309、docs/311）。
 *
 * 只做分组提示，不代表用途已批：中国营养学会、WHO、国家卫健委的候选
 * 必须按各自实际 ID、原始页面、段落锚点和快照分别核对。
 */
export function officialCandidateGroup(entry: { id?: string; source_id?: string; title?: string; source_url?: string }): string {
  const text = `${entry.id || ''} ${entry.source_id || ''} ${entry.title || ''} ${entry.source_url || ''}`.toLowerCase()
  if (text.includes('who.int') || /\bwho\b/.test(text)) return 'WHO'
  if (text.includes('nhc.gov.cn') || text.includes('nhc') || text.includes('卫健委')) return 'NHC'
  if (text.includes('cnsoc') || text.includes('中国营养学会')) return 'CNS'
  return ''
}
export function numericBasisRows(basis?: Record<string, unknown>) {
  if (!basis || typeof basis !== 'object' || Array.isArray(basis)) return []
  const labels: Record<string, string> = { period: '计量周期', population: '适用人群', metric: '指标', operator: '比较条件', value: '界限值', unit: '单位', age_years_min_exclusive: '年龄条件', sodium_equivalent_g: '钠折算参考（克）' }
  return Object.entries(basis).map(([key, value]) => ({ label: labels[key] || key,
    value: key === 'operator' ? ({ '>=': '至少', '<': '少于', '<=': '不超过', '>': '超过' }[String(value)] || String(value))
      : key === 'age_years_min_exclusive' ? `${value}岁以上（不含该年龄）`
      : value === null || value === undefined ? '未记录' : typeof value === 'object' ? JSON.stringify(value) : String(value) }))
}

const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)
const count = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
export function validKnowledgeCandidate(value: unknown): value is import('@/api/knowledgeReview').KnowledgeCandidate {
  if (!record(value)) return false
  return ['id', 'title', 'text', 'source_id', 'review_status', 'kind', 'content_hash', 'batch'].every(key => typeof value[key] === 'string' && !!value[key])
    && typeof value.source_url === 'string' && (value.source_url !== '' || /^[a-f0-9]{64}$/.test(String(value.source_file_sha256)))
    && ['pending_review', 'approved', 'rejected', 'retired'].includes(String(value.review_status))
    && /^[a-f0-9]{64}$/.test(String(value.content_hash))
    && ['population_tags', 'topic_tags'].every(key => value[key] === undefined || (Array.isArray(value[key]) && value[key].every((tag: unknown) => typeof tag === 'string')))
}
export function validKnowledgeCatalog(value: unknown): value is import('@/api/knowledgeReview').KnowledgeCatalog {
  if (!record(value) || !Array.isArray(value.items) || !value.items.every(validKnowledgeCandidate)) return false
  if (!count(value.page) || !count(value.size) || value.size < 1 || value.size > 50 || !count(value.total) || !count(value.total_pages)) return false
  if (value.total_pages !== Math.ceil(value.total / value.size) || value.items.length > value.size) return false
  const summary = value.summary
  return record(summary) && count(summary.records) && summary.records >= value.total && count(summary.sources) && summary.sources <= summary.records
    && record(summary.statuses) && Object.values(summary.statuses).every(count)
    && Object.values(summary.statuses).reduce<number>((sum, number) => sum + (number as number), 0) === summary.records
}

export function knowledgePageLabel(location: unknown): string {
  if (!record(location)) return 'PDF页码未记录'
  if (!['extracted_from_pdf', 'exact_text_located', 'publisher_pdf_read'].includes(String(location.state))) return 'PDF页码待复核'
  const locations = location.locations
  if (!Array.isArray(locations) || locations.length !== 1 || !Array.isArray(locations[0]) || !locations[0].length
    || !locations[0].every((page: unknown) => typeof page === 'number' && Number.isSafeInteger(page) && page >= 1)) return 'PDF页码待复核'
  return `PDF第${locations[0].join('、')}页（物理页码）`
}

export const knowledgeClassLabel = (value?: string) => ({ national_food_guidance: '国家食养指南', group_standard: '团体标准', action_report: '行动报告' }[value || ''] || '来源类型待登记')
