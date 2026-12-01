import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { setCurrentUserId, setActAsUserId, clearSession } from '@/utils/storage'
import { useDietStore } from '@/stores/diet'
import { useUserStore } from '@/stores/user'

/**
 * 代录路径（docs/333 SEC-02）：代管态必须走 /delegation/{relationId}/diet/*，
 * 不允许把 targetUserId 悄悄补到本人入口，更不允许拿不到关系时静默写到自己账上。
 */
const mocks = vi.hoisted(() => ({
  dietAdd: vi.fn(),
  dietGetByDate: vi.fn(),
  dietAnalyze: vi.fn(),
  dietDeleteMeal: vi.fn(),
  dietUpdateMeal: vi.fn(),
  dietAnalyzeMeal: vi.fn(),
  delegationAddMeal: vi.fn(),
  delegationReadDiet: vi.fn(),
  delegationContext: vi.fn(),
  delegationAudit: vi.fn(),
  myWards: vi.fn()
}))

vi.mock('@/api', () => ({
  api: {
    diet: {
      add: mocks.dietAdd,
      getByDate: mocks.dietGetByDate,
      analyze: mocks.dietAnalyze,
      deleteMeal: mocks.dietDeleteMeal,
      updateMeal: mocks.dietUpdateMeal,
      analyzeMeal: mocks.dietAnalyzeMeal
    },
    delegation: {
      addMeal: mocks.delegationAddMeal,
      readDiet: mocks.delegationReadDiet,
      context: mocks.delegationContext,
      audit: mocks.delegationAudit
    },
    relation: {
      myWards: mocks.myWards
    }
  }
}))

function loginAsGuardianWithWard(relationId: number | null = 9) {
  setActivePinia(createPinia())
  clearSession()
  setCurrentUserId(1)
  setActAsUserId(2)
  const userStore = useUserStore()
  userStore.user = { username: 'guardian', token: 't', user_id: 1 }
  userStore.actAsUserId = 2
  userStore.wards = relationId == null
    ? [{ wardId: 2, wardUsername: '家人' }]
    : [{ wardId: 2, wardUsername: '家人', relationId }]
  return userStore
}

describe('饮食代录路径（代管入口）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.myWards.mockResolvedValue([])
  })

  it('代管态读取当日记录走 delegation.readDiet，不调本人入口', async () => {
    loginAsGuardianWithWard(9)
    mocks.delegationReadDiet.mockResolvedValue([{ mealId: 31, mealType: '早餐', items: [] }])

    const store = useDietStore()
    await store.fetchTodayMeals('2026-12-01')

    expect(mocks.delegationReadDiet).toHaveBeenCalledWith(9, '2026-12-01')
    expect(mocks.dietGetByDate).not.toHaveBeenCalled()
    expect(store.currentMeals).toEqual([{ mealId: 31, mealType: '早餐', items: [] }])
  })

  it('代管态记一餐走 delegation.addMeal(relationId, payload)，不写本人账', async () => {
    loginAsGuardianWithWard(9)
    mocks.delegationAddMeal.mockResolvedValue({ mealId: 77, subjectId: 2 })

    const store = useDietStore()
    const payload = { eatDate: '2026-12-01', mealType: '午餐', items: [{ foodId: 3, eatWeight: 200 }] }
    await store.addMeal(payload)

    expect(mocks.delegationAddMeal).toHaveBeenCalledWith(9, payload)
    expect(mocks.dietAdd).not.toHaveBeenCalled()
  })

  it('代管态拿不到 relationId：报错且两条路径都不发请求（不回退本人）', async () => {
    loginAsGuardianWithWard(null)
    const store = useDietStore()

    await expect(store.addMeal({
      eatDate: '2026-12-01', mealType: '午餐', items: [{ foodId: 3, eatWeight: 200 }]
    })).rejects.toMatchObject({ errorCode: 'DELEGATION_RELATION_MISSING' })

    expect(mocks.myWards).toHaveBeenCalled()
    expect(mocks.dietAdd).not.toHaveBeenCalled()
    expect(mocks.delegationAddMeal).not.toHaveBeenCalled()
  })

  it('代管态读取关系缺失同样报错，不返回空成功', async () => {
    loginAsGuardianWithWard(null)
    const store = useDietStore()

    await expect(store.fetchTodayMeals('2026-12-01'))
      .rejects.toMatchObject({ errorCode: 'DELEGATION_RELATION_MISSING' })
    expect(mocks.dietGetByDate).not.toHaveBeenCalled()
    expect(mocks.delegationReadDiet).not.toHaveBeenCalled()
  })

  it('本人态仍走 /diet/add（不受代管改动影响）', async () => {
    setActivePinia(createPinia())
    clearSession()
    setCurrentUserId(1)
    setActAsUserId(null)
    const userStore = useUserStore()
    userStore.user = { username: 'self', token: 't', user_id: 1 }

    const store = useDietStore()
    const payload = { eatDate: '2026-12-01', mealType: '早餐', items: [{ foodId: 3, eatWeight: 100 }] }
    await store.addMeal(payload)

    expect(mocks.dietAdd).toHaveBeenCalledWith(payload)
    expect(mocks.delegationAddMeal).not.toHaveBeenCalled()
  })

  it('代管态删除/修改在本地就拒绝，不发到本人入口', async () => {
    loginAsGuardianWithWard(9)
    const store = useDietStore()

    await expect(store.deleteMeal(31, '2026-12-01'))
      .rejects.toMatchObject({ errorCode: 'DELEGATION_ACTION_NOT_SUPPORTED' })
    await expect(store.updateMeal(31, { mealType: '午餐', items: [] }))
      .rejects.toMatchObject({ errorCode: 'DELEGATION_ACTION_NOT_SUPPORTED' })

    expect(mocks.dietDeleteMeal).not.toHaveBeenCalled()
    expect(mocks.dietUpdateMeal).not.toHaveBeenCalled()
  })
})
