import axios from 'axios'
import { conversationIdOf, getAnonToken, rememberAnonToken, clearAnonTokens } from '@/utils/anonToken'
import type { ExecutionState } from '@/types/execution'
import { useExecutionStates } from '@/composables/useExecutionState'
import { getToken, clearSession, resolveActAsUserId, isSameGeneration, onIdentityChange } from '@/utils/storage'
import { isWriteMethod, createOperation, markSent, markUnknown, track } from '@/utils/identityGuard'
import { isSessionInvalid } from '@/utils/apiError'

/** 与服务端 OperationLogInterceptor.HEADER 保持一致 */
export const OPERATION_ID_HEADER = 'X-Operation-Id'
import { dispatchSSEEvent, extractSSEEvents } from '@/utils/sse'
import { TRACE_ID_HEADER, createTraceId, readTraceId } from '@/utils/trace'
import type {
  LoginResult, UserInfo, FoodItem, DietAnalysis, MealNutritionSnapshot, SavedRecipeItem,
  RecipeItem, ArticleItem, WardRelation, MetricsRecord, AiResult
} from './types'

export const instance = axios.create({
  baseURL: '/api',
  timeout: 30000
})

// 公共端点专用实例（G-4 分享查看）：**不挂任何拦截器** ——
// 分享页面向未注册用户，不能注入 JWT、不能因 401 跳登录、不能带"替亲属操作"标记。
export const publicInstance = axios.create({
  baseURL: '/api',
  timeout: 15000
})

/**
 * 在途请求（T2 / C03）。
 *
 * 切换账号或代管对象时，这些请求会被 abort —— 但 **abort 只中止客户端等待，
 * 不等于服务端回滚**。写请求即使被 abort，服务端也可能已经提交，
 * 所以响应拦截器里还要做代次校验，把写请求标成"结果待确认"。
 */
const inFlight = new Set<AbortController>()

/** 身份变化时取消所有在途请求（尽力而为，不保证赶上） */
export function abortInFlightRequests(): void {
  inFlight.forEach(c => {
    try { c.abort() } catch { /* 已结束的 controller 再 abort 无害 */ }
  })
  inFlight.clear()
}

// 身份一变就取消在途请求：否则旧身份的响应回来会写进新身份的界面
onIdentityChange(() => {
  abortInFlightRequests()
  // 身份变了，旧匿名会话的凭证不该继续用：否则新身份会用上一个身份的会话
  clearAnonTokens()
})

// 1) 请求拦截：把 token 放进 header；
//    如果当前用户处于"替亲属操作"状态，自动把 targetUserId 附加到请求参数；
//    并注入 traceId，使「浏览器 → 后端 → AI 服务」三段日志可用同一 ID 串联。
instance.interceptors.request.use(
  (config) => {
    const token = getToken()
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    // 匿名会话凭证：按 conversation_id 挑，**不能串用**（A 的 token 发给 B 会 403）
    {
      const cid = conversationIdOf(config.url, config.data)
      const anon = cid ? getAnonToken(cid) : null
      if (anon) config.headers['X-Anon-Token'] = anon
    }
    // T2：记下发起时的身份代次与操作标识，响应回来时据此判断"还是不是同一个人"
    const op = createOperation(config.method, config.url)
    ;(config as any).__epoch = op.epoch
    ;(config as any).__operationId = op.operationId
    ;(config as any).__op = op
    // 让服务端也记一份：切账号后前端只能提示"结果待确认"，
    // 真正能不能确认取决于服务端有没有按 operationId 落库。
    if (isWriteMethod(config.method)) {
      config.headers[OPERATION_ID_HEADER] = op.operationId
    }
    // 调用方自带 signal（如 SSE 流）时不覆盖
    if (!config.signal) {
      const controller = new AbortController()
      ;(config as any).__controller = controller
      config.signal = controller.signal
      inFlight.add(controller)
    }
    // 显式传入优先（便于把一次用户操作的多个请求归到同一条链路）
    if (!config.headers[TRACE_ID_HEADER]) {
      config.headers[TRACE_ID_HEADER] = createTraceId()
    }
    // 代管调用必须显式声明（例：饮食改走 /delegation/{relationId}/diet/*），
    // 不能让拦截器把 targetUserId 悄悄补到请求上 —— 旧饮食入口收到他人的
    // targetUserId 会直接 403 DELEGATION_REQUIRED，看着像"授权没生效"。
    const skipActAs = (config as any).skipActAs === true
    const actAs = skipActAs ? null : resolveActAsUserId()
    if (actAs != null) {
      // GET 请求用 params；其他请求把 targetUserId 加到 URL 查询串
      const method = (config.method || 'get').toLowerCase()
      if (method === 'get') {
        config.params = { ...(config.params || {}), targetUserId: actAs }
      } else {
        const sep = config.url && config.url.indexOf('?') >= 0 ? '&' : '?'
        config.url = `${config.url || ''}${sep}targetUserId=${actAs}`
      }
    }
    return config
  },
  (error) => Promise.reject(error)
)

/**
 * 身份在请求期间变了 → 按 C03 分类处理。
 *
 * - **读**：静默丢弃（用户不该看到上一个身份的私人数据，也不该为此弹提示）
 * - **写**：不能当撤销。服务端可能已经提交，标成 unknown 并留住 operationId，
 *   等用户回到原身份时按它查证。
 */
function rejectIfStale(config: any): null {
  const epoch = config?.__epoch
  if (typeof epoch !== 'number' || isSameGeneration(epoch)) return null

  const op = config.__op
  if (op) markSent(op)

  if (isWriteMethod(config.method)) {
    if (op) {
      markUnknown(op)
      track(op)
    }
    const err: any = new Error('操作结果待确认：提交时账号已切换，请回到原账号查看是否生效')
    err.__unknownResult = true
    err.operationId = config.__operationId
    err.silent = true
    throw err
  }

  const err: any = new Error('身份已切换，已丢弃上一个账号的数据')
  err.__stale = true
  err.silent = true
  throw err
}

const { record: recordExecution, forConversation: executionOf } = useExecutionStates()

/**
 * @deprecated 全局单例取不到"哪一条回答"的状态（并发会串、切会话会串）。
 * 改用 `useExecutionStates().forConversation(conversationId)`。
 * 这里保留只为不打断已有调用方，返回 null 表示"请改用新接口"。
 */
export function getLastExecution(): ExecutionState | null {
  return null
}

/** 取某会话最近一次回答的执行状态（推荐用法）。 */
export function getExecutionOf(conversationId: string): ExecutionState {
  return executionOf(conversationId)
}

// 2) 响应拦截：
//    - 统一响应 {code,message,data}：仅当业务成功(code==200 或无 code 字段)时才剥离 data 让前端直接访问；
//      后端存在"HTTP 200 + code 500/400"的错误路径，若不检查 code 会把错误静默吞成 null/错误形状，
//      导致登录失败只显示"登录失败，请稍后重试"、头像上传收不到真实 message。此处显式把业务错误抛出。
//    - 登录态失效时清除登录态与"替谁操作"标记，跳转到登录页（判据见 isSessionInvalid，docs/352）。
instance.interceptors.response.use(
  (response) => {
    const cfg = response.config as any
    if (cfg?.__controller) inFlight.delete(cfg.__controller)
    rejectIfStale(cfg)

    const body = response.data
    if (body && typeof body === 'object') {
      // 匿名会话创建时服务端**只下发一次** anon_token，收到就按会话存下来
      const _d = (body as any).data
      if (_d && typeof _d === 'object'
          && typeof _d.anon_token === 'string'
          && typeof _d.conversation_id === 'string') {
        rememberAnonToken(_d.conversation_id, _d.anon_token)
      }
      // 执行状态：**按会话记录**，不是一个全局值。
      // 全局值会被后一个请求覆盖，切会话也会串（skill 点名的 mutable module state 反模式）。
      const _ex = (_d as any)?.execution
      const _cid = (_d as any)?.conversation_id
      if (_ex && typeof _ex === 'object' && typeof _cid === 'string' && _cid) {
        recordExecution(_cid, _ex as ExecutionState)
      }
      if (typeof body.code === 'number' && body.code !== 200) {
        const err: any = new Error(body.message || `请求失败(${body.code})`)
        err.code = body.code
        err.biz = body
        // 业务错误码提到顶层：调用方按码分支，不用去翻 biz
        if (body.errorCode) err.errorCode = body.errorCode
        // 业务错误也带上 traceId：用户报错时可直接报编号，无需对时间戳猜
        err.traceId = readTraceId(response) || body.trace_id || null
        return Promise.reject(err)
      }
      if ('data' in body) {
        return body.data
      }
    }
    return body
  },
  (error) => {
    const cfg = error?.config
    if (cfg?.__controller) inFlight.delete(cfg.__controller)

    // 取消（abort/超时）：如果是身份切换导致的，按 C03 处理；其他保持原样
    if (error?.code === 'ERR_CANCELED' || axios.isCancel?.(error)) {
      try {
        rejectIfStale(cfg)
      } catch (mapped) {
        return Promise.reject(mapped)
      }
      // 非身份原因（超时、调用方主动取消）→ 原样抛出
      error.traceId = cfg?.headers?.[TRACE_ID_HEADER] || null
      return Promise.reject(error)
    }

    const url = error?.config?.url || ''
    // 网络/HTTP 错误也带上 traceId，便于把前端异常与后端日志对上
    error.traceId = readTraceId(error?.response) || error?.config?.headers?.[TRACE_ID_HEADER] || null
    // 后端在错误响应体里带了 errorCode（T4 错误码体系），提到顶层供调用方分支
    const bodyCode = error?.response?.data?.errorCode
    if (bodyCode) error.errorCode = bodyCode
    // 开发模式：profile/info 用 mock token 会返回 403，不跳登录页，避免无法预览页面
    const isDevProfileProbe = url.includes('/profile/info')
    // docs/352：只有"登录态已不可用"才清会话（判据集中在 isSessionInvalid）。
    // 403 是"已登录但没有权限 / 功能未开启"（FEATURE_DISABLED、代管撤权、权限不足…），
    // 此前除 6 个代管码外一律清登录态属于误判 —— 用户点一次被拒的功能就被踢到登录页，
    // 看不到真实原因。现在 403 留在页面就地提示，401 与"403 空 body（未认证）"仍然踢。
    if (isSessionInvalid(error) && !isDevProfileProbe) {
      clearSession()
      // 应用使用 createWebHashHistory，登录路由实际是 /#/login；
      // window.location.pathname 在 hash 模式下始终是 '/'，无法用来判断当前页。
      if (window.location.hash !== '#/login' && window.location.hash !== '#/register') {
        window.location.hash = '#/login'
      }
    }
    return Promise.reject(error)
  }
)

export const api = {
  // 操作结果查证（T2 / C03）：切账号时被中断的写操作，回到原身份后按 operationId 查
  operation: {
    get: (operationId: string) => instance.get<any, any>(`/operations/${operationId}`),
  },
  auth: {
    login: (data: { username: string; password: string }) => instance.post<LoginResult, LoginResult>('/auth/login', data),
    register: (data: { username: string; password: string; gender?: string; height?: number; weight?: number; age?: number; crowdType?: string }) =>
      instance.post<LoginResult, LoginResult>('/auth/register', data),
    resetPassword: (data: { username: string; oldPassword?: string; newPassword: string }) =>
      instance.post<null, null>('/auth/reset-password', data)
  },
  food: {
    /**
     * AI 推荐「每100克食物对比图」的候选食物（docs/143）。
     *
     * 返回的 nutrients 全部来自食物库，模型只给"挑哪些 + 为什么"。
     * 结果**不会自动进图表** —— 要人点选，这是刻意的。
     */
    chartSuggest: (topic: string, persona?: string, limit = 8) =>
      instance.post<any, any>('/food/chart-suggest', { topic, persona, limit }),
    list: () => instance.get<FoodItem[], FoodItem[]>('/food/list'),
    search: (keyword: string) => instance.get<FoodItem[], FoodItem[]>('/food/search', { params: { keyword } }),
    getByCategory: (category: string) => instance.get<FoodItem[], FoodItem[]>(`/food/category/${category}`),
    add: (data: any) => instance.post('/food/add', data),
    getPending: () => instance.get<any[], any[]>('/food/pending'),
    approve: (id: number) => instance.post(`/food/approve/${id}`),
    reject: (id: number) => instance.post(`/food/reject/${id}`),
    batchLookup: (names: string[]) => instance.post('/food/batch-lookup', { names })
  },
  diet: {
    add: (data: any) => instance.post('/diet/add', data, { skipActAs: true } as any),
    getByDate: (date: string) => instance.get<any, any>(`/diet/date/${date}`, { skipActAs: true } as any),
    analyze: (date: string) => instance.get<DietAnalysis, DietAnalysis>(`/diet/analyze/${date}`, { skipActAs: true } as any),
    deleteMeal: (mealId: number, opts?: { expectedRevision?: number; clientToken?: string }) =>
      instance.delete(`/diet/meal/${mealId}`, {
        params: {
          expectedRevision: opts?.expectedRevision,
          clientToken: opts?.clientToken
        },
        skipActAs: true
      } as any),
    /** 修改一餐（换食物/改份量/改餐次），返回这次实算的单餐营养快照 */
    updateMeal: (mealId: number, data: any) =>
      instance.put<MealNutritionSnapshot, MealNutritionSnapshot>(`/diet/meal/${mealId}`, data, { skipActAs: true } as any),
    /** 单餐营养快照：改/删之后解释与展示都以它为准 */
    analyzeMeal: (mealId: number) =>
      instance.get<MealNutritionSnapshot, MealNutritionSnapshot>(`/diet/meal/${mealId}/analysis`, { skipActAs: true } as any)
  },
  // 家属代管：URL 只认 relationId，subject 由服务端从关系行推导。
  // 这里不附 targetUserId —— 请求体/查询参数里的 subject 不会被采信。
  delegation: {
    context: (relationId: number) =>
      instance.get<any, any>(`/delegation/${relationId}/context`, { skipActAs: true } as any),
    readDiet: (relationId: number, date: string) =>
      instance.get<any[], any[]>(
        `/delegation/${relationId}/diet/${encodeURIComponent(date)}`,
        { skipActAs: true } as any
      ),
    addMeal: (relationId: number, data: any) =>
      instance.post<any, any>(`/delegation/${relationId}/diet/meals`, data, { skipActAs: true } as any),
    audit: (relationId: number) =>
      instance.get<any[], any[]>(`/delegation/${relationId}/audit`, { skipActAs: true } as any)
  },
  profile: {
    getInfo: () => instance.get<UserInfo, UserInfo>('/profile/info'),
    update: (data: any) => instance.put('/profile/update', data),
    // 饮食档案（过敏/忌口/口味偏好）
    updateDietary: (data: { allergicFoods?: string; dietaryRestrictions?: string; tastePreference?: string }) =>
      instance.put<any, any>('/profile/dietary', data),
    snapshot: (date?: string) => instance.post<any, any>('/profile/snapshot', null, { params: { date } })
  },
  file: {
    // 上传头像：FormData（avatar blob + userId）
    uploadAvatar: (formData: FormData) =>
      instance.post<any, any>('/file/uploadAvatar', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 60000
      }).then((res: any) => {
        // 响应拦截器可能已剥离 data，也可能返回完整响应
        const d = res?.data ?? res
        if (d && typeof d === 'string') return d
        if (d && d.url) return d.url
        if (d && d.avatar) return d.avatar
        return d
      })
  },
  admin: {
    listUsers: () => instance.get<any[], any[]>('/admin/users'),
    listUsersWithRelations: () => instance.get<any[], any[]>('/admin/users-with-relations'),
    getUserDetail: (userId: number) => instance.get<any, any>(`/admin/users/${userId}`),
    // AI 流程展示：取目标用户的实时健康上下文（体征/饮食/运动），供流水线作为目标人群注入
    getFlowUserDetail: (userId: number) => instance.get<any, any>(`/admin/flow/user-detail/${userId}`),
    deleteUser: (userId: number) => instance.delete(`/admin/users/${userId}`),
    listFoods: () => instance.get<FoodItem[], FoodItem[]>('/admin/food/list'),
    updateFood: (id: number, data: any) => instance.put(`/admin/food/update/${id}`, data),
    deleteFood: (id: number) => instance.delete(`/admin/food/${id}`),
    approveFood: (id: number) => instance.post(`/admin/food/approve/${id}`),
    rejectFood: (id: number) => instance.post(`/admin/food/reject/${id}`),
    getCrowdTypeStats: () => instance.get<any, any>('/admin/stats/crowd-type')
  },
  report: {
    save: (data: any) => instance.post('/report/save', data),
    getByDate: (date: string) => instance.get<any, any>(`/report/date/${date}`),
    list: () => instance.get<any[], any[]>('/report/list'),
    range: (startDate: string, endDate: string) => instance.get<any[], any[]>('/report/range', { params: { startDate, endDate } }),
    delete: (id: number) => instance.delete(`/report/${id}`)
  },
  // 亲属关系
  relation: {
    add: (wardUsername: string) => instance.post<any, any>('/relation/add', { wardUsername }),
    confirm: (relationId: number) => instance.post<any, any>(`/relation/confirm/${relationId}`),
    reject: (relationId: number) => instance.post<any, any>(`/relation/reject/${relationId}`),
    myWards: () => instance.get<WardRelation[], WardRelation[]>('/relation/my-wards'),
    myGuardians: () => instance.get<WardRelation[], WardRelation[]>('/relation/my-guardians'),
    pendingInvitations: () => instance.get<WardRelation[], WardRelation[]>('/relation/pending-invitations'),
    remove: (relationId: number) => instance.delete(`/relation/${relationId}`)
  },
  // G-4 健康数据分享：创建/列表/撤销需登录；查看端点凭令牌、免登录（publicInstance）
  share: {
    create: (payload: { scopes: string[]; ttl_hours?: number; note?: string; subjectUserId?: number }) =>
      instance.post<any, any>('/share', payload),
    my: () => instance.get<any, any>('/share/my'),
    revoke: (id: number) => instance.delete<any, any>(`/share/${id}`),
    view: async (token: string) => {
      try {
        const resp = await publicInstance.get('/share/view', { params: { token } })
        const body: any = resp.data
        if (body && body.code && body.code !== 200) {
          const err: any = new Error(body.message || '分享不可用')
          err.code = body.code
          err.errorCode = body.errorCode
          throw err
        }
        return body?.data ?? body
      } catch (e: any) {
        // 410（过期/撤销）与 403（分享者授权已失效）由后端给出可区分文案；
        // 不能把 axios 的 "Request failed with status code 403" 直接展示给用户。
        const body = e?.response?.data
        if (body && body.message) {
          const err: any = new Error(body.message)
          err.code = body.code
          err.errorCode = body.errorCode
          throw err
        }
        throw e
      }
    }
  },
  // 身体指标历史
  metrics: {
    history: (userId: number) => instance.get<MetricsRecord[], MetricsRecord[]>(`/metrics/history/${userId}`),
    range: (userId: number, startDate: string, endDate: string) =>
      instance.get<MetricsRecord[], MetricsRecord[]>(`/metrics/history/${userId}/range`, { params: { startDate, endDate } }),
    save: (payload: any) => instance.post('/metrics/save', payload),
    deleteByDate: (recordDate: string) => instance.delete('/metrics/delete', { params: { recordDate } }),
    predict: (userId: number, days = 7) => instance.get<any, any>(`/metrics/predict/${userId}`, { params: { days } })
  },
  // 运动记录
  exercise: {
    getRecords: () => instance.get<any, any>('/exercise/records'),
    recordsRange: (startDate: string, endDate: string) =>
      instance.get<any[], any[]>('/exercise/records/range', { params: { startDate, endDate } }),
    statsWeek: () => instance.get<any, any>('/exercise/stats/week'),
    statsToday: () => instance.get<any, any>('/exercise/stats/today'),
    /** 新增运动记录（支持指定日期）。targetUserId 由请求拦截器按"替谁操作"自动附加。 */
    add: (payload: {
      exerciseType: string
      durationMin: number
      recordDate?: string
      note?: string
    }) => instance.post<any, any>('/exercise/add-with-date', payload),
    /** 删除运动记录（id 为后端自增 id） */
    remove: (id: number | string) => instance.delete<any, any>(`/exercise/record/${id}`)
  },
  // AI 健康咨询
  ai: {
    consult: (question: string, highPerformance?: boolean) =>
      instance.post<AiResult, AiResult>(
        '/ai/consult',
        { question, high_performance: highPerformance ?? false },
        { timeout: 300000 }
      ),
    // 本地知识库检索：按营养问题检索知识卡片，供 AI 分析注入提示词
    knowledgeRetrieve: (data: { query: string; top_k?: number; target_crowd?: string }) =>
      instance.post<any, any>('/ai/knowledge/retrieve', data, { timeout: 300000 }),
    // 食物库体检看板：分类分布 + 能量守恒质量判定（只读聚合；判据唯一来源是 AI 侧 food_quality）
    foodQualityAudit: () =>
      instance.get<any, any>('/ai/food/quality-audit', { timeout: 60000 }),
    // SSE 流式咨询：fetch 原生实现，支持 thinking/delta/done/error 事件回调
    consultStream: (
      question: string,
      handlers: {
        onThinking?: (message?: string) => void
        onDelta?: (content: string) => void
        onDone?: (payload: any) => void
        onError?: (message: string) => void
        /** 请求发出前回调，带回本次链路的 traceId —— 用户点👍/👎时归因全靠它。 */
        onTrace?: (traceId: string) => void
      },
      options?: {
        high_performance?: boolean
        report_context?: any
        images?: string[]
        /**
         * 07 §5 多分支回溯：引用历史回答的编号（#编号）。随请求回传，
         * 后端把对应回答原文并回待发消息，使 AI 基于它作答/调整。
         */
        ref_seq?: number
        /**
         * P3-P3 语音贯通：语音预览承诺的能力（{ capability, slots?, goal? }）。
         * 只作提示——AI 侧规则闸门可否决（用户改了文本/问句形态/能力越界）。
         */
        capability_hint?: Record<string, any> | null
        /**
         * 续写会话：把上一轮 done 事件拿到的 conversation_id 带回，
         * 后端在同一会话里追加轮次（刷新后历史才能从存档恢复）。
         */
        conversation_id?: string
      }
    ): { abort: () => void } => {
      const controller = new AbortController()
      const actAs = resolveActAsUserId()
      let url = '/api/ai/consult/stream'
      if (actAs != null) {
        url += `?targetUserId=${actAs}`
      }
      const token = getToken()
      // SSE 走原生 fetch（axios 处理不了流式响应），因此 traceId 需在此显式注入，
      // 否则会出现「普通请求有 traceId、流式请求没有」的半吊子贯通。
      const traceId = createTraceId()
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        [TRACE_ID_HEADER]: traceId,
      }
      if (token) headers['Authorization'] = `Bearer ${token}`
      // 在请求发出前把 traceId 暴露给调用方：UI 据此在回答气泡上挂反馈按钮，
      // 反馈提交时带回同一 trace_id，后端才能把👍/👎归因到这一次链路。
      try { handlers.onTrace?.(traceId) } catch { /* 回调异常不影响发流 */ }

      const body: Record<string, any> = {
        question,
        high_performance: options?.high_performance ?? false,
      }
      if (options?.conversation_id) {
        body.conversation_id = options.conversation_id
      }
      if (options?.report_context != null) {
        body._report_context = options.report_context
      }
      // P3-P3 多模态：图片 dataURL（前端已压缩到 ≤1024px/JPEG）随请求体发送。
      // 上限 4 张与 Java 层一致；Java 透传给 AI 服务做视觉理解（deepseek-flash）。
      if (options?.images && options.images.length > 0) {
        body.images = options.images.slice(0, 4)
      }
      // P3-P3 语音贯通：语音预览承诺的能力随本次发送回传（AI 层保留否决权）
      if (options?.capability_hint && options.capability_hint.capability) {
        body.capability_hint = options.capability_hint
      }
      // 07 §5 多分支回溯：引用历史回答的 #编号 随请求回传（AI 层并回原文）
      if (options?.ref_seq != null) {
        body.ref_seq = options.ref_seq
      }

      // 流式超时：AI 服务挂起（不报错、也不吐数据）时，前端 fetch 会一直挂着，
      // UI 永远转圈（2026-10-18 T 线审计：原实现无任何超时）。
      // 用 AbortController 统一承载"用户主动停止"与"超时"两种取消，
      // 已收到的内容保留——用户能看到半截回答，而不是白等一场。
      const STREAM_TIMEOUT_MS = 120_000      // 与 Java SseEmitter 超时同量级
      let timedOut = false                 // 区分"用户主动停止"与"超时取消"
      let sawAnyEvent = false              // 流是否收到过至少一个事件（空流检测）
      const timeoutId = setTimeout(() => {
        timedOut = true
        controller.abort()
      }, STREAM_TIMEOUT_MS)

      fetch(url, {
        method: 'POST',
        headers,
        body: JSON.stringify(body),
        signal: controller.signal
      })
        .then(async (res) => {
          if (!res.ok || !res.body) {
            let errText = `HTTP ${res.status}`
            try {
              const j = await res.json()
              errText = j?.message || j?.data?.message || errText
            } catch { /* ignore：拿不到 JSON 就用状态码 */ }
            handlers.onError?.(errText)
            return
          }
          const reader = res.body.getReader()
          const decoder = new TextDecoder('utf-8')
          let buffer = ''
          while (true) {
            const { done, value } = await reader.read()
            if (done) break
            buffer += decoder.decode(value, { stream: true })
            // 解析逻辑统一走 utils/sse.ts（可单测，避免重复实现）
            const { events, rest } = extractSSEEvents(buffer)
            buffer = rest
            // 事件分发统一走 dispatchSSEEvent（未知事件 debug 记名、不崩）
            for (const ev of events) {
              sawAnyEvent = true
              dispatchSSEEvent(ev, handlers)
            }
          }
          // 收尾必须 flush 解码器：最后一块若是不完整的多字节序列（中文被
          // 网络分包拦腰截断），不 flush 会**永久丢失**这几个字。
          buffer += decoder.decode()
          // 处理无尾部空行的最后一条（补 \n\n 强制终止）
          const { events: tailEvents } = extractSSEEvents(buffer + '\n\n')
          for (const ev of tailEvents) {
            sawAnyEvent = true
            dispatchSSEEvent(ev, handlers)
          }
          // 空流检测：连接正常关闭但一个事件都没收到（上游静默断开 /
          // 网关吞掉响应）——调用方看不到任何回调，UI 会显示空回答。
          if (!sawAnyEvent) {
            handlers.onError?.('服务没有返回任何内容，请重试')
          }
        })
        .catch((e: any) => {
          if (e?.name === 'AbortError') {
            // 用户主动停止 → 静默（保留已收到的半截回答）；
            // 超时取消 → 明确告知，否则用户以为还在生成。
            if (timedOut) handlers.onError?.('生成超时，已保留部分内容，请重试或换个问法')
            return
          }
          handlers.onError?.(e?.message || '网络异常，请稍后再试')
        })
        .finally(() => clearTimeout(timeoutId))
      return { abort: () => controller.abort() }
    },
    /** P3-P3 语音意图分析：转写文本 → 本地 Ollama 结构化意图（Java 长超时透传） */
    voiceIntent: (transcript: string) =>
      instance.post<any, any>('/ai/voice/intent', { transcript }, { timeout: 60000 }),
    // P3-P2 主动提醒（Web 横幅）：拉取 / opt-in / dismiss·recall
    proactiveNotifications: (force = false) =>
      instance.get<any, any>('/ai/proactive/notifications', { params: { force } }),
    proactiveOptIn: (enabled: boolean) =>
      instance.post<any, any>('/ai/proactive/opt-in', { enabled }),
    proactiveAction: (notificationId: string, action: 'dismiss' | 'recall', reason?: string) =>
      instance.post<any, any>('/ai/proactive/action',
        { notification_id: notificationId, action, ...(reason ? { reason } : {}) }),
    /** docs/213：关闭某类提醒（落库，重启后仍生效；之后不再推送） */
    proactiveRulePref: (ruleId: string, enabled: boolean) =>
      instance.post<any, any>('/ai/proactive/rule-pref', { rule_id: ruleId, enabled }),
    /** docs/213：周报订阅读取（时间 / 渠道 / 状态） */
    weeklySubscription: () =>
      instance.get<any, any>('/ai/weekly-subscription'),
    /** docs/213：周报订阅保存 / 暂停 / 恢复 / 取消 */
    updateWeeklySubscription: (payload: {
      action: 'save' | 'pause' | 'resume' | 'cancel'
      weekday?: number
      hour?: number
      channel?: string
      timezone?: string
      user_profile?: Record<string, unknown>
    }) => instance.post<any, any>('/ai/weekly-subscription', payload),
    /** docs/213：最近周报投递记录（站内已送达的才有内容） */
    weeklyReports: (limit = 5) =>
      instance.get<any, any>('/ai/weekly-reports', { params: { limit } }),
    /** personal.reminder：用户定时提醒定义 + 每次触发结果（站内同源） */
    reminders: (limit = 20) =>
      instance.get<any, any>('/ai/reminders', { params: { limit } }),
    /** personal.reminder：保存 / 取消 / 完成一条定时提醒（归属由登录态注入） */
    updateReminder: (payload: {
      action: 'save' | 'cancel' | 'complete'
      reminder_id?: string
      title?: string
      message?: string
      timezone?: string
      hour?: number
      minute?: number
      repeat?: 'once' | 'daily'
      start_date?: string
      channel?: string
      quiet_start_hour?: number | null
      quiet_end_hour?: number | null
    }) => instance.post<any, any>('/ai/reminders', payload),
    // P2 长期记忆管理（D4）：看 / 加 / 退休。user_id 由 Java 按登录态注入，
    // 前端传不了也无需传 —— 记忆私密，客户端无权指定"看谁的记忆"。
    memoryList: (params?: { status?: string; kind?: string }) =>
      instance.get<any, any>('/ai/memory', { params: params || {} }),
    memoryAdd: (content: string, kind = 'preference') =>
      instance.post<any, any>('/ai/memory', { content, kind }),
    /** docs/216：更正记忆（内容/类型/有效期），更正后重新生效 */
    memoryUpdate: (memoryId: string, patch: { content?: string; kind?: string; expires_at?: string | null }) =>
      instance.patch<any, any>(`/ai/memory/${encodeURIComponent(memoryId)}`, patch),
    /** docs/216：失效记忆（保留审计记录，但不再参与注入/硬约束推理） */
    memoryExpire: (memoryId: string, reason = '') =>
      instance.post<any, any>(`/ai/memory/${encodeURIComponent(memoryId)}/expire`, { reason }),
    /** docs/216：硬删除记忆（行被移除，后续回答不再使用） */
    memoryDelete: (memoryId: string) =>
      instance.delete<any, any>(`/ai/memory/${encodeURIComponent(memoryId)}`),
    /** 兼容旧调用：退休等价于失效 */
    memoryRetire: (memoryId: string) =>
      instance.post<any, any>(`/ai/memory/${encodeURIComponent(memoryId)}/retire`, {}),
    // P1 记忆候选：抽取只入 pending，用户确认后才成为事实；user_id 由 Java 注入
    memoryCandidates: (status = 'pending') =>
      instance.get<any, any>('/ai/memory/candidates', { params: { status } }),
    /** 确认候选；传 content/kind 即「编辑后记住」 */
    memoryCandidateConfirm: (candidateId: string, patch?: { content?: string; kind?: string }) =>
      instance.post<any, any>(`/ai/memory/candidates/${encodeURIComponent(candidateId)}/confirm`, patch || {}),
    memoryCandidateReject: (candidateId: string, reason = '') =>
      instance.post<any, any>(`/ai/memory/candidates/${encodeURIComponent(candidateId)}/reject`, { reason }),
    // 对话回溯（07 §5 多分支）：拉取某会话的带标号回答树（#编号 / 能力 / 分支）
    conversationTurns: (conversationId: string) =>
      instance.get<any, any>('/ai/conversation/turns', { params: { conversation_id: conversationId } }),
    // F-6 写回确认：用户点确认后落库（两段式的第二段；user_id 由 Java 层注入）
    // items：一条消息多条饮食明细时整批确认（docs/194）
    confirmWrite: (payload: { connector: string; params: Record<string, any>; items?: any[] }) =>
      instance.post<any, any>('/ai/connector/write/confirm', payload),
    generateRecipe: (prompt: string) => instance.post<any, any>('/ai/generate-recipe', { prompt }, { timeout: 300000 }),
    // 营养分析
    nutritionAnalyze: () => instance.post<any, any>('/ai/nutrition/analyze', {}, { timeout: 300000 }),
    // 食物审核
    foodAudit: (foodData: any) => instance.post<any, any>('/ai/food/audit', foodData, { timeout: 300000 }),
    // 语音文本解析
    voiceParse: (text: string) => instance.post<any, any>('/ai/voice/parse', { text }, { timeout: 300000 }),
    // 周报生成
    weeklyReport: () => instance.post<any, any>('/ai/report/weekly', {}, { timeout: 300000 }),
    // 文章生成
    articleGenerate: (topic: string, targetCrowd?: string) => instance.post<any, any>('/ai/article/generate', { topic, target_crowd: targetCrowd || '' }, { timeout: 300000 }),
    // 膳食计划
    dietPlan: (goal?: string) => instance.post<any, any>('/ai/diet/plan', { goal: goal || '' }, { timeout: 300000 }),
    // 菜谱推荐
    recipeRecommend: (ingredients: string[], crowdType?: string, goal?: string) =>
      instance.post<any, any>('/ai/recipe/recommend', { ingredients, crowd_type: crowdType || '普通人', goal: goal || '健康饮食' }, { timeout: 300000 }),
    // 运动建议
    exerciseAdvice: (goal?: string, preferences?: string, highPerformance?: boolean) =>
      instance.post<any, any>(
        '/ai/exercise/advice',
        { goal: goal || '保持健康', preferences: preferences || '', high_performance: highPerformance ?? false },
        { timeout: 300000 }
      ),
    // NLU 饮食解析
    mealParse: (text: string, mealType?: string) =>
      instance.post<any, any>('/ai/meal/parse', { text, meal_type: mealType || '' }, { timeout: 300000 }),
    // 用户反馈（数据飞轮入口）：trace_id 必填；带上 question/answer 才回流 few-shot 样本库。
    // reason 取值 accuracy|relevance|vague|blocked|slow|other（点👎时建议传）。
    submitFeedback: (data: {
      trace_id: string
      rating: 'up' | 'down'
      reason?: string
      comment?: string
      question?: string
      answer?: string
      answer_len?: number
    }) => instance.post<any, any>('/ai/feedback', data, { timeout: 10000 }),
    // 生成物回滚门（P3-P0）：工件的落库 / 版本链 / 撤回 / 更正
    generations: (params?: { type?: string; status?: string; limit?: number }) =>
      instance.get<any, any>('/ai/generations', { params: params || {} }),
    createGeneration: (data: { type?: string; content: string; version?: string; meta?: any }) =>
      instance.post<any, any>('/ai/generations', data),
    recallGeneration: (generationId: string, data?: { reason?: string }) =>
      instance.post<any, any>(`/ai/generations/${generationId}/recall`, data || {}),
    replaceGeneration: (generationId: string, data: { content: string; meta?: any }) =>
      instance.post<any, any>(`/ai/generations/${generationId}/replace`, data),
  },
  // 菜谱管理
  recipe: {
    search: (keyword: string) => instance.get<RecipeItem[], RecipeItem[]>('/recipes', { params: { keyword } }),
    list: () => instance.get<RecipeItem[], RecipeItem[]>('/recipes'),
    getDetail: (recipeId: number, userId?: number) => instance.get<any, any>(`/recipes/${recipeId}/detail`, { params: { userId } }),
    getIngredients: (recipeId: number) => instance.get<any[], any[]>(`/recipes/${recipeId}/ingredients`),
    create: (data: any) => instance.post('/recipes', data),
    update: (id: number, data: any) => instance.put(`/recipes/${id}`, data),
    delete: (id: number) => instance.delete(`/recipes/${id}`),
    mySaved: () => instance.get<SavedRecipeItem[], SavedRecipeItem[]>('/recipe/my-saved'),
    save: (data: any) => instance.post<SavedRecipeItem, SavedRecipeItem>('/recipe/save', data),
    deleteSaved: (id: number) => instance.delete(`/recipe/my-saved/${id}`)
  },
  // 科普文章
  article: {
    list: (params?: any) => instance.get<ArticleItem[], ArticleItem[]>('/articles', { params }),
    detail: (id: number) => instance.get<ArticleItem, ArticleItem>(`/articles/${id}`),
    create: (data: any) => instance.post('/articles', data),
    update: (id: number, data: any) => instance.put(`/articles/${id}`, data),
    delete: (id: number) => instance.delete(`/articles/${id}`),
    search: (keyword: string) => instance.get<ArticleItem[], ArticleItem[]>('/articles/search', { params: { keyword } }),
    categories: () => instance.get<string[], string[]>('/articles/categories'),
    topics: () => instance.get<any[], any[]>('/articles/topics'),
    like: (id: number) => instance.post(`/articles/${id}/like`),
    // AI 生成：主题 + 人群 → 母稿 → 拆分三版 → 入库
    // B方案双模型流水线（本地框架→云端外扩→本地校验）实测约 2~3 分钟，需单独放宽超时
    generate: (topic: string, persona?: string) =>
      instance.post<any, any>('/articles/generate', { topic, persona: persona ?? '' }, { timeout: 320000 }),
    // 同主题不同篇幅的相关文章
    related: (topicGroupId: string, excludeId?: number) =>
      instance.get<ArticleItem[], ArticleItem[]>(`/articles/related/${topicGroupId}`, { params: { excludeId } }),
    // 按主题分组ID获取三版
    topicGroup: (topicGroupId: string) => instance.get<ArticleItem[], ArticleItem[]>(`/articles/topic-group/${topicGroupId}`),
    // 质量报告：闸门判定（published/pending_review/rejected）+ 生成留痕，仅管理端用
    qualityReport: (id: number) => instance.get<any, any>(`/articles/${id}/quality-report`),
    candidates: (id: number) => instance.get<any[], any[]>(`/articles/${id}/candidates`),
    /**
     * 生成单篇候选。
     *
     * generationId 是**幂等键**：传同一个 id = 重试同一任务（后端复用已存产物、
     * 不重新调模型）；不传 = 新任务。
     *
     * 为什么由前端生成：请求失败时前端已经知道该用哪个 id 重试，
     * 不用依赖错误响应把它带回来（响应丢了也还能重试）。
     */
    generateCandidate: (id: number, foodIds: number[], generationId?: string) =>
      instance.post<any, any>(`/articles/${id}/candidates/generate`,
        { foodIds, ...(generationId ? { generationId } : {}) }, { timeout: 320000 }),
    /**
     * 查询长任务在 AI 侧的真实状态（不生成、不写库）。
     *
     * 读超时时前端只知道"没收到响应"，不知道任务是否还在跑；
     * 必须查状态，不能把超时当成失败直接让用户重来（可能重复付费）。
     * AI 不可达时后端返回 GENERATION_STATUS_UNKNOWN，而不是假装任务不存在。
     */
    generationStatus: (id: number, generationId: string) =>
      instance.get<any, any>(`/articles/${id}/candidates/generations/${generationId}/status`,
        { timeout: 15000 }),
    /** 取消长任务；已终态时后端幂等返回当前状态，不报错。 */
    cancelGeneration: (id: number, generationId: string) =>
      instance.post<any, any>(`/articles/${id}/candidates/generations/${generationId}/cancel`,
        {}, { timeout: 15000 }),
    reviewCandidate: (id: number, candidateId: number, payload: { version: number; accept: boolean; note: string }) =>
      instance.post<any, any>(`/articles/${id}/candidates/${candidateId}/review`, payload),
    // 审核留痕：kind=ai_precheck 只是材料，kind=human_review 才可能满足发布闸门。
    candidateReviewLedger: (id: number, candidateId: number) =>
      instance.get<any[], any[]>(`/articles/${id}/candidates/${candidateId}/review-ledger`),
    // 发布：审核通过 ≠ 上线，这是单独一步。后端会校验技术检查与专业审核都通过。
    // expectedArticleRevision 用于 CAS：传了但服务端版本已变，会 409 而不是覆盖别人的修改。
    publishCandidate: (id: number, candidateId: number, expectedArticleRevision?: number) =>
      instance.post<any, any>(`/articles/${id}/candidates/${candidateId}/publish`, null,
        { params: expectedArticleRevision == null ? {} : { expectedArticleRevision } }),
    // 发布/回滚历史（T5）：只追加的事件流，能看到"谁在什么时候把内容改成了什么"
    publications: (id: number) => instance.get<any[], any[]>(`/articles/${id}/publications`),
    // 回滚到某次发布之前。只有"当前版本仍是那次发布产出"时才允许，否则 409。
    rollbackPublication: (id: number, publicationId: number,
                          payload: { expectedArticleRevision?: number; reason: string; idempotencyKey: string }) =>
      instance.post<any, any>(`/articles/${id}/publications/${publicationId}/rollback`, payload),
    // 撤回（下线）：内容留档、公开面消失。原因必填，成功后公开列表/详情立即 404。
    withdrawPublication: (id: number,
                          payload: { expectedArticleRevision?: number; reason: string; idempotencyKey: string }) =>
      instance.post<any, any>(`/articles/${id}/publications/withdraw`, payload),
    stageCandidate: (id: number, payload: any) => instance.post<any, any>(`/articles/${id}/candidates`, payload),

    /**
     * 候选里固定的图表引用（docs/175）。
     *
     * 返回的是**候选当初引用的那一版**证据，不是"最新版"。
     * 阻断时（缺失/撤回/摘要不符）返回体不含图注与记录，前端不能拿它渲染图。
     */
    candidateChart: (id: number, candidateId: number) =>
      instance.get<any, any>(`/articles/${id}/candidates/${candidateId}/chart`),

    /**
     * 图表二进制。
     *
     * 用 blob 而不是 `<img src>`：资源端点要 JWT，`<img>` 带不了 Authorization 头。
     * 传进来的 path 是后端返回的 `/api/...`，这里去掉前缀走 instance 的 baseURL。
     */
    candidateChartAsset: (assetPath: string) =>
      instance.get<Blob, Blob>(assetPath.replace(/^\/api/, ''), {
        responseType: 'blob', timeout: 20000
      }),

    /** 导出地址（浏览器直接打开，走 Cookie/查询串由后端既有权限决定） */
    candidateExportPath: (id: number, candidateId: number) =>
      `/api/articles/${id}/candidates/${candidateId}/export`
  }
}
