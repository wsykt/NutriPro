import { instance } from './index'

/** 只读工作流接口（Java 代理 → ai_service 内部接口）。 */

export interface WorkflowStepDefinition {
  step_id: string
  role_id: string
  depends_on?: string[]
}

export interface WorkflowCatalogEntry {
  workflow_id: string
  group?: string
  steps: WorkflowStepDefinition[]
  entry_scopes?: string[]
  limits?: Record<string, unknown>
  max_revision?: number
  gate_steps?: string[]
  revision_steps?: string[]
  enabled: boolean
}

export interface WorkflowCatalogView {
  workflows: WorkflowCatalogEntry[]
  enabled: string[]
  source?: string
}

export interface WorkflowRunStepView {
  step_id: string
  role_id: string
  revision: number
  status: string
  state: string | null
  task_id?: string | null
  error_code?: string | null
}

export interface WorkflowCandidateVerification {
  state?: string | null
  artifact_valid?: boolean
  summary?: unknown
}

export interface WorkflowCandidateView {
  chars?: number
  writing_task_id?: string | null
  verification_task_id?: string | null
  verification?: WorkflowCandidateVerification
}

export interface WorkflowReviewView {
  review_id?: string | null
  decision?: string | null
  note?: string | null
  created_at?: string | null
}

export interface WorkflowRunView {
  run_id: string
  workflow_id: string
  status: string
  display_state: string
  stage?: string
  revision_count?: number
  revision_exhausted?: boolean
  publication_allowed?: boolean
  ready_for_publish?: boolean
  published?: boolean
  evidence_refs?: unknown[]
  blockers?: unknown[]
  steps?: WorkflowRunStepView[]
  candidate?: WorkflowCandidateView | null
  review?: WorkflowReviewView | null
  replayed?: boolean
  stale?: boolean
  recovered?: boolean
  created_at?: string | null
  updated_at?: string | null
  finished_at?: string | null
}

export interface WorkflowRequestError {
  code: string
  message: string
  status?: number
}

/** 证据包条目：只暴露版本/定位符等可核对字段，不含原始记录正文。 */
export interface StepContextEvidenceItem {
  evidence_id?: string | null
  ref_id?: string | null
  kind?: string | null
  source?: string | null
  version?: string | null
  locator?: string | null
  record_digest?: string | null
  citation_slot?: unknown
}

export interface StepContextMissing {
  code: string
  message: string
  stage?: string | null
  detail?: unknown
}

export interface StepContextDependency {
  step_id: string
  status?: string | null
  state?: string | null
  revision?: number | null
  task_id?: string | null
  summary?: Record<string, unknown> | null
}

/** 用量拿不到时 status=unavailable 且 tokens 为空，页面不能当成 0。 */
export interface StepContextUsage {
  status?: 'known' | 'partial' | 'unavailable'
  task_id?: string | null
  tokens?: number | null
  calls?: number | null
  cost_cents?: number | null
  cost_known?: boolean
  unknown_cost?: boolean
  overrun_calls?: number | null
  reason?: string | null
}

export interface WorkflowStepContextView {
  schema?: string
  run_id: string
  workflow_id?: string
  step_id: string
  role_id?: string
  revision?: number
  revision_count?: number
  status?: string
  state?: string | null
  error_code?: string | null
  projected_at?: string | null
  input?: {
    fingerprint?: string | null
    goal?: { topic?: string | null; group?: string | null; persona?: string | null }
    subject?: { subject_id?: number | null; profile_version?: string | null; access?: string }
    versions?: {
      workflow_version?: string | null
      profile_version?: string | null
      rule_version?: string | null
      plan_digest?: string | null
    }
  }
  evidence?: {
    pack_id?: string | null
    evidence_version?: string | null
    chart_digest?: string | null
    status?: string | null
    expected_version?: string | null
    version_mismatch?: boolean
    counts?: Record<string, unknown>
    citation_slots?: Array<{ n?: unknown; kind?: unknown; ref_id?: unknown }>
    items?: StepContextEvidenceItem[]
    items_available?: boolean
    plan_refs?: string[]
    revoked_refs?: string[]
    visibility?: 'resolved' | 'unavailable'
    source?: string
  }
  missing?: StepContextMissing[]
  dependencies?: StepContextDependency[]
  budget?: {
    limits?: { max_tokens?: number | null; max_calls?: number | null }
    declared_step_tokens?: number | null
    chain?: Record<string, unknown>
    usage?: StepContextUsage
  }
}

/** 逐论断审核（P07）：只读视图 + 管理端采用/驳回。 */
export interface ClaimLocatorView {
  available: boolean
  source_file?: string
  locator?: string
  page?: string
  reference?: unknown
  tier?: string | null
  tier_label?: string | null
  note?: string
}

export interface ClaimBindingView {
  reference?: unknown
  status?: string | null
  pmid?: string | null
  doi?: string | null
  tier?: string | null
  tier_label?: string | null
  public_citation_allowed?: boolean | null
  numeric_basis_allowed?: boolean | null
  source_file?: string
  locator?: string
  page?: string
  matched_values?: unknown[]
}

export interface ClaimFindingView {
  code?: string | null
  severity?: string | null
  reference?: unknown
  reason?: string | null
  paragraph_id?: string | null
}

export interface ClaimDecisionView {
  status: 'pending' | 'active' | 'stale'
  decision?: 'adopt' | 'reject' | null
  valid?: boolean
  reasons?: string[]
  review_id?: string | null
  actor_id?: number | null
  reason?: string | null
  created_at?: number | null
  content_sha256?: string | null
  content_version?: string | null
  evidence_version?: string | null
}

export interface ClaimReviewItemView {
  claim_id: string
  text?: string
  section?: string | null
  paragraph_id?: string | null
  article_start?: number
  article_end?: number
  status?: string | null
  sentence_support?: {
    status?: string | null
    alignment?: unknown
    issues?: string[]
    is_semantic_review?: boolean
    model_calls?: number
  }
  locator?: ClaimLocatorView
  bindings?: ClaimBindingView[]
  finding_codes?: string[]
  hard_finding_codes?: string[]
  findings?: ClaimFindingView[]
  decision?: ClaimDecisionView
  claim_fingerprint?: string
}

export interface PublicationGateView {
  program_allowed?: boolean
  artifact_valid?: boolean
  hard_blockers?: number
  program_gate?: boolean
  human_adoption_valid?: boolean
  all_claims_adopted?: boolean
  claim_counts?: Record<string, number>
  professional_review_complete?: boolean
  professional_reviewer?: string | null
  professional_review_status?: string
  ready_for_publish?: boolean
  published?: boolean
  publication_status?: string
  reasons?: string[]
}

export interface ReviewPacketView {
  run_id: string
  workflow_id?: string
  status?: string
  display_state?: string
  schema?: string
  identity?: {
    available?: boolean
    article_sha256?: string
    article_chars?: number
    content_version?: string
    evidence_version?: string
    evidence_pack_id?: string
    records_sha256?: string
    chart_digest?: string
    evidence_digest?: string
    source_refs?: string[]
    source_status_digest?: string
    pack?: Record<string, unknown>
    error_code?: string | null
    binding_error?: string
  }
  claims?: ClaimReviewItemView[]
  counts?: { total?: number; adopted?: number; rejected?: number; pending?: number; stale?: number }
  all_claims_adopted?: boolean
  approval?: {
    status?: 'none' | 'active' | 'invalidated' | 'superseded'
    reasons?: string[]
    review?: {
      review_id?: string
      decision?: string
      note?: string
      actor_id?: number
      created_at?: number
      status?: string
      review_scope?: string
      content_sha256?: string
      content_version?: string
      evidence_version?: string
      evidence_pack_id?: string
      evidence_digest?: string
      source_status_digest?: string
      professional_reviewer?: string | null
      invalidated_reason?: string | null
      invalidated_at?: number | null
    } | null
  }
  review_status?: string
  publication_gate?: PublicationGateView
  publication_status?: string
  ready_for_publish?: boolean
  published?: boolean
  capability_boundary?: string
  claim_review_written?: Record<string, unknown>
}

// 工作流/团队接口的 actor 只由登录态决定，不接受 targetUserId；
// 显式 skipActAs，避免代管态被拦截器补上已收口的旧参数。
const IDENTITY_SCOPED = { skipActAs: true } as any

/** 工作流目录：关闭的工作流也会返回，enabled=false 由页面如实展示。 */
export function fetchWorkflowCatalog(): Promise<WorkflowCatalogView> {
  return instance.get<WorkflowCatalogView, WorkflowCatalogView>(
    '/ai/team/workflows/catalog', IDENTITY_SCOPED)
}

/** 按 run_id 读取只读状态。 */
export function fetchWorkflowRun(runId: string): Promise<WorkflowRunView> {
  return instance.get<WorkflowRunView, WorkflowRunView>(
    `/ai/team/workflows/runs/${encodeURIComponent(runId)}`,
    IDENTITY_SCOPED,
  )
}

/** 读取单个步骤的真实上下文（只读投影）。 */
export function fetchStepContext(
  runId: string,
  stepId: string,
): Promise<WorkflowStepContextView> {
  return instance.get<WorkflowStepContextView, WorkflowStepContextView>(
    `/ai/team/workflows/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(stepId)}/context`,
    IDENTITY_SCOPED,
  )
}

/** 管理端逐论断审核视图（只读）。 */
export function fetchReviewPacket(runId: string): Promise<ReviewPacketView> {
  return instance.get<ReviewPacketView, ReviewPacketView>(
    `/ai/team/workflows/runs/${encodeURIComponent(runId)}/review-packet`,
    IDENTITY_SCOPED,
  )
}

/** 记录单个论断的采用/驳回；actor 由登录态决定，请求体不携带。 */
export function reviewClaim(
  runId: string,
  claimId: string,
  decision: 'adopt' | 'reject',
  reason: string,
): Promise<ReviewPacketView> {
  return instance.post<ReviewPacketView, ReviewPacketView>(
    `/ai/team/workflows/runs/${encodeURIComponent(runId)}/claims/${encodeURIComponent(claimId)}/review`,
    { decision, reason },
    IDENTITY_SCOPED,
  )
}

/** 统一提取后端错误码，供页面显示稳定原因而不是猜文案。 */
export function toWorkflowError(error: unknown): WorkflowRequestError {
  const value = error as {
    code?: unknown
    message?: unknown
    errorCode?: unknown
    biz?: { code?: unknown; errorCode?: unknown; detail?: unknown; message?: unknown }
    response?: { status?: unknown; data?: { code?: unknown; errorCode?: unknown; detail?: unknown; message?: unknown } }
  } | null
  const responseData = value?.response?.data
  const rawCode = value?.errorCode
    ?? value?.biz?.errorCode
    ?? value?.biz?.detail
    ?? responseData?.errorCode
    ?? responseData?.detail
    ?? (typeof value?.code === 'string' && !value.code.startsWith('ERR_') ? value.code : '')
  const status = typeof value?.response?.status === 'number' ? value.response.status : undefined
  const message = value?.biz?.message
    ?? responseData?.message
    ?? (typeof value?.message === 'string' ? value.message : '')
  const messageText = message == null ? '' : String(message)
  return {
    code: rawCode ? String(rawCode) : 'WORKFLOW_REQUEST_FAILED',
    message: messageText || '工作流状态读取失败',
    status,
  }
}
