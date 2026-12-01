<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch, nextTick } from 'vue'
import { api } from '@/api'
import { session, createGen, toast } from '../store'
import TaskCard from '../components/TaskCard.vue'
import WriteProposal from '../components/WriteProposal.vue'
import FormSwitch from '../components/FormSwitch.vue'
import { renderMd } from '../md'
import { executionHint, type ExecutionState } from '@/types/execution'

type Msg = {
  id: number
  role: 'me' | 'ai'
  text: string
  streaming?: boolean
  error?: string
  traceId?: string
  question?: string
  feedback?: 'up' | 'down'
  citations?: Array<{ source?: string; category?: string; snippet?: string; score?: number; score_kind?: string }>
  taskCard?: any
  writeProposal?: any
  /** 后端 thinking 事件带来的提示文案 */
  hint?: string
  /** 开始时间戳：用于显示已等待秒数 */
  startedAt?: number
  /**
   * 这条回答的执行状态（正常 / 基础规则回答）。
   * **绑在消息上**，不是全局变量 —— 否则并发时会被后一条覆盖，
   * 切会话也会串，历史里更看不出当时是哪种执行方式。
   */
  execution?: ExecutionState
}

let seq = 0
const msgs = reactive<Msg[]>([])
// 每 500ms 推进一次，供「已等待 N 秒」使用；只在有流式消息时才跑
const tick = ref(Date.now())
let tickTimer: any = null
function ensureTicker() {
  if (tickTimer) return
  tickTimer = setInterval(() => {
    tick.value = Date.now()
    if (!msgs.some(m => m.streaming)) {
      clearInterval(tickTimer)
      tickTimer = null
    }
  }, 500)
}
const input = ref('')
const boxRef = ref<HTMLElement | null>(null)
// 多形态并行时会有多个流，单个 aborter 会丢掉前面几个的句柄
const aborters: Array<{ abort: () => void }> = []

const QUICK = ['分析我的营养', '这周运动够吗', '帮我出一份控糖午餐', '我今天吃了什么']

// 形态 → 后端能力名（hint 只接受这几个 + qa）
const FORM_CAP: Record<string, string> = {
  qa: 'qa', diet: 'diet', food_recommend: 'food_recommend', exercise: 'exercise'
}
const FORM_LABEL: Record<string, string> = {
  qa: '科普解释', diet: '一日膳食', food_recommend: '菜谱推荐', exercise: '运动方案'
}

/** 只在最后一条 AI 回答下挂形态切换条，避免每屏都是按钮 */
const lastAiId = computed(() => {
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].role === 'ai') return msgs[i].id
  }
  return 0
})

/**
 * 流式等待时的提示。
 * 原来固定显示「正在生成…」，20 秒里一个字都不变；现在优先用后端
 * thinking 文案，并补一个已等待秒数——长等待时用户能判断是继续等还是中断。
 */
function streamHint(m: Msg) {
  const base = m.hint || '正在生成…'
  const sec = m.startedAt ? Math.floor((tick.value - m.startedAt) / 1000) : 0
  return sec >= 3 ? `${base}（已等待 ${sec} 秒）` : base
}

function scrollToEnd() {
  nextTick(() => {
    const el = boxRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

function send(text?: string) {
  const q = (text ?? input.value).trim()
  if (!q) return
  if (msgs.some(m => m.streaming)) {
    toast('上一条还在生成，可先中断')
    return
  }
  input.value = ''
  msgs.push({ id: ++seq, role: 'me', text: q })
  askOne(q)
}

/**
 * 发起一次生成（不推用户气泡）。
 * ``hint`` 用于「换个形式」：``{capability, force:true}`` 让后端跳过能力判定，
 * 直接按用户选的形态产出 —— 同一句话可以有多种正确形态，选择权给用户。
 */
function askOne(q: string, hint?: Record<string, any>) {
  const ai = reactive<Msg>({ id: ++seq, role: 'ai', text: '', streaming: true,
                             question: q, startedAt: Date.now() })
  msgs.push(ai)
  ensureTicker()
  scrollToEnd()

  try {
    const handle = api.ai.consultStream(q, {
      onThinking: (msg?: string) => {
        if (msg) ai.hint = msg
        scrollToEnd()
      },
      onDelta: (c: string) => {
        ai.text += c
        scrollToEnd()
      },
      onTrace: (t: string) => { ai.traceId = t },
      onDone: (payload: any) => {
        // 执行状态挂在**这条消息**上（不是全局），历史里重新渲染也能看到
        if (payload?.execution && typeof payload.execution === 'object') {
          ai.execution = payload.execution as ExecutionState
        }
        ai.streaming = false
        if (!ai.text) ai.text = payload?.response || '（AI 返回为空）'
        session.lastAnswer = ai.text
        session.lastQuestion = q
        session.lastTrace = ai.traceId || ''
        ai.citations = Array.isArray(payload?.citations) ? payload.citations : []
        session.lastCitations = ai.citations || []
        if (payload?.task_card) ai.taskCard = payload.task_card
        if (payload?.write_proposal) ai.writeProposal = { ...payload.write_proposal, state: 'pending' }
        // 落库到服务端回滚门（type=artifact），画布据此展示版本链
        createGen(q, ai.text, ai.traceId || '').catch((e: any) => {
          toast('工件落库失败：' + (e?.message || '未知错误'))
        })
        scrollToEnd()
      },
      onError: (message: string) => {
        ai.streaming = false
        ai.error = message || '生成失败'
      }
    }, { capability_hint: hint || null })
    aborters.push(handle)
  } catch (e: any) {
    ai.streaming = false
    ai.error = e?.message || '请求失败'
  }
}

/** 用户选定形态：单选取一个，多选并行发起（总耗时≈最慢那个，不是 N 倍） */
function pickForms(forms: string[]) {
  const lastUser = [...msgs].reverse().find(m => m.role === 'me')
  const q = (lastUser?.text || '').trim()
  if (!q || !forms.length) return
  const labels = forms.map(f => FORM_LABEL[f] || f).join('、')
  msgs.push({ id: ++seq, role: 'me', text: `换个形式：${labels}` })
  for (const f of forms) {
    askOne(q, { capability: FORM_CAP[f] || f, force: true })
  }
}

function abort() {
  while (aborters.length) {
    try { aborters.pop()?.abort() } catch { /* ignore */ }
  }
  const last = msgs[msgs.length - 1]
  if (last && last.streaming) {
    last.streaming = false
    if (!last.text) last.error = '已中断'
    toast('已中断生成')
  }
}

async function feedback(m: Msg, rating: 'up' | 'down') {
  if (m.feedback) return
  try {
    await api.ai.submitFeedback({
      trace_id: m.traceId || session.lastTrace,
      rating,
      question: m.question,
      answer: m.text
    })
    m.feedback = rating
    toast(rating === 'up' ? '已记入好评样本（进 few-shot 池）' : '已记入 badcase（回流评测集）')
  } catch (e: any) {
    toast('反馈失败：' + (e?.message || '未知错误'))
  }
}

function openCite(m: Msg) {
  session.lastCitations = m.citations || []
  session.lastTrace = m.traceId || session.lastTrace
  session.lastAnswer = m.text
  session.lastQuestion = m.question || session.lastQuestion
  session.drawer = 'cite'
}

watch(() => session.chatPrefill, v => {
  if (v) {
    input.value = v
    session.chatPrefill = ''
  }
})

onMounted(() => {
  if (!msgs.length) {
    msgs.push({
      id: ++seq,
      role: 'ai',
      text: '我是你的营养助手。可以直接问我，也可以让我生成/修改工件 —— 每次生成都会在「工件」里留下一个可回滚的版本。'
    })
  }
  // 仅开发态：?ask=xxx 自动发问（便于联调与截图）
  if (import.meta.env.DEV) {
    const ask = new URLSearchParams(location.search).get('ask')
    if (ask) send(ask)
  }
})
</script>

<template>
  <div class="chat">
    <div ref="boxRef" class="msgs">
      <div v-for="m in msgs" :key="m.id" class="m" :class="m.role">
        <template v-if="m.role === 'ai'">
          <div class="tag" v-if="m.streaming">{{ streamHint(m) }}</div>
          <div class="tag" v-else-if="!m.error">
            {{ executionHint(m.execution) ? '基础规则回答' : 'AI 回答' }}
          </div>
          <div v-if="m.streaming" class="txt">{{ m.text }}<span class="caret"></span></div>
          <div v-else class="txt md" v-html="renderMd(m.text)"></div>
          <div v-if="!m.streaming && executionHint(m.execution)" class="exec-hint">
            {{ executionHint(m.execution) }}
          </div>
          <div v-if="m.error" class="err">{{ m.error }}</div>
          <TaskCard v-if="!m.streaming && m.taskCard" :card="m.taskCard" @edit="send('帮我改一下这个任务卡')" />
          <WriteProposal v-if="!m.streaming && m.writeProposal" :proposal="m.writeProposal" />
          <template v-if="!m.streaming && !m.error && m.text && m.question">
            <div class="disc">以上仅为营养参考，有基础疾病请遵医嘱。</div>
            <span class="cite" @click="openCite(m)">
              {{ m.citations && m.citations.length ? '依据 ' + m.citations.length + ' 条' : 'trace ' + ((m.traceId || '').slice(0, 8) || '—') }}
            </span>
            <div class="fb">
              <button :class="{ on: m.feedback === 'up' }" @click="feedback(m, 'up')">👍 有用</button>
              <button :class="{ on: m.feedback === 'down' }" @click="feedback(m, 'down')">👎 不准</button>
            </div>
            <FormSwitch v-if="m.id === lastAiId && !m.streaming && !m.error" @pick="pickForms" />
          </template>
        </template>
        <template v-else>{{ m.text }}</template>
      </div>
    </div>

    <div class="composer">
      <div class="chips">
        <span class="lbl">一句话就能做：</span>
        <button v-for="q in QUICK" :key="q" @click="send(q)">{{ q }}</button>
      </div>
      <div class="in-row">
        <input
          v-model="input"
          placeholder="说一句话，AI 自己决定用哪个能力…"
          aria-label="向 AI 提问"
          @keyup.enter="send()"
        />
        <button v-if="msgs.some(m => m.streaming)" class="btn" @click="abort">中断</button>
        <button class="send" :disabled="msgs.some(m => m.streaming)" @click="send()">发送</button>
      </div>
    </div>
  </div>
</template>
