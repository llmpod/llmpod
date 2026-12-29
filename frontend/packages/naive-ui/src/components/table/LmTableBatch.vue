<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NCheckbox } from 'naive-ui'
import type { DataTableRowData, SelectOption } from 'naive-ui'
import LmSelect from '../form/LmSelect.vue'
import { useLmTableContext } from './context'
import type { LmBatchAction, LmTableBatchSelectPayload } from './types'

defineOptions({ name: 'LmTableBatch', inheritAttrs: false })

type BatchSelectListener = (payload: LmTableBatchSelectPayload) => unknown

interface Props {
  actions: LmBatchAction[]
  /** 批量操作下拉占位文案 */
  placeholder?: string
  /** 确认按钮文案 */
  confirmText?: string
  /**
   * 批量确认回调(兼容 @select="handler"):
   * - 同步/异步正常完成(未返回 false 且未 reject)后自动清空勾选与待选动作;
   * - 返回 false 或 reject(如用户在二次确认弹窗点「取消」或批量接口失败)时保留原勾选状态。
   */
  onSelect?: BatchSelectListener | BatchSelectListener[]
}

const props = withDefaults(defineProps<Props>(), {
  placeholder: '批量操作',
  confirmText: '确定',
  onSelect: undefined,
})

const ctx = useLmTableContext()

const selectedKeys = computed(() => ctx?.checkedRowKeys.value ?? [])
const selectedCount = computed(() => selectedKeys.value.length)
const hasSelection = computed(() => selectedCount.value > 0)

/** 当前页展示行(与 NDataTable 当前页同范围:local 模式取 displayData 切片,remote 模式同 data) */
const pageRows = computed<DataTableRowData[]>(() => ctx?.displayData?.value ?? ctx?.data.value ?? [])

/** 复选列(selection 插件或手写 selection 列):读取行级 disabled 配置 */
const selectionCol = computed(() =>
  ctx?.rawColumns.value.find((col) => (col as { type?: string }).type === 'selection'),
)

/** 行级勾选禁用判定(与 NDataTable / LmTableCard 复选列语义一致,禁用行不参与全选) */
function isRowDisabled(row: DataTableRowData): boolean {
  const disabled = (
    selectionCol.value as { disabled?: boolean | ((row: DataTableRowData) => boolean) } | undefined
  )?.disabled
  if (typeof disabled === 'function') return disabled(row)
  return disabled === true
}

/** 当前页可勾选行 keys(排除行级禁用项,与 NDataTable 表头全选同范围) */
const selectablePageKeys = computed<Array<string | number>>(() => {
  if (!ctx) return []
  return pageRows.value.filter((row) => !isRowDisabled(row)).map((row) => ctx.rowKey(row))
})
const hasSelectableRows = computed(() => selectablePageKeys.value.length > 0)

const selectedKeySet = computed(() => new Set(selectedKeys.value))

const isChecked = computed(() => {
  if (!hasSelectableRows.value) return false
  return selectablePageKeys.value.every((k) => selectedKeySet.value.has(k))
})
const isIndeterminate = computed(() => {
  if (!hasSelectableRows.value || isChecked.value) return false
  return selectablePageKeys.value.some((k) => selectedKeySet.value.has(k))
})

function toggleAll(checked: boolean) {
  if (!ctx) return
  if (checked) {
    const next = [...new Set([...selectedKeys.value, ...selectablePageKeys.value])]
    ctx.setSelection(next)
  } else {
    const pageKeySet = new Set(selectablePageKeys.value)
    const remaining = selectedKeys.value.filter((k) => !pageKeySet.has(k))
    if (remaining.length === 0) {
      ctx.clearSelection()
    } else {
      ctx.setSelection(remaining)
    }
  }
}

const selectedAction = ref<string | null>(null)
const executing = ref(false)

const selectOptions = computed<SelectOption[]>(() =>
  props.actions.map((a) => ({
    label: a.label,
    value: a.value,
    disabled: a.disabled,
    class: a.danger ? 'text-error' : '',
  })),
)

const canConfirm = computed(() => hasSelection.value && !!selectedAction.value && !executing.value)

function resetBatchSelection() {
  ctx?.clearSelection()
  selectedAction.value = null
}

async function onConfirm() {
  if (!canConfirm.value || !selectedAction.value) return
  const action = props.actions.find((a) => a.value === selectedAction.value)
  if (!action) return
  const payload: LmTableBatchSelectPayload = {
    action: action.value,
    selectedKeys: [...selectedKeys.value],
    selectedRows: [...(ctx?.checkedRows.value ?? [])],
    refresh: (opts?: { keepPage?: boolean }) => ctx?.refresh(opts),
    clearSelection: resetBatchSelection,
  }
  const listeners = props.onSelect
    ? Array.isArray(props.onSelect)
      ? props.onSelect
      : [props.onSelect]
    : []
  if (!listeners.length) {
    resetBatchSelection()
    return
  }
  executing.value = true
  try {
    let shouldClear = true
    for (const listener of listeners) {
      const res = await listener(payload)
      if (res === false) shouldClear = false
    }
    if (shouldClear) resetBatchSelection()
  } catch {
    // 回调抛错或二次确认取消:保留用户已勾选行与当前所选动作
  } finally {
    executing.value = false
  }
}

// 选中被清空时重置待执行操作,避免残留
watch(hasSelection, (value) => {
  if (!value) selectedAction.value = null
})
</script>

<template>
  <div v-bind="$attrs" class="flex flex-wrap items-center gap-[.8rem]">
    <n-checkbox
      class="w-[4rem] flex justify-center"
      :checked="isChecked"
      :indeterminate="isIndeterminate"
      :disabled="!hasSelectableRows || executing"
      aria-label="全选当前页"
      @update:checked="toggleAll"
    />
    <LmSelect
      v-model:value="selectedAction"
      :options="selectOptions"
      :placeholder="placeholder"
      :disabled="!hasSelection || executing"
      size="small"
      class="w-[16rem]"
    />
    <n-button
      size="small"
      type="primary"
      :loading="executing"
      :disabled="!canConfirm"
      @click="onConfirm"
    >
      {{ confirmText }}
    </n-button>
    <div
      v-if="hasSelection"
      class="lm-table-batch__summary flex items-center gap-[.6rem] text-xs text-default tabular-nums whitespace-nowrap"
      aria-live="polite"
    >
      <span>已选 <strong class="font-semibold text-strong">{{ selectedCount }}</strong> 项</span>
      <n-button
        text
        size="tiny"
        type="primary"
        :disabled="executing"
        @click="resetBatchSelection"
      >
        清空
      </n-button>
    </div>
  </div>
</template>
