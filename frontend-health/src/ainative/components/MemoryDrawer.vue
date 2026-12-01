<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { api } from '@/api'
import { session, toast } from '../store'

const tab = ref<'mem' | 'cite'>('mem')
const memories = ref<any[]>([])
const loading = ref(false)
const newContent = ref('')
const newKind = ref('preference')

const SCORE_LABEL: Record<string, string> = {
  similarity: '相似度',
  rerank: '相关度·精排',
  rrf: '相关度·融合',
  none: '无分数'
}
function scoreLabel(kind?: string): string {
  return SCORE_LABEL[kind || ''] || '相关度'
}
function fmtScore(v: any): string {
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n.toFixed(4) : '—'
}

const KINDS = [
  { k: 'preference', label: '偏好' },
  { k: 'constraint', label: '约束' },
  { k: 'health', label: '健康声明' },
  { k: 'goal', label: '目标' },
  { k: 'habit', label: '习惯' }
]
const KIND_LABEL: Record<string, string> = {
  preference: '偏好',
  constraint: '约束',
  health: '健康声明',
  goal: '目标',
  habit: '习惯'
}

const editingId = ref('')
const editContent = ref('')

function kindLabel(kind?: string): string {
  return KIND_LABEL[kind || ''] || (kind || '记忆')
}
/** 硬约束：过敏、疾病禁忌、素食。它们由输出侧检查器强制执行，删除记忆只移除来源。 */
function isHard(m: any): boolean {
  const text = String(m?.content || '')
  if (m?.kind === 'health') return true
  if (m?.kind !== 'constraint') return false
  return /过敏|不耐受|素食/.test(text)
}
function sourceLabel(source?: string): string {
  if (!source) return '来源未知'
  if (source === 'manual') return '手动添加'
  if (source === 'chat' || source === 'chat_statement') return '对话原话'
  if (source === 'sim') return '演示数据'
  if (source === 'weekly_report_edit') return '周报编辑'
  if (source === 'advice_adopted') return '建议采纳'
  if (source === 'diet_record') return '记录确认'
  return source
}
/** 任务来源缩写，避免长 run_id 撑破抽屉。 */
function shortId(id?: string): string {
  const s = String(id || '')
  return s.length > 10 ? `${s.slice(0, 6)}…${s.slice(-4)}` : s
}
function startEdit(m: any) {
  editingId.value = m.id || m.memory_id
  editContent.value = String(m.content || '')
}
function cancelEdit() {
  editingId.value = ''
  editContent.value = ''
}
async function saveEdit(m: any) {
  const content = editContent.value.trim()
  if (!content) return
  const id = m.id || m.memory_id
  try {
    await api.ai.memoryUpdate(id, { content })
    toast('已更正（后续回答按新内容使用）')
    cancelEdit()
    await load()
  } catch (e: any) {
    toast('更正失败：' + (e?.message || '未知错误'))
  }
}
async function expire(m: any) {
  const id = m.id || m.memory_id
  try {
    await api.ai.memoryExpire(id, '用户标记不再适用')
    memories.value = memories.value.filter(x => (x.id || x.memory_id) !== id)
    toast('已失效（不再参与推理）')
  } catch (e: any) {
    toast('失效失败：' + (e?.message || '未知错误'))
  }
}
async function remove(m: any) {
  const id = m.id || m.memory_id
  if (!window.confirm(`确定删除「${m.content}」？删除后不会再出现在后续回答里。`)) return
  try {
    await api.ai.memoryDelete(id)
    memories.value = memories.value.filter(x => (x.id || x.memory_id) !== id)
    toast('已删除（后续回答不再使用）')
  } catch (e: any) {
    toast('删除失败：' + (e?.message || '未知错误'))
  }
}

async function load() {
  loading.value = true
  try {
    const data: any = await api.ai.memoryList({ status: 'active' })
    memories.value = Array.isArray(data?.memories) ? data.memories : []
  } catch (e: any) {
    toast('记忆加载失败：' + (e?.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

async function add() {
  const content = newContent.value.trim()
  if (!content) return
  try {
    await api.ai.memoryAdd(content, newKind.value)
    newContent.value = ''
    toast('已添加（下次对话即生效）')
    await load()
  } catch (e: any) {
    toast('添加失败：' + (e?.message || '未知错误'))
  }
}

// 抽屉被「打开依据」唤起时，内部 tab 要跟着切到 cite —— 否则打开后停在记忆页，
// 用户看不到刚问出来的依据（2026-10-18 实测踩坑）。
watch(() => session.drawer, (v) => {
  if (v === 'cite') tab.value = 'cite'
  else if (v === 'mem') tab.value = 'mem'
})

onMounted(load)
</script>

<template>
  <aside class="drawer" :class="{ open: !!session.drawer }" aria-label="记忆与依据">
    <div class="dr-head">
      <b style="font-size:13.5px">上下文</b>
      <div class="spacer"></div>
      <button class="btn ghost" @click="session.drawer = ''">收起</button>
    </div>

    <div style="display:flex;gap:4px;padding:10px 12px 0">
      <button class="btn" :style="tab === 'mem' ? 'background:var(--brand-weak);color:var(--brand);border-color:transparent;font-weight:600' : ''" @click="tab = 'mem'">
        记忆 {{ memories.length }}
      </button>
      <button class="btn" :style="tab === 'cite' ? 'background:var(--brand-weak);color:var(--brand);border-color:transparent;font-weight:600' : ''" @click="tab = 'cite'">
        依据
      </button>
    </div>

    <!-- 记忆 -->
    <div v-if="tab === 'mem'" class="dr-body">
      <div v-if="loading" class="hint">加载中…</div>
      <div v-else-if="!memories.length" class="hint">还没有记忆。对话里说「我不吃香菜」这类偏好，AI 会自动抽取。</div>

      <div v-for="m in memories" :key="m.id || m.memory_id" class="mem">
        <template v-if="editingId === (m.id || m.memory_id)">
          <input
            v-model="editContent"
            style="width:100%;height:32px;border:1px solid var(--line);border-radius:8px;padding:0 9px;background:var(--surface-2);color:var(--text);outline:none;font-size:12.5px"
            @keyup.enter="saveEdit(m)"
            @keyup.esc="cancelEdit"
          />
          <div class="meta">
            <button @click="saveEdit(m)">保存</button>
            <button @click="cancelEdit">取消</button>
          </div>
        </template>
        <template v-else>
          <p>
            {{ m.content }}
            <span v-if="isHard(m)" class="hard-badge">硬约束</span>
          </p>
          <div class="meta">
            <span>{{ kindLabel(m.kind) }}</span>
            <span>{{ (m.created_at || '').slice(0, 10) || '时间未知' }}</span>
            <span>· {{ sourceLabel(m.source) }}</span>
            <button @click="startEdit(m)">更正</button>
            <button @click="expire(m)">失效</button>
            <button @click="remove(m)">删除</button>
          </div>
          <div v-if="m.origin_run_id" class="origin" :title="m.origin_run_id">
            来自任务 {{ shortId(m.origin_run_id) }}
            <span v-if="m.origin_conversation_id"> · 对话 {{ shortId(m.origin_conversation_id) }}</span>
            <span v-if="m.origin_turn_seq != null"> · 第 {{ m.origin_turn_seq }} 轮</span>
          </div>
          <div v-if="m.source_text" class="basis" :title="m.source_text">
            依据：{{ m.source_text }}
          </div>
        </template>
      </div>

      <div style="margin-top:14px;border-top:1px solid var(--line);padding-top:12px">
        <div class="hint" style="margin-bottom:6px">手动添加一条</div>
        <input
          v-model="newContent"
          placeholder="例如：晚上不吃主食"
          style="width:100%;height:34px;border:1px solid var(--line);border-radius:9px;padding:0 10px;background:var(--surface-2);color:var(--text);outline:none;font-size:12.5px"
          @keyup.enter="add"
        />
        <div style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">
          <button
            v-for="k in KINDS"
            :key="k.k"
            class="btn"
            :style="newKind === k.k ? 'background:var(--brand-weak);color:var(--brand);border-color:transparent' : ''"
            @click="newKind = k.k"
          >{{ k.label }}</button>
          <button class="btn primary" style="margin-left:auto" @click="add">添加</button>
        </div>
      </div>
    </div>

    <!-- 依据 -->
    <div v-else class="dr-body">
      <div class="cite-blk">
        <b>最近一次提问</b>
        <p>{{ session.lastQuestion || '—' }}</p>
      </div>

      <template v-if="session.lastCitations.length">
        <div v-for="(c, i) in session.lastCitations" :key="i" class="cite-blk">
          <b>
            {{ c.source || '知识库片段' }}
            <span v-if="c.category" style="font-weight:400;color:var(--text-3)"> · {{ c.category }}</span>
          </b>
          <p>{{ c.snippet }}</p>
          <div class="trace">{{ scoreLabel(c.score_kind) }} {{ fmtScore(c.score) }}</div>
        </div>
      </template>
      <div v-else class="hint" style="margin-bottom:8px">
        这次回答没有命中知识库（纯生成）。命中时会在这里列出片段、来源与相似度。
      </div>

      <div class="cite-blk">
        <b>trace_id</b>
        <p>{{ session.lastTrace || '—' }}</p>
      </div>
      <div class="cite-blk">
        <b>回答长度</b>
        <p>{{ session.lastAnswer ? session.lastAnswer.length + ' 字' : '—' }}</p>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.hard-badge {
  display: inline-block;
  margin-left: 5px;
  padding: 1px 5px;
  border-radius: 5px;
  font-size: 10px;
  line-height: 1.5;
  color: #b42318;
  background: #fee4e2;
  vertical-align: middle;
}
.basis {
  margin-top: 3px;
  font-size: 11px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.origin {
  margin-top: 3px;
  font-size: 10.5px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
