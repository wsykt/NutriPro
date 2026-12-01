<template>
  <div id="app">
    <!-- 演示模式横幅（T9 / C09）：明示当前看的是演示数据还是实时数据 -->
    <div v-if="isDemoSource"
         class="fixed top-0 left-0 right-0 z-[9999] bg-amber-500 text-white text-center text-xs py-1 font-medium">
      演示模式：当前展示的是演示数据，不写入真实记录
    </div>

    <!-- 全局底层呼吸柔光 -->
    <div class="ambient-glow ambient-glow-green"></div>
    <div class="ambient-glow ambient-glow-blue"></div>

    <!-- 顶部导航（内部应用）：排除 dashboard/admin，同时排除登录/注册/重置密码/首次引导页，防止登录跳转过程中 isLoggedIn 先变 true 导致顶部导航栏闪现 -->
    <nav v-if="userStore.isLoggedIn && !$route.path.startsWith('/dashboard') && !$route.path.startsWith('/admin') && !$route.path.startsWith('/demo') && !isAuthPage($route.path)" class="sticky top-0 z-50 bg-white/95 backdrop-blur-sm px-6 md:px-12 py-3 border-b border-morandi-soft/50 shadow-sm">
      <div class="max-w-7xl mx-auto flex items-center justify-between">
        <router-link to="/" class="text-lg font-bold text-morandi-text">HealthManage</router-link>
        <div class="hidden md:flex gap-6 text-sm font-medium">
          <router-link to="/" class="text-morandi-lightText hover:text-morandi-accent transition-colors">首页</router-link>
          <router-link to="/dashboard/food-search" class="text-morandi-lightText hover:text-morandi-accent transition-colors">食物搜索</router-link>
          <router-link to="/dashboard/food-input" class="text-morandi-lightText hover:text-morandi-accent transition-colors">录入饮食</router-link>
          <router-link to="/dashboard/nutrition" class="text-morandi-lightText hover:text-morandi-accent transition-colors">营养分析</router-link>
          <router-link to="/dashboard/profile" class="text-morandi-lightText hover:text-morandi-accent transition-colors">个人中心</router-link>
          <router-link v-if="userStore.isAdmin" to="/admin" class="text-morandi-lightText hover:text-morandi-accent transition-colors">管理后台</router-link>
        </div>
        <button @click="handleLogout" class="text-sm text-morandi-lightText hover:text-morandi-accent cursor-pointer">
          退出登录
        </button>
      </div>
    </nav>

    <div class="min-h-screen content-layer" :class="(userStore.isLoggedIn && !$route.path.startsWith('/dashboard') && !$route.path.startsWith('/admin') && !$route.path.startsWith('/demo') && !isAuthPage($route.path)) ? 'py-6 md:py-8' : ''">
      <router-view v-slot="{ Component }">
        <transition name="fade" mode="out-in">
          <component :is="Component" />
        </transition>
      </router-view>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted } from 'vue'
import { usePendingOperations } from '@/composables/usePendingOperations'
import { ref } from 'vue'
import { getDataSource } from '@/utils/dataSource'
import { useRouter } from 'vue-router'
import { useUserStore } from './stores/user'

const router = useRouter()
const userStore = useUserStore()

// 这些页面即使 isLoggedIn 为 true 也不显示 App 级顶部导航（各自有独立 header，或登录跳转过程中会出现闪现）
const AUTH_PAGES = ['/login', '/register', '/forgot-password', '/onboarding']
function isAuthPage(path: string) {
  return AUTH_PAGES.some(p => path === p || path.startsWith(p + '/'))
}

// 切换账号时若留下结果待确认的写操作，给用户一个提示（T2 / C03）
usePendingOperations()

// 演示数据源标识：任何组件切到 fixture 后，这里会显示横幅。
// 用轮询而不是事件，是因为切换点分散在各演示页，事件总线会引入额外耦合。
const isDemoSource = ref(getDataSource() === 'fixture')
setInterval(() => { isDemoSource.value = getDataSource() === 'fixture' }, 500)

onMounted(() => { userStore.init() })

const handleLogout = () => {
  userStore.logout()
  router.push('/')
}
</script>

<style>
.fade-enter-active, .fade-leave-active {
  transition: opacity 0.25s ease;
}
.fade-enter-from, .fade-leave-to {
  opacity: 0;
}

/* 尊重系统「减少动态效果」：关掉路由切换的淡入与全局动画。
   无障碍要求，同时让自动化截图（Edge --force-prefers-reduced-motion）拿到稳定终态。 */
@media (prefers-reduced-motion: reduce) {
  .fade-enter-active, .fade-leave-active { transition: none !important; }
  .fade-enter-from, .fade-leave-to { opacity: 1 !important; }
  *, *::before, *::after {
    animation-duration: .001ms !important;
    animation-delay: 0ms !important;
    transition-duration: .001ms !important;
  }
}
</style>
