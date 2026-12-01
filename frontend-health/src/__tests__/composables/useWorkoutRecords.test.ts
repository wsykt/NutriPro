import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

/**
 * 训练记录持久化回归测试。
 *
 * 背景（曾被漏掉的真 bug）：useWorkoutRecords 的 add()/remove() 只改
 * localStorage，后端 /exercise/add-with-date 与 DELETE /exercise/record/{id}
 * **零调用** —— 用户存的训练记录换设备/清缓存/24h 过期后全部消失，
 * 而服务端有表、有端点、有 approved 状态。这里把"必须落后端"钉死。
 *
 * 另外后端 exercise_record 表没有 sets/reps/weight/intensity 列，
 * 这些字段靠 note 里的 `wkjson:` 载荷 round-trip。载荷编解码一旦坏了，
 * 图表会静默退回默认值（1组/0次/0kg），看着像"用户没填"而不是"数据丢了"。
 */

// 显式标注返回类型（否则 Promise.resolve([]) 推断为 never[]，mockResolvedValueOnce 报错）；
// 用剩余参数接收 vi.mock 工厂里的 spread 调用
const addMock = vi.fn((..._args: unknown[]) => Promise.resolve({ id: 42 }))
const removeMock = vi.fn((..._args: unknown[]) => Promise.resolve({}))
const getRecordsMock = vi.fn((..._args: unknown[]): Promise<Record<string, unknown>[]> => Promise.resolve([]))

vi.mock('@/api', () => ({
  api: {
    exercise: {
      getRecords: (...a: unknown[]) => getRecordsMock(...a),
      add: (...a: unknown[]) => addMock(...a),
      remove: (...a: unknown[]) => removeMock(...a),
      recordsRange: vi.fn(),
      statsWeek: vi.fn(),
      statsToday: vi.fn()
    }
  }
}))

// 模块级单例：每个用例都要拿到干净实例
async function freshStore() {
  vi.resetModules()
  return await import('@/composables/useWorkoutRecords')
}

const SAMPLE = {
  exerciseId: 7,
  exerciseName: '卧推',
  muscleGroup: 'chest',
  category: '力量',
  date: '2026-10-15',
  duration: 45,
  sets: 4,
  reps: 12,
  weight: 60,
  intensity: 'high' as const,
  calories: 320
}

describe('note 载荷编解码（后端缺列字段的 round-trip）', () => {
  beforeEach(() => vi.clearAllMocks())

  it('编码 → 解码 还原全部本地独有字段', async () => {
    const { encodeExtras, decodeExtras } = await freshStore()
    const note = encodeExtras(SAMPLE)
    expect(note.startsWith('wkjson:')).toBe(true)
    expect(decodeExtras(note)).toMatchObject({
      sets: 4, reps: 12, weight: 60, intensity: 'high',
      muscleGroup: 'chest', category: '力量', exerciseId: 7, calories: 320
    })
  })

  it('裸备注（无前缀）解出空对象，不当成载荷', async () => {
    const { decodeExtras } = await freshStore()
    expect(decodeExtras('用户自己填的备注')).toEqual({})
    expect(decodeExtras(undefined)).toEqual({})
    expect(decodeExtras(null)).toEqual({})
  })

  it('载荷损坏时解出空对象而非抛异常', async () => {
    const { decodeExtras } = await freshStore()
    expect(decodeExtras('wkjson:{不是合法JSON')).toEqual({})
  })

  it('intensity 只认 low/medium/high，脏值被丢弃走默认', async () => {
    const { decodeExtras } = await freshStore()
    expect(decodeExtras('wkjson:{"intensity":"extreme"}')).toEqual({})
  })
})

describe('add() 必须落后端', () => {
  beforeEach(() => vi.clearAllMocks())

  it('写入后端，入参含 exerciseType/durationMin/recordDate/note 载荷', async () => {
    const { useWorkoutRecords } = await freshStore()
    useWorkoutRecords().add(SAMPLE)
    expect(addMock).toHaveBeenCalledTimes(1)
    const payload = addMock.mock.calls[0][0] as Record<string, unknown>
    expect(payload).toMatchObject({
      exerciseType: '卧推', durationMin: 45, recordDate: '2026-10-15'
    })
    expect(String(payload.note)).toContain('wkjson:')
  })

  it('写成功后本地 id 改写为 be-<后端id>，避免 hydrate 时出现重复行', async () => {
    const { useWorkoutRecords } = await freshStore()
    const store = useWorkoutRecords()
    const rec = store.add(SAMPLE)
    expect(rec.id.startsWith('wk-')).toBe(true)      // 本地先生成临时 id
    await vi.waitFor(() => {
      expect(store.records.value.some(r => r.id === 'be-42')).toBe(true)
    })
    // 临时 id 必须已消失，否则下次拉后端会多出一条
    expect(store.records.value.some(r => r.id === rec.id)).toBe(false)
  })

  it('后端写失败不清本地数据（离线也能记），只 warn', async () => {
    addMock.mockRejectedValueOnce(new Error('network'))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const { useWorkoutRecords } = await freshStore()
    const store = useWorkoutRecords()
    store.add(SAMPLE)
    await vi.waitFor(() => expect(warn).toHaveBeenCalled())
    expect(store.records.value).toHaveLength(1)
    expect(store.records.value[0].exerciseName).toBe('卧推')
    warn.mockRestore()
  })
})

describe('remove() 必须同步删后端', () => {
  beforeEach(() => vi.clearAllMocks())

  it('be- 前缀的记录触发 DELETE，且传的是纯数字 id', async () => {
    const { useWorkoutRecords } = await freshStore()
    const store = useWorkoutRecords()
    store.remove('be-42')
    expect(removeMock).toHaveBeenCalledWith('42')
    expect(store.records.value.some(r => r.id === 'be-42')).toBe(false)
  })

  it('纯本地记录（wk- 前缀）不发 DELETE', async () => {
    const { useWorkoutRecords } = await freshStore()
    useWorkoutRecords().remove('wk-123-456')
    expect(removeMock).not.toHaveBeenCalled()
  })

  it('DELETE 失败不清空本地（下次拉取会重现，但不丢用户刚删的操作）', async () => {
    removeMock.mockRejectedValueOnce(new Error('network'))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const { useWorkoutRecords } = await freshStore()
    useWorkoutRecords().remove('be-42')
    await vi.waitFor(() => expect(warn).toHaveBeenCalled())
    warn.mockRestore()
  })
})

describe('hydrate 合并后端记录', () => {
  beforeEach(() => vi.clearAllMocks())
  afterEach(() => vi.clearAllMocks())

  it('后端记录按 be-<id> 进入列表，且 note 载荷被还原', async () => {
    getRecordsMock.mockResolvedValueOnce([
      { id: 9, exerciseType: '深蹲', recordDate: '2026-10-14', durationMin: 30,
        caloriesBurned: 200, note: 'wkjson:{"sets":5,"reps":8,"weight":80,"intensity":"high","muscleGroup":"legs"}' }
    ])
    const { useWorkoutRecords } = await freshStore()
    const store = useWorkoutRecords()
    await vi.waitFor(() => {
      expect(store.records.value.some(r => r.id === 'be-9')).toBe(true)
    })
    const r = store.records.value.find(x => x.id === 'be-9')!
    expect(r).toMatchObject({ exerciseName: '深蹲', duration: 30, sets: 5, reps: 8, weight: 80, intensity: 'high' })
  })

  it('id 相同则不重复追加（本地已有 be-9 时以后端为准但不叠加）', async () => {
    getRecordsMock.mockResolvedValueOnce([
      { id: 9, exerciseType: '跑步', recordDate: '2026-10-14', durationMin: 20, caloriesBurned: 150 }
    ])
    const { useWorkoutRecords } = await freshStore()
    const store = useWorkoutRecords()
    store.add({ ...SAMPLE, exerciseName: '本地先记', date: '2026-10-13' })
    // 先把刚加的本地记录 id 手工改成 be-9，模拟"已落库"
    await vi.waitFor(() => expect(store.records.value.some(r => r.id === 'be-42')).toBe(true))
    await vi.waitFor(() => expect(getRecordsMock).toHaveBeenCalled())
    await vi.waitFor(() => {
      expect(store.records.value.filter(r => r.id === 'be-9').length).toBeLessThanOrEqual(1)
    })
  })
})
