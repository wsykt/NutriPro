<template>
  <section class="cand-chart" aria-label="候选图表与证据">
    <!-- 加载态：不显示"暂无图表"，因为"还没读到"和"确实没有"是两件事 -->
    <p v-if="loading" role="status">正在读取图表引用…</p>

    <p v-else-if="error" class="cand-chart-error" role="alert">
      图表引用读取失败：{{ error }}
    </p>

    <p v-else-if="!charts.length" class="cand-chart-empty">
      该候选尚未附加图表。
    </p>

    <!-- 多来源并列是**规则提示**，不是配置：只要同一候选挂了多张图，
         就必须明确说「不可定量比较」。否则两张不同来源的柱子并排出现，
         读者会默认是同一口径的对比。 -->
    <div v-if="charts.length > 1" class="cand-chart-cross" role="alert" data-test="cross-source-note">
      <p class="cand-chart-cross-title">跨來源並列展示 · 不可定量比較</p>
      <p>
        本候選包含 {{ charts.length }} 張獨立來源圖表，各自固定引用自己的證據版本。
        不同來源的食物身份、可食部口徑與方法綁定尚未對齊；
        不取平均、不取最高、不取差值、不合併補值，也不推斷哪一來源更準。
      </p>
    </div>

    <article v-for="chart in charts" :key="chart.chartId + ':' + chart.evidenceDigest"
      class="cand-chart-item" :data-status="chart.status">

      <header class="cand-chart-head">
        <h4>图表 · {{ chart.chartId }}</h4>
        <p class="cand-chart-meta">
          证据版本 {{ chart.evidenceVersion }}
          · 摘要 {{ shortDigest(chart.evidenceDigest) }}
          <span v-if="chart.attachedAt"> · 附加于 {{ formatTime(chart.attachedAt) }}</span>
        </p>
      </header>

      <!-- 阻断：明确说明原因，**不渲染图**。裸图比没有图更糟 —— 读者会以为它是有效的。 -->
      <div v-if="chart.blocked" class="cand-chart-blocked" role="alert">
        <p class="cand-chart-blocked-title">证据不可用 · {{ blockedLabel(chart.status) }}</p>
        <p>{{ chart.reason || '固定证据无法校验，已停止展示该图表。' }}</p>
        <p class="cand-chart-meta">
          引用的证据版本仍记录为 {{ chart.evidenceVersion }}
          （摘要 {{ shortDigest(chart.evidenceDigest) }}）。
          <template v-if="chart.status === 'evidence_revoked'">
            撤回是终态：同一摘要不能再登记，恢复展示须登记新版本并显式重新附加。
          </template>
          <template v-else>
            该引用在证据恢复前不展示图。
          </template>
        </p>
      </div>

      <template v-else>
        <!-- 新版本只提示，不自动替换 -->
        <p v-if="(chart.otherVersionsExist || 0) > 0" class="cand-chart-version-note" role="status">
          该图表存在 {{ chart.otherVersionsExist || 0 }} 个更新的证据版本。
          <strong>本候选仍引用附加时固定的 {{ chart.evidenceVersion }}，未自动替换</strong>；
          换图需要显式操作。
        </p>

        <div class="cand-chart-frame">
          <img v-if="chart.assetUrl" :src="assetUrls[chart.chartId]" :alt="chartAlt(chart)" />
          <p v-else class="cand-chart-error" role="alert">图表资源地址缺失，无法展示。</p>
        </div>
        <p class="cand-chart-scroll-hint">← 左右滑动可查看完整图表</p>

        <ol v-if="captionLines(chart).length" class="cand-chart-caption">
          <li v-for="(line, i) in captionLines(chart)" :key="i">{{ line }}</li>
        </ol>

        <!-- 未核状态：逐项列出，不合并成一句"仅供参考" -->
        <dl v-if="unknownEntries(chart).length" class="cand-chart-unknowns">
          <template v-for="item in unknownEntries(chart)" :key="item.key">
            <dt>{{ item.label }}<span class="cand-chart-tag">{{ item.statusLabel }}</span></dt>
            <dd>{{ item.statement }}</dd>
          </template>
        </dl>

        <!-- 表格放在自己的滚动容器里：直接给 table 设 overflow 在窄屏下仍会把父级撑宽 -->
        <p v-if="chart.records && chart.records.length" class="cand-chart-table-note">
          下表为可选中文本版，与图中表格同源；图为便于单独转发而自带一份。
        </p>
        <div v-if="chart.records && chart.records.length" class="cand-chart-table-wrap">
        <table class="cand-chart-table">
          <caption>图表数据来源记录（{{ chart.records.length }} 条）</caption>
          <thead>
            <tr>
              <th>编号</th><th>名称</th><th>值</th><th>n</th><th>SD</th>
              <th>样品状态</th><th>前处理</th><th>原始定位</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in chart.records" :key="row.foodId + ':' + row.lineNumber">
              <td>{{ row.foodId }}</td>
              <td>{{ row.name }}</td>
              <td>{{ row.valuePer100g }} {{ row.unit }}</td>
              <td>{{ row.sampleCount }}</td>
              <td>{{ row.standardDeviation ?? '—' }}</td>
              <td>{{ row.sampleState || '未声明' }}</td>
              <td>{{ row.preparation || '未声明' }}</td>
              <td class="cand-chart-locator">{{ row.locator }}</td>
            </tr>
          </tbody>
        </table>
        </div>

        <details class="cand-chart-source">
          <summary>查看來源</summary>
          <dl>
            <template v-for="item in sourceEntries(chart)" :key="item.key">
              <dt>{{ item.label }}</dt><dd>{{ item.value }}</dd>
            </template>
            <dt>证据摘要</dt><dd class="cand-chart-mono">{{ chart.evidenceDigest }}</dd>
            <dt>图表资源摘要</dt><dd class="cand-chart-mono">{{ chart.assetSha256 }}</dd>
          </dl>
        </details>
      </template>
    </article>
  </section>
</template>

<script setup lang="ts">
import { ref, watch, onBeforeUnmount } from 'vue'
import { api } from '@/api'

const props = defineProps<{
  articleId: number
  candidateId: number
}>()

interface ChartBlock {
  chartId: string
  evidenceDigest: string
  evidenceVersion: string
  attachedAt?: string
  status: string
  blocked: boolean
  reason?: string
  caption?: Record<string, string>
  unknowns?: Record<string, any>
  records?: any[]
  source?: Record<string, any>
  selection?: Record<string, any>
  assetUrl?: string
  assetSha256?: string
  otherVersionsExist?: number
  note?: string
}

const charts = ref<ChartBlock[]>([])
const assetUrls = ref<Record<string, string>>({})
const loading = ref(false)
const error = ref('')

/** 阻断原因要说人话，不能把后端的枚举直接甩给运营看 */
const BLOCKED_LABELS: Record<string, string> = {
  evidence_missing: '固定证据版本不存在',
  evidence_revoked: '该证据已被撤回',
  payload_tampered: '证据内容与登记摘要不符',
  asset_mismatch: '图表资源与登记摘要不符'
}

/** 未核状态的用词：不能写"已确认"，也不能写"没有" */
const UNKNOWN_LABELS: Record<string, string> = {
  unverified: '未核',
  unclear: '未明确',
  partially_understood: '部分已知'
}

const UNKNOWN_FIELD_LABELS: Record<string, string> = {
  method: '测定方法',
  edibleBasis: '可食部口径',
  samplingYear: '采样年份',
  standardDeviation: '标准差含义'
}

const SOURCE_FIELD_LABELS: Record<string, string> = {
  datasetId: '数据集',
  datasetLabel: '来源名称',
  file: '文件',
  sha256: '文件摘要',
  bytes: '字节数',
  versionNote: '版本说明'
}

function blockedLabel(status: string): string {
  return BLOCKED_LABELS[status] || status
}

function shortDigest(digest?: string): string {
  return digest ? digest.slice(0, 12) + '…' : '—'
}

function formatTime(value?: string): string {
  if (!value) return ''
  return value.replace('T', ' ').slice(0, 19)
}

function captionLines(chart: ChartBlock): string[] {
  const caption = chart.caption || {}
  return Object.keys(caption)
    .sort()
    .map(key => caption[key])
    .filter(line => typeof line === 'string' && line.trim())
}

function unknownEntries(chart: ChartBlock) {
  const unknowns = chart.unknowns || {}
  return Object.keys(unknowns).map(key => {
    const item = unknowns[key] || {}
    return {
      key,
      label: UNKNOWN_FIELD_LABELS[key] || key,
      statusLabel: UNKNOWN_LABELS[item.status] || item.status || '未核',
      statement: item.statement || ''
    }
  })
}

function sourceEntries(chart: ChartBlock) {
  const source = chart.source || {}
  return Object.keys(source)
    .filter(key => SOURCE_FIELD_LABELS[key])
    .map(key => ({
      key,
      label: SOURCE_FIELD_LABELS[key],
      value: key === 'sha256' ? shortDigest(String(source[key])) : String(source[key])
    }))
}

function chartAlt(chart: ChartBlock): string {
  const count = chart.records?.length || 0
  return `图表 ${chart.chartId}：${count} 条来源记录，证据版本 ${chart.evidenceVersion}`
}

function revokeAssets() {
  Object.values(assetUrls.value).forEach(url => {
    if (url) URL.revokeObjectURL(url)
  })
  assetUrls.value = {}
}

async function load() {
  if (!props.articleId || !props.candidateId) return
  loading.value = true
  error.value = ''
  revokeAssets()
  try {
    const data: any = await api.article.candidateChart(props.articleId, props.candidateId)
    charts.value = (data?.charts || []) as ChartBlock[]

    // 只给**未被阻断**的图表取资源；阻断态拿到图也没地方显示，
    // 多取一次只是把"证据不可用"变成"悄悄有图"
    for (const chart of charts.value) {
      if (chart.blocked || !chart.assetUrl) continue
      try {
        const blob = await api.article.candidateChartAsset(chart.assetUrl)
        assetUrls.value = {
          ...assetUrls.value,
          [chart.chartId]: URL.createObjectURL(blob as Blob)
        }
      } catch (e: any) {
        // 资源取不到 → 该图表按"资源不可用"处理，不影响其它图表与图注
        charts.value = charts.value.map(item =>
          item.chartId === chart.chartId
            ? { ...item, blocked: true, status: 'asset_mismatch', reason: '图表资源无法读取' }
            : item
        )
      }
    }
  } catch (e: any) {
    error.value = e?.response?.data?.message || e?.message || '未知错误'
    charts.value = []
  } finally {
    loading.value = false
  }
}

watch(() => [props.articleId, props.candidateId], load, { immediate: true })
onBeforeUnmount(revokeAssets)
</script>

<style scoped>
.cand-chart { margin: 12px 0 16px; }
.cand-chart-cross {
  background:#fff2ee; border:1px solid #e9bdb0; color:#8a3b22;
  border-radius:8px; padding:10px 14px; margin:0 0 14px; font-size:12px; line-height:1.75;
}
.cand-chart-cross-title { font-weight:650; font-size:13px; margin:0 0 4px; }
.cand-chart-cross p { margin:0; }
.cand-chart-head h4 { margin: 0 0 4px; font-size: 14px; }
.cand-chart-meta { margin: 0; font-size: 12px; color: #6b7a75; }
.cand-chart-item {
  border: 1px solid #e2e8e5; border-radius: 8px; padding: 12px; margin-bottom: 12px;
  background: #fcfdfc;
}
.cand-chart-item[data-status="evidence_revoked"],
.cand-chart-item[data-status="evidence_missing"],
.cand-chart-item[data-status="payload_tampered"],
.cand-chart-item[data-status="asset_mismatch"] { background: #fff8f6; border-color: #f0c9be; }
.cand-chart-blocked { color: #8a3b22; }
.cand-chart-blocked-title { font-weight: 600; margin: 0 0 6px; }
.cand-chart-version-note {
  font-size: 12px; background: #fff9e8; border: 1px solid #f0e0b0;
  color: #6b5518; padding: 8px 10px; border-radius: 6px; margin: 0 0 10px;
}
.cand-chart-frame { overflow-x: auto; border: 1px solid #e6ecea; border-radius: 6px; background: #fff; }
.cand-chart-frame img { display: block; width: 100%; min-width: 560px; height: auto; }
.cand-chart-scroll-hint { display: none; font-size: 11px; color: #8a9a95; margin: 6px 2px 0; }
.cand-chart-caption { font-size: 12px; color: #4a5751; margin: 10px 0 0; padding-left: 18px; line-height: 1.7; }
.cand-chart-unknowns { font-size: 12px; margin: 10px 0 0; }
.cand-chart-unknowns dt { font-weight: 600; color: #3d4a45; margin-top: 6px; }
.cand-chart-unknowns dd { margin: 2px 0 0; color: #5c6b65; }
.cand-chart-tag {
  display: inline-block; margin-left: 6px; padding: 0 6px; border-radius: 4px;
  background: #eef2f0; color: #5c6b65; font-weight: 400; font-size: 11px;
}
.cand-chart-table-note { font-size: 11px; color: #8a9a95; margin: 12px 0 0; }
.cand-chart-table-wrap {
  overflow-x: auto; -webkit-overflow-scrolling: touch;
  max-width: 100%; margin-top: 12px;
}
.cand-chart-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.cand-chart-table caption { text-align: left; font-size: 12px; color: #6b7a75; padding-bottom: 6px; }
.cand-chart-table th, .cand-chart-table td {
  border: 1px solid #e6ecea; padding: 5px 7px; text-align: left; vertical-align: top;
}
.cand-chart-table th { background: #f4f7f6; font-weight: 600; }
.cand-chart-locator { color: #6b7a75; }
.cand-chart-source { margin-top: 10px; font-size: 12px; }
.cand-chart-source summary { cursor: pointer; color: #2f6f5e; }
.cand-chart-source dl { margin: 8px 0 0; }
.cand-chart-source dt { font-weight: 600; color: #3d4a45; margin-top: 6px; }
.cand-chart-source dd { margin: 2px 0 0; color: #5c6b65; }
.cand-chart-mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-all; }
.cand-chart-empty { font-size: 13px; color: #6b7a75; }
.cand-chart-error { font-size: 13px; color: #8a3b22; }

@media (max-width: 720px) {
  .cand-chart-scroll-hint { display: block; }
  /* 窄屏下表格保底宽度，靠外层容器滚动，不用 nowrap 撑父级 */
  .cand-chart-table { min-width: 640px; }
  .cand-chart-item { max-width: 100%; overflow: hidden; }
  .cand-chart { max-width: 100%; overflow: hidden; }
}
</style>
