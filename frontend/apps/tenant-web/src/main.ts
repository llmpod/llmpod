import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { dismissSplash } from '@repo/hooks'
import App from './App.vue'
import { router } from './router'
import { useAuthStore } from './store/auth'
import 'virtual:uno.css'
import '@repo/naive-ui/styles'
import './styles/index.css'

// 等初始导航完成(守卫拉 profile + 懒加载路由 chunk)再挂载,挂载完成后由 dismissSplash 淡出移除首屏 splash,
// 首屏内容就绪才退场且避免直接替换造成的硬切;若提前移除会露出空 RouterView 造成白屏间隙。
// 初始导航失败(接口 500/断网等)也照常挂载并退场 splash:MessageHost 随 App 渲染,保持错误提示可见
const pinia = createPinia()
const app = createApp(App).use(pinia).use(router)

// 打破鉴权启动瀑布:若已持有 token,立即并行触发后台 profile/menus 校验(命中 sessionStorage SWR 快照时首屏 0ms 放行)
const auth = useAuthStore(pinia)
if (auth.token) {
  void auth.fetchProfile().catch(() => undefined)
}

router
  .isReady()
  .catch(() => undefined)
  .then(() => {
    app.mount('#app')
    dismissSplash()
  })
