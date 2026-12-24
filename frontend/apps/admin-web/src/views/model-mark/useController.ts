import { h, onBeforeUnmount, onMounted } from 'vue'
import { CheckmarkOutline, CopyOutline } from '@vicons/ionicons5'
import { NIcon } from 'naive-ui'
import { copyToClipboard, message, useDialog } from '@repo/hooks'
import { resolvePlaygroundMode } from '@repo/naive-ui'
import ModelApiAccessDialog from './ModelApiAccessDialog.vue'
import {
  MODEL_TYPE_ORDER,
  modelTypeMap,
  useStore,
  type ModelType,
  type RouteData,
  type RouteStatus,
} from './useStore'

export type StatusFilter = 'all' | RouteStatus
export type TypeFilter = 'all' | ModelType

export interface FilterOption<T extends string> {
  value: T
  label: string
  count: number
}

export function useController() {
  const { records, loading, fetchModels, fetchProxyEndpoint } = useStore()
  const router = useRouter()

  /** 关键词搜索(按名称/描述/能力标签/模型类型本地过滤) */
  const keyword = ref('')
  /** 状态筛选(方案 A:默认全部,已发布优先分组呈现) */
  const selectedStatus = ref<StatusFilter>('all')
  /** 模型类型筛选 */
  const selectedType = ref<TypeFilter>('all')
  /** 全部视图下「已下架」分区是否折叠(默认展开) */
  const unpublishedCollapsed = ref(false)

  /** 卡片内快捷复制模型名反馈 */
  const copiedModelId = ref<number | null>(null)
  let copyTimer: ReturnType<typeof setTimeout> | undefined

  onMounted(() => {
    void fetchModels()
    // 数据面接入地址:与模型列表并行拉取,失败静默
    void fetchProxyEndpoint()
  })

  onBeforeUnmount(() => {
    if (copyTimer) clearTimeout(copyTimer)
  })

  /** 顶栏状态分段选项(含实时数量) */
  const statusOptions = computed<FilterOption<StatusFilter>[]>(() => {
    let publishedCount = 0
    let unpublishedCount = 0
    for (const model of records.value) {
      if (model.status === 'published') publishedCount += 1
      else unpublishedCount += 1
    }
    return [
      { value: 'all', label: '全部', count: records.value.length },
      { value: 'published', label: '已发布', count: publishedCount },
      { value: 'unpublished', label: '已下架', count: unpublishedCount },
    ]
  })

  /** 当前状态范围内的模型集合 */
  const statusScoped = computed(() => {
    if (selectedStatus.value === 'all') return records.value
    return records.value.filter((model) => model.status === selectedStatus.value)
  })

  /** 分类标签选项:仅展示当前状态范围内实际存在的类型 */
  const typeOptions = computed<FilterOption<TypeFilter>[]>(() => {
    const counts = new Map<ModelType, number>()
    for (const model of statusScoped.value) {
      counts.set(model.model_type, (counts.get(model.model_type) ?? 0) + 1)
    }
    const items: FilterOption<TypeFilter>[] = [
      { value: 'all', label: '全部', count: statusScoped.value.length },
    ]
    const seen = new Set<ModelType>()
    for (const type of MODEL_TYPE_ORDER) {
      const count = counts.get(type) ?? 0
      if (count > 0) {
        items.push({ value: type, label: modelTypeMap[type] ?? type, count })
        seen.add(type)
      }
    }
    // 兜底:后端新增未知类型时不丢弃
    for (const [type, count] of counts.entries()) {
      if (!seen.has(type) && count > 0) {
        items.push({ value: type, label: modelTypeMap[type] ?? type, count })
      }
    }
    return items
  })

  // 切换状态后,若已选类型在新状态下已不存在,自动回到「全部」,避免落入空白页
  watch(selectedStatus, () => {
    if (selectedType.value === 'all') return
    const exists = statusScoped.value.some((model) => model.model_type === selectedType.value)
    if (!exists) selectedType.value = 'all'
  })

  /** 筛选并排序后的展示列表:已发布始终优先,同状态内保持原有相对顺序 */
  const filtered = computed(() => {
    const text = keyword.value.trim().toLowerCase()
    const list = statusScoped.value.filter((model) => {
      if (selectedType.value !== 'all' && model.model_type !== selectedType.value) {
        return false
      }
      if (!text) return true
      const typeLabel = (modelTypeMap[model.model_type] ?? model.model_type).toLowerCase()
      return (
        model.name.toLowerCase().includes(text) ||
        (model.description ?? '').toLowerCase().includes(text) ||
        model.tags.some((tag) => tag.toLowerCase().includes(text)) ||
        typeLabel.includes(text)
      )
    })
    return [...list].sort((a, b) => {
      const weightA = a.status === 'published' ? 0 : 1
      const weightB = b.status === 'published' ? 0 : 1
      return weightA - weightB
    })
  })

  /** 按状态拆分的分组集合(供「全部」视图分区排布,避免已发布与已下架同行混排断层) */
  const publishedFiltered = computed(() =>
    filtered.value.filter((model) => model.status === 'published'),
  )
  const unpublishedFiltered = computed(() =>
    filtered.value.filter((model) => model.status !== 'published'),
  )

  /** 仅在「全部」视图且两类状态同时存在时分区显示 */
  const shouldGroupByStatus = computed(
    () =>
      selectedStatus.value === 'all' &&
      publishedFiltered.value.length > 0 &&
      unpublishedFiltered.value.length > 0,
  )

  /** 是否存在任意生效中的筛选条件(用于空态展示「重置筛选」按钮) */
  const hasActiveFilters = computed(
    () =>
      selectedStatus.value !== 'all' ||
      selectedType.value !== 'all' ||
      keyword.value.trim().length > 0,
  )

  function resetFilters() {
    selectedStatus.value = 'all'
    selectedType.value = 'all'
    keyword.value = ''
  }

  /** 一键复制模型名称 */
  async function copyModelName(model: RouteData) {
    try {
      await copyToClipboard(model.name)
      copiedModelId.value = model.id
      message.success('已复制模型名称')
      if (copyTimer) clearTimeout(copyTimer)
      copyTimer = setTimeout(() => {
        copiedModelId.value = null
      }, 1500)
    } catch {
      message.error('复制失败，请手动复制')
    }
  }

  /** 当前查看的模型 + 详情抽屉显隐 */
  const activeModel = ref<RouteData | null>(null)
  const detailDrawerShow = ref(false)

  /** 点击卡片:打开模型详情抽屉 */
  function openDetail(model: RouteData) {
    activeModel.value = model
    detailDrawerShow.value = true
  }

  /** 点击卡片「接入」按钮:弹窗打开该模型的 API 接入示例 */
  function openApiAccess(model: RouteData) {
    useDialog({
      title: () =>
        h('div', { class: 'flex min-w-0 items-center gap-[.5rem] pr-[.8rem]' }, [
          h(
            'span',
            {
              class: 'min-w-0 truncate font-mono text-base font-semibold text-strong',
              title: model.name,
            },
            model.name,
          ),
          h(
            'button',
            {
              type: 'button',
              class:
                'inline-flex h-[2.4rem] w-[2.4rem] shrink-0 cursor-pointer items-center justify-center rounded-[.5rem] border-none bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong',
              title: copiedModelId.value === model.id ? '已复制' : '复制模型名',
              'aria-label': `复制模型名称 ${model.name}`,
              onClick: () => void copyModelName(model),
            },
            [
              h(NIcon, {
                size: 15,
                component: copiedModelId.value === model.id ? CheckmarkOutline : CopyOutline,
              }),
            ],
          ),
        ]),
      component: ModelApiAccessDialog,
      props: { model },
      area: 56,
      btn: false,
      dialogProps: { maskClosable: true },
    })
  }

  /** 在线调试:跳转 Playground,携带模型名;图像/视频类同步附带 ?tab= 一步定位工坊 */
  function goPlayground(model: RouteData) {
    const mode = resolvePlaygroundMode(model.model_type)
    const query: Record<string, string> = { model: model.name }
    if (mode && mode !== 'chat') query.tab = mode
    router.push({ name: 'playground', query })
  }

  return {
    records,
    keyword,
    selectedStatus,
    selectedType,
    unpublishedCollapsed,
    statusOptions,
    typeOptions,
    hasActiveFilters,
    resetFilters,
    copiedModelId,
    copyModelName,
    loading,
    filtered,
    publishedFiltered,
    unpublishedFiltered,
    shouldGroupByStatus,
    openDetail,
    openApiAccess,
    goPlayground,
    activeModel,
    detailDrawerShow,
  }
}
