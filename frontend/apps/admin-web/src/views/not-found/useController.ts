import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CompassOutline } from '@vicons/ionicons5'
import { useAuthStore } from '@/store/auth'

/** 是否为 portal 登录页路径(登录后整页重定向进入时,不视作可退回的站内历史) */
const isLoginPath = (path: string): boolean => /^\/login(?:[/?#]|$)/.test(path)

export function useController() {
  const route = useRoute()
  const router = useRouter()
  const auth = useAuthStore()

  /** 当前未命中的访问路径 */
  const currentPath = computed(() => route.fullPath || route.path || '/')

  /** 是否存在可退回的站内上一页历史 */
  const canGoBack = computed(() => {
    const back = router.options?.history?.state?.back
    return typeof back === 'string' && back.length > 0 && !isLoginPath(back)
  })

  /** 返回第一个有权限且未隐藏/未关闭的菜单页;无可用菜单时退回根路径 */
  function goHome() {
    const first = auth.firstMenuName()
    void router.replace(first ? { name: first } : { path: '/' })
  }

  /** 返回上一页;无站内历史时兜底回首页 */
  function goBack() {
    if (canGoBack.value) {
      router.back()
      return
    }
    goHome()
  }

  return {
    CompassOutline,
    currentPath,
    canGoBack,
    goHome,
    goBack,
  }
}
