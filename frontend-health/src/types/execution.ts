/**
 * 回答的执行状态（docs/119 契约，Python → Java → 前端统一）。
 *
 * 为什么需要它：模型失败时服务端会降级到规则引擎，仍然返回 200 和一段合格的基础回答。
 * 正文里虽然带了"⚠️ …已切换至本地知识库回答"，但那是**文本** ——
 * 前端没法据此改变 UI（比如把"个性化分析"置灰），历史重新打开也只能靠人眼找那句话。
 */
export interface ExecutionState {
  /** normal = 正常模型回答；rule_fallback = 基础规则回答 */
  mode: 'normal' | 'rule_fallback'
  degraded: boolean
  /** 为空表示正常；MODEL_UNAVAILABLE / MODEL_TIMEOUT 等 */
  reason_code: string
}

export const NORMAL_EXECUTION: ExecutionState = {
  mode: 'normal',
  degraded: false,
  reason_code: '',
}

/** 降级时给用户看的提示。**不暴露异常堆栈、内部地址、模型名**。 */
export function executionHint(e?: ExecutionState | null): string | null {
  if (!e || !e.degraded) return null
  return '本次使用基础规则回答，个性化分析暂不可用。'
}

/**
 * 降级是否**可以**用于该任务类型。
 *
 * 规则引擎能给出通用常识，但给不出"结合你的体重/运动/饮食算出来的结论"，
 * 也给不出带证据定位的答案。所以需要个性化计算或证据支撑的任务，
 * 不能靠通用规则回答宣布"已完成"。
 */
export function degradedIsAcceptable(taskType: string): boolean {
  const strict = ['diet_plan', 'exercise', 'nutrition', 'report', 'article']
  return !strict.includes(taskType)
}
