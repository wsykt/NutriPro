<template>
  <section class="medical-review" aria-label="医学解释审阅">
    <h4>医学解释与引证</h4>
    <p v-if="!review">尚无可用的医学解释审核记录，不能据此判断医学正确性。</p>
    <template v-else-if="review.configured === false">
      <p>当前主题尚未配置定向医学检查，需要另行审阅。</p>
    </template>
    <template v-else>
      <p class="medical-boundary">母稿定向检查，仍待专业复核。以下原句来自完整母稿，可能不在当前篇幅中；位置不用于定位本页拆分正文。</p>
      <p v-if="!valid">审核记录格式不完整，请查看原始检查报告。</p>
      <template v-else>
        <p role="status">定向提示 {{ findings.length }} 项 · 来源冲突 {{ sourceIssues.length }} 项 · 引文身份问题 {{ referenceIssues.length }} 项</p>
        <p v-if="!findings.length && !sourceIssues.length && !referenceIssues.length">本轮未检出已配置规则覆盖的问题，不代表全文医学审核通过。</p>
        <details v-for="(item, index) in findings" :key="index" class="medical-finding">
          <summary>{{ label(item.code) }}</summary>
          <blockquote>{{ item.text }}</blockquote>
          <p>{{ item.reason }}</p>
          <p v-if="Number.isInteger(item.article_start) && Number.isInteger(item.article_end)" class="medical-location">母稿码点位置：{{ item.article_start }}–{{ item.article_end }}</p>
          <a v-if="pmid(item.source_pmid)" :href="`https://pubmed.ncbi.nlm.nih.gov/${item.source_pmid}/`" target="_blank" rel="noopener noreferrer">核对来源 PMID {{ item.source_pmid }}</a>
        </details>
        <ul v-if="sourceIssues.length || referenceIssues.length">
          <li v-for="(item, index) in sourceIssues" :key="`source-${index}`">{{ label(item.code) }}<span v-if="pmid(item.pmid)"> · PMID {{ item.pmid }}</span></li>
          <li v-for="(item, index) in referenceIssues" :key="`ref-${index}`">{{ label(item.code) }}<span v-if="typeof item.reference === 'string'"> · 引文 [{{ item.reference }}]</span></li>
        </ul>
        <details v-if="typeof review.article_sha256 === 'string'"><summary>核对母稿版本</summary><p class="medical-hash">SHA256：{{ review.article_sha256 }}</p></details>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{ reportJson?: string }>()
type Row = Record<string, unknown>
function object(value: unknown): value is Row { return !!value && typeof value === 'object' && !Array.isArray(value) }
const review = computed<Row | null>(() => {
  try {
    const report: unknown = JSON.parse(props.reportJson || '{}')
    if (!object(report) || !object(report.aiValidation)) return null
    const value = report.aiValidation.medical_interpretation_review
    return object(value) && typeof value.configured === 'boolean' ? value : null
  } catch { return null }
})
function rows(value: unknown): value is Row[] { return Array.isArray(value) && value.every(object) }
const valid = computed(() => {
  const value = review.value
  return !!value && rows(value.findings) && value.findings.every(row => typeof row.code === 'string' && typeof row.text === 'string' && typeof row.reason === 'string')
    && rows(value.source_issues) && rows(value.reference_issues)
})
const findings = computed(() => valid.value ? review.value!.findings as Row[] : [])
const sourceIssues = computed(() => valid.value ? review.value!.source_issues as Row[] : [])
const referenceIssues = computed(() => valid.value ? review.value!.reference_issues as Row[] : [])
function pmid(value: unknown): boolean { return typeof value === 'string' && /^\d{1,12}$/.test(value) }
const labels: Record<string, string> = {
  metabolic_fate_not_established_by_ffm_plateau: '统计折点不足以推断代谢去向',
  unmeasured_food_portion_equivalence: '食物份量尚未核算',
  portion_count_does_not_guarantee_daily_target: '份数不能保证全天达标',
  unsupported_automatic_upper_range_choice: '自动选择区间上端缺乏依据',
  unsupported_practice_superlative: '绝对化实践判断需要复核',
  moderator_association_not_a_dose_prescription: '效应修饰不能直接当作剂量处方',
  source_dose_ranges_omitted_from_interpretation: '正文概括可能遗漏来源中的剂量',
  meal_frequency_condition_needs_review: '餐次建议的适用条件需要复核',
  biomarkers_do_not_establish_recovery_benefit: '生化指标不能直接证明恢复获益',
  meal_split_arithmetic_mismatch: '餐次分摊算术不一致',
  conflicting_source_contents: '同一来源存在不同内容，未合并使用',
  ambiguous_reference_identity: '引文编号无法唯一对应来源'
}
function label(code: unknown): string { return typeof code === 'string' ? labels[code] || code : '审核记录待核对' }
</script>

<style scoped>
.medical-review { margin: 16px 0; padding: 14px; border: 1px solid #d7dfe7; border-radius: 8px; background: #f7f9fc; color: #263546; }
.medical-boundary, .medical-location { font-size: 13px; line-height: 1.6; }
.medical-finding { padding: 10px 0; border-top: 1px solid #d7dfe7; }
summary { cursor: pointer; }
blockquote { margin: 10px 0; padding: 10px; border-left: 3px solid #bf8738; background: white; white-space: pre-wrap; overflow-wrap: anywhere; }
.medical-hash { overflow-wrap: anywhere; font-size: 12px; }
</style>
