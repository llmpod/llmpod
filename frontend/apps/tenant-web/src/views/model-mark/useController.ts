import { onBeforeUnmount, onMounted } from 'vue'
import { copyToClipboard, message } from '@repo/hooks'
import { resolvePlaygroundMode } from '@repo/naive-ui'
import {
  MODEL_TYPE_ORDER,
  modelTypeMap,
  useStore,
  type ModelType,
  type RouteData,
} from './useStore'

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
  /** 模型类型筛选 */
  const selectedType = ref<TypeFilter>('all')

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

  /** 分类胶囊选项:仅展示当前实际存在的类型 */
  const typeOptions = computed<FilterOption<TypeFilter>[]>(() => {
    const counts = new Map<ModelType, number>()
    for (const model of records.value) {
      counts.set(model.model_type, (counts.get(model.model_type) ?? 0) + 1)
    }
    const items: FilterOption<TypeFilter>[] = [
      { value: 'all', label: '全部', count: records.value.length },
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

  const filtered = computed(() => {
    const text = keyword.value.trim().toLowerCase()
    return records.value.filter((model) => {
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
  })

  /** 是否存在任意生效中的筛选条件 */
  const hasActiveFilters = computed(
    () => selectedType.value !== 'all' || keyword.value.trim().length > 0,
  )

  function resetFilters() {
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
    selectedType,
    typeOptions,
    hasActiveFilters,
    resetFilters,
    copiedModelId,
    copyModelName,
    loading,
    filtered,
    openDetail,
    goPlayground,
    activeModel,
    detailDrawerShow,
  }
}
