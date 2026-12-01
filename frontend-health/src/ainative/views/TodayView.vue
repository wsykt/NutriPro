<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '@/api'
import { session, toast } from '../store'

const loading = ref(true)
const busy = ref('')
const enabled = ref(false)
const optInRequired = ref(true)
const optIn = ref(false)
const notifications = ref<any[]>([])
const memories = ref<any[]>([])
const candidates = ref<any[]>([])
const editingCandidate = ref('')
const candidateDraft = ref('')
const taskCards = ref<any[]>([])
const loadError = ref('')

async function loadProactive(force = false) {
  try {
    const data: any = await api.ai.proactiveNotifications(force)
    enabled.value = !!data?.enabled
    optInRequired.value = data?.opt_in_required !== false
    optIn.value = !!data?.opt_in
    notifications.value = Array.isArray(data?.notifications) ? data.notifications : []
  } catch (e: any) {
    loadError.value = e?.message || '主动提醒拉取失败'
  }
}

/** 任务卡在 AI 侧以 type=task_card 的生成物落库，content 是 JSON 字符串 */
async function loadTaskCards() {
  try {
    const data: any = await api.ai.generations({ type: 'task_card', limit: 20 })
    taskCards.value = (data?.items || [])
      // 生成物本身 active，但任务卡内部状态可能是 cancelled —— 已取消的不该再占位
      .filter((g: any) => g.status === 'active')
      .map((g: any) => {
        try { return JSON.parse(g.content) } catch { return null }
      })
      .filter((c: any) => c && c.status !== 'cancelled')
  } catch {
    taskCards.value = []
  }
}

async function loadMemory() {
  try {
    const data: any = await api.ai.memoryList({ status: 'active' })
    memories.value = Array.isArray(data?.memories) ? data.memories : []
  } catch {
    memories.value = []
  }
  try {
    const data: any = await api.ai.memoryCandidates('pending')
    candidates.value = Array.isArray(data?.candidates) ? data.candidates : []
  } catch {
    candidates.value = []
  }
}

async function confirmCandidate(c: any, content?: string) {
  if (!c?.id || busy.value) return
  busy.value = c.id
  try {
    await api.ai.memoryCandidateConfirm(c.id, content ? { content } : undefined)
    candidates.value = candidates.value.filter(x => x.id !== c.id)
    editingCandidate.value = ''
    candidateDraft.value = ''
    await loadMemory()
    toast('已记住（下一条回答即生效）')
  } catch (e: any) {
    toast('记住失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = ''
  }
}

async function rejectCandidate(c: any) {
  if (!c?.id || busy.value) return
  busy.value = c.id
  try {
    await api.ai.memoryCandidateReject(c.id, '用户忽略')
    candidates.value = candidates.value.filter(x => x.id !== c.id)
    toast('已忽略（保留审计，不会写入记忆）')
  } catch (e: any) {
    toast('忽略失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = ''
  }
}

function editCandidate(c: any) {
  editingCandidate.value = c.id
  candidateDraft.value = String(c.content || '')
}


/** 任务编号缩写：抽屉/卡片只需看出"来自哪次任务"。 */
function shortId(id?: string): string {
  const s = String(id || '')
  return s.length > 10 ? `${s.slice(0, 6)}…${s.slice(-4)}` : s
}


async function enableProactive() {
  busy.value = 'optin'
  try {
    await api.ai.proactiveOptIn(true)
    optIn.value = true
    await loadProactive(true)
    toast('已开启主动提醒')
  } catch (e: any) {
    toast('开启失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = ''
  }
}

async function dismiss(n: any) {
  busy.value = n.notification_id
  try {
    await api.ai.proactiveAction(n.notification_id, 'dismiss')
    notifications.value = notifications.value.filter(x => x.notification_id !== n.notification_id)
    toast('已忽略（今天不再重复推送）')
  } catch (e: any) {
    toast('操作失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = ''
  }
}

async function disableRule(n: any) {
  busy.value = n.notification_id
  try {
    await api.ai.proactiveRulePref(n.rule_id, false)
    notifications.value = notifications.value.filter(x => x.notification_id !== n.notification_id)
    toast('已关闭此类提醒，之后不再推送')
  } catch (e: any) {
    toast('关闭失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = ''
  }
}

async function recall(n: any) {
  busy.value = n.notification_id
  try {
    await api.ai.proactiveAction(n.notification_id, 'recall', '用户撤回')
    notifications.value = notifications.value.filter(x => x.notification_id !== n.notification_id)
    toast('已撤回（服务端记为 recall）')
  } catch (e: any) {
    toast('撤回失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = ''
  }
}

async function retire(m: any) {
  const id = m.id || m.memory_id
  try {
    await api.ai.memoryRetire(id)
    memories.value = memories.value.filter(x => (x.id || x.memory_id) !== id)
    toast('已退役，不再注入上下文')
  } catch (e: any) {
    toast('退役失败：' + (e?.message || '未知错误'))
  }
}

function goChatEdit() {
  session.chatPrefill = '我想调整一下任务卡：'
  session.view = 'chat'
}

function askMore(n: any) {
  session.chatPrefill = `关于这条提醒，我想再问一下：${n.content}`
  session.view = 'chat'
}

onMounted(async () => {
  await Promise.all([loadProactive(true), loadMemory(), loadTaskCards()])
  loading.value = false
})
</script>

<template>
  <div class="page">
    <div v-if="loading" class="empty">正在向 AI 拉取今日上下文…</div>

    <template v-else>
      <div v-if="loadError" class="card" style="border-left:3px solid var(--danger);margin-bottom:12px">
        <div class="c-text">主动提醒拉取失败：{{ loadError }}</div>
        <div class="acts"><button class="btn" @click="loadProactive(true)">重试</button></div>
      </div>

      <!-- opt-in：主动触达必须先经用户同意 -->
      <div v-if="optInRequired && !optIn" class="card" style="border-left:3px solid var(--accent);margin-bottom:12px">
        <div class="c-head"><span class="c-kind">需要你同意</span></div>
        <div class="c-title">开启「主动提醒」</div>
        <div class="c-text">开启后，AI 会结合你的饮食、运动与体征数据主动给出提示（每日最多 2 条，可随时关闭，每条都能撤回）。</div>
        <div class="acts">
          <button class="btn primary" :disabled="busy === 'optin'" @click="enableProactive">
            {{ busy === 'optin' ? '开启中…' : '开启' }}
          </button>
          <button class="btn ghost" @click="optInRequired = false">先不要</button>
        </div>
      </div>

      <div v-if="!enabled" class="empty">主动提醒已在服务端关闭（PROACTIVE_ENABLED=false），此处不会产生推送。</div>

      <template v-else-if="optIn">
        <div v-if="!notifications.length" class="empty">
          今天没有需要提醒的事 —— AI 会在检测到值得说的事时主动出现。
        </div>

        <div
          v-for="n in notifications"
          :key="n.notification_id"
          class="card"
          style="border-left:3px solid var(--accent);margin-bottom:12px"
        >
          <div class="c-head">
            <span class="c-kind">主动提醒</span>
            <span class="badge" :class="n.severity === 'warn' ? 'warn' : 'ok'">{{ n.rule_id || 'rule' }}</span>
          </div>
          <div class="c-title">{{ n.title }}</div>
          <div class="c-text">{{ n.content }}</div>
          <div class="why">生成于 {{ n.delivered_at }} · 可随时撤回</div>
          <div class="acts">
            <button class="btn" :disabled="busy === n.notification_id" @click="dismiss(n)">知道了</button>
            <button class="btn ghost" :disabled="busy === n.notification_id" @click="disableRule(n)">不再提醒此类</button>
            <button class="btn ghost" :disabled="busy === n.notification_id" @click="recall(n)">撤回</button>
            <button class="btn ghost" @click="askMore(n)">继续问</button>
          </div>
        </div>
      </template>

      <!-- 任务卡：多轮任务（订计划/改卡/取消）由服务端持久化 -->
      <div v-if="taskCards.length" class="sec">任务 <span class="badge">{{ taskCards.length }}</span></div>
      <div v-for="(c, i) in taskCards" :key="i" class="card task" style="margin-bottom:10px">
        <div class="c-head">
          <span class="c-kind">任务卡</span>
          <span class="badge ok">{{ c.status || 'active' }}</span>
          <span v-if="c.version" class="badge v">v{{ c.version }}</span>
        </div>
        <div class="c-title">{{ c.title || '多轮任务' }}</div>
        <div class="c-text" v-if="c.note">{{ c.note }}</div>
        <div v-if="(c.items || []).length" class="slots">
          <div v-for="it in c.items" :key="it.key" class="slot" :class="{ done: it.done }">
            <span>{{ it.key }}</span><b>{{ it.done ? '已排' : '待排' }}</b>
          </div>
        </div>
        <div class="acts">
          <button class="btn primary" @click="goChatEdit">改任务</button>
          <button class="btn ghost" @click="goChatEdit">取消</button>
        </div>
      </div>

      <!-- 待确认候选：抽取只入 pending，记住后才成为记忆事实 -->
      <template v-if="candidates.length">
        <div class="sec">
          待确认
          <span class="badge">{{ candidates.length }}</span>
        </div>
        <div v-for="c in candidates" :key="c.id" class="card" style="margin-bottom:8px;padding:11px 14px;border-left:3px solid var(--accent)">
          <div class="c-head">
            <span class="c-kind">{{ c.kind }}</span>
            <span v-if="c.origin_turn_seq" class="badge">来自 #{{ c.origin_turn_seq }}</span>
            <span v-if="c.origin_run_id" class="badge" :title="c.origin_run_id">任务 {{ shortId(c.origin_run_id) }}</span>
          </div>
          <template v-if="editingCandidate === c.id">
            <input v-model="candidateDraft" maxlength="40" style="width:100%;height:32px;margin-top:6px" />
            <div class="acts">
              <button class="btn primary" :disabled="busy === c.id" @click="confirmCandidate(c, candidateDraft.trim())">保存并记住</button>
              <button class="btn ghost" @click="editingCandidate = ''">取消</button>
            </div>
          </template>
          <template v-else>
            <div class="c-text">{{ c.content }}</div>
            <div class="why" v-if="c.source_text">依据：{{ c.source_text }}</div>
            <div class="acts">
              <button class="btn primary" :disabled="busy === c.id" @click="confirmCandidate(c)">记住</button>
              <button class="btn" :disabled="busy === c.id" @click="editCandidate(c)">编辑</button>
              <button class="btn ghost" :disabled="busy === c.id" @click="rejectCandidate(c)">忽略</button>
            </div>
          </template>
        </div>
      </template>

      <!-- 记忆：AI 记得什么，用户能看见也能改 -->
      <div class="sec">
        记忆
        <span class="badge">{{ memories.length }}</span>
        <div class="spacer"></div>
        <button class="btn ghost" @click="session.drawer = 'mem'">管理</button>
      </div>

      <div v-if="!memories.length" class="empty">还没有记忆 —— 对话里提到偏好/约束后，AI 会自动抽取。</div>
      <div v-for="m in memories.slice(0, 4)" :key="m.id || m.memory_id" class="card" style="margin-bottom:8px;padding:11px 14px">
        <div class="c-text">{{ m.content }}</div>
        <div class="why">
          <span>{{ m.kind }}</span><span>·</span><span>{{ (m.created_at || '').slice(0, 10) }}</span>
          <button class="btn ghost" style="margin-left:auto" @click="retire(m)">记错了</button>
        </div>
      </div>

      <div class="hint" style="margin-top:18px">
        这一页的数据全部来自真实接口：<code>/api/ai/proactive/notifications</code> 与 <code>/api/ai/memory</code>。
      </div>
    </template>
  </div>
</template>
