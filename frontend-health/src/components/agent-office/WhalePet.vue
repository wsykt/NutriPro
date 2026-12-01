<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import type { OfficeAgent } from '@/features/agent-office/catalog'
import { MASCOT_SRC, TEAM_COLORS } from '@/features/agent-office/catalog'
import type { PetPosition } from '@/features/agent-office/useOfficeSimulation'
const props = defineProps<{ sourceMode?: 'demo' | 'real' | 'advice' | 'diet'; agent: OfficeAgent; position: PetPosition; selected: boolean; active: boolean; animated: boolean; statusLabel?: string; statusTone?: string; embedded?: boolean; size?: number }>()
defineEmits<{ select: [id: string] }>()
// Task state comes from the parent, independently of pet movement or animation settings.
const bubble = computed(() => {
  if (props.sourceMode !== 'demo') {
    return { tone: props.statusTone || 'unknown', label: props.statusLabel || '未读取真实状态', source: '真实' }
  }
  const tone = props.statusTone || (props.active ? 'running' : 'idle')
  const label = props.statusLabel || (props.active ? '工作中' : '待命')
  return { tone, label, source: '演示' }
})
const gaze = shallowRef('perspective(400px) rotateY(0deg) rotateX(0deg)')
function followPointer(event: PointerEvent) {
  const box = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const x = (event.clientX - box.left) / box.width - .5
  const y = (event.clientY - box.top) / box.height - .5
  gaze.value = `perspective(400px) rotateY(${x * 14}deg) rotateX(${-y * 9}deg)`
}
function restGaze() { gaze.value = 'perspective(400px) rotateY(0deg) rotateX(0deg)' }
</script>

<template>
  <button class="pet" :class="[position.motion, { selected, active, still: !animated }]"
    :style="{ left: embedded ? `calc(50% + ${position.x}px)` : position.x + 'px', top: embedded ? `calc(50% + ${position.y}px)` : position.y + 'px', marginTop: embedded ? 'calc(var(--pet-height) / -2)' : undefined, '--pet-width': (size || 104) + 'px', '--pet-height': (size ? size * 1.18 : 132) + 'px', '--pet-color': TEAM_COLORS[agent.team], '--flip': position.flip ? -1 : 1 }"
    :aria-label="`${agent.name}，${agent.job}，查看任务上下文`" :aria-pressed="selected" @click="$emit('select', agent.id)" @pointermove="followPointer" @pointerleave="restGaze">
    <span class="nameplate work-bubble" :class="'tone-' + bubble.tone" :data-state="bubble.tone" :title="`${agent.name} · ${bubble.source} · ${bubble.label}`">
      <span class="bubble-heading"><strong>{{ agent.name }}</strong><span class="bubble-source">{{ bubble.source }}</span></span>
      <span class="bubble-status" role="status"><i aria-hidden="true" /><span>{{ bubble.label }}</span><span v-if="bubble.tone === 'running'" class="work-dots" aria-hidden="true"><b /><b /><b /></span></span>
    </span>
    <span class="pet-shadow" />
    <span class="pet-body"><span class="pet-gaze" :style="{ transform: animated ? gaze : 'none' }"><img :src="MASCOT_SRC" alt="" draggable="false" /></span></span>
    <span v-if="position.motion === 'working'" class="working-spark" aria-hidden="true">✧</span>
    <span v-if="position.motion === 'waiting'" class="waiting-mark" aria-hidden="true">…</span>
    <span class="pet-role">{{ agent.job }}</span>
  </button>
</template>

<style scoped>
.pet{position:absolute;width:var(--pet-width,104px);height:var(--pet-height,132px);margin-left:calc(var(--pet-width,104px) / -2);margin-top:calc(var(--pet-height,132px) * -.765);z-index:5;border:0;background:none;cursor:pointer;transition:left 1.8s cubic-bezier(.4,0,.2,1),top 1.8s cubic-bezier(.4,0,.2,1);padding:0;color:#2c4753;isolation:isolate}.pet:hover,.pet.selected{z-index:9}.pet:focus-visible{outline:2px solid #327f92;outline-offset:6px;border-radius:16px}.nameplate{--bubble-accent:#73858a;--bubble-tint:#f2f5f4;position:absolute;bottom:calc(100% + 5px);left:50%;transform:translateX(-50%);width:max-content;max-width:220px;min-width:110px;padding:8px 12px;border-radius:14px;background:#fffefbef;border:1px solid #dce6e3;box-shadow:0 5px 14px #29484c12;display:flex;flex-direction:column;gap:5px;z-index:3;text-align:left}.nameplate::after{content:'';position:absolute;width:9px;height:9px;bottom:-6px;left:calc(50% - 5px);background:#fffefb;border-right:1px solid #dce6e3;border-bottom:1px solid #dce6e3;transform:rotate(45deg)}.bubble-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;font-size:12px;color:#2c4753}.bubble-source{font-size:9px;font-weight:400;color:#83928d}.bubble-status{display:flex;align-items:center;gap:6px;padding:3px 6px;border-radius:6px;font-size:11px;line-height:1.4;font-weight:600;color:var(--bubble-accent);background:var(--bubble-tint)}.bubble-status>span:not(.work-dots){max-width:170px;overflow-wrap:anywhere}.bubble-status>i{flex:none;width:6px;height:6px;border-radius:50%;background:var(--bubble-accent)}.tone-running{--bubble-accent:#347f68;--bubble-tint:#e8f4ec}.tone-pending{--bubble-accent:#99712d;--bubble-tint:#fbf1dc}.tone-done,.tone-candidate{--bubble-accent:#527c64;--bubble-tint:#edf5e9}.tone-failed{--bubble-accent:#a15b56;--bubble-tint:#f8e8e6}.tone-partial{--bubble-accent:#5d7c95;--bubble-tint:#e7eef3}.tone-interrupted{--bubble-accent:#7b6b8d;--bubble-tint:#efeaf4}.work-dots{display:flex;gap:2px;margin-left:2px}.work-dots b{width:3px;height:3px;background:currentColor;border-radius:50%;animation:work-dot 1.2s ease-in-out infinite}.work-dots b:nth-child(2){animation-delay:.16s}.work-dots b:nth-child(3){animation-delay:.32s}.pet.selected .nameplate{border-color:var(--pet-color);box-shadow:0 0 0 3px #71a8b418}@keyframes work-dot{0%,70%,100%{opacity:.3;transform:translateY(0)}35%{opacity:1;transform:translateY(-2px)}}.pet-body{position:absolute;inset:1px 0 9px;transform-origin:50% 90%;animation:breathe 3.8s ease-in-out infinite;filter:drop-shadow(0 4px 3px #42657815)}.pet-gaze{display:block;width:100%;height:100%;transition:transform .2s ease-out;transform-origin:50% 70%}.pet-body img{width:100%;height:100%;object-fit:contain;user-select:none;transform:scaleX(var(--flip));pointer-events:none}.pet-shadow{position:absolute;bottom:13px;left:30%;width:40%;height:9px;background:#738b8b27;border-radius:50%;filter:blur(2px)}.pet-role{position:absolute;bottom:-4px;left:50%;transform:translateX(-50%);font-size:9px;color:#677c7f;white-space:nowrap;background:#f7f8f1c9;border-radius:4px;padding:2px 5px}.walking .pet-body{animation:waddle .32s ease-in-out infinite}.working .pet-body{animation:work 1.4s ease-in-out infinite}.waiting .pet-body{animation:wait 3s ease-in-out infinite}.working-spark{position:absolute;right:1px;top:30px;color:#dcaa60;font-size:28px;animation:spark 1.5s ease-in-out infinite}.waiting-mark{position:absolute;right:3px;top:16px;background:white;border:1px solid #e8dfc8;border-radius:8px;color:#ab8b52;padding:0 5px}.pet.active .pet-shadow{background:#82bfa447;width:50%;left:25%}.pet.still,.pet.still *{animation:none!important;transition:none!important}@keyframes breathe{0%,100%{transform:translateY(0) rotate(-1deg)}50%{transform:translateY(-3px) rotate(1deg) scaleY(1.025)}}@keyframes waddle{0%,100%{transform:translateY(0) rotate(-5deg)}50%{transform:translateY(-7px) rotate(5deg)}}@keyframes work{0%,100%{transform:rotate(-2deg)}50%{transform:translateY(2px) rotate(2deg)}}@keyframes wait{0%,100%{transform:rotate(0)}40%{transform:rotate(-4deg)}70%{transform:rotate(3deg)}}@keyframes spark{0%,100%{opacity:.3;transform:scale(.7)}50%{opacity:1;transform:scale(1)}}@media(prefers-reduced-motion:reduce){.pet,.pet *{animation:none!important;transition:none!important}}
</style>
