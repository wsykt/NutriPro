import { createApp } from 'vue'
import App from './App.vue'
import './style.css'
import { purgeUnscopedCache } from '../utils/storage'

// 与主站入口保持一致：清掉身份隔离上线前留下的无归属缓存
purgeUnscopedCache()

createApp(App).mount('#ainative')
