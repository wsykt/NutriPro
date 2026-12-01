import { onScopeDispose } from 'vue'
import { getIdentityGeneration, onIdentityChange } from '@/utils/storage'

/** The snapshot is authoritative Java output for one saved meal, never a daily verdict. */
export interface MealSnapshot {
  meal_id: number
  eat_date: string
  meal_type: string
  revision?: number
  snapshot_digest?: string
  items?: Array<{ item_id?: number; food_id: number; food_name?: string; eat_weight_g?: number }>
  nutrition?: {
    totals?: Record<string, number | null>
    coverage?: {
      complete?: boolean
      items_total?: number
      items_counted?: number
      items_unresolved?: number
      /** 逐营养素的读取情况；missing>0 表示该项在本次记录里没读到 */
      nutrients?: Record<string, { known?: number; missing?: number; approximate?: number; coverage?: number; unit?: string }>
    }
    calculation?: Record<string, any>
  }
}

export interface MealResultTarget {
  mealId?: number
  result?: MealSnapshot
  resultLoading?: boolean
  resultError?: string
  deleted?: boolean
}

/** Retrying nutrition is GET-only: never resend an already confirmed write. */
export function useMealSnapshotRecovery(readMeal: (mealId: number) => Promise<MealSnapshot>) {
  const attempts = new WeakMap<MealResultTarget, number>()
  const pending = new Set<MealResultTarget>()
  let disposed = false
  const clearPending = () => {
    for (const target of pending) target.resultLoading = false
    pending.clear()
  }
  const unsubscribe = onIdentityChange(clearPending)
  onScopeDispose(() => { disposed = true; unsubscribe(); clearPending() })

  async function load(target: MealResultTarget): Promise<boolean> {
    if (disposed || target.resultLoading || target.deleted || !target.mealId) return false
    const mealId = target.mealId
    const previousSnapshot = target.result
    const epoch = getIdentityGeneration()
    const attempt = (attempts.get(target) || 0) + 1
    attempts.set(target, attempt)
    target.resultLoading = true
    target.resultError = ''
    pending.add(target)
    const isCurrent = () => !disposed && epoch === getIdentityGeneration()
      && attempts.get(target) === attempt && target.mealId === mealId && !target.deleted
      && target.result === previousSnapshot
    try {
      const snapshot = await readMeal(mealId)
      if (!isCurrent()) return false
      if (!snapshot || snapshot.meal_id !== mealId || !snapshot.nutrition) {
        throw new Error('SNAPSHOT_NOT_MATCHED')
      }
      target.result = snapshot
      return true
    } catch {
      if (isCurrent()) target.resultError = '这一餐已记录，营养结果暂时无法读取。可重试读取，不会再次记录。'
      return false
    } finally {
      if (attempts.get(target) === attempt) {
        target.resultLoading = false
        pending.delete(target)
      }
    }
  }
  return { load }
}
