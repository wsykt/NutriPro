<script setup lang="ts">
import { computed, type Component } from 'vue'
import { useRouter } from 'vue-router'
import { BookOpen, LayoutGrid } from 'lucide-vue-next'

/**
 * 星轨面包屑（首页 / 中转站 / 当前页）。
 *
 * 为什么抽组件
 * -----------
 * 改造前 5 个视图（AiConsult / Articles / RecipeLibrary / FoodInput /
 * FoodSearch）各自内联了同一套 17 行模板 + 20 行 CSS + goHome/goHub，
 * 只有「中转站文案/图标」和「叶子文案/图标」不同。改一次面包屑样式要同步
 * 改 5 处，漏一处就会出现"同一个站点两种长相"。
 *
 * 路由口径（原本就一致，收在这里）
 * -----------
 * 首页 → /dashboard/home；中转站 → /dashboard/hub?group=xxx
 * （knowledge / diet / recipe）。group 由调用方按所在分区传。
 */
const props = withDefaults(defineProps<{
  /** 中转站节点文案，如「知识中心」「饮食管理」「菜谱美食」 */
  hubLabel: string
  /** 当前页（叶子）节点文案 */
  leafLabel: string
  /** 中转站节点图标，默认 BookOpen */
  hubIcon?: Component
  /** 叶子节点图标 */
  leafIcon?: Component
  /** 中转站分组的 group 查询参数 */
  hubGroup?: string
  /** 是否允许被 flex 压缩。默认 false（不压缩）——AiConsult/Articles/RecipeLibrary 的原行为；
   *  FoodInput/FoodSearch 的顶行要能压缩，传 true。 */
  allowShrink?: boolean
  /** 根节点右边距，默认 0（AiConsult 原本是 6px） */
  marginRight?: string
  /** 窄屏（≤760px）是否隐藏。Articles/RecipeLibrary 原本隐藏，传 true；
   *  FoodInput/FoodSearch 原本不隐藏，传 false。 */
  hideOnMobile?: boolean
}>(), {
  hubIcon: undefined,
  leafIcon: undefined,
  hubGroup: '',
  allowShrink: false,
  marginRight: '',
  hideOnMobile: false,
})

const router = useRouter()

function goHome() {
  router.push('/dashboard/home')
}

function goHub() {
  router.push(props.hubGroup
    ? { path: '/dashboard/hub', query: { group: props.hubGroup } }
    : { path: '/dashboard/hub' })
}

// flex-shrink / margin-right 原本在各视图 CSS 里有细微差别，用内联样式精确复刻，
// 避免"统一"顺带改掉了某一处的布局。
const rootStyle = computed(() => ({
  flexShrink: props.allowShrink ? 1 : 0,
  marginRight: props.marginRight || undefined,
}))
</script>

<template>
  <div class="star-crumbs" :class="{ 'is-hidden-mobile': hideOnMobile }" :style="rootStyle">
    <span class="crumb-wrap">
      <button class="crumb-node" @click="goHome"><span class="nd"><LayoutGrid :size="12" /></span>首页</button>
    </span>
    <span class="crumb-wrap">
      <span class="crumb-link"></span>
      <button class="crumb-node" @click="goHub">
        <span class="nd"><component :is="hubIcon || BookOpen" :size="12" /></span>{{ hubLabel }}
      </button>
    </span>
    <span class="crumb-wrap">
      <span class="crumb-link"></span>
      <span class="crumb-node hot">
        <span class="nd"><component :is="leafIcon || BookOpen" :size="13" /></span>{{ leafLabel }}
      </span>
    </span>
  </div>
</template>

<style scoped>
.star-crumbs { display: flex; align-items: center; }
.crumb-wrap { display: flex; align-items: center; }
.crumb-link { width: 42px; height: 0; border-top: 1.5px dashed rgba(184, 134, 59, 0.45); margin: 0 5px; }
.crumb-node {
  display: inline-flex; align-items: center; gap: 7px;
  font-size: 11.5px; color: #8C7A5E;
  background: none; border: none; padding: 0;
  font-family: inherit; letter-spacing: 0.04em;
}
.crumb-node .nd {
  width: 22px; height: 22px; border-radius: 50%;
  border: 1px solid rgba(217, 162, 74, 0.4); color: #8C7A5E;
  display: flex; align-items: center; justify-content: center;
  background: rgba(24, 19, 12, 0.9); transition: 0.25s;
}
button.crumb-node { cursor: pointer; transition: color 0.25s ease; }
button.crumb-node:hover { color: #E8B973; }
.crumb-node.hot { color: #F6EAD6; font-weight: 700; }
.crumb-node.hot .nd {
  color: #E8B973; border-color: #E8B973;
  background: radial-gradient(circle at 34% 30%, #3A2E1B, #1A140C 72%);
  box-shadow: 0 0 14px rgba(217, 162, 74, 0.45);
}
/* 窄屏隐藏（原本写在 Articles/RecipeLibrary 各自的 @media 里）。
   用「类选择器 + 作用域属性」把特异性抬到 (0,3,0)，压过上面同文件的
   .star-crumbs 基础规则 —— 否则两条特异性相同，谁生效取决于打包器的
   样式注入顺序，属于"看运气"的布局。 */
@media (max-width: 760px) {
  .star-crumbs.is-hidden-mobile { display: none; }
}
</style>
