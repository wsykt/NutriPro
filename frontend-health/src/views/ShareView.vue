<template>
  <div class="amber-auth share-page">
    <header class="amber-top-nav">
      <router-link to="/" class="amber-brand">
        <span class="amber-brand-name">
          <span class="amber-brand-fallback">NutriPro</span>
        </span>
      </router-link>
      <span class="share-nav-tip">只读分享</span>
    </header>

    <main class="share-stage">
      <div class="share-card">
        <p class="share-eyebrow">Shared Health Record</p>
        <h1 class="share-title">健康数据分享</h1>

        <p v-if="loading" class="share-hint">正在读取…</p>

        <template v-else-if="error">
          <div class="share-error">
            <p class="share-error-title">链接不可用</p>
            <p class="share-error-msg">{{ error }}</p>
            <p class="share-error-tip">
              分享链接可能已过期、已被创建者撤销，或地址不完整。
              需要时请向对方重新索取。
            </p>
          </div>
        </template>

        <template v-else-if="data">
          <div class="share-notice">
            <span class="share-notice-dot"></span>
            本页为只读分享，包含敏感健康信息，请勿转发给无关人员
          </div>

          <section v-if="profile" class="share-block">
            <h2 class="share-block-title">基本信息</h2>
            <dl class="share-dl">
              <div><dt>称呼</dt><dd>{{ profile.display_name }}</dd></div>
              <div><dt>性别</dt><dd>{{ profile.gender || '—' }}</dd></div>
              <div><dt>年龄段</dt><dd>{{ profile.age_band }}</dd></div>
              <div><dt>人群</dt><dd>{{ profile.crowd_type || '—' }}</dd></div>
              <div v-if="profile.allergic_foods"><dt>过敏食物</dt><dd class="warn">{{ profile.allergic_foods }}</dd></div>
              <div v-if="profile.dietary_restrictions"><dt>饮食禁忌</dt><dd class="warn">{{ profile.dietary_restrictions }}</dd></div>
            </dl>
          </section>

          <section v-if="metrics" class="share-block">
            <h2 class="share-block-title">身体指标</h2>
            <dl class="share-dl">
              <div><dt>身高</dt><dd>{{ metrics.height_cm ?? '—' }} cm</dd></div>
              <div><dt>体重</dt><dd>{{ metrics.weight_kg ?? '—' }} kg</dd></div>
              <div><dt>BMI</dt><dd>{{ metrics.bmi ?? '—' }}</dd></div>
            </dl>
          </section>

          <section v-if="exercise" class="share-block">
            <h2 class="share-block-title">运动汇总（近 {{ exercise.window_days }} 天）</h2>
            <dl class="share-dl">
              <div><dt>运动次数</dt><dd>{{ exercise.sessions }} 次</dd></div>
              <div><dt>累计时长</dt><dd>{{ exercise.total_minutes }} 分钟</dd></div>
            </dl>
          </section>

          <p class="share-foot">
            有效期至 {{ formatExpiry(expiresAt) }} · 创建者可随时撤销
          </p>
        </template>
      </div>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '@/api'

const loading = ref(true)
const error = ref('')
const data = ref<any>(null)
const expiresAt = ref('')

const profile = computed(() => data.value?.data?.profile || null)
const metrics = computed(() => data.value?.data?.body_metrics || null)
const exercise = computed(() => data.value?.data?.exercise_summary || null)

function readToken(): string {
  const hash = window.location.hash || ''
  const q = hash.indexOf('?')
  const search = q >= 0 ? hash.slice(q + 1) : window.location.search.replace(/^\?/, '')
  const params = new URLSearchParams(search)
  return params.get('token') || ''
}

function formatExpiry(v: string): string {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  return d.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  })
}

onMounted(async () => {
  const token = readToken()
  if (!token) {
    error.value = '缺少分享令牌'
    loading.value = false
    return
  }
  try {
    const out = await api.share.view(token)
    data.value = out
    expiresAt.value = out?.expires_at || ''
  } catch (e: any) {
    error.value = e?.message || '分享链接不可用'
  } finally {
    loading.value = false
  }
})
</script>

<style scoped>
.share-page { background: var(--color-bg, #FBF7F0); min-height: 100vh; }
.share-nav-tip { font-size: 12px; color: #8C7A5E; letter-spacing: .08em; }
.share-stage { max-width: 640px; margin: 0 auto; padding: 32px 20px 64px; }
.share-card {
  background: #fff; border: 1px solid #E8DCC8; border-radius: 16px;
  padding: 28px 26px; box-shadow: 0 1px 0 rgba(0, 0, 0, .02);
}
.share-eyebrow { margin: 0 0 6px; font-size: 11px; letter-spacing: .16em; color: #B08D57; text-transform: uppercase; }
.share-title { margin: 0 0 18px; font-size: 22px; font-weight: 500; color: #2C2C2A; }
.share-hint { color: #8C7A5E; font-size: 13px; }
.share-notice {
  display: flex; align-items: center; gap: 8px; margin-bottom: 18px;
  padding: 9px 12px; border-radius: 10px; background: #FAEEDA;
  color: #854F0B; font-size: 12px; line-height: 1.5;
}
.share-notice-dot { width: 6px; height: 6px; border-radius: 50%; background: #BA7517; flex-shrink: 0; }
.share-block { margin-bottom: 20px; }
.share-block-title { margin: 0 0 10px; font-size: 13px; font-weight: 500; color: #5F5E5A; letter-spacing: .04em; }
.share-dl { margin: 0; display: grid; gap: 8px; }
.share-dl > div { display: flex; gap: 10px; font-size: 14px; }
.share-dl dt { width: 84px; flex-shrink: 0; color: #8C7A5E; }
.share-dl dd { margin: 0; color: #2C2C2A; }
.share-dl dd.warn { color: #A32D2D; }
.share-foot { margin: 22px 0 0; font-size: 12px; color: #8C7A5E; border-top: 1px solid #F1EFE8; padding-top: 14px; }
.share-error-title { margin: 0 0 8px; font-size: 16px; color: #791F1F; }
.share-error-msg { margin: 0 0 12px; font-size: 14px; color: #2C2C2A; }
.share-error-tip { margin: 0; font-size: 12px; color: #8C7A5E; line-height: 1.6; }
</style>
