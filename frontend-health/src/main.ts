import { createApp } from 'vue'
import { createPinia } from 'pinia'
import router from './router'
import axios from 'axios'
import App from './App.vue'
import './assets/style/tailwind.css'
// 正文表格/插图的样式只有一份实现，站内详情与展厅共用（变量在各容器上给）
import './styles/prose.css'
// 打印样式：文章要能离开屏幕（营养师出纸质单/附方案）
import './styles/print.css'
import { purgeUnscopedCache } from './utils/storage'

// 缓存键改成带身份段（`u12:workout_records`）之前写入的旧键没有归属信息，
// 无法判断属于哪个账号 —— 按方案要求直接舍弃，不猜测所有者。启动时清一次。
purgeUnscopedCache()

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.config.globalProperties.$axios = axios
app.mount('#app')
