<script setup lang="ts">
/**
 * 产出形态切换条。
 *
 * 为什么需要它：同一个问题往往有多种正确形态 —— 问「老年人应该吃什么」，
 * 科普解释、一日膳食、菜谱推荐都算答对。系统默认只给一种，用户想要的
 * 可能是另一种。与其让 AI 猜，不如把选择权交出来：
 * - 单击 = 立刻换一种（1 次生成）；
 * - 「多选」= 勾几种一起生成（并行，总耗时≈最慢那个）。
 *
 * 为什么不做成「先问再答」：那会给每一次提问都加一个回合，
 * 而大多数问题（"帮我排一天食谱"）形态是明确的。
 */
import { ref } from 'vue'

const emit = defineEmits<{ (e: 'pick', forms: string[]): void }>()

const FORMS = [
  { key: 'qa', label: '科普解释' },
  { key: 'diet', label: '一日膳食' },
  { key: 'food_recommend', label: '菜谱推荐' },
  { key: 'exercise', label: '运动方案' }
]

const multi = ref(false)
const picked = ref<string[]>([])

function toggle(key: string) {
  const i = picked.value.indexOf(key)
  if (i >= 0) picked.value.splice(i, 1)
  else picked.value.push(key)
}

function pickOne(key: string) {
  if (!multi.value) {
    emit('pick', [key])
    return
  }
  toggle(key)
}

function confirm() {
  if (!picked.value.length) return
  emit('pick', [...picked.value])
  picked.value = []
  multi.value = false
}
</script>

<template>
  <div class="form-switch">
    <span class="fs-label">换个形式</span>
    <button
      v-for="f in FORMS"
      :key="f.key"
      class="fs-chip"
      :class="{ on: multi && picked.includes(f.key) }"
      @click="pickOne(f.key)"
    >{{ f.label }}</button>

    <button class="fs-mode" :class="{ on: multi }" @click="multi = !multi">
      {{ multi ? '取消多选' : '多选' }}
    </button>
    <button v-if="multi" class="fs-go" :disabled="!picked.length" @click="confirm">
      生成所选{{ picked.length ? `（${picked.length}）` : '' }}
    </button>
  </div>
</template>
