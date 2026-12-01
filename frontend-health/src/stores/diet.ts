import { defineStore } from 'pinia'
import {
  setCache, getCache, removeCache, setPublicCache, getPublicCache,
  getIdentityGeneration, isSameGeneration, resolveActAsUserId
} from '@/utils/storage'
import { localDateString } from '@/utils/date'

const CACHE_KEY_MEALS = 'diet_meals'
const CACHE_KEY_NUTRITION = 'diet_nutrition'
const CACHE_KEY_SEARCH = 'diet_search'

/**
 * 代管态下的写/读目标。
 *
 * 返回 relationId 时才允许走代管入口；**拿不到关系就报错，不回退本人**。
 * 回退本人会让"帮家人记一餐"静默写进监护人自己的账上，比报错更难发现。
 */
async function resolveDelegationTarget(): Promise<{ actAs: number | null; relationId: number | null }> {
  const actAs = resolveActAsUserId()
  if (actAs == null) return { actAs: null, relationId: null }
  const { useUserStore } = await import('./user')
  const userStore = useUserStore()
  let relationId = userStore.actAsRelationId
  if (relationId == null) {
    // 登录时已 loadWards；这里补一次，覆盖"直接带 actAs 打开页面"的情况
    try { await userStore.loadWards() } catch { /* 下面统一给出可读错误 */ }
    relationId = userStore.actAsRelationId
  }
  return { actAs, relationId }
}

function relationMissingError(): Error {
  const err: any = new Error('未找到与当前亲属的有效代管关系，本次未写入。请刷新后重试，或让家人重新确认授权。')
  err.errorCode = 'DELEGATION_RELATION_MISSING'
  err.localMessage = err.message
  return err
}

function delegationUnsupportedError(action: string): Error {
  const err: any = new Error(`代管模式暂不支持${action}，请让家人本人登录后操作。`)
  err.errorCode = 'DELEGATION_ACTION_NOT_SUPPORTED'
  err.localMessage = err.message
  return err
}

export const useDietStore = defineStore('diet', {
  state: () => ({
    currentMeals: [] as any[],
    nutritionSummary: null as any | null,
    foodSearchResults: [] as any[],
    selectedMealType: '' as string
  }),
  actions: {
    /**
     * 主动失效某一天及其所在月份的饮食缓存（docs/201 D2）。
     *
     * 写入成功后必须立即调用，不能等 5 分钟 TTL：AI 写回 → 跳回饮食页这条链路上，
     * 页面会先命中 `diet_meals_<date>` 的旧缓存，5 分钟内（含 F5）都看不到新记录，
     * 用户会误判写入失败并重复记录。
     *
     * 日期参数非法/缺失时按本地"今天"处理。
     *
     * 说明：当前饮食缓存只有日维度键（diet_meals_ / diet_nutrition_ + 日期），
     * 代码里没有月维度缓存；月份键一并删除是幂等的，保证以后加月汇总缓存时
     * 写回后也不会显示旧汇总，不需要再改调用方。
     */
    invalidateDietCache(date?: string) {
      const day = /^\d{4}-\d{2}-\d{2}$/.test(String(date || '')) ? String(date) : localDateString()
      const month = day.slice(0, 7)
      removeCache(`${CACHE_KEY_MEALS}_${day}`)
      removeCache(`${CACHE_KEY_NUTRITION}_${day}`)
      removeCache(`${CACHE_KEY_MEALS}_${month}`)
      removeCache(`${CACHE_KEY_NUTRITION}_${month}`)
    },
    async fetchTodayMeals(date?: string) {
      // 代次必须在**任何 await 之前**捕获。下面的 `await import('../api')`
      // 也是异步的——放在它后面捕获，等到真正发请求时身份可能已经切完了，
      // 防护就形同虚设（2026-10-26 实测踩到）。
      const gen = getIdentityGeneration()
      const today = date || localDateString()
      const cacheKey = `${CACHE_KEY_MEALS}_${today}`
      const cached = getCache<any[]>(cacheKey)
      if (cached) {
        this.currentMeals = cached
        return
      }
      const target = await resolveDelegationTarget()
      if (target.actAs != null && target.relationId == null) {
        this.currentMeals = []
        throw relationMissingError()
      }
      const { api } = await import('../api')
      try {
        const data: any = target.actAs != null
          ? await api.delegation.readDiet(target.relationId as number, today)
          : await api.diet.getByDate(today)
        if (!isSameGeneration(gen)) return
        this.currentMeals = Array.isArray(data) ? data : []
        setCache(cacheKey, this.currentMeals, 5)
      } catch (e) {
        if (!isSameGeneration(gen)) return
        // 代管失败要让页面看见原因（403/404/关系缺失），不能吞成空列表
        if (target.actAs != null) throw e
        console.warn('获取当日饮食记录失败', e)
        this.currentMeals = []
      }
    },
    async addMeal(payload: { eatDate: string; mealType: string; remark?: string; items: any[] }) {
      const target = await resolveDelegationTarget()
      if (target.actAs != null && target.relationId == null) throw relationMissingError()
      const { api } = await import('../api')
      if (target.actAs != null) {
        // 代录：归属人由服务端从关系行推导，请求体里不带任何 userId
        await api.delegation.addMeal(target.relationId as number, payload)
      } else {
        await api.diet.add(payload)
      }
      // 清除当日缓存，下次 fetchTodayMeals 会重新拉取
      this.invalidateDietCache(payload.eatDate)
    },
    async deleteMeal(
      mealId: number,
      date?: string,
      opts?: { expectedRevision?: number; clientToken?: string },
    ) {
      if (resolveActAsUserId() != null) throw delegationUnsupportedError('删除饮食记录')
      const { api } = await import('../api')
      // 版本号从当前列表里取（读取时由后端带回）；删除必须带着它，
      // 否则后端拒绝，避免把别人刚改过的这一餐静默删掉（docs/221）。
      const meal = this.currentMeals.find((m: any) => m.mealId === mealId)
      const { newClientToken } = await import('../utils/identityGuard')
      await api.diet.deleteMeal(mealId, {
        expectedRevision: opts?.expectedRevision ?? meal?.revision,
        // 重试时由调用方复用同一 token，服务端才会按"同一次删除"回放而不是报 404
        clientToken: opts?.clientToken ?? newClientToken(),
      })
      this.invalidateDietCache(date)
      // 从当前列表中移除
      this.currentMeals = this.currentMeals.filter((m: any) => m.mealId !== mealId)
    },
    /**
     * 修改一餐（docs/209）。成功后同样要主动失效缓存，
     * 否则饮食页 5 分钟内仍显示改前的份量与营养。
     * 返回服务端这次实算的单餐快照，供记录卡直接展示。
     */
    async updateMeal(
      mealId: number,
      payload: {
        eatDate?: string
        mealType: string
        remark?: string
        items: any[]
        /** 乐观并发版本号（docs/221），缺省时后端拒绝写入 */
        expectedRevision?: number
        /** 幂等令牌（docs/221），重试时复用 */
        clientToken?: string
      },
      date?: string,
    ) {
      if (resolveActAsUserId() != null) throw delegationUnsupportedError('修改饮食记录')
      const { api } = await import('../api')
      const snapshot = await api.diet.updateMeal(mealId, payload)
      this.invalidateDietCache(payload.eatDate || date)
      return snapshot
    },
    async searchFood(keyword: string) {
      if (!keyword.trim()) {
        this.foodSearchResults = []
        return
      }
      const cacheKey = `${CACHE_KEY_SEARCH}_${keyword.trim()}`
      // 食物搜索是公共数据（人人相同），不按用户隔离，避免每个账号各存一份
      const cached = getPublicCache<any[]>(cacheKey)
      if (cached) {
        this.foodSearchResults = cached
        return
      }
      const { api } = await import('../api')
      try {
        const data: any = await api.food.search(keyword.trim())
        this.foodSearchResults = Array.isArray(data) ? data : []
        setPublicCache(cacheKey, this.foodSearchResults, 5)
      } catch (e) {
        console.warn('搜索食物失败', e)
        this.foodSearchResults = []
      }
    },
    async fetchNutritionSummary(date?: string) {
      // 营养分析暂无代管入口：代管态直接跳过，避免把监护人自己的汇总当成亲人的展示
      if (resolveActAsUserId() != null) {
        this.nutritionSummary = null
        return
      }
      const gen = getIdentityGeneration()
      const today = date || localDateString()
      const cacheKey = `${CACHE_KEY_NUTRITION}_${today}`
      const cached = getCache<any>(cacheKey)
      if (cached) {
        this.nutritionSummary = cached
        return
      }
      const { api } = await import('../api')
      try {
        const data: any = await api.diet.analyze(today)
        if (!isSameGeneration(gen)) return
        this.nutritionSummary = data
        setCache(cacheKey, data, 5)
      } catch (e) {
        if (!isSameGeneration(gen)) return
        console.warn('获取营养分析失败', e)
        this.nutritionSummary = null
      }
    },
    setMealType(type: string) {
      this.selectedMealType = type
    }
  },
  getters: {
    mealCount: (state) => state.currentMeals.length,
    hasMeals: (state) => state.currentMeals.length > 0
  }
})
