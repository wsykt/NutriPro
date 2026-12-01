import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue'
import { DEMO_STAGES, OFFICE_AGENTS, type OfficeAgent, type PetMotion } from './catalog'

export interface PetPosition { x: number; y: number; motion: PetMotion; flip: boolean }
export function useOfficeSimulation() {
  const selectedId = shallowRef('content.research')
  const stage = shallowRef(1)
  const playing = shallowRef(false)
  const motionEnabled = shallowRef(true)
  const tick = shallowRef(0)
  const walkingId = shallowRef<string | null>(null)
  const selectedAgent = computed(() => OFFICE_AGENTS.find(a => a.id === selectedId.value) || OFFICE_AGENTS[0])
  const currentStage = computed(() => DEMO_STAGES[stage.value])
  const activeId = computed(() => DEMO_STAGES[stage.value].role)
  let heartbeat: ReturnType<typeof setInterval> | undefined
  let nextStage: ReturnType<typeof setInterval> | undefined
  let arrival: ReturnType<typeof setTimeout> | undefined

  function selectAgent(id: string) { if (OFFICE_AGENTS.some(a => a.id === id)) selectedId.value = id }
  function advance() {
    if (stage.value >= DEMO_STAGES.length - 1) { playing.value = false; stopSequence(); return }
    stage.value += 1
    walkingId.value = activeId.value
    selectedId.value = activeId.value
    if (arrival) clearTimeout(arrival)
    arrival = setTimeout(() => { walkingId.value = null }, 1800)
  }
  function stopSequence() { if (nextStage) clearInterval(nextStage); nextStage = undefined }
  function togglePlay() {
    if (playing.value) { playing.value = false; stopSequence(); return }
    if (stage.value === DEMO_STAGES.length - 1) stage.value = 0
    playing.value = true
    nextStage = setInterval(advance, 6500)
  }
  function reset() {
    stopSequence(); if (arrival) clearTimeout(arrival)
    playing.value = false; stage.value = 0; walkingId.value = null; selectedId.value = 'chief'; tick.value = 0
  }
  function position(agent: OfficeAgent): PetPosition {
    if (!motionEnabled.value) return { x: agent.x, y: agent.y, motion: 'idle', flip: false }
    if (walkingId.value === agent.id) return { x: agent.x + 65, y: agent.y - 15, motion: 'walking', flip: false }
    if (activeId.value === agent.id) return { x: agent.x, y: agent.y, motion: stage.value === 4 ? 'waiting' : 'working', flip: false }
    const i = OFFICE_AGENTS.indexOf(agent)
    const wander = (tick.value + i) % 9 === 0 && agent.team !== 'chief'
    return { x: agent.x + (wander ? (i % 2 ? 45 : -42) : 0), y: agent.y + (wander ? -24 : 0), motion: wander ? 'walking' : 'idle', flip: wander && i % 2 === 0 }
  }
  onMounted(() => {
    if (typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches) motionEnabled.value = false
    heartbeat = setInterval(() => { if (motionEnabled.value) tick.value += 1 }, 5200)
  })
  onBeforeUnmount(() => { if (heartbeat) clearInterval(heartbeat); stopSequence(); if (arrival) clearTimeout(arrival) })
  return { selectedId, selectedAgent, stage, playing, motionEnabled, currentStage, activeId, position, selectAgent, advance, togglePlay, reset }
}
