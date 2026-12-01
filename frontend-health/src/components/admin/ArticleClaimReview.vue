<template>
  <section class="claim-review" aria-label="核心论断与证据">
    <h4>核心论断与证据</h4>

    <!-- 没有记录 ≠ 通过。这是 N7 的底线：未运行不能显示绿灯。 -->
    <p v-if="!review">尚无论断检查记录，**不能据此判断论断是否有据**。</p>

    <template v-else-if="review.configured === false">
      <p>当前主题尚未配置论断检查规则，需要另行审阅。</p>
    </template>

    <template v-else>
      <p class="claim-boundary">
        母稿段落级检查，仍待专业复核。位置是母稿码点偏移（{{ offsetUnit }}），
        不是本页拆分正文的位置，不要用来在本页切片。
      </p>

      <p role="status">
        段落状态：{{ statusText }} · 检出问题 {{ findings.length }} 项
      </p>

      <!-- 恒显示这两条：即使没检出问题，也不能读成"通过" -->
      <p class="claim-flag">
        覆盖完整：{{ review.coverage_complete === true ? '是' : '否（未覆盖全文）' }} ·
        临床审核：{{ review.clinical_review_complete === true ? '已完成' : '未完成' }}
      </p>

      <p v-if="!findings.length">
        本轮未检出已配置规则覆盖的问题，<strong>不代表论断已被证据支持</strong>。
      </p>

      <details v-for="(item, index) in findings" :key="index" class="claim-finding">
        <summary>{{ label(item.code) }}<span v-if="item.claim_id" class="dim"> · {{ item.claim_id }}</span></summary>
        <blockquote>{{ item.text }}</blockquote>
        <p>{{ item.reason }}</p>
        <p v-if="Number.isInteger(item.article_start) && Number.isInteger(item.article_end)" class="claim-location">
          母稿码点 {{ item.article_start }}–{{ item.article_end }}
        </p>
      </details>

      <details v-if="paragraphs.length">
        <summary>逐段状态（{{ paragraphs.length }} 段）</summary>
        <ul class="claim-paras">
          <li v-for="p in paragraphs" :key="String(p.paragraph_id)">
            <span class="dim">#{{ p.paragraph_id }}</span>
            {{ statusLabel(p.status) }}
            <span v-if="claimIds(p).length" class="dim">· {{ claimIds(p).join('、') }}</span>
          </li>
        </ul>
      </details>

      <details v-if="typeof review.article_sha256 === 'string'">
        <summary>核对母稿版本</summary>
        <p class="claim-hash">SHA256：{{ review.article_sha256 }}</p>
      </details>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ reportJson?: string }>()
type Row = Record<string, unknown>

function object(value: unknown): value is Row {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}
function rows(value: unknown): value is Row[] {
  return Array.isArray(value) && value.every(object)
}

// claim_review 由 Python 的 paragraph_claim_report 产出，
// 经 Java 存进 report.aiValidation.claim_review。
const review = computed<Row | null>(() => {
  try {
    const report: unknown = JSON.parse(props.reportJson || '{}')
    if (!object(report) || !object(report.aiValidation)) return null
    const value = report.aiValidation.claim_review
    // configured 必须是布尔值，否则视为"记录不完整"，不当作"已配置"
    return object(value) && typeof value.configured === 'boolean' ? value : null
  } catch {
    return null
  }
})

const offsetUnit = computed(() => String(review.value?.offset_unit || 'python_unicode_code_points'))
const findings = computed(() => (rows(review.value?.findings) ? review.value!.findings as Row[] : []))
const paragraphs = computed(() => (rows(review.value?.paragraphs) ? review.value!.paragraphs as Row[] : []))

const statusText = computed(() => {
  const counts = review.value?.status_counts
  if (!object(counts)) return '无'
  const parts = Object.entries(counts)
    .filter(([, v]) => typeof v === 'number' && v > 0)
    .map(([k, v]) => `${statusLabel(k)} ${v}`)
  return parts.length ? parts.join(' · ') : '无'
})

function claimIds(p: Row): string[] {
  return rows(p.claims) ? (p.claims as Row[]).map(c => String(c.claim_id)) : []
}

const statusLabels: Record<string, string> = {
  located_and_cited_pending_review: '已定位并引用，待审核',
  needs_review: '需要复核',
  outside_current_claim_coverage: '不在本轮论断覆盖范围',
  excluded_from_prose_claim_screen: '非正文段落，不参与筛查',
}
function statusLabel(key: unknown): string {
  const k = String(key || '')
  return statusLabels[k] || k || '未知'
}

const codeLabels: Record<string, string> = {
  unsupported_quantitative_claim: '量化结论缺少证据支撑',
  unsupported_automatic_upper_range_choice: '自动取区间上端缺乏依据',
  moderator_association_not_a_dose_prescription: '效应修饰不能当作剂量处方',
  scope_not_stated: '未说明适用范围',
  population_mismatch: '人群与证据不一致',
  unit_mismatch: '单位与证据不一致',
  citation_not_found: '引用的来源不存在',
}
function label(code: unknown): string {
  const k = String(code || '')
  return codeLabels[k] || k || '未命名检查项'
}
</script>

<style scoped>
.claim-review { margin-top: 14px; }
.claim-review h4 { margin: 0 0 6px; font-size: 14px; }
.claim-boundary { color: #8a6d3b; font-size: 12px; line-height: 1.5; }
.claim-flag { font-size: 12px; color: #666; }
.claim-finding { margin: 8px 0; }
.claim-finding blockquote {
  margin: 4px 0; padding-left: 8px; border-left: 3px solid #ddd;
  color: #444; font-size: 13px;
}
.claim-location, .claim-hash { font-size: 12px; color: #888; }
.claim-paras { margin: 4px 0; padding-left: 18px; font-size: 12px; }
.claim-paras li { margin: 2px 0; }
.dim { color: #999; }
</style>
