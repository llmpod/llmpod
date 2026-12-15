import { useStore } from './useStore'
import { useAuthStore } from '@/store/auth'
import { usePolling } from '@/analytics/usePolling'

/** 定时刷新间隔:平台总览整屏每 30s 静默拉一轮(§0) */
const REFRESH_INTERVAL_MS = 30_000

/** 上游依赖卡片内容区静态样式(模块级常量,避免模板内联字面量每次 render 触发 LmCard 子组件重渲染) */
export const UPSTREAM_CARD_CONTENT_STYLE = { display: 'flex', flexDirection: 'column' } as const

export function useController() {
  const router = useRouter()
  const auth = useAuthStore()
  const {
    kpiCards,
    trendView,
    trendTotalsText,
    upstreamCards,
    banner,
    serviceInfo,
    nodesInfo,
    gpuInfo,
    gpuPools,
    deploySummary,
    deployList,
    fetchOverview,
  } = useStore()

  /** 首屏加载态:数据请求期间展示骨架屏;后续轮询静默更新 */
  const loading = ref(true)

  /** 轮询 fetcher:轻量原生 SVG 趋势图直接响应 trendView 变更,零 ECharts 开销 */
  async function fetchAll() {
    await fetchOverview()
  }

  const { refresh: poll } = usePolling(fetchAll, REFRESH_INTERVAL_MS)

  onMounted(() => {
    void poll().then(() => {
      loading.value = false
    })
  })

  /** 本地/外部上游汇总双行(稳定 computed 引用,避免模板内联数组字面量反复新建) */
  const upstreamSummaryList = computed(() =>
    upstreamCards.value ? [upstreamCards.value.local, upstreamCards.value.external] : [],
  )

  /** 上游需关注供应商数(无上游数据时 0) */
  const upstreamAttentionCount = computed(
    () => upstreamCards.value?.providers.filter((item) => item.attention).length ?? 0,
  )

  /** 横幅标题:正常 / N 项需关注 */
  const bannerTitleText = computed(() =>
    banner.value.ok ? '正常' : `${banner.value.items.length} 项需关注`,
  )

  /** 横幅摘要:需关注项以 · 连接;正常时为空 */
  const bannerDetailText = computed(() => (banner.value.ok ? '' : banner.value.items.join(' · ')))

  /** 跳转开关:目标页面无菜单权限时隐藏跳转入口(口径同路由守卫 hasMenu) */
  const canDeploy = computed(() => auth.hasMenu('deploy'))
  const canNodePool = computed(() => auth.hasMenu('node-pool'))

  /** 跳转部署列表并按状态自动筛选 */
  function goDeployStatus(status: string) {
    void router.push({ name: 'deploy', query: { action: 'status', status } })
  }

  /** 跳转指定部署详情视图 */
  function goDeployDetail(id: string) {
    void router.push({ name: 'deploy', query: { action: 'detail', id } })
  }

  /** 跳转集群拓扑详情(?topology=<clusterId> 由集群列表页解析) */
  function goClusterDetail(id: number) {
    void router.push({ name: 'node-pool', query: { topology: String(id) } })
  }

  return {
    loading,
    banner,
    bannerTitleText,
    bannerDetailText,
    kpiCards,
    trendView,
    trendTotalsText,
    upstreamCards,
    upstreamSummaryList,
    upstreamCardContentStyle: UPSTREAM_CARD_CONTENT_STYLE,
    upstreamAttentionCount,
    serviceInfo,
    nodesInfo,
    gpuInfo,
    gpuPools,
    deploySummary,
    deployList,
    canDeploy,
    canNodePool,
    goDeployStatus,
    goDeployDetail,
    goClusterDetail,
  }
}
