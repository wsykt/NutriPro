import { computed, ref } from 'vue'

/**
 * 浏览器语音识别（Web Speech API）共用封装（D2）。
 *
 * 背景：AiConsult.vue（聊天侧语音意图）与 FoodInput.vue（饮食语音录入）
 * 各自写了一份 SpeechRecognition 逻辑，两份都在做同一件事——
 * 能力检测 / 安全上下文检查 / 生命周期管理 / 失败降级提示，
 * 但文案与边界处理已经出现分叉（一个检查了 start() 抛异常、一个没有）。
 *
 * 收口原则：
 * - 只做"听得准"，**不做语义理解**（意图分析在服务端：语音走 Ollama、
 *   食物解析走 /ai/voice/parse），composable 不关心识别后的业务；
 * - 不支持 / 非安全上下文 / start 抛异常，一律给可行动文案，绝不静默无反应；
 * - 组件仍各自决定"识别结果怎么用"（onResult 回调）。
 */

export interface UseSpeechRecognitionOptions {
  /** 识别到最终文本时回调（可以是 async —— 内部已 fire-and-forget 包裹） */
  onResult: (transcript: string) => void | Promise<void>
  /** 失败/不支持时的提示回调（组件决定展示在哪：提示条 or 错误行） */
  onError?: (message: string) => void
  /** 开始聆听 */
  onStart?: () => void
  /** 停止聆听（无论成功失败） */
  onEnd?: () => void
  lang?: string
}

const DEFAULT_LANG = 'zh-CN'

const MSG = {
  unsupported: '当前浏览器不支持语音识别（SpeechRecognition 仅 Chrome / Edge 支持），请更换浏览器或直接输入文字',
  insecure: '语音识别需要安全连接：请用 http://localhost:5173 访问本页面（当前非 localhost，麦克风不可用），或直接输入文字',
  init: '语音识别初始化失败，请更换浏览器或直接输入文字',
  failed: '语音识别失败（未检测到声音或浏览器无麦克风权限），请重试或直接输入文字',
  cantStart: '无法开启麦克风（可能被系统拦截或环境不支持），请检查浏览器麦克风权限或直接输入文字',
}

export function useSpeechRecognition(options: UseSpeechRecognitionOptions) {
  const isRecording = ref(false)
  const lastError = ref('')
  /** 浏览器是否支持（仅 Chrome/Edge 提供） */
  const supported = computed(
    () => typeof window !== 'undefined'
      && !!((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition))
  /** 是否处于安全上下文（https 或 localhost）——非安全环境下麦克风静默不可用 */
  const secure = computed(() => typeof window !== 'undefined' && window.isSecureContext === true)

  let active: any = null

  const emitError = (msg: string) => {
    lastError.value = msg
    options.onError?.(msg)
  }

  const stop = () => {
    if (active) {
      try { active.stop() } catch { /* ignore */ }
      try { active.abort() } catch { /* ignore */ }
      active = null
    }
    if (isRecording.value) {
      isRecording.value = false
      options.onEnd?.()
    }
  }

  const start = () => {
    if (isRecording.value) return
    lastError.value = ''
    if (!supported.value) { emitError(MSG.unsupported); return }
    if (!secure.value) { emitError(MSG.insecure); return }
    // 上一次实例未释放就 start 会抛 InvalidStateError
    if (active) { try { active.abort() } catch { /* ignore */ } active = null }

    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
    let recognition: any
    try {
      recognition = new SR()
    } catch {
      emitError(MSG.init)
      return
    }
    active = recognition
    recognition.lang = options.lang || DEFAULT_LANG
    recognition.continuous = false
    recognition.interimResults = false

    recognition.onstart = () => { isRecording.value = true; options.onStart?.() }
    recognition.onend = () => {
      if (isRecording.value) { isRecording.value = false; options.onEnd?.() }
    }
    recognition.onerror = () => {
      isRecording.value = false
      active = null
      options.onEnd?.()
      emitError(MSG.failed)
    }
    recognition.onresult = (ev: any) => {
      const transcript = String(ev?.results?.[0]?.[0]?.transcript || '').trim()
      if (!transcript) return
      isRecording.value = false
      options.onEnd?.()
      try {
        const r = options.onResult(transcript)
        if (r && typeof (r as any).catch === 'function') {
          // 回调是 async：内部异常不得冒泡成未捕获 Promise（否则页面静默无反应）
          ;(r as Promise<void>).catch(() => emitError(MSG.failed))
        }
      } catch {
        emitError(MSG.failed)
      }
    }

    try {
      recognition.start()
    } catch {
      isRecording.value = false
      active = null
      emitError(MSG.cantStart)
    }
  }

  const toggle = () => { isRecording.value ? stop() : start() }

  return { isRecording, supported, secure, lastError, start, stop, toggle }
}

export default useSpeechRecognition
