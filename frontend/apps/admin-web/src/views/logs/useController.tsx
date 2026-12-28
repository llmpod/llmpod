import { NTag } from 'naive-ui'
import type { TooltipInst } from 'naive-ui'
import { LmTableGroup } from '@repo/naive-ui'
import type { LmSelectAction } from '@repo/naive-ui'
import { useTable, useOperate } from '@repo/hooks'
import { listTenants } from '@/api/tenant'
import {
  useStore,
  actionMap,
  resultMap,
  actionFilterOptions,
  disableFutureDate,
  resourceTypeLabel,
  formatDateTime,
  normalizeDateRange,
  type AuditAction,
  type AuditLogData,
} from './useStore'

/** 资源类型单行省略标签样式(与 renderEllipsisTag 对齐:10rem 上限 + 父容器收缩兜底) */
const RESOURCE_TAG_STYLE = {
  display: 'block',
  width: 'fit-content',
  maxWidth: 'min(10rem, 100%)',
  overflow: 'hidden',
  textOverflow: 'ellipsis',
  whiteSpace: 'nowrap',
  lineHeight: 'var(--n-height)',
} as const

/** 共享 Tooltip 悬停显示/隐藏防抖延迟(ms,对齐 naive-ui NTooltip 默认值) */
const TOOLTIP_DELAY_MS = 100

export function useController() {
  const { request } = useStore()

  /** 当前查看的日志 + 详情抽屉显隐 */
  const activeLog = ref<AuditLogData | null>(null)
  const detailDrawerShow = ref(false)

  function openDetail(row: AuditLogData) {
    activeLog.value = row
    detailDrawerShow.value = true
  }

  // === 页面级单实例共享 Tooltip(事件委托 + 按需溢出检测,消除百行分页下逐行 NTooltip/VBinder 开销) ===
  const tooltipRef = ref<TooltipInst | null>(null)
  const tooltip = reactive({
    show: false,
    text: '',
    x: 0,
    y: 0,
  })
  let activeTooltipTarget: HTMLElement | null = null
  let openTooltipTimer: ReturnType<typeof setTimeout> | null = null
  let closeTooltipTimer: ReturnType<typeof setTimeout> | null = null

  function clearTooltipTimers() {
    if (openTooltipTimer !== null) {
      clearTimeout(openTooltipTimer)
      openTooltipTimer = null
    }
    if (closeTooltipTimer !== null) {
      clearTimeout(closeTooltipTimer)
      closeTooltipTimer = null
    }
  }

  function hideTooltipImmediate() {
    clearTooltipTimers()
    activeTooltipTarget = null
    if (tooltip.show) tooltip.show = false
  }

  function scheduleHideTooltip() {
    if (openTooltipTimer !== null) {
      clearTimeout(openTooltipTimer)
      openTooltipTimer = null
    }
    if (!tooltip.show) {
      activeTooltipTarget = null
      return
    }
    if (closeTooltipTimer !== null) clearTimeout(closeTooltipTimer)
    closeTooltipTimer = setTimeout(() => {
      closeTooltipTimer = null
      activeTooltipTarget = null
      tooltip.show = false
    }, TOOLTIP_DELAY_MS)
  }

  /** 判断标签文本是否真实溢出(+1 抗亚像素取整,与 EllipsisTag 一致) */
  function isEllipsisOverflow(target: HTMLElement): boolean {
    return target.scrollWidth > target.clientWidth + 1
  }

  /** 更新共享 Tooltip 锚点到目标元素顶部居中,已显示时同步跟随位置 */
  function applyTooltipTarget(target: HTMLElement, text: string) {
    const rect = target.getBoundingClientRect()
    tooltip.text = text
    tooltip.x = rect.left + rect.width / 2
    tooltip.y = rect.top
    tooltip.show = true
    void nextTick(() => tooltipRef.value?.syncPosition())
  }

  /** 容器事件委托:仅在 hover 到带 data-ellipsis-tooltip 且真实溢出的标签时激活单实例 Tooltip */
  function onTableMouseOver(event: MouseEvent) {
    const target = (event.target as Element | null)?.closest<HTMLElement>('[data-ellipsis-tooltip]')
    if (!target) return

    const text = target.dataset.ellipsisTooltip ?? ''
    if (!text || !isEllipsisOverflow(target)) {
      hideTooltipImmediate()
      return
    }

    if (closeTooltipTimer !== null) {
      clearTimeout(closeTooltipTimer)
      closeTooltipTimer = null
    }

    if (activeTooltipTarget === target && (tooltip.show || openTooltipTimer !== null)) return
    activeTooltipTarget = target

    if (tooltip.show) {
      applyTooltipTarget(target, text)
      return
    }

    if (openTooltipTimer !== null) clearTimeout(openTooltipTimer)
    openTooltipTimer = setTimeout(() => {
      openTooltipTimer = null
      if (activeTooltipTarget !== target || !target.isConnected) return
      applyTooltipTarget(target, text)
    }, TOOLTIP_DELAY_MS)
  }

  /** 鼠标真正移出当前触发标签后延迟关闭(允许移入气泡内容区复制) */
  function onTableMouseOut(event: MouseEvent) {
    if (!activeTooltipTarget) return
    const related = event.relatedTarget as Node | null
    if (related && activeTooltipTarget.contains(related)) return
    scheduleHideTooltip()
  }

  function onTooltipMouseEnter() {
    if (closeTooltipTimer !== null) {
      clearTimeout(closeTooltipTimer)
      closeTooltipTimer = null
    }
  }

  function onTooltipMouseLeave() {
    scheduleHideTooltip()
  }

  function onWindowScroll() {
    if (tooltip.show || openTooltipTimer !== null) hideTooltipImmediate()
  }

  /** 行操作:详情 */
  const selectActions: LmSelectAction<AuditLogData>[] = [{ title: '详情', onClick: openDetail }]

  /** 操作者展示名:用户名快照优先,缺失回退 #id,系统占位 */
  function actorLabel(row: AuditLogData): string {
    if (row.actor_name) return row.actor_name
    return '系统'
  }

  /** 租户 ID → 名称 映射(供表格展示租户名) */
  const tenantMap = ref<Map<number, string>>(new Map())
  /** 租户筛选下拉选项 */
  const tenantFilterOptions = ref<{ label: string; value: number }[]>([])

  /** 拉取租户列表(供租户列展示与筛选下拉);失败不阻塞页面 */
  async function fetchTenants() {
    try {
      const page = await listTenants({ page: 1, page_size: 100 })
      // 平台租户(id=0)不作为筛选维度,「租户」列也统一展示为「平台」,故不入映射
      const tenants = page.items.filter((item) => item.id !== 0)
      tenantMap.value = new Map(tenants.map((item) => [item.id, item.name]))
      tenantFilterOptions.value = tenants.map((item) => ({ label: item.name, value: item.id }))
    } catch {
      // 选项加载失败不阻塞页面,租户列回退 #id 展示
    }
  }

  onMounted(() => {
    void fetchTenants()
    window.addEventListener('scroll', onWindowScroll, { capture: true, passive: true })
  })
  onBeforeUnmount(() => {
    hideTooltipImmediate()
    window.removeEventListener('scroll', onWindowScroll, true)
  })

  const { LmTable, LmPage, LmRefresh, LmColumn, LmSearch, param, search, hasActiveQuery, reset } =
    useTable<
      AuditLogData,
      {
        action: AuditAction | ''
        tenant_id: number | null
        resource_id: string
        dateRange: [number, number] | null
      }
    >({
      request,
      param: {
        action: '',
        tenant_id: null,
        resource_id: '',
        dateRange: null,
      },
      columns: [
        {
          title: '时间',
          key: 'created_at',
          width: 170,
          hideable: false,
          render: (row) => formatDateTime(row.created_at),
        },
        {
          title: '操作者',
          key: 'actor_name',
          minWidth: 160,
          render: (row) =>
            h('div', { class: 'flex items-center gap-[.5rem]' }, [
              h('span', actorLabel(row)),
              // h(
              //   NTag,
              //   { type: row.actor_type === 'system' ? 'warning' : 'default', size: 'small', bordered: false },
              //   { default: () => actorTypeMap[row.actor_type] ?? row.actor_type },
              // ),
            ]),
        },
        {
          title: '操作类型',
          key: 'action',
          width: 96,
          render: (row) => {
            const conf = actionMap[row.action] ?? { label: row.action, type: 'default' as const }
            return h(
              NTag,
              { type: conf.type, size: 'small', bordered: false },
              { default: () => conf.label },
            )
          },
        },
        {
          title: '资源',
          key: 'resource_type',
          minWidth: 200,
          render: (row) => {
            const label = row.resource_type ? resourceTypeLabel(row.resource_type) : null
            return h('div', { class: 'flex items-center gap-[.5rem] min-w-0' }, [
              label
                ? // 资源类型未收录枚举时回退原始串,可能很长:限宽单行省略,经页面级单实例 Tooltip 提示
                  h(
                    NTag,
                    {
                      type: 'primary',
                      size: 'small',
                      bordered: false,
                      style: RESOURCE_TAG_STYLE,
                      'data-ellipsis-tooltip': label,
                    },
                    { default: () => label },
                  )
                : null,
              h('span', { class: 'truncate' }, row.resource_id ?? '--'),
            ])
          },
        },
        {
          title: '租户',
          key: 'tenant_id',
          width: 140,
          // 平台租户(id=0)与全局日志(tenant_id 为空)统一展示为「平台」;
          // 其余按租户名展示,映射缺失回退 #id
          render: (row) => {
            if (row.tenant_id == null || row.tenant_id === 0) return '平台'
            return tenantMap.value.get(row.tenant_id) ?? `#${row.tenant_id}`
          },
        },
        {
          title: '结果',
          key: 'result',
          width: 90,
          render: (row) => {
            const conf = resultMap[row.result] ?? { label: row.result, type: 'default' as const }
            return h(
              NTag,
              { type: conf.type, size: 'small', bordered: false },
              { default: () => conf.label },
            )
          },
        },
        useOperate<AuditLogData>(selectActions, { width: 80 }),
      ],
      rowKey: 'id',
      config: {
        pagination: { pageSize: 20 },
        tableProps: { flexHeight: false },
      },
    })

  /** 操作筛选变更:回第 1 页并请求 */
  function onActionChange(value: AuditAction | '' | null) {
    hideTooltipImmediate()
    param.action = value ?? ''
    void search()
  }

  /** 租户筛选变更:回第 1 页并请求 */
  function onTenantChange(value: number | null) {
    hideTooltipImmediate()
    param.tenant_id = value
    void search()
  }

  /** 日期区间变更:归一化为整天范围后回第 1 页并请求 */
  function onDateChange(value: [number, number] | null) {
    hideTooltipImmediate()
    param.dateRange = normalizeDateRange(value)
    void search()
  }

  return {
    LmTableGroup,
    LmTable,
    LmPage,
    LmRefresh,
    LmColumn,
    LmSearch,
    param,
    actionFilterOptions,
    tenantFilterOptions,
    disableFutureDate,
    onActionChange,
    onTenantChange,
    onDateChange,
    hasActiveQuery,
    reset,
    activeLog,
    detailDrawerShow,
    tooltipRef,
    tooltip,
    onTableMouseOver,
    onTableMouseOut,
    onTooltipMouseEnter,
    onTooltipMouseLeave,
  }
}
