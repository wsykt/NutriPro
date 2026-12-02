<template>
  <section class="ad-card knowledge-panel" aria-label="知识库扩充候选">
    <div class="ad-head"><div><h3 class="ad-h3">知识库扩充<span class="ad-h3-en">EVIDENCE REVIEW</span></h3><p class="muted">核对新材料的来源与适用条件，为知识审核做准备。</p></div><button class="ad-btn" :disabled="loading" @click="load">刷新</button></div>
    <div class="knowledge-summary" aria-label="候选批次统计">
      <div><span>候选记录</span><strong>{{ summary?.records ?? '—' }}</strong></div>
      <div><span>来源资料</span><strong>{{ summary?.sources ?? '—' }}</strong></div>
      <div><span>待审核</span><strong>{{ summary ? (summary.statuses.pending_review || 0) : '—' }}</strong></div>
    </div>
    <p class="knowledge-notice">本页展示扩充候选。核对过来源页面与完成医学审核是两项记录；是否进入正式检索仍需单独验证和启用。</p>
    <div v-if="officialEntries.length" class="official-candidates" aria-label="官网候选核对">
      <h4>官网候选（按实际 ID 分开核对）</h4>
      <p class="muted">
        中国营养学会、WHO、国家卫健委的候选分别核对原始页面、段落锚点与快照；
        未记录公开引用用途时按待审处理，不进入公开稿，也不得把数值跨人群使用。
      </p>
      <ul>
        <li v-for="entry in officialEntries" :key="entry.id">
          <span class="ad-chip">{{ officialCandidateGroup(entry) }}</span>
          <strong>{{ entry.title }}</strong>
          <span class="muted">{{ entry.id }} · {{ knowledgeStatusLabel(entry.review_status) }} · 公开引用用途未记录时保持待审</span>
        </li>
      </ul>
    </div>
    <div class="knowledge-cycle" aria-label="知识改进任务">
      <h4>知识改进任务</h4>
      <template v-if="improvement?.available">
        <p v-if="improvement.last_run">最近任务：{{ cycleStatus(improvement.last_run.status) }} · {{ improvement.last_run.finished_at || improvement.last_run.started_at }}</p>
        <p v-else>尚无候选验证任务。</p>
        <p v-if="improvement.last_completed_report">最近完成验证 {{ improvement.last_completed_report.cases }} 个案例；检索缺口 {{ improvement.last_completed_report.retrieval_gaps }} 个，待证据审核 {{ improvement.last_completed_report.awaiting_evidence_review }} 个。</p>
        <p>已记录 {{ improvement.generation_signals ?? 0 }} 类生成信号。信号仅存指纹，不把个人回答自动变成共享知识。</p>
      </template>
      <p v-else>{{ improvement?.reason === 'unavailable' ? '任务账本暂不可读，请检查服务存储；候选资料仍可查看。' : '尚未读取到知识改进任务记录。' }}</p>
      <p class="muted">系统整理候选、标记重复并验证检索；正式启用需要来源、人群适用性审核及独立检索验证。</p>
    </div>
    <form class="ad-filters" @submit.prevent="search">
      <label>搜索内容<input v-model="keyword" class="ad-input" type="search" maxlength="80" placeholder="标题、正文、来源或主题" /></label>
      <label>审核状态<select v-model="status" class="ad-select"><option value="">全部状态</option><option value="pending_review">待审核</option><option value="approved">已审核</option><option value="rejected">已退回</option><option value="retired">已停用</option></select></label>
      <label>来源类型<select v-model="sourceClass" class="ad-select"><option value="">全部来源</option><option value="national_food_guidance">国家食养指南</option><option value="group_standard">团体标准</option><option value="action_report">行动报告</option><option value="unclassified">其他待登记来源</option></select></label>
      <button class="ad-btn solid" :disabled="loading">查询</button><button class="ad-btn" type="button" :disabled="loading" @click="reset">重置</button>
    </form>
    <p v-if="error" role="alert" class="ad-err">{{ error }} <button class="ad-btn" @click="load">重试</button></p>
    <p v-else-if="loading" role="status" class="ad-empty">正在读取已校验的候选批次…</p>
    <template v-else>
      <p role="status" class="muted">找到 {{ total }} 条候选</p>
      <p v-if="!items.length" class="ad-empty">没有匹配的候选，请调整筛选条件。</p>
      <div class="knowledge-layout">
        <div class="knowledge-list">
          <button v-for="entry in items" :key="entry.id" class="knowledge-entry" :class="{ selected: selectedId === entry.id }" :aria-pressed="selectedId === entry.id" @click="select(entry.id)">
            <span class="ad-chip" :class="entry.review_status === 'pending_review' ? 'warn' : ''">{{ knowledgeStatusLabel(entry.review_status) }}</span>
            <span v-if="entry.document_class" class="ad-chip">{{ knowledgeClassLabel(entry.document_class) }}</span><h4>{{ entry.title }}</h4><p>{{ entry.text }}</p><span class="muted">{{ entry.source_id }} · {{ entry.population_tags?.join('、') || '人群未记录' }}</span>
          </button>
        </div>
        <aside v-if="selectedId" class="knowledge-detail" aria-label="候选证据详情" :aria-busy="detailLoading">
          <button class="ad-btn sm" @click="closeDetail">关闭详情</button>
          <p v-if="detailLoading" role="status">正在核对条目…</p>
          <p v-else-if="detailError" role="alert" class="ad-err">{{ detailError }} <button class="ad-btn" @click="select(selectedId)">重试详情</button></p>
          <template v-else-if="detail">
            <h4>{{ detail.title }}</h4><p class="entry-text">{{ detail.text }}</p>
            <dl><dt>适用人群</dt><dd>{{ detail.population_tags?.join('、') || '未记录' }}</dd><dt>来源</dt><dd><a v-if="safeSourceUrl(detail.source_url)" :href="safeSourceUrl(detail.source_url)" target="_blank" rel="noopener noreferrer">打开原始来源 ↗</a><span v-else>{{ detail.source_file_sha256 && !detail.source_url ? "原件已登记，暂无已核对公开链接" : "来源链接无效，请核对" }}</span></dd><dt>页面日期 / 访问日期</dt><dd>{{ detail.source_published_at || '未记录' }} / {{ detail.accessed_at || '未记录' }}</dd><dt>原文章节</dt><dd>{{ detail.source_section || '未记录' }}</dd></dl>
            <dl><dt>资料类型</dt><dd>{{ knowledgeClassLabel(detail.document_class) }}</dd><dt>发布机构 / 版本</dt><dd>{{ detail.publisher || '未记录' }} / {{ detail.edition || '未记录' }}</dd><dt>原文位置</dt><dd>{{ knowledgePageLabel(detail.source_location) }}</dd><dt v-if="safeSourceUrl(detail.source_landing_url)">来源发布页</dt><dd v-if="safeSourceUrl(detail.source_landing_url)"><a :href="safeSourceUrl(detail.source_landing_url)" target="_blank" rel="noopener noreferrer">核对官方发布页 ↗</a></dd></dl>
            <p v-if="detail.source_file_sha256" class="muted">原件SHA-256：<code>{{ detail.source_file_sha256 }}</code></p>
            <blockquote v-if="detail.source_quote">{{ detail.source_quote }}</blockquote>
            <h5>数字与适用口径</h5><dl v-if="basis.length"><template v-for="(row, index) in basis" :key="index"><dt>{{ row.label }}</dt><dd>{{ row.value }}</dd></template></dl><p v-else class="muted">本条没有结构化数字口径，不据此补造数值。</p>
            <p class="muted">{{ detail.source_check?.publisher_page_read === true ? '已记录来源页面核对' : '尚无来源页面核对记录' }} · {{ detail.source_check?.clinical_review_complete === true ? '已记录医学审核' : '尚未完成医学审核' }}</p>
            <h5>适用局限</h5><p class="entry-text">{{ detail.limitations || '未记录，需补齐' }}</p>
            <details><summary>条目标识与校验</summary><p>{{ detail.id }}</p><p>批次：{{ detail.batch }}</p><code>{{ detail.content_hash }}</code></details>
          </template>
        </aside>
      </div>
      <nav class="knowledge-pages" aria-label="知识候选分页"><button class="ad-btn" :disabled="page <= 0" @click="changePage(page - 1)">上一页</button><span>{{ totalPages ? page + 1 : 0 }} / {{ totalPages }} 页</span><button class="ad-btn" :disabled="page + 1 >= totalPages" @click="changePage(page + 1)">下一页</button></nav>
    </template>
  </section>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { knowledgeReviewApi, type KnowledgeCandidate, type KnowledgeCatalog, type KnowledgeImprovement } from '@/api/knowledgeReview'
import { safeSourceUrl, numericBasisRows, knowledgeStatusLabel, validKnowledgeCatalog, validKnowledgeCandidate, knowledgePageLabel, knowledgeClassLabel, officialCandidateGroup } from '@/utils/knowledgeReview'
const sourceClass = ref('')
const keyword = ref(''), status = ref(''), page = ref(0), total = ref(0), totalPages = ref(0)
const loading = ref(false), error = ref(''), items = ref<KnowledgeCandidate[]>([])
const improvement = ref<KnowledgeImprovement | null>(null)
function cycleStatus(status: string) { return ({ completed: '已完成', failed: '失败（保留上次成功结果）', running: '执行中或中断，需核对' } as Record<string, string>)[status] || '状态待核对' }
const summary = ref<KnowledgeCatalog['summary'] | null>(null)
const selectedId = ref(''), detail = ref<KnowledgeCandidate | null>(null), detailLoading = ref(false), detailError = ref('')
const basis = computed(() => numericBasisRows(detail.value?.numeric_basis))
const officialEntries = computed(() => items.value.filter(entry => !!officialCandidateGroup(entry)))
let listSequence = 0, detailSequence = 0
function closeDetail() { detailSequence++; selectedId.value = ''; detail.value = null; detailError.value = ''; detailLoading.value = false }
function load() { return loadPage(true) }
async function loadPage(allowCorrection: boolean) {
  const request = ++listSequence
  loading.value = true; error.value = ''; items.value = []; summary.value = null; improvement.value = null; total.value = 0; totalPages.value = 0; closeDetail()
  try {
    const data = await knowledgeReviewApi.list({ page: page.value, size: 12, q: keyword.value.trim(), status: status.value, document_class: sourceClass.value || undefined })
    if (request !== listSequence) return
    if (!validKnowledgeCatalog(data) || data.page !== page.value || data.size !== 12) throw new Error('候选批次数据格式异常')
    const lastPage = Math.max(0, data.total_pages - 1)
    if (page.value > lastPage) {
      if (!allowCorrection) throw new Error('候选数量已变化，请重新查询')
      page.value = lastPage
      await loadPage(false)
      return
    }
    items.value = data.items; total.value = data.total; totalPages.value = data.total_pages; summary.value = data.summary; improvement.value = data.improvement || null
  } catch (e: any) {
    if (request === listSequence) error.value = e?.response?.data?.message || e?.message || '候选资料读取失败，请重试'
  } finally { if (request === listSequence) loading.value = false }
}
async function select(id: string) {
  const request = ++detailSequence
  selectedId.value = id; detail.value = null; detailLoading.value = true; detailError.value = ''
  try {
    const data = await knowledgeReviewApi.detail(id)
    if (request !== detailSequence) return
    if (!validKnowledgeCandidate(data) || data.id !== id) throw new Error('候选详情与所选条目不一致')
    detail.value = data
  } catch (e: any) { if (request === detailSequence) detailError.value = e?.response?.data?.message || e?.message || '详情读取失败' }
  finally { if (request === detailSequence) detailLoading.value = false }
}
function search() { page.value = 0; load() }
function reset() { keyword.value = ''; status.value = ''; sourceClass.value = ''; search() }
function changePage(next: number) { page.value = next; load() }
onMounted(load)
onUnmounted(() => { listSequence++; detailSequence++ })
</script>

<style scoped>
.knowledge-panel .muted { color: var(--ad-sub); font-size: 12px; line-height: 1.8; }
.knowledge-summary { display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:20px 0; }
.knowledge-summary > div { padding:16px;border:1px solid var(--ad-line);border-radius:12px;display:grid;gap:8px; }
.knowledge-summary span { color:var(--ad-sub);font-size:12px; }.knowledge-summary strong { color:var(--ad-title);font-size:26px; }
.knowledge-notice { background:var(--ad-accent-soft);padding:14px;border-radius:10px;line-height:1.8;font-size:13px; }
.official-candidates { margin:14px 0;padding:14px;border:1px solid #e7d9b8;border-radius:10px;background:#fffdf7;font-size:13px;line-height:1.8; }
.official-candidates h4 { margin:0 0 6px;color:var(--ad-title); }
.official-candidates ul { margin:8px 0 0;padding-left:18px; }
.official-candidates li { margin:6px 0; }
.ad-filters label { display:grid;gap:6px; }.knowledge-layout { display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:20px;align-items:start; }
.knowledge-layout:not(:has(.knowledge-detail)) { grid-template-columns:1fr; }
.knowledge-list { display:grid;gap:12px; }.knowledge-entry { text-align:left;background:var(--ad-card);color:var(--ad-text);border:1px solid var(--ad-line);border-radius:12px;padding:18px;cursor:pointer;font:inherit; }
.knowledge-entry.selected,.knowledge-entry:hover { border-color:var(--ad-accent); }.knowledge-entry h4 { color:var(--ad-title);margin:12px 0; }.knowledge-entry p { line-height:1.8;font-size:13px; }
.knowledge-detail { padding:20px;border:1px solid var(--ad-line);border-radius:12px;position:sticky;top:12px;overflow-wrap:anywhere; }
.knowledge-detail h4 { color:var(--ad-title);font-size:18px; }.knowledge-detail h5 { font-size:14px;margin-bottom:12px; }.entry-text { white-space:pre-wrap;line-height:1.9;font-size:13px; }
.knowledge-detail dl { display:grid;grid-template-columns:110px minmax(0,1fr);gap:10px;font-size:12px;line-height:1.8; }.knowledge-detail dt { color:var(--ad-sub); }.knowledge-detail dd { margin:0; }.knowledge-detail a { color:var(--ad-accent); }
blockquote { margin:16px 0;padding:12px;border-left:3px solid var(--ad-accent);background:var(--ad-accent-soft);line-height:1.8; }code { font-size:11px;word-break:break-all; }
.knowledge-cycle { margin:16px 0;padding:16px;border:1px solid var(--ad-line);border-radius:12px;font-size:13px;line-height:1.8; }.knowledge-cycle h4 { margin:0;color:var(--ad-title); }
.knowledge-pages { display:flex;justify-content:center;align-items:center;gap:15px;margin-top:20px; }
@media(max-width:850px) { .knowledge-layout { grid-template-columns:1fr; }.knowledge-detail { position:static; } }
@media(max-width:480px) { .knowledge-summary { gap:6px; }.knowledge-summary > div { padding:10px; }.knowledge-detail dl { grid-template-columns:90px minmax(0,1fr); } }
</style>
