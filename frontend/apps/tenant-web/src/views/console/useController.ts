import type { Component } from 'vue'
import {
  AddOutline,
  BarChartOutline,
  FlashOutline,
  PeopleOutline,
  SettingsOutline,
  TimeOutline,
} from '@vicons/ionicons5'
import { useAuthStore } from '@/store/auth'
import { useStore } from './useStore'

/** 定时刷新间隔:工作台整屏聚合每 30s 静默拉一轮 */
const REFRESH_INTERVAL_MS = 30_000

export function useController() {
  const auth = useAuthStore()
  const router = useRouter()
  const { statCards, trendDays, trendCalls, myModels, recentCalls, wallet, fetchConsole } =
    useStore()

  /** 页面加载态:数据请求期间展示骨架屏 */
  const loading = ref(true)

  /** 按当前时段生成问候语 */
  const greeting = computed(() => {
    const hour = new Date().getHours()
    if (hour < 6) return '凌晨好'
    if (hour < 12) return '早上好'
    if (hour < 14) return '中午好'
    if (hour < 18) return '下午好'
    return '晚上好'
  })

  /** 快捷操作(跳转对应功能页,动作型入口附带一次性 action 参数直达弹窗) */
  const quickActions: ReadonlyArray<{
    label: string
    icon: Component
    name: string
    query?: Record<string, string>
  }> = [
    { label: '创建API Key', icon: AddOutline, name: 'api-key', query: { action: 'create' } },
    { label: '在线调试', icon: FlashOutline, name: 'playground' },
    { label: '团队管理', icon: PeopleOutline, name: 'team' },
    { label: '调用统计', icon: BarChartOutline, name: 'statistics' },
    { label: '设置', icon: SettingsOutline, name: 'config' },
  ]

  /** 跳转指定路由 */
  function goRoute(name: string, query?: Record<string, string>) {
    if (query) void router.push({ name, query })
    else void router.push({ name })
  }

  /** 定时刷新:可见时每 30s 静默拉一轮(失败静默重试);标签页隐藏暂停,回到前台立即刷新 */
  let refreshTimer: ReturnType<typeof setTimeout> | undefined
  let disposed = false

  function clearRefreshTimer() {
    if (refreshTimer !== undefined) {
      clearTimeout(refreshTimer)
      refreshTimer = undefined
    }
  }

  function scheduleNextRefresh() {
    if (disposed || document.hidden) return
    if (refreshTimer !== undefined) return
    refreshTimer = setTimeout(() => void refresh(), REFRESH_INTERVAL_MS)
  }

  async function refresh() {
    if (disposed) return
    clearRefreshTimer()
    try {
      await fetchConsole()
    } catch {
      // 单次刷新失败静默跳过,下个周期自动重试
    }
    scheduleNextRefresh()
  }

  function onVisibilityChange() {
    if (document.hidden) clearRefreshTimer()
    else void refresh()
  }

  onMounted(() => {
    void fetchConsole()
      .catch(() => {})
      .then(() => {
        loading.value = false
      })
      .finally(scheduleNextRefresh)
    document.addEventListener('visibilitychange', onVisibilityChange)
  })
  onUnmounted(() => {
    disposed = true
    clearRefreshTimer()
    document.removeEventListener('visibilitychange', onVisibilityChange)
  })

  return {
    loading,
    greeting,
    username: computed(() => auth.userInfo?.username),
    quickActions,
    goRoute,
    statCards,
    trendDays,
    trendCalls,
    myModels,
    recentCalls,
    wallet,
    TimeOutline,
  }
}
