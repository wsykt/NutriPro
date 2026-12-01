<script setup lang="ts">
import { onMounted, ref, computed } from 'vue'
import { api } from '@/api'
import { getToken, setToken, setCurrentUserId } from '@/utils/storage'
import { session, toast, toastState } from './store'
import TodayView from './views/TodayView.vue'
import ChatView from './views/ChatView.vue'
import CanvasView from './views/CanvasView.vue'
import MemoryDrawer from './components/MemoryDrawer.vue'

const META: Record<string, [string, string]> = {
  today: ['今日', 'AI 主动产出：提醒 / 记忆 / 待确认'],
  chat: ['对话', '流式回答 · 可中断 · 每条可反馈'],
  canvas: ['工件', '每次生成落一个版本 · 可回滚']
}

const username = ref('admin')
const password = ref('admin123')
const loginError = ref('')
const loggingIn = ref(false)
const theme = ref<'light' | 'dark'>('light')

const title = computed(() => META[session.view][0])
const subtitle = computed(() => META[session.view][1])

function decodeJwt(token: string): any {
  try {
    const raw = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
    const padded = raw + '='.repeat((4 - (raw.length % 4)) % 4)
    return JSON.parse(decodeURIComponent(escape(atob(padded))))
  } catch {
    return null
  }
}

function restore() {
  const token = getToken()
  if (!token) return
  const payload = decodeJwt(token)
  if (!payload) return
  session.user = {
    userId: Number(payload.sub) || 0,
    username: payload.username || '用户'
  }
}

async function doLogin() {
  loginError.value = ''
  loggingIn.value = true
  try {
    const res: any = await api.auth.login({ username: username.value.trim(), password: password.value })
    setToken(res.access_token)
    setCurrentUserId(res.user_id ?? null)
    session.user = { userId: res.user_id ?? 0, username: res.username || username.value }
    toast('已登录：' + session.user.username)
  } catch (e: any) {
    loginError.value = e?.message || '登录失败'
  } finally {
    loggingIn.value = false
  }
}

function logout() {
  session.user = null
  session.gens = []
  session.currentId = ''
  session.viewingId = ''
  try { localStorage.removeItem('health_token') } catch { /* ignore */ }
  location.reload()
}

function toggleTheme() {
  theme.value = theme.value === 'dark' ? 'light' : 'dark'
  document.documentElement.dataset.theme = theme.value
}

onMounted(() => {
  // 仅开发态：支持 ?token=<jwt>&view=chat 直接进入（便于本地联调与截图）；
  // 生产构建里 import.meta.env.DEV 为 false，整段被摇掉。
  if (import.meta.env.DEV) {
    const q = new URLSearchParams(location.search)
    const t = q.get('token')
    if (t) setToken(t)
    const v = q.get('view')
    if (v === 'chat' || v === 'canvas' || v === 'today') session.view = v
  }
  restore()
  const prefersDark = window.matchMedia?.('(prefers-color-scheme: dark)').matches
  theme.value = prefersDark ? 'dark' : 'light'
  document.documentElement.dataset.theme = theme.value
})
</script>

<template>
  <!-- ================= 登录 ================= -->
  <div v-if="!session.user">
    <div class="login">
      <h2>NutriPro</h2>
      <p>AI 原生工作台 · 用真实账号登录</p>
      <div class="field">
        <label for="u">用户名</label>
        <input id="u" v-model="username" autocomplete="username" @keyup.enter="doLogin" />
      </div>
      <div class="field">
        <label for="p">密码</label>
        <input id="p" v-model="password" type="password" autocomplete="current-password" @keyup.enter="doLogin" />
      </div>
      <button class="wide" :disabled="loggingIn" @click="doLogin">
        {{ loggingIn ? '登录中…' : '登录' }}
      </button>
      <div v-if="loginError" class="err">{{ loginError }}</div>
      <p style="margin-top:14px">演示账号 admin / admin123（由后端 DataInitializer 创建）</p>
    </div>
  </div>

  <!-- ================= 工作台 ================= -->
  <div v-else class="app">
    <aside class="rail">
      <div class="brand">
        <div class="mark">N</div>
        <div><div class="bname">NutriPro</div><div class="bsub">AI 原生工作台</div></div>
      </div>
      <nav class="nav">
        <button :class="{ on: session.view === 'today' }" @click="session.view = 'today'">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 6h16M4 12h11M4 18h7"/></svg>
          <span>今日</span>
        </button>
        <button :class="{ on: session.view === 'chat' }" @click="session.view = 'chat'">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M20 12a7.5 7.5 0 0 1-7.5 7.5H7L3.5 22l1.2-3.9A7.5 7.5 0 1 1 20 12Z"/><path d="M9 11.5h6M9 8.5h4"/></svg>
          <span>对话</span>
        </button>
        <button :class="{ on: session.view === 'canvas' }" @click="session.view = 'canvas'">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9 4.5v15"/></svg>
          <span>工件</span>
        </button>
      </nav>
      <div class="rail-label">上下文</div>
      <div class="rail-foot">
        <div class="mini"><span class="dot"></span><span>已连后端 8082</span></div>
        <button class="nav" style="display:flex;flex-direction:row;gap:9px;align-items:center;padding:8px 9px;border-radius:10px;color:var(--text-2);width:100%;text-align:left;font-size:13px" @click="session.drawer = 'mem'">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 4a4 4 0 0 1 4 4v1a3 3 0 0 1 0 6v1a4 4 0 0 1-8 0v-1a3 3 0 0 1 0-6V8a4 4 0 0 1 4-4Z"/></svg>
          <span>记忆</span>
        </button>
        <button class="nav" style="display:flex;flex-direction:row;gap:9px;align-items:center;padding:8px 9px;border-radius:10px;color:var(--text-3);width:100%;text-align:left;font-size:13px" @click="toggleTheme">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="12" r="3.6"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6 7 7M17 17l1.4 1.4M18.4 5.6 17 7M7 17l-1.4 1.4"/></svg>
          <span>外观</span>
        </button>
        <button class="mini" style="width:100%;text-align:left" title="退出登录" @click="logout">
          <span class="ava">{{ session.user.username.slice(0, 1) }}</span>
          <span>{{ session.user.username }} · 退出</span>
        </button>
      </div>
    </aside>

    <main class="main">
      <div class="topbar">
        <div>
          <h1>{{ title }}</h1>
          <div class="sub">{{ subtitle }}</div>
        </div>
        <div class="spacer"></div>
        <button class="icon-btn" title="记忆与依据" @click="session.drawer = 'cite'">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 5h16M4 12h16M4 19h10"/></svg>
        </button>
      </div>

      <div class="body" :class="{ 'no-scroll': session.view === 'chat' }">
        <TodayView v-if="session.view === 'today'" />
        <ChatView v-else-if="session.view === 'chat'" />
        <CanvasView v-else />
      </div>
    </main>

    <MemoryDrawer />

    <div class="toast" :class="{ on: !!toastState.text }" role="status" aria-live="polite">{{ toastState.text }}</div>
  </div>
</template>

<style>
.body.no-scroll{overflow:hidden}
</style>
