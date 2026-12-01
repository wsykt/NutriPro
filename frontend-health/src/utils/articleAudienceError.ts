/**
 * 文章人群门禁的错误提示口径（docs/310、docs/312）。
 *
 * 为什么单独一个文件：AI 侧现在能区分「人群冲突」「需要澄清」「未声明人群」，
 * Java 侧透成 errorCode，但组件里如果只显示 `message`，用户看到的是
 * "题目指向的人（孕妇）与文章声明的目标人群（普通成人）不一致" —— 说明了原因，
 * 却没告诉他**该改哪一项**。三个码对应三种不同的用户动作，散在各个弹窗里写
 * 一定会漂移，所以收敛到一处并配单测。
 *
 * 与后端 ErrorCode 一一对应，改口径时两边一起改。
 */

export type AudienceErrorKind = 'conflict' | 'unclear' | 'not_declared' | 'unknown'

export interface AudienceErrorHint {
  kind: AudienceErrorKind
  /** 短标题，用于弹窗首行 */
  title: string
  /** 用户该做什么（不是现象描述） */
  hint: string
}

const HINTS: Record<Exclude<AudienceErrorKind, 'unknown'>, AudienceErrorHint> = {
  conflict: {
    kind: 'conflict',
    title: '人群冲突',
    hint: '题目写的是另一个人群。请把「目标人群」改成题目实际指向的人群，或把题目改成当前人群能写的角度。',
  },
  unclear: {
    kind: 'unclear',
    title: '需要确认人群',
    hint: '题目里的人不唯一或与目标人群只是部分重叠。请明确按哪一个人群写；如果只是提到，可在题目里写「本文不覆盖某某人群」。',
  },
  not_declared: {
    kind: 'not_declared',
    title: '缺少目标人群',
    hint: '请先选择目标人群，系统不会默认按普通成人写。',
  },
}

const CODE_TO_KIND: Record<string, Exclude<AudienceErrorKind, 'unknown'>> = {
  ARTICLE_AUDIENCE_CONFLICT: 'conflict',
  ARTICLE_AUDIENCE_UNCLEAR: 'unclear',
  ARTICLE_AUDIENCE_NOT_DECLARED: 'not_declared',
}

/**
 * 把后端的 errorCode + message 翻译成「标题 + 该改哪一项」。
 *
 * 认不出的码一律归 unknown：此时只显示后端原文，不编造用户动作。
 */
export function explainAudienceError(
  errorCode?: string | null,
  message?: string | null,
): AudienceErrorHint & { message: string } {
  const code = String(errorCode || '').trim()
  const text = String(message || '').trim()
  const kind = CODE_TO_KIND[code]
  if (!kind) {
    return { kind: 'unknown', title: '生成失败', hint: '', message: text || '操作失败' }
  }
  return { ...HINTS[kind], message: text }
}

/** 弹窗里最终展示的一行文字：有原文时附在后面，便于核对具体人群。 */
export function formatAudienceError(hint: AudienceErrorHint & { message: string }): string {
  if (hint.kind === 'unknown') return hint.message
  return hint.message ? `${hint.title}：${hint.hint}（${hint.message}）` : `${hint.title}：${hint.hint}`
}
