import { onBeforeUnmount } from 'vue'
import { NIcon, NSwitch, NTag } from 'naive-ui'
import { LmTableGroup } from '@repo/naive-ui'
import type { LmSelectAction } from '@repo/naive-ui'
import { useTable, useOperate, useDialog, useConfirm, useEntryAction, message } from '@repo/hooks'
import { protocolBrandIcon } from '@/views/node-pool/topology/components/brandIcons'
import EndpointForm from './EndpointForm.vue'
import {
  useStore,
  healthStatusMap,
  type EndpointData,
} from './useStore'

export function useController() {
  const { request, toggleEnabled, remove, testConnection, subscribe } = useStore()

  /** 删除：二次确认 */
  async function onRemove(row: EndpointData) {
    try {
      await useConfirm({
        title: '删除端点',
        content: `确定删除端点「${row.name}」吗？删除后不可恢复。若已有已发布的模型挂载了该端点，删除后这些模型将失去该上游，可能导致调用失败。`,
        confirmText: '删除',
        cancelText: '取消',
      })
      await remove(row.id)
      message.success(`已删除：${row.name}`)
    } catch {
      // 取消
    }
  }

  /** 切换中的行 id：确认弹窗与接口请求期间置 loading，防重复点击 */
  const togglingIds = ref(new Set<number>())

  /** 切换启用状态（二次确认）：停用即时退出数据面候选集，需说明影响面 */
  async function onToggleEnabled(row: EndpointData) {
    if (togglingIds.value.has(row.id)) return
    togglingIds.value.add(row.id)
    const action = row.enabled ? '停用' : '启用'
    const content = row.enabled
      ? `确定停用端点「${row.name}」吗？停用后该端点立即退出调用候选集。若已有已发布的模型挂载了该端点，这些模型将失去该上游，可能导致调用失败。记录保留，可随时重新启用。`
      : `确定启用端点「${row.name}」吗？`
    try {
      await useConfirm({
        title: `${action}端点`,
        content,
        confirmText: action,
        cancelText: '取消',
      })
      const enabled = await toggleEnabled(row)
      message.success(enabled ? `已启用：${row.name}` : `已停用：${row.name}`)
    } catch {
      // 取消
    } finally {
      togglingIds.value.delete(row.id)
    }
  }

  /**
   * 测试连通性：向该端点真发一次最小 chat 请求（结论恒走 200，healthy 才是判定依据）。
   * 探的是该行已存配置，后端会把结论写回该行健康，store 的 notify 已联动表格刷新 ——
   * 「Key 被上游吊销」这类问题测一次就能在健康列上暴露。
   */
  async function onTest(row: EndpointData) {
    try {
      const result = await testConnection(row.id)
      const cost = `耗时 ${result.elapsed_ms}ms`
      if (result.healthy) {
        message.success(`连通正常：${row.name} · ${cost}`)
        return
      }
      // 连接失败/超时没有状态码；上游拒绝时给出 HTTP 状态 + 上游原话（不翻译，原样透出）
      const reason = result.status_code === null ? '连接失败/超时' : `HTTP ${result.status_code}`
      message.error(
        `连通异常：${row.name} · ${reason} · ${cost}\n${result.detail ?? '上游无响应内容'}`,
      )
    } catch {
      // 422（入参不足/地址无法解析/本地部署端点不适用）与 404（端点不存在）由 HTTP 层统一提示
    }
  }

  /** 行操作：测试 / 编辑 / 删除（启停由启用列 switch 承接） */
  const selectActions: LmSelectAction<EndpointData>[] = [
    {
      title: '测试',
      // 本地部署端点后端判不适用（422 且不消耗上游往返），不给死入口
      show: (row) => row.upstream_type !== 'local',
      onClick: (row) => onTest(row as EndpointData),
    },
    { title: '编辑', onClick: (row) => openEdit(row as EndpointData) },
    { title: '删除', danger: true, onClick: (row) => onRemove(row as EndpointData) },
  ]

  const { LmTable, LmPage, LmRefresh, LmColumn, LmSearch, refresh, hasActiveQuery, reset } =
    useTable<EndpointData, { keyword: string }>({
      request,
      param: { keyword: '' },
      columns: [
        { title: '名称', key: 'name', minWidth: 140, hideable: false },
        {
          title: '协议',
          key: 'protocol',
          width: 136,
          render: (row) => {
            const icon = protocolBrandIcon(row.protocol)
            const label = row.protocol.toUpperCase()
            if (!icon) return label
            return h('div', { class: 'inline-flex items-center gap-[.5rem]' }, [
              h(NIcon, { size: 15, component: icon, class: 'shrink-0' }),
              h('span', label),
            ])
          },
        },
        { title: '转发基址', key: 'api_base', minWidth: 200, ellipsis: { tooltip: true } },
        { title: '上游模型', key: 'served_model', minWidth: 120, ellipsis: { tooltip: true } },
        {
          title: '支持操作',
          key: 'operations',
          minWidth: 180,
          render: (row) => {
            const operations = Array.isArray(row.operations) ? row.operations : []
            if (operations.length === 0) {
              return '自动'
            }
            return h(
              'div',
              { class: 'flex flex-wrap gap-[.3rem]' },
              operations.map((operation) =>
                h(
                  NTag,
                  { key: operation, size: 'small', bordered: false },
                  { default: () => operation },
                ),
              ),
            )
          },
        },
        {
          title: '供应商',
          key: 'provider_name',
          width: 120,
          // 供应商名选填；为空时按端点来源兜底：本地部署=本地，外部登记=外部
          render: (row) => row.provider_name
            ?? (row.upstream_type === 'local' ? '本地' : '外部'),
        },
        {
          title: '健康',
          key: 'health_status',
          width: 90,
          render: (row) => {
            const conf = healthStatusMap[row.health_status]
              ?? { label: row.health_status, type: 'default' }
            return h(
              NTag,
              { type: conf.type, size: 'small', bordered: false },
              { default: () => conf.label },
            )
          },
        },
        {
          title: '启用',
          key: 'enabled',
          width: 80,
          render: (row) =>
            h(NSwitch, {
              value: row.enabled,
              size: 'small',
              loading: togglingIds.value.has(row.id),
              'onUpdate:value': () => onToggleEnabled(row),
            }),
        },
        useOperate<EndpointData>(selectActions, { width: 120 }),
      ],
      rowKey: 'id',
      config: {
        pagination: { pageSize: 10 },
        tableProps: { flexHeight: false },
        filter: {
          mode: 'local',
          fields: ['name', 'served_model', 'provider_name', 'api_base'],
        },
        columnSetting: { storageKey: 'llmpod:admin:model-release:endpoints' },
      },
    })

  const unsubscribe = subscribe(() => {
    void refresh()
  })
  onBeforeUnmount(unsubscribe)

  /** 新建端点弹窗 */
  function openCreate() {
    useDialog({
      title: '接入端点',
      component: EndpointForm,
      area: 62,
      btn: { confirmText: '创建', cancelText: '取消' },
      dialogProps: { maskClosable: false },
    })
  }

  /** 编辑端点弹窗 */
  function openEdit(row: EndpointData) {
    useDialog({
      title: '编辑端点',
      component: EndpointForm,
      props: { initial: row },
      area: 48,
      btn: { confirmText: '保存', cancelText: '取消' },
      dialogProps: { maskClosable: false },
    })
  }

  useEntryAction({ create: openCreate })

  return {
    LmTableGroup,
    LmTable,
    LmPage,
    LmRefresh,
    LmColumn,
    LmSearch,
    hasActiveQuery,
    reset,
    openCreate,
  }
}
