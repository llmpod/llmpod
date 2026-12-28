import { onMounted, ref } from 'vue'
import { NTag } from 'naive-ui'
import { LmTableGroup } from '@repo/naive-ui'
import type { LmSelectAction } from '@repo/naive-ui'
import type { SelectOption } from 'naive-ui'
import { useTable, useOperate, useDialog } from '@repo/hooks'
import { listTenantKeys, type ApiKeyData } from '@/api/api-key'
import {
  useStore,
  logStatusMap,
  statusFilterOptions,
  formatDecimal,
  formatNumber,
  formatDateTime,
  disableFutureDate,
  formatMediaUsageSummary,
  type RequestLogData,
} from './useStore'

export function useController() {
  const { request } = useStore()

  /** 本租户 Key 下拉选项(api_key_id 筛选用;失败不阻塞页面) */
  const apiKeyOptions = ref<SelectOption[]>([])

  async function fetchKeyOptions() {
    try {
      const keys: ApiKeyData[] = await listTenantKeys()
      apiKeyOptions.value = keys.map((k) => ({
        label: `#${k.id} ${k.name}`,
        value: k.id,
      }))
    } catch {
      // 选项加载失败不阻塞页面,筛选选项为空
    }
  }

  onMounted(fetchKeyOptions)

  /** 查看详情:弹窗展示请求/响应 body */
  function openDetail(row: RequestLogData) {
    useDialog({
      title: '调用日志详情',
      component: () => import('./RequestLogDetail.vue'),
      area: 70,
      props: { requestId: row.request_id },
      btn: false,
    })
  }

  const selectActions: LmSelectAction<RequestLogData>[] = [
    { title: '详情', onClick: openDetail },
  ]

  const {
    LmTable,
    LmPage,
    LmRefresh,
    LmColumn,
    LmSearch,
    param,
    search,
    hasActiveQuery,
    reset,
  } = useTable<
    RequestLogData,
    {
      status: string
      model: string
      api_key_id: number | null
      dateRange: [number, number] | null
    }
  >({
    request,
    param: { status: '', model: '', api_key_id: null, dateRange: null },
    columns: [
      { title: '模型别名', key: 'model_alias', minWidth: 140, hideable: false },
      { title: '调用类型', key: 'operation', width: 160 },
      {
        title: '状态',
        key: 'status',
        width: 100,
        render: (row) => {
          const conf = logStatusMap[row.status] ?? { label: row.status, type: 'default' }
          return h(
            NTag,
            { type: conf.type, size: 'small', bordered: false },
            { default: () => conf.label },
          )
        },
      },
      {
        title: '重试',
        key: 'retry_count',
        width: 80,
        align: 'right',
        render: (row) =>
          row.retry_count > 0
            ? h(
                NTag,
                { type: 'warning', size: 'small', bordered: false },
                { default: () => `${row.retry_count} 次` },
              )
            : h('span', { class: 'text-secondary' }, '0'),
      },
      {
        title: '用量',
        key: 'total_tokens',
        width: 190,
        align: 'right',
        render: (row) => {
          const mediaUsage = formatMediaUsageSummary(row)
          if (mediaUsage) {
            return h('div', { class: 'flex flex-col items-end gap-[.25rem]' }, [
              h('span', mediaUsage),
              ...(row.usage_estimated
                ? [
                    h(
                      NTag,
                      { size: 'small', type: 'warning', bordered: false },
                      { default: () => '估算' },
                    ),
                  ]
                : []),
            ])
          }
          return h('div', { class: 'flex flex-col items-end gap-[.15rem]' }, [
            h('span', `${formatNumber(row.prompt_tokens)} + ${formatNumber(row.completion_tokens)}`),
            h('div', { class: 'flex items-center gap-[.3rem]' }, [
              h('span', { class: 'text-xs text-secondary' }, `= ${formatNumber(row.total_tokens)}`),
              ...(row.usage_estimated
                ? [
                    h(
                      NTag,
                      { size: 'small', type: 'warning', bordered: false },
                      { default: () => '估算' },
                    ),
                  ]
                : []),
            ]),
          ])
        },
      },
      {
        title: '缓存',
        key: 'cached_tokens',
        width: 100,
        align: 'right',
        render: (row) => formatNumber(row.cached_tokens),
      },
      {
        title: '费用',
        key: 'cost',
        width: 110,
        align: 'right',
        render: (row) => formatDecimal(row.cost),
      },
      {
        title: '延迟',
        key: 'latency_ms',
        width: 100,
        align: 'right',
        render: (row) => (row.latency_ms == null ? '—' : `${row.latency_ms} ms`),
      },
      {
        title: '时间',
        key: 'created_at',
        width: 150,
        render: (row) => formatDateTime(row.created_at),
      },
      useOperate<RequestLogData>(selectActions, { width: 90 }),
    ],
    rowKey: 'id',
    config: {
      pagination: { pageSize: 20 },
      tableProps: { flexHeight: false },
      request: { pageSizeField: 'page_size' },
    },
  })

  /** 状态筛选变更:回第 1 页并请求 */
  function onStatusChange(value: string | number) {
    param.status = String(value)
    void search()
  }

  /** API Key 筛选变更:回第 1 页并请求 */
  function onApiKeyChange(value: number | null) {
    param.api_key_id = value
    void search()
  }

  /** 时间范围筛选变更(清空=全时间):回第 1 页并请求 */
  function onDateRangeChange(value: [number, number] | null) {
    param.dateRange = value
    void search()
  }

  return {
    LmTableGroup,
    LmTable,
    LmPage,
    LmRefresh,
    LmColumn,
    LmSearch,
    statusFilterOptions,
    apiKeyOptions,
    disableFutureDate,
    param,
    onStatusChange,
    onApiKeyChange,
    onDateRangeChange,
    openDetail,
    hasActiveQuery,
    reset,
  }
}
