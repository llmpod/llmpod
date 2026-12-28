import { closeAllDialog, goToPortalLogin, message } from '@repo/hooks'
import type { RouteLocationNormalized, Router } from 'vue-router'
import { useAuthStore } from '@/store/auth'

function resolveTenantRedirect(to: Partial<RouteLocationNormalized>): string | undefined {
  if (typeof to.fullPath === 'string' && to.fullPath) {
    return to.fullPath.startsWith('/tenant')
      ? to.fullPath
      : `/tenant${to.fullPath.startsWith('/') ? '' : '/'}${to.fullPath}`
  }
  if (typeof window !== 'undefined' && window.location.pathname.startsWith('/tenant')) {
    return `${window.location.pathname}${window.location.search}${window.location.hash}`
  }
  return undefined
}

export function setupGuard(router: Router) {
  // 命令式弹窗宿主 <DialogHost /> 挂在 App.vue,与 RouterView 平级,不随页面卸载:
  // 跨页面路由切换必须主动清场,同路径仅 query 变更(如 useEntryAction 清除 ?action)不误关当前页弹窗。
  router.afterEach((to, from) => {
    if (to?.path && from?.path && to.path === from.path) return
    closeAllDialog()
  })

  router.beforeEach(async (to) => {
    const auth = useAuthStore()
    const isLogin = !!auth.token

    if (to.meta.public) return true

    // 受保护页：未登录 → 整页跳 portal 登录页（带当前页 redirect）
    if (!isLogin) {
      const redirect = resolveTenantRedirect(to)
      goToPortalLogin(redirect ? { redirect } : undefined)
      return false
    }

    // 预取目标页组件 chunk:与下方 fetchProfile 网络往返并行,消除
    // 「profile 接口返回才触发 BasicLayout/页面 chunk 下载」的串行等待
    if (!auth.userInfo) {
      const prefetch = (to.matched ?? []).map((record) => record.components?.default).filter(Boolean)
      void Promise.allSettled(prefetch.map((load) => (load as () => Promise<unknown>)()))
    }

    // 首次进入拉取用户信息与可见菜单（401 时由请求层清 token 并跳登录）
    if (!auth.userInfo) await auth.fetchProfile()

    // 重定向等无 name 路由直接放行
    if (!to.name) return true

    // 一个菜单权限都没有 → 登录态已无意义,清 token 整页回登录页重新登录
    if (!Object.keys(auth.menus).length) {
      const notice = '账号无任何菜单权限,请重新登录'
      auth.clearToken()
      message.warning(notice)
      goToPortalLogin({ notice })
      return false
    }

    // 404 兜底页不参与菜单鉴权:直接展示页面不存在提示,不误弹「无操作权限」
    if (to.name === 'not-found') return true

    if (auth.hasMenu(String(to.name))) return true

    // 菜单被本人自助关闭(如登录落地页已隐藏)→ 静默换到第一个可用菜单;无菜单权限才提示
    const selfHidden = auth.menuEntry(String(to.name))?.enabled === false
    const first = auth.firstMenuName()
    if (!selfHidden) message.error('无操作权限')
    return first && first !== to.name ? { name: first } : false
  })
}
