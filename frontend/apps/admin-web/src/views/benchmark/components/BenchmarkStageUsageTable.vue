<script setup lang="ts">
import { h, watch } from 'vue'
import type { DataTableColumns } from 'naive-ui'
import { useTable } from '@repo/hooks'
import {
  formatNumber,
  formatStageRangeLabel,
  type BenchmarkMode,
  type BenchmarkStageRow,
} from '../useStore'

const props = defineProps<{
  rows: readonly BenchmarkStageRow[]
  mode: BenchmarkMode
  selectedIndex: number
}>()

const emit = defineEmits<{
  select: [index: number]
}>()

function renderStageButton(row: BenchmarkStageRow) {
  const label = formatStageRangeLabel(props.mode, row)
  const selected = row.index === props.selectedIndex
  return h(
    'button',
    {
      type: 'button',
      class: [
        'bench-stage-link cursor-pointer border-0 bg-transparent p-0 text-left text-xs font-medium tabular-nums transition-colors',
        selected ? 'font-semibold' : 'hover:underline',
      ],
      onClick: (event: MouseEvent) => {
        event.stopPropagation()
        emit('select', row.index)
      },
    },
    label,
  )
}

const columns: DataTableColumns<BenchmarkStageRow> = [
  {
    title: '时间段',
    key: 'timeRange',
    minWidth: 150,
    render: renderStageButton,
  },
  {
    title: '请求次数',
    key: 'requests',
    align: 'right',
    width: 90,
    render: (row) => formatNumber(row.requests),
  },
  {
    title: '成功',
    key: 'succeeded',
    align: 'right',
    width: 80,
    render: (row) => h('span', { class: 'text-success-text' }, formatNumber(row.succeeded)),
  },
  {
    title: '失败',
    key: 'failed',
    align: 'right',
    width: 80,
    render: (row) =>
      h(
        'span',
        { class: row.failed > 0 ? 'font-medium text-error-text' : 'text-secondary' },
        formatNumber(row.failed),
      ),
  },
  {
    title: '取消',
    key: 'cancelled',
    align: 'right',
    width: 76,
    render: (row) =>
      h(
        'span',
        { class: row.cancelled > 0 ? 'text-warning-text' : 'text-secondary' },
        formatNumber(row.cancelled),
      ),
  },
  {
    title: '平均输入 (Token/请求)',
    key: 'actualInput',
    align: 'right',
    width: 150,
    render: (row) => formatNumber(row.actualInput),
  },
  {
    title: '平均输出 (Token/请求)',
    key: 'actualOutput',
    align: 'right',
    width: 150,
    render: (row) => formatNumber(row.actualOutput),
  },
  {
    title: '平均响应耗时 (ms)',
    key: 'total',
    align: 'right',
    width: 140,
    render: (row) => formatNumber(row.total),
  },
]

const { LmTable, setData } = useTable<BenchmarkStageRow>({
  request: async () => ({ data: [], total: 0 }),
  columns,
  rowKey: 'sequence',
  immediate: false,
  config: {
    pagination: false,
    card: { enabled: false },
    tableProps: {
      flexHeight: false,
      maxHeight: 'none',
      singleLine: false,
      scrollX: 860,
      class: 'tabular-nums',
      rowClassName: (row: BenchmarkStageRow) =>
        row.index === props.selectedIndex ? 'bench-stage-selected' : '',
      rowProps: (row: BenchmarkStageRow) => ({
        class: 'cursor-pointer',
        onClick: () => emit('select', row.index),
      }),
    },
  },
})

watch(
  () => props.rows,
  (rows) => {
    setData([...rows])
  },
  { immediate: true },
)
</script>

<template>
  <LmTable>
    <template #empty>
      <LmTableEmpty description="尚无已完成时段" />
    </template>
  </LmTable>
</template>
