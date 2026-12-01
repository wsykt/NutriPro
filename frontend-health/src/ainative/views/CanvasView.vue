<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '@/api'
import { session, currentGen, viewingGen, chain, loadGens, replaceGen, recallGen, toast } from '../store'
import { renderMd } from '../md'

const input = ref('')
const streaming = ref(false)
const draft = ref('')

const cur = computed(() => currentGen())
const shown = computed(() => viewingGen())
const versions = computed(() => chain())
const isViewingOld = computed(() => !!shown.value && shown.value.generation_id !== session.currentId)

const metaOf = (g: any) => {
  if (!g?.meta) return {}
  if (typeof g.meta === 'string') { try { return JSON.parse(g.meta) } catch { return {} } }
  return g.meta
}
const questionOf = (g: any) => metaOf(g).question || '（无提问记录）'
const shortTime = (iso?: string) => (iso || '').replace('T', ' ').slice(5, 16)

onMounted(loadGens)

function viewVersion(id: string) {
  session.viewingId = id
}

/** 以当前查看的历史版本为准：服务端再发一条更正版，形成新的 active */
async function adoptShown() {
  if (!cur.value || !shown.value || !isViewingOld.value) return
  try {
    await replaceGen(cur.value.generation_id, '以此前版本为准', shown.value.content)
    session.viewingId = session.currentId
    toast('已以此版本为准（生成新版本，旧版仍可查）')
  } catch (e: any) {
    toast('操作失败：' + (e?.message || '未知错误'))
  }
}

/** 在当前工件上继续修改：流式生成 → replace → 服务端标旧版 replaced */
function send() {
  const text = input.value.trim()
  if (!text || streaming.value) return
  if (!cur.value) {
    toast('还没有工件 —— 先去对话生成第一版')
    return
  }
  const target = cur.value
  input.value = ''
  streaming.value = true
  draft.value = ''
  const question = `在上一版的基础上修改：${text}`
  api.ai.consultStream(question, {
    onDelta: (c: string) => { draft.value += c },
    onDone: (payload: any) => {
      const body = draft.value || payload?.response || ''
      streaming.value = false
      draft.value = ''
      if (!body) { toast('生成结果为空'); return }
      replaceGen(target.generation_id, question, body)
        .then(() => { session.viewingId = session.currentId; toast('已生成新版本') })
        .catch((e: any) => toast('落库失败：' + (e?.message || '未知错误')))
    },
    onError: (m: string) => {
      streaming.value = false
      draft.value = ''
      toast('生成失败：' + (m || '未知错误'))
    }
  })
}

async function recall() {
  if (!cur.value) return
  try {
    await recallGen(cur.value.generation_id, '用户撤回')
    toast('已撤回（状态 recalled，历史仍保留）')
  } catch (e: any) {
    toast('撤回失败：' + (e?.message || '未知错误'))
  }
}

function goChat() {
  session.view = 'chat'
}
</script>

<template>
  <div class="canvas">
    <div class="pane">
      <div class="art-head">
        <div style="font-weight:600;font-size:14px;max-width:46%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
          {{ shown ? questionOf(shown) : '工件' }}
        </div>
        <span v-if="shown" class="badge" :class="isViewingOld ? 'warn' : 'ok'">
          {{ isViewingOld ? '历史版本' : '当前' }}
        </span>
        <span v-if="shown" class="badge">{{ shown.status }}</span>
        <div class="spacer"></div>
        <span class="hint">{{ shortTime(shown?.created_at) }}</span>
      </div>

      <div class="art-body">
        <template v-if="shown">
          <div class="art-text md" v-html="renderMd(shown.content)"></div>
          <div v-if="draft" class="art-text" style="margin-top:14px;border-top:1px dashed var(--line);padding-top:12px">
            <span class="badge">生成中</span>
            <div style="margin-top:6px">{{ draft }}<span class="caret"></span></div>
          </div>
          <div v-if="isViewingOld" class="acts">
            <button class="btn primary" @click="adoptShown">以此版本为准</button>
            <button class="btn ghost" @click="viewVersion(session.currentId)">回到当前版本</button>
          </div>
        </template>
        <div v-else class="empty">
          还没有工件。去「对话」说一句「帮我出一份控糖午餐」，生成结果会自动落库成 v1。
          <div class="acts" style="justify-content:center">
            <button class="btn primary" @click="goChat">去对话生成</button>
          </div>
        </div>
      </div>

      <div style="border-top:1px solid var(--line);padding:10px 16px;display:flex;gap:8px">
        <input
          v-model="input"
          placeholder="继续修改，例如：周四换成牛肉"
          style="flex:1;min-width:0;height:36px;border:1px solid var(--line);border-radius:10px;padding:0 11px;background:var(--surface-2);color:var(--text);outline:none;font-size:13px"
          @keyup.enter="send"
        />
        <button class="send" style="height:36px" :disabled="streaming || !cur" @click="send">
          {{ streaming ? '生成中…' : '发送' }}
        </button>
      </div>
    </div>

    <div class="pane">
      <div class="art-head">
        <div style="font-weight:600;font-size:13.5px">版本链</div>
        <span class="badge">{{ versions.length }}</span>
        <div class="spacer"></div>
        <button v-if="cur" class="btn ghost" style="font-size:11.5px" @click="recall">撤回当前</button>
      </div>
      <div class="art-body" style="padding:12px 16px">
        <div v-if="session.loadingGens" class="hint">加载中…</div>
        <div v-else-if="!versions.length" class="hint">每次 AI 生成都会落一条记录，可随时切回旧版。</div>

        <button
          v-for="(g, i) in versions"
          :key="g.generation_id"
          class="ver"
          :class="{ cur: g.generation_id === session.viewingId }"
          @click="viewVersion(g.generation_id)"
        >
          <span class="k"></span>
          <span>v{{ versions.length - i }} · {{ questionOf(g).slice(0, 14) }}{{ questionOf(g).length > 14 ? '…' : '' }}</span>
          <span class="when">{{ shortTime(g.created_at) }}</span>
        </button>

        <div class="hint" style="margin-top:12px">
          数据来自 <code>/api/ai/generations</code>：新版本由服务端把旧记录标为 <code>replaced</code> 并写 <code>meta.replaces</code>，
          因此版本链可跨设备、跨刷新追溯。
        </div>
      </div>
    </div>
  </div>
</template>
