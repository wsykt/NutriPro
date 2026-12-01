<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { ArrowUpRight, FileText, LockKeyhole, CircleHelp, ChevronRight, Check, Clock3 } from 'lucide-vue-next'
import { DEMO_CONTEXT, DEMO_STAGES, TEAM_LABELS, TEAM_COLORS, MASCOT_SRC, type OfficeAgent } from '@/features/agent-office/catalog'
import { blockersOf, formatEvidenceRef, formatTimestamp, formatValue, latestStepsById, stepStateVisual, STEP_ROLE_LABELS, type RealInspectorContext } from '@/features/agent-office/realRun'
import type { StepContextEvidenceItem } from '@/api/teamWorkflow'
const props = defineProps<{ agent: OfficeAgent; stage: number; activeId: string; real?: RealInspectorContext | null; showAvatar?: boolean }>()
const tab = shallowRef('context')
watch(() => props.agent.id, () => { tab.value = 'context' })
const tabs = [{ id: 'context', label: '上下文' }, { id: 'task', label: '任务' }, { id: 'evidence', label: '证据' }]
const isReal = computed(() => Boolean(props.real))
const stateLine = computed(() => {
  const real = props.real
  if (!real) {
    return props.activeId === props.agent.id ? (props.stage === 4 ? '演示：等待人工审阅' : '演示：正在处理任务') : '演示：待命中'
  }
  if (real.catalogError) return `真实状态未知：${real.catalogError.code}`
  if (!real.workflowEnabled) return '工作流未启用（WORKFLOW_DISABLED）'
  if (!real.hasRunId) return '未提供 run_id，未读取真实任务'
  if (real.runError) return `真实状态读取失败：${real.runError.code}`
  if (!real.run) return '未读取到真实 run'
  return real.state.label
})
const stateDotClass = computed(() => {
  const tone = props.real?.state.tone
  if (!props.real) return { busy: props.activeId === props.agent.id }
  if (tone === 'running') return { busy: true }
  if (tone === 'pending') return { waiting: true }
  if (tone === 'failed') return { failed: true }
  return {}
})
const realGoal = computed(() => {
  const real = props.real
  if (!real) return ''
  if (real.catalogError) return `工作流目录读取失败：${real.catalogError.code}`
  if (!real.workflowEnabled) return '工作流当前未启用，没有真实任务在运行。'
  if (!real.hasRunId) return '还没有提供 run_id，因此没有真实任务上下文可展示。'
  if (real.runError) return `读取 run 失败：${real.runError.code}`
  if (!real.run) return '尚未读取到真实 run。'
  return real.state.label
})
const contextFields = computed(() => {
  const real = props.real
  const run = real?.run
  if (!real || !run) return []
  const fields: { label: string; value: string }[] = [
    { label: '工作流', value: real.workflowId || '未返回' },
    { label: 'run_id', value: run.run_id || '未返回' },
    { label: 'status / display_state', value: `${run.status || '未返回'} / ${run.display_state || '未返回'}` },
    { label: 'stage', value: run.stage || '未返回' },
    { label: 'revision_count', value: String(run.revision_count ?? '未返回') },
    { label: '证据引用', value: `${run.evidence_refs?.length || 0} 条` },
    { label: '阻断项', value: `${run.blockers?.length || 0} 条` },
    { label: 'updated_at', value: formatTimestamp(run.updated_at) },
  ]
  if (real.step) {
    fields.push({ label: '当前步骤', value: `${STEP_ROLE_LABELS[real.step.role_id] || real.step.step_id} · ${stepStateVisual(real.step).label} · r${real.step.revision ?? 0}` })
    fields.push({ label: '步骤 task_id', value: real.step.task_id || '未返回' })
    if (real.step.error_code) fields.push({ label: '步骤 error_code', value: real.step.error_code })
  } else if (real.state.key === 'unmapped_role') {
    fields.push({ label: '当前角色', value: '没有对应的真实工作流步骤' })
  }
  if (run.candidate?.chars != null) fields.push({ label: '候选字数', value: String(run.candidate.chars) })
  return fields
})
const missingContext = ['模型提示词与隐藏推理（不展示）', '原始健康档案（不展示）', '服务端未返回的字段保持空白']
const stepCtx = computed(() => props.real?.stepContext || null)
const stepCtxError = computed(() => props.real?.stepContextError || null)
const stepCtxLoading = computed(() => props.real?.loadingStepContext === true)
const inputFields = computed(() => {
  const input = stepCtx.value?.input
  if (!input) return [] as { label: string; value: string }[]
  const fields = [
    { label: '输入指纹', value: input.fingerprint || '服务端未返回' },
    { label: '目标 topic', value: input.goal?.topic || '服务端未返回' },
    { label: '人群 / 语气', value: `${input.goal?.group || '未返回'} / ${input.goal?.persona || '未返回'}` },
    { label: '授权 subject', value: input.subject?.subject_id != null ? `${input.subject.subject_id}（${input.subject.access || '未返回访问口径'}）` : '服务端未返回' },
    { label: '档案版本', value: input.subject?.profile_version || '服务端未返回' },
    { label: 'workflow 版本', value: input.versions?.workflow_version || '服务端未返回' },
    { label: 'profile 版本', value: input.versions?.profile_version || '服务端未返回' },
    { label: 'rule 版本', value: input.versions?.rule_version || '服务端未返回' },
    { label: 'plan_digest', value: input.versions?.plan_digest || '服务端未返回' },
  ]
  return fields
})
const evidenceFields = computed(() => {
  const ev = stepCtx.value?.evidence
  if (!ev) return [] as { label: string; value: string }[]
  const fields = [
    { label: '证据包 pack_id', value: ev.pack_id || '服务端未返回' },
    { label: '证据版本', value: ev.evidence_version || '服务端未返回' },
    { label: 'chart_digest', value: ev.chart_digest || '服务端未返回' },
    { label: '证据包状态', value: ev.status || '服务端未返回' },
    { label: '步骤期望版本', value: ev.expected_version || '未声明' },
    { label: '版本对照', value: ev.version_mismatch === true ? '与期望版本不一致' : (ev.expected_version && ev.evidence_version ? '一致' : '无法比对') },
    { label: '条目来源', value: ev.source === 'pack_file' ? '证据包文件' : ev.source === 'step_output' ? '步骤产物' : '未提供' },
    { label: '可见性', value: ev.visibility === 'resolved' ? '已按授权解析' : '可见集不可用' },
    { label: '计数摘要', value: formatValue(ev.counts) },
  ]
  return fields
})
const evidenceItems = computed<StepContextEvidenceItem[]>(() => stepCtx.value?.evidence?.items || [])
const evidenceItemLabel = (item: StepContextEvidenceItem): string => {
  const head = item.ref_id || item.evidence_id || '未命名引用'
  return `${head}${item.version ? ` · ${item.version}` : ''}${item.locator ? ` · ${item.locator}` : ''}`
}
const revokedRefs = computed(() => stepCtx.value?.evidence?.revoked_refs || [])
const stepMissing = computed(() => stepCtx.value?.missing || [])
const stepDependencies = computed(() => stepCtx.value?.dependencies || [])
const dependencyLabel = (dep: { step_id: string; status?: string | null; state?: string | null; revision?: number | null; task_id?: string | null; summary?: Record<string, unknown> | null }): string => {
  const parts = [dep.step_id, dep.status || '未返回']
  if (dep.state) parts.push(dep.state)
  if (dep.revision != null) parts.push(`r${dep.revision}`)
  if (dep.task_id) parts.push(dep.task_id)
  return parts.join(' · ')
}
const limitText = computed(() => {
  const limits = stepCtx.value?.budget?.limits
  if (!limits) return '服务端未返回'
  const parts: string[] = []
  if (limits.max_calls != null) parts.push(`调用 ≤ ${limits.max_calls}`)
  if (limits.max_tokens != null) parts.push(`token ≤ ${limits.max_tokens}`)
  return parts.length ? parts.join(' · ') : '服务端未返回可读预算'
})
const usageText = computed(() => {
  const usage = stepCtx.value?.budget?.usage
  if (!usage) return '服务端未返回'
  if (usage.status === 'unavailable') {
    return `服务端未返回${usage.reason ? `（${usage.reason}）` : ''}`
  }
  if (usage.tokens == null) {
    return '服务端未返回 token 用量'
  }
  return `${usage.tokens} tokens · ${usage.calls ?? '未返回'} 次${usage.status === 'partial' ? ' · 部分费用未知' : ''}`
})
const costText = computed(() => {
  const usage = stepCtx.value?.budget?.usage
  if (!usage) return '服务端未返回'
  if (usage.cost_known === false || usage.unknown_cost) return '费用未知（服务端未返回）'
  if (usage.cost_cents == null) return '服务端未返回'
  return `${usage.cost_cents} 分`
})
const realSteps = computed(() => {
  const real = props.real
  if (!real?.run) return [] as { key: string; title: string; visual: ReturnType<typeof stepStateVisual>; revision: number; taskId?: string | null; errorCode?: string | null }[]
  const byId = latestStepsById(real.run)
  const rows = ['research', 'writing', 'verification'].map(stepId => {
    const step = byId[stepId] || null
    return { key: stepId, title: STEP_ROLE_LABELS[stepId] || stepId, visual: stepStateVisual(step), revision: step?.revision ?? 0, taskId: step?.task_id, errorCode: step?.error_code }
  })
  for (const step of real.run.steps || []) {
    if (!rows.find(row => row.key === step.step_id)) {
      rows.push({ key: step.step_id, title: STEP_ROLE_LABELS[step.role_id] || step.step_id, visual: stepStateVisual(step), revision: step.revision ?? 0, taskId: step.task_id, errorCode: step.error_code })
    }
  }
  return rows
})
const evidenceRefs = computed(() => props.real?.run?.evidence_refs || [])
const blockers = computed(() => blockersOf(props.real?.run))
const verificationSummary = computed(() => formatValue(props.real?.run?.candidate?.verification?.summary))
const reviewLine = computed(() => {
  const review = props.real?.run?.review
  if (!review) return '服务端未返回复核记录'
  return `${review.decision || '未返回决定'}${review.note ? ` · ${review.note}` : ''}${review.created_at ? ` · ${formatTimestamp(review.created_at)}` : ''}`
})
</script>

<template>
  <aside class="inspector" aria-label="选中 Agent 的任务与上下文">
    <div class="inspector-kicker"><span>AGENT INSPECTOR</span><span class="demo-chip" :class="{ real: isReal }">{{ isReal ? '真实 run' : '演示' }}</span></div>
    <div class="identity"><div v-if="showAvatar !== false" class="identity-image" :style="{ background: TEAM_COLORS[agent.team] + '14' }"><img :src="MASCOT_SRC" alt="" /></div><div><div class="identity-name">{{ agent.name }}<span :style="{ color: TEAM_COLORS[agent.team] }">{{ agent.job }}</span></div><p>{{ TEAM_LABELS[agent.team] }} / {{ agent.id }}</p><span class="identity-state"><i :class="stateDotClass" />{{ stateLine }}</span></div></div>
    <p class="role-summary">{{ agent.summary }}</p>
    <div class="inspector-tabs" role="tablist" aria-label="Agent 详情类别"><button v-for="item in tabs" :key="item.id" role="tab" :aria-selected="tab === item.id" @click="tab = item.id">{{ item.label }}</button></div>
    <div v-if="tab === 'context'" class="tab-content" role="tabpanel" aria-label="上下文">
      <template v-if="real">
        <div class="section-label">真实任务上下文 <span>只读</span></div><p class="goal">{{ realGoal }}</p>
        <div v-if="contextFields.length" class="context-meta"><template v-for="field in contextFields" :key="field.label"><span>{{ field.label }}</span><b>{{ field.value }}</b></template></div>
        <p v-else class="boundary">没有可展示的真实上下文字段。</p>
        <div class="section-label">步骤真实上下文 <span>{{ stepCtx?.schema || (real.stepId ? '只读' : '接口未提供') }}</span></div>
        <p v-if="!real.stepId" class="boundary">该角色没有对应的真实工作流步骤，服务端没有逐步骤上下文可读。</p>
        <p v-else-if="stepCtxLoading" class="boundary">正在读取 {{ real.stepId }} 的上下文…</p>
        <div v-else-if="stepCtxError" class="real-error" role="alert"><b>步骤上下文读取失败</b><p>{{ stepCtxError.code }} · {{ stepCtxError.message }}</p></div>
        <template v-else-if="stepCtx">
          <div class="context-sub">输入版本</div>
          <div class="context-meta"><template v-for="field in inputFields" :key="field.label"><span>{{ field.label }}</span><b>{{ field.value }}</b></template></div>
          <div class="context-sub">证据与版本</div>
          <div class="context-meta"><template v-for="field in evidenceFields" :key="field.label"><span>{{ field.label }}</span><b>{{ field.value }}</b></template></div>
          <p v-if="!evidenceItems.length" class="boundary small">证据条目为空（服务端未返回条目）。页面不补造来源或原文定位。</p>
          <ul v-else class="facts"><li v-for="(item, i) in evidenceItems" :key="i"><Check :size="12" /><span>{{ evidenceItemLabel(item) }}</span></li></ul>
          <div v-if="revokedRefs.length" class="missing"><span v-for="ref in revokedRefs" :key="ref">{{ ref }} · 当前授权不可见</span></div>
          <div class="context-sub">缺失项 <em>{{ stepMissing.length }}</em></div>
          <ul v-if="stepMissing.length" class="facts"><li v-for="(item, i) in stepMissing" :key="i"><CircleHelp :size="12" /><span><code>{{ item.code }}</code> · {{ item.message }}<template v-if="item.stage"> · {{ item.stage }}</template><template v-if="item.detail"> · {{ formatValue(item.detail) }}</template></span></li></ul>
          <p v-else class="boundary small">服务端未返回缺失项。</p>
          <div class="context-sub">依赖产物 <em>{{ stepDependencies.length }}</em></div>
          <ul v-if="stepDependencies.length" class="facts"><li v-for="dep in stepDependencies" :key="dep.step_id"><Check :size="12" /><span>{{ dependencyLabel(dep) }}<template v-if="dep.summary"> · {{ formatValue(dep.summary) }}</template></span></li></ul>
          <p v-else class="boundary small">该步骤没有上游依赖产物。</p>
          <div class="context-sub">预算与用量</div>
          <div class="context-meta"><span>预算上限</span><b>{{ limitText }}</b><span>步骤预扣 token</span><b>{{ stepCtx.budget?.declared_step_tokens ?? '服务端未返回' }}</b><span>实际用量</span><b>{{ usageText }}</b><span>费用</span><b>{{ costText }}</b><span>读取时间</span><b>{{ formatTimestamp(stepCtx.projected_at) }}</b></div>
        </template>
        <p v-else class="boundary">服务端未返回该步骤上下文（接口未提供）。</p>
        <div class="section-label">缺失 / 未由接口提供</div><div class="missing"><span v-for="item in missingContext" :key="item">{{ item }}</span></div>
        <div class="privacy-note"><LockKeyhole :size="13" /><p>数据来自服务端工作流的只读投影；上下文按步骤读取，服务端未返回的字段保持空白，不补造事实、推理或原始健康数据。</p></div>
        <div v-if="real.run" class="section-label">复核记录</div><p v-if="real.run" class="boundary">{{ reviewLine }}</p>
      </template>
      <template v-else>
        <div class="section-label">当前目标 <ArrowUpRight :size="12" /></div><p class="goal">{{ activeId === agent.id || agent.team === 'content' || agent.id === 'chief' ? DEMO_CONTEXT.goal : '当前没有分配给该角色的演示任务' }}</p>
        <div class="context-meta"><span>上下文来源</span><b>{{ DEMO_CONTEXT.source }}</b><span>适用范围</span><b>{{ DEMO_CONTEXT.audience }}</b></div>
        <div class="section-label">已知事实 <span>03</span></div><ul class="facts"><li v-for="fact in DEMO_CONTEXT.facts" :key="fact"><Check :size="12" /><span>{{ fact }}</span></li></ul>
        <div class="section-label">缺失 / 待确认 <CircleHelp :size="12" /></div><div class="missing"><span v-for="item in DEMO_CONTEXT.missing" :key="item">{{ item }}</span></div>
        <div class="privacy-note"><LockKeyhole :size="13" /><p>仅展示任务摘要与来源。不展示隐藏推理、密钥或无关个人信息。</p></div>
      </template>
    </div>
    <div v-else-if="tab === 'task'" class="tab-content" role="tabpanel" aria-label="任务">
      <template v-if="real">
        <div class="section-label">真实工作流 <span>{{ real.workflowId || '未返回' }}</span></div>
        <template v-if="real.run">
          <ol class="steps"><li v-for="(step, i) in realSteps" :key="step.key" :class="{ done: step.visual.tone === 'done', current: step.visual.tone === 'running', failed: step.visual.tone === 'failed' }"><span class="step-index"><Check v-if="step.visual.tone === 'done'" :size="11" /><template v-else>{{ i + 1 }}</template></span><div><strong>{{ step.title }} <em class="step-state" :class="'tone-' + step.visual.tone">{{ step.visual.short }}</em></strong><p>{{ step.visual.label }}<template v-if="step.revision"> · r{{ step.revision }}</template><template v-if="step.taskId"> · {{ step.taskId }}</template><template v-if="step.errorCode"> · {{ step.errorCode }}</template></p></div><Clock3 v-if="step.visual.tone === 'running'" :size="12" /></li></ol>
          <div class="budget"><span>run_id</span><b>{{ real.run.run_id }}</b><span>display_state</span><b>{{ real.run.display_state }}</b><span>真实调用次数</span><b>服务端未返回</b><span>预算上限</span><b>{{ real.limits }}</b><span>本次费用</span><b>unknown</b><span>更新时间</span><b>{{ formatTimestamp(real.run.updated_at) }}</b></div>
        </template>
        <div v-else class="empty-evidence"><FileText :size="27" /><b>没有可展示的真实 run</b><p>工作流未启用、未提供 run_id 或读取失败。页面保持空白，不用演示任务填充。</p></div>
        <div class="privacy-note"><LockKeyhole :size="13" /><p>只读投影：不提交、不确认、不恢复。刷新后按 run_id 重新读取服务端状态。</p></div>
      </template>
      <template v-else>
        <div class="section-label">文章候选演示 <span>DEMO-001</span></div>
        <ol class="steps"><li v-for="(step, i) in DEMO_STAGES" :key="step.title" :class="{ done: i < stage, current: i === stage }"><span class="step-index"><Check v-if="i < stage" :size="11" /><template v-else>{{ i + 1 }}</template></span><div><strong>{{ step.title }}</strong><p>{{ step.note }}</p></div><Clock3 v-if="i === stage" :size="12" /></li></ol>
        <div class="budget"><span>真实调用</span><b>0 次</b><span>本次演示费用</span><b>未发起模型请求</b><span>真实任务预算</span><b>未连接</b></div>
        <div class="privacy-note"><LockKeyhole :size="13" /><p>播放与下一步仅改变本地演示状态，不提交任务、批准或发布。</p></div>
      </template>
    </div>
    <div v-else class="tab-content" role="tabpanel" aria-label="证据">
      <template v-if="real">
        <div class="section-label">证据引用 <span>{{ evidenceRefs.length }}</span></div>
        <div v-if="evidenceRefs.length" class="tool-tags"><span v-for="(ref, i) in evidenceRefs" :key="i">{{ formatEvidenceRef(ref) }}</span></div>
        <p v-else class="boundary">服务端此 run 未返回 evidence_refs。页面不补造页码、来源或原文定位。</p>
        <div class="section-label">核查阻断 <span>{{ blockers.length }}</span></div>
        <ul v-if="blockers.length" class="facts"><li v-for="(item, i) in blockers" :key="i"><CircleHelp :size="12" /><span>{{ item.code }} · {{ item.message }}</span></li></ul>
        <p v-else class="boundary">服务端未返回阻断项。</p>
        <div class="section-label">核查摘要</div><p class="boundary">{{ verificationSummary }}</p>
        <div class="section-label">复核记录</div><p class="boundary">{{ reviewLine }}</p>
        <div class="section-label">角色允许的能力</div><div class="tool-tags"><span v-for="tool in agent.tools" :key="tool">{{ tool }}</span></div>
        <div class="section-label">职责边界</div><p class="boundary">{{ agent.boundary }}</p>
      </template>
      <template v-else>
        <div class="section-label">证据接力</div><div class="evidence-flow"><span>研究</span><ChevronRight :size="12" /><span>固定证据包</span><ChevronRight :size="12" /><span>写作 / 核查</span></div>
        <div class="empty-evidence"><FileText :size="27" /><b>还没有连接真实证据包</b><p>接入后显示来源、页码、版本、用途与未核项。这里不填充看似真实的引用。</p></div>
        <div class="section-label">角色允许的能力</div><div class="tool-tags"><span v-for="tool in agent.tools" :key="tool">{{ tool }}</span></div>
        <div class="section-label">职责边界</div><p class="boundary">{{ agent.boundary }}</p>
      </template>
    </div>
    <footer class="inspector-footer"><i /> {{ isReal ? '只读投影 · 不提交、不确认、不恢复' : '生产启用状态未连接 · 演示不代表已启用' }}</footer>
  </aside>
</template>

<style scoped>
.inspector{border:1px solid #e3e8e1;border-radius:18px;background:#fffefa;overflow:hidden;align-self:start;box-shadow:0 8px 28px #203e3505;min-width:0}.inspector-kicker{padding:19px 20px 14px;display:flex;align-items:center;justify-content:space-between;font-size:8px;letter-spacing:1.8px;color:#99a59c}.demo-chip{letter-spacing:0;color:#a18145;border:1px solid #eee1bb;background:#fbf5e3;padding:3px 7px;border-radius:5px}.identity{padding:0 20px;display:flex;gap:12px;align-items:center}.identity-image{width:65px;height:69px;border-radius:14px;overflow:hidden;flex-shrink:0}.identity-image img{width:100%;height:100%;object-fit:contain}.identity-name{font-size:20px;font-weight:700;letter-spacing:1px;display:flex;align-items:center;gap:10px}.identity-name>span{font-size:10px;font-weight:500;letter-spacing:0}.identity p{font-size:9px;margin:6px 0 7px;color:#9ba69c;overflow-wrap:anywhere}.identity-state{display:flex;align-items:center;gap:5px;color:#809183;font-size:9px}.identity-state i{height:5px;width:5px;border-radius:50%;background:#b2bbae}.identity-state i.busy{background:#78a58b}.role-summary{padding:0 20px;margin:16px 0 20px;font-size:11px;color:#819084;line-height:1.8}.inspector-tabs{display:flex;border-bottom:1px solid #e9ece5;padding:0 20px;gap:23px}.inspector-tabs button{padding:0 0 12px;color:#98a193;border:0;border-bottom:2px solid transparent;background:none;font-size:11px;cursor:pointer}.inspector-tabs button[aria-selected=true]{color:#3e7d76;border-bottom-color:#719c90;font-weight:700}.tab-content{padding:20px;min-height:480px}.section-label{display:flex;justify-content:space-between;align-items:center;color:#718577;font-size:10px;font-weight:600;letter-spacing:.6px;margin:0 0 12px}.section-label:not(:first-child){margin-top:24px}.section-label>span{font-size:8px;color:#a7b2a8;letter-spacing:1px}.goal{font-size:13px;line-height:1.9;margin:0 0 18px;font-weight:600;color:#44584c}.context-meta{background:#f5f7f1;padding:13px;border:1px solid #eaf0e5;border-radius:9px;display:grid;gap:7px;font-size:9px}.context-meta>span{color:#9da89c;font-size:8px}.context-meta>b{font-weight:400;color:#708172;line-height:1.7}.facts{padding:0;list-style:none;margin:0}.facts li{display:flex;align-items:start;gap:8px;margin:10px 0;font-size:10px;line-height:1.8;color:#829082}.facts svg{flex-shrink:0;color:#7b9d81;margin-top:4px}.missing{display:flex;gap:6px;flex-wrap:wrap}.missing span{font-size:9px;background:#faf5e9;color:#a18b60;padding:5px 7px;border-radius:5px}.privacy-note{display:flex;align-items:start;gap:8px;color:#a3ad9f;border-top:1px solid #edf0e8;margin-top:24px;padding-top:15px}.privacy-note svg{flex-shrink:0;margin-top:2px}.privacy-note p{font-size:9px;margin:0;line-height:1.8}.inspector-footer{padding:13px 20px;border-top:1px solid #e8ece4;color:#9ba698;font-size:8px;background:#fafbf6;display:flex;align-items:center;gap:6px}.inspector-footer i{width:4px;height:4px;border-radius:50%;background:#c0c8b8}.steps{list-style:none;padding:0;margin:0}.steps li{display:flex;gap:10px;padding:0 0 23px;position:relative;color:#b0baab}.steps li:not(:last-child):before{content:'';position:absolute;left:10px;top:22px;bottom:2px;border-left:1px dashed #d9e3d5}.step-index{width:21px;height:21px;border:1px solid #e1e7db;background:#f8faf4;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:9px;flex-shrink:0;z-index:1}.steps strong{font-size:10px;font-weight:500}.steps p{font-size:9px;line-height:1.8;margin:5px 0 0;color:#9aa794}.steps .done .step-index{background:#e8f0e5;color:#7e9c7b}.steps .current{color:#3d8479}.steps .current .step-index{background:#659b8e;color:white;border-color:#659b8e;box-shadow:0 0 0 4px #eaf2e7}.steps li>svg{margin-left:auto;flex-shrink:0}.budget{display:grid;grid-template-columns:1fr 1fr;gap:11px;padding:15px;background:#f6f8f2;border-radius:9px;font-size:9px;color:#94a08d}.budget b{text-align:right;font-weight:500;color:#677c68}.evidence-flow{display:flex;align-items:center;gap:5px;font-size:9px;color:#71988a;flex-wrap:wrap}.evidence-flow span{padding:6px;background:#edf4ec;border-radius:5px}.empty-evidence{display:flex;align-items:center;flex-direction:column;padding:28px 10px;border:1px dashed #dce5d5;border-radius:10px;margin-top:15px;text-align:center;color:#a0af98}.empty-evidence b{font-size:11px;font-weight:500;margin-top:12px}.empty-evidence p{font-size:10px;line-height:1.9;margin:8px 0 0}.tool-tags{display:flex;flex-wrap:wrap;gap:7px}.tool-tags span{font-size:10px;background:#eef4ec;color:#789176;padding:6px 8px;border-radius:5px}.boundary{font-size:11px;color:#8c9b85;line-height:1.9}.demo-chip.real{color:#3f7a70;border-color:#cfe2d8;background:#edf6f0}.identity-state i.waiting{background:#d2a967}.identity-state i.failed{background:#b06b63}.step-state{font-style:normal;font-size:8px;padding:2px 5px;border-radius:4px;margin-left:4px;background:#f0f3ed;color:#7f8f80;vertical-align:1px}.step-state.tone-running{background:#e6f2e9;color:#4c8a72}.step-state.tone-done{background:#e7f1e4;color:#6b9068}.step-state.tone-pending{background:#f8efdc;color:#9a7734}.step-state.tone-partial{background:#e7eef3;color:#5d7c95}.step-state.tone-failed{background:#f8e8e6;color:#a15b56}.step-state.tone-interrupted{background:#efeaf4;color:#7b6b8d}.steps li.failed .step-index{border-color:#e4c7c2;background:#fbefed;color:#a15b56}
.context-sub{display:flex;align-items:center;gap:6px;margin:16px 0 8px;font-size:9px;font-weight:600;color:#7d907f;letter-spacing:.4px}.context-sub em{font-style:normal;font-size:8px;color:#a7b2a8;font-weight:400}.context-sub:before{content:'';width:2px;height:9px;background:#c3d4c3;border-radius:1px}.facts code{font-family:inherit;background:#eef3e7;color:#6f8860;padding:1px 4px;border-radius:3px}.boundary.small{font-size:10px;color:#a0ad99;margin:6px 0 0}.real-error{display:flex;flex-direction:column;gap:5px;padding:11px 12px;border:1px solid #ecd2cd;background:#fcf4f2;border-radius:8px;font-size:10px;color:#8c6a66}.real-error b{font-size:10px;color:#a2635c}.real-error p{margin:0;overflow-wrap:anywhere;line-height:1.7}
</style>
