<template>
  <div class="sc">
    <header class="sc-nav">
      <a class="brand" href="#/demo">
        <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 3c4.5 0 8 3.2 8 7.4 0 5.3-4.6 9.6-8 10.6-3.4-1-8-5.3-8-10.6C4 6.2 7.5 3 12 3z"
                fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" />
          <path d="M12 7.2v9.4M8.6 11.2h6.8" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
        </svg>
        <b>膳食智研</b><span>营养科普与饮食管理</span>
      </a>

      <!-- 站内锚点用按钮 + scrollIntoView：hash 路由下 href="#xxx" 会改掉路由 -->
      <nav v-if="anchors" class="links">
        <button v-for="a in anchors" :key="a.id" class="navlink" @click="jump(a.id)">{{ a.label }}</button>
      </nav>

      <a v-if="!hideEnter" class="enter" href="#/login">进入系统 <span>→</span></a>
    </header>

    <slot />

    <footer class="sc-foot">
      <p v-if="footNote">{{ footNote }}</p>
      <p>内容通过数据服务读取。营养科普用于日常健康参考，不替代个体化医疗建议。</p>
    </footer>
  </div>
</template>

<script setup lang="ts">
/**
 * 展厅外壳（导航 + 页脚 + 基础视觉变量）
 *
 * 三个详情页（文章 / 菜谱 / 食材）与展厅首页共用这一个壳，
 * 保证字体、色板、导航行为只有一份实现。
 */
withDefaults(defineProps<{
  anchors?: { id: string; label: string }[]
  footNote?: string
  hideEnter?: boolean
}>(), {
  anchors: () => [],
  footNote: '',
  hideEnter: false
})

function jump(id: string) {
  const el = document.getElementById(id)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
</script>

<style scoped>
.sc {
  --ink: #211c15;
  --muted: #7a7164;
  --line: rgba(33, 28, 21, 0.12);
  --paper: #fbf7ef;
  --card: #fffdf8;
  --amber: #a8651c;
  --amber-soft: #f3e6d1;
  background: var(--paper);
  color: var(--ink);
  min-height: 100vh;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
}
.sc :deep(*) { box-sizing: border-box; }

.sc-nav {
  display: flex; align-items: center; gap: 28px;
  padding: 18px 48px; border-bottom: 1px solid var(--line);
  position: sticky; top: 0; z-index: 20;
  background: rgba(251, 247, 239, 0.94);
  backdrop-filter: blur(6px);
}
.brand { display: flex; align-items: center; gap: 9px; color: var(--ink); text-decoration: none; }
.brand svg { color: var(--amber); }
.brand b { font-size: 15px; font-weight: 600; letter-spacing: .04em; }
.brand span { font-size: 11.5px; color: var(--muted); padding-left: 9px; border-left: 1px solid var(--line); }
.links { display: flex; gap: 22px; margin-left: 12px; }
.navlink {
  font-family: inherit; font-size: 13px; color: var(--muted);
  background: none; border: none; padding: 0; cursor: pointer;
}
.navlink:hover { color: var(--amber); }
.enter {
  margin-left: auto; font-size: 13px; color: var(--ink); text-decoration: none;
  border-bottom: 1px solid var(--ink); padding-bottom: 2px;
}
.enter span { color: var(--amber); }
.enter:hover { color: var(--amber); border-color: var(--amber); }

.sc-foot { padding: 34px 48px 44px; font-size: 11.5px; color: var(--muted); }
.sc-foot p { margin: 0 0 6px; }
.sc-foot code { font-size: 11px; background: rgba(33,28,21,.06); padding: 1px 5px; border-radius: 3px; }

@media (max-width: 1080px) {
  .sc-nav { padding: 14px 24px; gap: 16px; }
  .links { display: none; }
  .sc-foot { padding: 26px 24px 34px; }
}

/* 430px 下品牌名 + 副标题 + 进入系统会撑出横向滚动条（整页被推到 500px 宽，
   表格的窄屏卡片布局因此看起来被截断）→ 窄屏只留品牌名 */
@media (max-width: 560px) {
  .sc-nav { padding: 12px 16px; gap: 10px; }
  .brand span { display: none; }
  .brand b { font-size: 14px; }
  .enter { font-size: 12px; }
}
</style>
