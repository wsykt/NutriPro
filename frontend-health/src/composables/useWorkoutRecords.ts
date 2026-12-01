import { ref, computed } from 'vue'
import {
  setCache, getCache, getIdentityScope, getIdentityGeneration, isSameGeneration
} from '@/utils/storage'
import { api } from '@/api'
import { writeFailureText } from '@/utils/apiError'

/**
 * 训练记录共享存储 —— MuscleChart（运动管理）保存记录，
 * TrainingPlan（训练计划）读取并展示，实现两个页面间的数据流通。
 *
 * 数据来源（后端为准，本地为缓存）：
 * 1. 后端 /exercise/records（首屏异步拉取，含种子数据）
 * 2. localStorage（key: health_workout_records）作为本地缓存
 * 两者按 id 去重合并，避免历史/种子数据因 localStorage 过期而消失。
 *
 * ⚠️ 曾经只有读没有写：add()/remove() 只改 localStorage，后端
 * /exercise/add-with-date 与 DELETE /exercise/record/{id} 零调用。
 * 后果是用户存的训练记录**换设备/清缓存/24h 过期后全部消失**，
 * 而服务端其实有表、有端点、有 approved 状态——纯粹是前端没接上。
 * 现在 add/remove 都会真正落到后端。
 *
 * 关于 sets/reps/weight/intensity：后端 exercise_record 表没有这几列，
 * 短期不改表结构，把它们 JSON 编码进 note 字段随记录一起落库
 * （前端不展示 note，读取时原样解回），保证 round-trip 不丢字段。
 */

export type Intensity = 'low' | 'medium' | 'high'

export interface WorkoutRecord {
  id: string
  exerciseId: number
  exerciseName: string
  muscleGroup: string
  category: string
  date: string            // YYYY-MM-DD
  duration: number        // 分钟
  sets: number
  reps: number            // 每组次数
  weight: number          // kg，0 表示自重
  intensity: Intensity
  calories: number
  createdAt: string       // ISO 时间戳
}

const STORAGE_KEY = 'workout_records'

// 后端同步失败提示：本地已生效但服务器没写成，必须让用户看见并原地重试
const syncError = ref('')
let retrySyncAction: null | (() => Promise<void>) = null

/** 清空同步失败提示。 */
export function dismissWorkoutSyncError(): void {
  syncError.value = ''
  retrySyncAction = null
}

/** 重试最近一次失败的后端同步。 */
export async function retryWorkoutSync(): Promise<void> {
  const fn = retrySyncAction
  if (!fn) return
  syncError.value = ''
  retrySyncAction = null
  await fn()
}

// 模块级单例，跨组件共享
const records = ref<WorkoutRecord[]>([])

/**
 * 上一次加载时所属的身份作用域（`u12` / `u12-a34` / `anon`）。
 *
 * 原来这里是两个裸布尔 `loaded` / `remoteLoaded`，一旦置 true 就永不复位。
 * 后果有两个，而且是叠加的：
 * 1. **泄漏**：A 登出、B 登录后，`load()` 直接 return，B 看到的是 A 的记录；
 *    这些记录还会被 `buildSnapshotText()` 拼进 AI 上下文。
 * 2. **B 拿不到自己的数据**：`remoteLoaded=true` 让 `hydrateFromBackend()` 不再执行，
 *    B 永远拉不到后端属于他的记录，只能看着 A 的缓存。
 * 改成记录 scope 之后，身份一变就重新加载。
 */
let loadedScope: string | null = null
let remoteScope: string | null = null

/**
 * note 字段的载荷标记。
 *
 * 后端 exercise_record 表没有 sets/reps/weight/intensity/muscleGroup/category 列，
 * 而这些字段是 MuscleChart 图表的核心输入。短期不改表结构，就把它们 JSON
 * 编码进 note 一起落库 —— 前端任何地方都不展示 note，读取时原样解回。
 * 前缀用 `wkjson:` 而不是裸 JSON，是为了能和"用户真填的备注"区分开。
 */
const NOTE_PAYLOAD_PREFIX = 'wkjson:'

/** 把本地独有字段编码进 note（后端 schema 没有这些列）。导出供测试。 */
export function encodeExtras(r: Omit<WorkoutRecord, 'id' | 'createdAt'>): string {
  const payload = {
    sets: r.sets, reps: r.reps, weight: r.weight, intensity: r.intensity,
    muscleGroup: r.muscleGroup, category: r.category,
    exerciseId: r.exerciseId, calories: r.calories
  }
  return NOTE_PAYLOAD_PREFIX + JSON.stringify(payload)
}

/** 从 note 解回本地独有字段；解析不了就返回空对象（走默认值）。导出供测试。 */
export function decodeExtras(note: unknown): Partial<WorkoutRecord> {
  const s = String(note ?? '')
  if (!s.startsWith(NOTE_PAYLOAD_PREFIX)) return {}
  try {
    const p = JSON.parse(s.slice(NOTE_PAYLOAD_PREFIX.length))
    const out: Partial<WorkoutRecord> = {}
    if (Number.isFinite(p?.sets)) out.sets = Number(p.sets)
    if (Number.isFinite(p?.reps)) out.reps = Number(p.reps)
    if (Number.isFinite(p?.weight)) out.weight = Number(p.weight)
    if (p?.intensity === 'low' || p?.intensity === 'medium' || p?.intensity === 'high') {
      out.intensity = p.intensity
    }
    if (typeof p?.muscleGroup === 'string' && p.muscleGroup) out.muscleGroup = p.muscleGroup
    if (typeof p?.category === 'string' && p.category) out.category = p.category
    if (Number.isFinite(p?.exerciseId)) out.exerciseId = Number(p.exerciseId)
    if (Number.isFinite(p?.calories)) out.calories = Number(p.calories)
    return out
  } catch { return {} }
}

/** 将后端 ExerciseRecord 映射为前端 WorkoutRecord */
function mapRemoteRecord(backendRecord: any): WorkoutRecord | null {
  const type = String(backendRecord?.exerciseType ?? backendRecord?.exercise_type ?? '').trim()
  const date = String(backendRecord?.recordDate ?? backendRecord?.record_date ?? '').trim()
  if (!type || !date) return null
  // 按运动类型归类（种子数据以有氧为主）
  const cardio = ['跑', '走', '游泳', '骑行', '骑自行车', '跳绳', '徒步', '爬山', '舞蹈', '太极', '有氧']
  const strength = ['力量', '举重', '深蹲', '卧推', '划船']
  const category = cardio.some(k => type.includes(k)) ? '有氧'
    : strength.some(k => type.includes(k)) ? '力量' : type
  const extras = decodeExtras(backendRecord?.note)
  return {
    id: `be-${backendRecord.id}`,
    exerciseId: Number(extras.exerciseId ?? backendRecord.exerciseId ?? 0) || 0,
    exerciseName: type,
    muscleGroup: extras.muscleGroup || category,
    category: extras.category || category,
    date,
    duration: Number(backendRecord.durationMin ?? backendRecord.duration_min ?? 0) || 0,
    sets: Number(extras.sets ?? 1) || 1,
    reps: Number(extras.reps ?? 0) || 0,
    weight: Number(extras.weight ?? 0) || 0,
    intensity: (extras.intensity as Intensity) || 'medium',
    calories: Number(extras.calories ?? backendRecord.caloriesBurned ?? backendRecord.calories_burned ?? 0) || 0,
    createdAt: backendRecord.createdAt ?? backendRecord.created_at ?? new Date().toISOString()
  }
}

/** 从后端拉取运动记录，与本地记录按 id 去重合并 */
function hydrateFromBackend() {
  if (typeof window === 'undefined') return
  const scope = getIdentityScope()
  if (remoteScope === scope) return
  remoteScope = scope
  // 捕获发起时的代次：响应回来时若身份已变，这条数据不能落进新身份的界面
  const gen = getIdentityGeneration()
  api.exercise.getRecords()
    .then((raw: any) => {
      if (!isSameGeneration(gen)) return
      const list = Array.isArray(raw) ? raw : raw?.data
      if (!Array.isArray(list) || list.length === 0) return
      const remote = list.map(mapRemoteRecord).filter(Boolean) as WorkoutRecord[]
      if (remote.length === 0) return
      const byId = new Map<string, WorkoutRecord>()
      records.value.forEach(r => byId.set(r.id, r))
      remote.forEach(r => { if (!byId.has(r.id)) byId.set(r.id, r) })
      records.value = Array.from(byId.values())
      persist()
    })
    .catch(() => { /* 后端不可用时回退到本地缓存 */ })
}

function load() {
  const scope = getIdentityScope()
  if (loadedScope === scope) return
  // 首次加载，或身份变了：先清空内存态，再按新身份读缓存
  loadedScope = scope
  remoteScope = null
  records.value = []
  const cached = getCache<WorkoutRecord[]>(STORAGE_KEY)
  if (cached && Array.isArray(cached)) records.value = cached
  hydrateFromBackend()
}

/**
 * 身份切换时由调用方主动重置（登出 / 换账号 / 切监护对象）。
 *
 * `load()` 里的 scope 检查只在组件重新挂载时才生效；如果用户在单页内切换账号，
 * 组件没重新挂载，就得靠这个显式调用把内存里的旧数据清掉。
 */
export function resetWorkoutRecords(): void {
  records.value = []
  loadedScope = null
  remoteScope = null
}

function persist() {
  setCache(STORAGE_KEY, records.value, 60 * 24) // 训练记录缓存24小时
}

// 事件通知：跨页面同步时使用
const STORAGE_EVENT = 'workout-records-changed'

function notify() {
  window.dispatchEvent(new CustomEvent(STORAGE_EVENT))
}

/**
 * 跨标签页同步。
 *
 * 两处修正：
 * 1. 原来每次调用 `useWorkoutRecords()` 都 `addEventListener` 一次，从不移除 ——
 *    页面里多个组件用这个 composable 就会叠出多个监听器。改成模块级只绑一次。
 * 2. 原来比对的键是 `health_workout_records`，但缓存键现在带身份段
 *    （`health_u12:workout_records`），永远匹配不上。改成按当前身份算期望键，
 *    顺带保证别的账号在另一标签页写入时不会被本标签页接收。
 */
let listenerBound = false
function bindStorageListener() {
  if (listenerBound || typeof window === 'undefined') return
  listenerBound = true
  window.addEventListener('storage', (e) => {
    const expected = `health_${getIdentityScope()}:${STORAGE_KEY}`
    if (e.key !== expected) return
    try {
      const parsed = e.newValue ? JSON.parse(e.newValue) : null
      const data = parsed && Array.isArray(parsed.data)
        ? parsed.data
        : (Array.isArray(parsed) ? parsed : null)
      if (data) records.value = data
    } catch { /* ignore */ }
  })
}

export function useWorkoutRecords() {
  load()
  bindStorageListener()

  const all = computed(() =>
    [...records.value].sort((a, b) => b.date.localeCompare(a.date))
  )

  /**
   * 新增训练记录：先本地落地（UI 立即可见），再异步写后端。
   *
   * 写成功后把本地 id 改写成 `be-<后端id>` —— 这样下次 hydrate 时后端返回的
   * 同一条记录会因为 id 相同被去重掉，不会出现"本地一份 + 后端一份"的重复行。
   * 写失败不清本地数据（离线也能记，下次 hydrate 仍能合并），只留 warn。
   */
  function add(r: Omit<WorkoutRecord, 'id' | 'createdAt'>): WorkoutRecord {
    const localId = `wk-${Date.now()}-${Math.floor(Math.random() * 1000)}`
    const rec: WorkoutRecord = {
      ...r,
      id: localId,
      createdAt: new Date().toISOString()
    }
    records.value = [rec, ...records.value]
    persist()
    notify()

    const payload = {
      exerciseType: r.exerciseName,
      durationMin: Math.round(Number(r.duration) || 0),
      recordDate: r.date,
      note: encodeExtras(r)
    }
    const sync = () => api.exercise.add(payload).then((created: any) => {
      const backendId = created?.id ?? created?.data?.id
      if (backendId == null) return
      const idx = records.value.findIndex(x => x.id === localId)
      if (idx < 0) return
      // 同一对象改 id，避免引用变化导致图表重算
      records.value[idx] = { ...records.value[idx], id: `be-${backendId}` }
      persist()
      notify()
      syncError.value = ''
      retrySyncAction = null
    }).catch((e) => {
      console.warn('[useWorkoutRecords] 运动记录写后端失败，已保留本地:', e?.message || e)
      // 本地已可见，但服务器没写成：明确告诉用户，并保留原地重试
      syncError.value = `训练记录已保存在本机，但同步到服务器失败：${writeFailureText(e)} 换设备或清缓存前请点「重试同步」。`
      retrySyncAction = sync
    })
    void sync()

    return rec
  }

  /** 删除训练记录：本地立即移除；来自后端的记录同步 DELETE（id 形如 be-123） */
  function remove(id: string) {
    records.value = records.value.filter(r => r.id !== id)
    persist()
    notify()
    if (id.startsWith('be-')) {
      const backendId = id.slice(3)
      const sync = () => api.exercise.remove(backendId).then(() => {
        syncError.value = ''
        retrySyncAction = null
      }).catch((e) => {
        console.warn('[useWorkoutRecords] 运动记录删除后端失败，下次拉取会重现:', e?.message || e)
        syncError.value = `删除已在本机生效，但服务器同步失败：${writeFailureText(e)} 刷新后该记录可能重新出现，请点「重试同步」。`
        retrySyncAction = sync
      })
      void sync()
    }
  }

  function clear() {
    records.value = []
    persist()
    notify()
  }

  /** 获取最近 N 天的训练记录 */
  function recentDays(days: number): WorkoutRecord[] {
    const now = new Date()
    const start = new Date(now)
    start.setDate(now.getDate() - days + 1)
    start.setHours(0, 0, 0, 0)
    return records.value.filter(r => new Date(r.date) >= start)
  }

  /** 计算消耗热量 */
  function calcCalories(met: number, weightKg: number, durationMin: number): number {
    return Math.round(met * weightKg * (durationMin / 60))
  }

  /** 生成近 7 日训练数据快照文本（发给 AI） */
  function buildSnapshotText(weightKg: number): string {
    const recent = recentDays(7)
    if (recent.length === 0) return '近 7 日无训练记录。'

    const totalCal = recent.reduce((s, r) => s + r.calories, 0)
    const totalMin = recent.reduce((s, r) => s + r.duration, 0)
    const totalSets = recent.reduce((s, r) => s + r.sets, 0)

    // 按部位汇总
    const byGroup: Record<string, { count: number; exercises: Set<string> }> = {}
    recent.forEach(r => {
      const g = r.category || r.muscleGroup || '其他'
      if (!byGroup[g]) byGroup[g] = { count: 0, exercises: new Set() }
      byGroup[g].count++
      byGroup[g].exercises.add(r.exerciseName)
    })

    // 按日期汇总
    const byDate: Record<string, WorkoutRecord[]> = {}
    recent.forEach(r => {
      if (!byDate[r.date]) byDate[r.date] = []
      byDate[r.date].push(r)
    })

    const dateLines = Object.entries(byDate)
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([date, list]) => {
        const items = list.map(r =>
          `${r.exerciseName}(${r.sets}组×${r.reps}次${r.weight > 0 ? `@${r.weight}kg` : '自重'},${r.duration}分钟)`
        ).join('、')
        return `  ${date}: ${items}`
      }).join('\n')

    const groupLines = Object.entries(byGroup)
      .map(([g, info]) => `${g}(${info.count}次: ${Array.from(info.exercises).join('/')})`)
      .join('、')

    return `【近 7 日训练数据快照】
- 训练次数：${recent.length} 次
- 总时长：${totalMin} 分钟
- 总组数：${totalSets} 组
- 估算消耗：${totalCal} kcal
- 训练部位分布：${groupLines}
- 体重：${weightKg} kg
- 明细：
${dateLines}`
  }

  return {
    records: all,
    syncError,
    retrySync: retryWorkoutSync,
    dismissSyncError: dismissWorkoutSyncError,
    add,
    remove,
    clear,
    recentDays,
    calcCalories,
    buildSnapshotText
  }
}
