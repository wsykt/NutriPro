<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue'
import { ArrowLeft, ArrowUpRight, BookOpen, Leaf, PenLine, ShieldCheck, Waves } from 'lucide-vue-next'
import WhalePet from './WhalePet.vue'
import { OFFICE_AGENTS, type OfficeAgent, type Team } from '@/features/agent-office/catalog'
import type { PetPosition } from '@/features/agent-office/useOfficeSimulation'
const props = defineProps<{ selectedId: string; activeId: string; animated: boolean; positions: Record<string, PetPosition>; sourceMode?: 'demo' | 'real' | 'advice' | 'diet'; statusLabels?: Record<string, string>; statusTones?: Record<string, string> }>()
type RoomTeam = Exclude<Team, 'chief'>
const emit = defineEmits<{ select: [id: string]; 'room-change': [room: RoomTeam | null] }>()
const focusedRoom = shallowRef<RoomTeam | null>(null)
const rooms = [
  { id: 'content' as const, name: '内容工坊', en: 'CONTENT STUDIO', subtitle: '研究 · 写作 · 核查', icon: PenLine },
  { id: 'retrieval' as const, name: '知识档案馆', en: 'KNOWLEDGE LIBRARY', subtitle: '检索 · 证据 · 版本', icon: BookOpen },
  { id: 'personal' as const, name: '个人服务站', en: 'PERSONAL CARE', subtitle: '记录 · 分析 · 生活', icon: Leaf },
  { id: 'governance' as const, name: '质量保障室', en: 'QUALITY & OPERATIONS', subtitle: '预算 · 审计 · 运行', icon: ShieldCheck },
].map(room => ({ ...room, agents: OFFICE_AGENTS.filter(a => a.team === room.id) }))
const chief = OFFICE_AGENTS.find(a => a.id === 'chief')!
const visibleRooms = computed(() => rooms.filter(r => r.id === focusedRoom.value))
const activeTeams = computed(() => new Set(rooms.filter(room => room.agents.some(agent => props.sourceMode !== 'demo' ? props.statusTones?.[agent.id] === 'running' : agent.id === props.activeId)).map(r => r.id)))
// SVG uses CSS pixels so arrowheads and lanes keep their size when the panel resizes.
const overviewMap = shallowRef<HTMLElement | null>(null)
const mapWidth = shallowRef(1000)
let mapObserver: ResizeObserver | undefined
function measureMap() {
  if (overviewMap.value) mapWidth.value = overviewMap.value.clientWidth || 1000
}
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined') {
    mapObserver = new ResizeObserver(measureMap)
    if (overviewMap.value) mapObserver.observe(overviewMap.value)
  }
  measureMap()
})
watch(overviewMap, (element, previous) => {
  if (previous) mapObserver?.unobserve(previous)
  if (element) { mapObserver?.observe(element); measureMap() }
}, { flush: 'post' })
onBeforeUnmount(() => mapObserver?.disconnect())
const links = computed(() => rooms.map((room, index) => {
  const side = index % 2 === 0 ? -1 : 1
  const vertical = index < 2 ? -1 : 1
  const center = { x: mapWidth.value / 2, y: 305 }
  // Inner corner of each card; endpoints stop in the open corridor, not inside the card.
  const entry = { x: center.x + side * 122, y: center.y + vertical * 87 }
  const dx = entry.x - center.x, dy = entry.y - center.y
  const scale = 1 / Math.sqrt((dx / 88) ** 2 + (dy / 82) ** 2)
  const start = { x: center.x + dx * scale, y: center.y + dy * scale }
  const length = Math.hypot(dx, dy)
  const nx = -dy / length * 7, ny = dx / length * 7
  const point = (x: number, y: number) => `${x.toFixed(2)} ${y.toFixed(2)}`
  return {
    id: room.id,
    out: `M ${point(start.x + nx, start.y + ny)} L ${point(entry.x + nx, entry.y + ny)}`,
    back: `M ${point(entry.x - nx, entry.y - ny)} L ${point(start.x - nx, start.y - ny)}`,
  }
}))
function roomPosition(agent: OfficeAgent): PetPosition {
  const position = props.positions[agent.id]
  if (!position) return { x: 0, y: 0, motion: 'idle', flip: false }
  return { ...position, x: Math.max(-22, Math.min(22, position.x - agent.x)), y: Math.max(-18, Math.min(10, position.y - agent.y)) }
}
function roomStatus(room: typeof rooms[number]): string {
  if (props.sourceMode === 'real') {
    const active = room.agents.find(a => props.statusTones?.[a.id] === 'running')
    return (active && props.statusLabels?.[active.id]) || props.statusLabels?.[room.agents[0].id] || '未读取真实状态'
  }
  return activeTeams.value.has(room.id) ? '演示：协作中' : '演示：待命'
}
function openRoom(id: RoomTeam) {
  focusedRoom.value = id
  const room = rooms.find(r => r.id === id)
  if (room && !room.agents.some(a => a.id === props.selectedId)) emit('select', room.agents[0].id)
}
watch(focusedRoom, value => emit('room-change', value))
watch(() => props.selectedId, id => {
  const agent = OFFICE_AGENTS.find(a => a.id === id)
  if (focusedRoom.value && agent && agent.team !== 'chief' && agent.team !== focusedRoom.value) focusedRoom.value = agent.team
})
</script>

<template>
  <section class="scene-shell" aria-label="鲸娘 Agent 办公室">
    <div class="scene-toolbar"><span><i /> {{ focusedRoom ? 'INSIDE THE ROOM' : 'TEAM OVERVIEW' }} <b>{{ focusedRoom ? '房间内查看桌宠与工位' : '四个房间，围绕知衡协作' }}</b></span><button v-if="focusedRoom" class="return-overview" @click="focusedRoom = null"><ArrowLeft :size="13" /> 返回四房总览</button><span v-else class="toolbar-tip">知衡居中 · 进入房间查看成员</span></div>
    <div v-if="!focusedRoom" ref="overviewMap" class="overview-map" :class="{ 'motion-off': !animated }" aria-label="四个房间环绕中央知衡的协作总览">
      <svg class="hub-connections" :viewBox="`0 0 ${mapWidth} 610`" preserveAspectRatio="none" role="img" aria-label="四组双向协作箭头：知衡派发任务，房间回传结果">
        <defs><marker id="office-out-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto"><path d="M 0 0 L 9 5 L 0 10 z" fill="#719c8c" /></marker><marker id="office-back-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto"><path d="M 0 0 L 9 5 L 0 10 z" fill="#8ca7b2" /></marker></defs>
        <g v-for="link in links" :key="link.id" class="hub-link" :class="{ 'is-working': activeTeams.has(link.id) }" :data-room="link.id"><title>{{ link.id }}：{{ activeTeams.has(link.id) ? (sourceMode === 'real' ? '真实步骤运行中' : '演示协作中') : '未显示运行中步骤' }}</title><path class="link-track" :d="link.out" /><path class="link-track" :d="link.back" /><path class="flow-arrow flow-out" :d="link.out" marker-end="url(#office-out-arrow)" /><path class="flow-arrow flow-back" :d="link.back" marker-end="url(#office-back-arrow)" /></g>
      </svg>
      <button v-for="room in rooms" :key="room.id" class="room-portal" :class="room.id" :aria-label="`进入${room.name}放大查看`" @click="openRoom(room.id)">
        <span class="portal-heading"><span class="portal-icon"><component :is="room.icon" :size="23" /></span><span><strong>{{ room.name }}</strong><small>{{ room.en }}</small></span><span class="portal-count">{{ room.agents.length }}<small>位成员</small></span></span>
        <span class="portal-purpose">{{ room.subtitle }}</span><span class="portal-members"><span v-for="agent in room.agents.slice(0, 3)" :key="agent.id">{{ agent.name }}</span><small v-if="room.agents.length > 3">+{{ room.agents.length - 3 }}</small></span>
        <span class="portal-bottom"><span class="portal-state" :class="{ working: activeTeams.has(room.id) }"><i />{{ roomStatus(room) }}</span><span>进入房间 <ArrowUpRight :size="13" /></span></span>
      </button>
      <div class="central-chief" :class="{ selected: selectedId === 'chief' }" role="group" aria-label="中央知衡协调工位"><span class="chief-rings" /><WhalePet :source-mode="sourceMode" :agent="chief" :position="roomPosition(chief)" :size="140" embedded :selected="selectedId === 'chief'" :active="activeId === 'chief'" :animated="animated" :status-label="statusLabels?.chief" :status-tone="statusTones?.chief" @select="emit('select', $event)" /><button class="desk hub-chief-desk" aria-label="查看中央知衡的任务上下文" @click="emit('select', 'chief')"><span class="laptop"><i /></span><span class="notebook" /><span class="mug" /><span class="desk-number">HQ · 总协调</span></button><span class="hub-chief-caption">知衡 · 总协调</span></div>
    </div>
    <template v-else>
      <nav class="room-nav" aria-label="选择功能房间"><button @click="focusedRoom = null">四房总览</button><button v-for="room in rooms" :key="room.id" :aria-pressed="focusedRoom === room.id" @click="openRoom(room.id)"><component :is="room.icon" :size="12" />{{ room.name }}<span>{{ room.agents.length }}</span></button><button class="chief-context-link" @click="emit('select', 'chief')">查看知衡上下文 <ArrowUpRight :size="12" /></button></nav>
      <div class="room-grid focused">
        <section v-for="room in visibleRooms" :key="room.id" class="room" :class="room.id" :aria-label="room.name"><header class="room-heading"><div class="room-title"><span class="room-icon"><component :is="room.icon" :size="17" /></span><div><h3>{{ room.name }}<small>{{ room.agents.length }} 位成员</small></h3><p>{{ room.en }}</p></div></div><span class="room-subtitle">{{ room.subtitle }}</span></header>
          <div class="room-stations spacious"><div v-for="agent in room.agents" :key="agent.id" class="agent-station"><span class="station-shadow" /><WhalePet :source-mode="sourceMode" :agent="agent" :position="roomPosition(agent)" :size="202" embedded :selected="selectedId === agent.id" :active="activeId === agent.id" :animated="animated" :status-label="statusLabels?.[agent.id]" :status-tone="statusTones?.[agent.id]" @select="emit('select', $event)" /><button class="desk" :class="{ 'desk-selected': selectedId === agent.id }" :aria-label="`选择${agent.name}的工位`" @click="emit('select', agent.id)"><span class="laptop"><i /></span><span class="notebook" /><span class="mug" /><span class="desk-number">{{ String(OFFICE_AGENTS.indexOf(agent)).padStart(2, '0') }}</span></button><button class="station-label" @click="emit('select', agent.id)"><strong>{{ agent.name }}</strong><span>{{ agent.job }}</span></button></div></div>
          <footer class="room-footer"><span><i /> {{ room.subtitle }}</span><button @click="focusedRoom = null">回到四房总览 <ArrowUpRight :size="11" /></button></footer>
        </section>
      </div>
    </template>
    <div class="scene-legend"><span><i class="green" /> 派发任务</span><span><i class="blue" /> 回传结果</span><span><i class="sand" /> 非运行状态连线静止</span><small>{{ sourceMode !== 'demo' ? '按服务端任务状态点亮 · 非请求次数' : '演示协作示意 · 非真实消息流量' }}</small></div>
  </section>
</template>

<style scoped>

.scene-shell{background:#f8faf4;border:1px solid #dfe6dd;border-radius:18px;overflow:hidden;box-shadow:0 10px 28px #29473c05}.scene-toolbar{height:48px;border-bottom:1px solid #e2e7df;display:flex;justify-content:space-between;align-items:center;padding:0 20px;background:#fcfcf7;color:#87968c;font-size:10px;letter-spacing:1.4px}.scene-toolbar>span{display:flex;align-items:center;gap:9px}.scene-toolbar b{font-size:11px;letter-spacing:0;color:#728578;font-weight:400}.scene-toolbar i{height:5px;width:5px;background:#83a79a;border-radius:50%}.toolbar-tip{font-size:10px!important;letter-spacing:0;color:#91a38d}.return-overview{display:flex;gap:6px;align-items:center;background:#eaf0e4;color:#698a71;padding:7px 10px;border:0;border-radius:6px;letter-spacing:0;font-size:11px;cursor:pointer}.overview-map{position:relative;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));grid-auto-rows:200px;gap:150px 260px;padding:30px;background:radial-gradient(ellipse at center,#e4eee25c,transparent 45%),radial-gradient(circle,#d5e2cd50 1px,transparent 1px);background-size:auto,18px 18px;isolation:isolate}.hub-connections{position:absolute;inset:0;width:100%;height:100%;z-index:2;pointer-events:none;overflow:visible}.hub-link{opacity:.65}.link-track{fill:none;stroke:#d1ddca;stroke-width:3}.flow-arrow{fill:none;stroke-width:1.8;stroke-linecap:round}.flow-out{stroke:#719c8c}.flow-back{stroke:#8ca7b2}.hub-link.is-working{opacity:1}.is-working .flow-arrow{stroke-dasharray:5 8;animation:office-transfer 1s linear infinite}.is-working .flow-back{animation-delay:-.5s}.motion-off .flow-arrow{animation:none!important;stroke-dasharray:none}.room-portal{--room-accent:#acc7b1;--room-bg:#f1f7ed;display:flex;flex-direction:column;position:relative;z-index:1;background:var(--room-bg);border:1px solid #dce5d6;border-top:4px solid var(--room-accent);border-radius:12px;text-align:left;padding:20px 18px;color:#748a6b;cursor:pointer;box-shadow:0 5px 0 #c7d2bd20;transition:transform .18s,box-shadow .18s;min-width:0}.room-portal:hover{transform:translateY(-3px);box-shadow:0 10px 20px #78927012}.room-portal.content{--room-accent:#dfb795;--room-bg:#fff7ec}.room-portal.retrieval{--room-accent:#a7c9d2;--room-bg:#eff7f6}.room-portal.personal{--room-accent:#b0caaf;--room-bg:#f1f7ec}.room-portal.governance{--room-accent:#c6b8d6;--room-bg:#f8f3fa}.portal-heading{display:flex;gap:10px;align-items:center;width:100%;min-width:0}.portal-icon{display:flex;align-items:center;justify-content:center;width:42px;height:42px;border:1px solid #cad8c355;background:#ffffff95;border-radius:11px;flex-shrink:0}.portal-heading strong{font-size:16px;font-weight:600;letter-spacing:.6px;white-space:nowrap}.portal-heading small{display:block;font-size:6px;letter-spacing:1.5px;color:#a6b39b;margin-top:5px}.portal-count{margin-left:auto;font-size:24px;font-family:Georgia,serif;color:#a0b092;text-align:center}.portal-count small{font-size:8px;letter-spacing:0;font-family:inherit;white-space:nowrap}.portal-purpose{font-size:11px;letter-spacing:1px;color:#9baa90;margin-top:12px}.portal-members{display:flex;gap:6px;align-items:center;margin-top:10px;flex-wrap:wrap}.portal-members>span{font-size:10px;border:1px solid #dbe5cf80;padding:3px 7px;border-radius:5px;background:#ffffff70;color:#8a9b7d}.portal-members>small{font-size:10px;color:#b2bda4}.portal-bottom{margin-top:auto;padding-top:12px;width:100%;display:flex;align-items:center;justify-content:space-between;border-top:1px solid #b9caae24;gap:5px;font-size:9px;color:#9aab8c}.portal-bottom>span{display:flex;align-items:center;gap:5px}.portal-state i{width:5px;height:5px;border-radius:50%;background:#b7c2ae}.portal-state.working{color:#60917c}.portal-state.working i{background:#7aa78b;box-shadow:0 0 0 3px #93b89f18}.central-chief{position:absolute;z-index:3;left:50%;top:50%;transform:translate(-50%,-50%);width:166px;height:190px;isolation:isolate}.chief-rings{position:absolute;left:50%;top:54%;transform:translate(-50%,-50%);width:154px;height:110px;border:1px solid #bed3ba;border-radius:50%;background:radial-gradient(ellipse,#e0eddf,#f5f9edb0);box-shadow:0 0 0 8px #f4f8ef,0 0 0 9px #dce7d3;z-index:0}.central-chief.selected .chief-rings{border-color:#8fb397;box-shadow:0 0 0 8px #edf5e8,0 0 0 9px #bad0b4}.hub-chief-desk{top:150px!important;width:132px!important;height:37px!important;background:#b7d2c4!important;border-color:#9bbdab!important;box-shadow:0 6px 0 #92b09f!important}.hub-chief-caption{position:absolute;left:0;right:0;bottom:-15px;text-align:center;font-size:12px;letter-spacing:2px;color:#78977b}.central-chief :deep(.pet){z-index:5}.central-chief :deep(.pet-role){display:none}.room-nav{display:flex;gap:5px;padding:15px 18px 12px;align-items:center;flex-wrap:wrap;background:#fbfcf6}.room-nav button{display:flex;align-items:center;gap:6px;border:1px solid transparent;background:none;color:#9aa990;font-size:11px;padding:8px 10px;border-radius:7px;cursor:pointer;white-space:nowrap}.room-nav button[aria-pressed=true]{background:#edf3e6;border-color:#dae6d0;color:#62856b}.room-nav button>span{font-size:9px;min-width:16px;padding:1px 4px;text-align:center;border-radius:4px;background:#eaf0e2;color:#9aaa87}.room-nav .chief-context-link{margin-left:auto;font-size:10px}.room-grid{padding:4px 18px 21px;background:#fbfcf6}.room-grid.focused{display:block}@keyframes office-transfer{to{stroke-dashoffset:-40}}@media(prefers-reduced-motion:reduce){.flow-arrow,.room-portal{animation:none!important;transition:none!important}.flow-arrow{stroke-dasharray:none!important}}
.room{--room-accent:#acc7b1;--room-bg:#f1f7ed;border:1px solid #d8e3d4;border-top:5px solid var(--room-accent);border-radius:10px 10px 15px 15px;background:var(--room-bg);overflow:hidden;box-shadow:0 5px 0 #c7d2bd25;min-width:0}.room.content{--room-accent:#dfb795;--room-bg:#fff7ec}.room.retrieval{--room-accent:#a7c9d2;--room-bg:#eff7f6}.room.personal{--room-accent:#b0caaf;--room-bg:#f1f7ec}.room.governance{--room-accent:#c6b8d6;--room-bg:#f8f3fa}.room-heading{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:17px 16px 12px;border-bottom:1px solid #b4c4ab26}.room-title{display:flex;gap:9px;align-items:center}.room-icon{display:flex;align-items:center;justify-content:center;width:32px;height:32px;border:1px solid #ccd9c354;background:#ffffff90;border-radius:9px;color:#829b7c}.room-heading h3{font-size:14px;font-weight:600;color:#617b60;margin:0;letter-spacing:.6px}.room-heading h3>small{font-size:9px;color:#a5b09c;margin-left:7px;letter-spacing:0;font-weight:400}.room-heading p{font-size:6px;letter-spacing:1.5px;color:#a5b39c;margin:5px 0 0}.expand-room{display:flex;align-items:center;gap:5px;background:#ffffff90;border:1px solid #dbe5d1;color:#809a75;padding:6px 7px;border-radius:6px;font-size:9px;cursor:pointer;white-space:nowrap}.room-subtitle{font-size:11px;color:#9aaa8d}.room-stations{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px 3px;padding:17px 10px 16px;background:repeating-linear-gradient(0deg,transparent 0,transparent 51px,#adbea008 52px),repeating-linear-gradient(90deg,transparent 0,transparent 69px,#adbea008 70px);min-height:240px}.room-stations.spacious{gap:20px 15px;padding:25px}.agent-station{position:relative;height:228px;min-width:0}.spacious .agent-station{height:305px}.station-shadow{position:absolute;left:50%;bottom:33px;transform:translateX(-50%);height:25px;width:100px;border-radius:50%;background:#a0ad8b1c}.desk{position:absolute;left:50%;top:160px;transform:translateX(-50%);width:115px;height:45px;background:linear-gradient(150deg,#e4c6a1,#eed7b9);border:1px solid #cfb491;border-radius:8px 8px 6px 6px;box-shadow:0 6px 0 #c6ab8c,0 9px 8px #7d826423;z-index:6;padding:0;cursor:pointer}.desk-selected{outline:2px solid #6798a4;outline-offset:4px}.spacious .desk{width:156px;height:57px;top:219px}.laptop{position:absolute;top:1px;left:50%;width:31px;height:22px;background:#748e92;border:2px solid #628084;border-radius:3px;transform:skewY(-4deg);box-shadow:1px 3px 0 #b4c0b8}.laptop i{position:absolute;inset:3px;background:linear-gradient(125deg,#aac9c7,#dbe4d7)}.notebook{position:absolute;left:15px;top:9px;width:22px;height:25px;background:repeating-linear-gradient(0deg,#f9f5df 0,#f9f5df 4px,#c8d1c1 5px);transform:rotate(-8deg);border-radius:2px}.mug{position:absolute;right:11px;bottom:12px;width:10px;height:12px;border-radius:3px 3px 5px 5px;background:#f8fbf3;box-shadow:2px 1px 0 #a9bcb0}.desk-number{position:absolute;right:5px;bottom:-5px;background:#f4e1bf;padding:1px 4px;font-size:7px;color:#9b8565;border-radius:2px}.chief-desk{top:240px;width:170px;height:46px;background:#a7c7c6;border-color:#8daead;box-shadow:0 6px 0 #82a6a7}.chief-desk .desk-number{background:#c5e0d7;color:#708e85;font-size:8px;right:9px}.station-label{position:absolute;left:0;right:0;bottom:0;display:flex;align-items:center;justify-content:center;gap:6px;background:none;border:0;cursor:pointer;padding:4px 0}.station-label strong{font-size:12px;font-weight:600;color:#6d8366}.station-label>span{font-size:9px;color:#a2af95}.room-footer{border-top:1px solid #bdcaae2c;padding:12px 13px;display:flex;justify-content:space-between;align-items:center;gap:7px;font-size:9px;color:#a5b196}.room-footer>span{display:flex;gap:5px;align-items:center;white-space:nowrap}.room-footer i{height:4px;width:4px;border-radius:50%;background:var(--room-accent)}.room-footer button{display:flex;gap:4px;align-items:center;font-size:8px;background:none;border:0;color:#8ba17c;cursor:pointer}.scene-legend{padding:13px 18px;background:#fcfcf8;display:flex;gap:16px;align-items:center;color:#819087;font-size:10px;border-top:1px solid #e1e6dc;flex-wrap:wrap}.scene-legend>span{display:flex;align-items:center;gap:5px}.scene-legend i{width:5px;height:5px;border-radius:50%;display:inline-block}.green{background:#7aa887}.blue{background:#7d9eae}.sand{background:#d9b977}.scene-legend small{margin-left:auto;font-size:9px;color:#a0a99e}button:focus-visible{outline:2px solid #3f827b;outline-offset:3px}

</style>
