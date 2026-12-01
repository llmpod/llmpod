<script setup lang="ts">
import { useController } from './useController'
import AuditDetailDrawer from './AuditDetailDrawer.vue'

const {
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
} = useController()
</script>

<template>
  <div
    class="flex flex-col gap-[.75rem]"
    @mouseover="onTableMouseOver"
    @mouseout="onTableMouseOut"
  >
    <LmCard>
      <LmTableGroup>
        <template #header-right>
          <LmSelect
            :value="param.action"
            :options="actionFilterOptions"
            class="!w-[10rem]"
            @update:value="onActionChange"
          />
          <LmSelect
            :value="param.tenant_id"
            :options="tenantFilterOptions"
            filterable
            clearable
            placeholder="选择租户"
            class="!w-[16rem]"
            @update:value="onTenantChange"
          />
          <n-date-picker
            :value="param.dateRange"
            type="daterange"
            clearable
            :is-date-disabled="disableFutureDate"
            class="!w-[26rem]"
            @update:value="onDateChange"
          />
          <LmSearch field="resource_id" placeholder="按资源 ID 精确搜索" class="!w-[18rem]" />
          <LmRefresh />
          <LmColumn />
        </template>
        <template #content>
          <LmTable>
            <template #empty>
              <LmTableEmpty
                v-if="!hasActiveQuery"
                description="暂无日志"
              />
              <LmTableEmpty
                v-else
                description="未找到匹配的结果"
                action-text="清空筛选"
                @action="reset"
              />
            </template>
          </LmTable>
        </template>
        <template #footer-right>
          <LmPage />
        </template>
      </LmTableGroup>
    </LmCard>

    <!-- 页面级单实例共享 Tooltip:由事件委托驱动,避免大分页逐行挂载 NTooltip -->
    <n-tooltip
      ref="tooltipRef"
      :show="tooltip.show"
      :x="tooltip.x"
      :y="tooltip.y"
      trigger="manual"
      placement="top"
    >
      <div
        class="max-w-[32rem] whitespace-normal break-all"
        @mouseenter="onTooltipMouseEnter"
        @mouseleave="onTooltipMouseLeave"
      >
        {{ tooltip.text }}
      </div>
    </n-tooltip>

    <!-- 审计事件详情抽屉 -->
    <AuditDetailDrawer v-model:show="detailDrawerShow" :log="activeLog" />
  </div>
</template>
