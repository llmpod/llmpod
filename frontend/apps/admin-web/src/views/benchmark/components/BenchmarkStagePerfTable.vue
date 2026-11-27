<script setup lang="ts">
import { h, watch } from 'vue'
import type { DataTableColumns } from 'naive-ui'
import { useTable } from '@repo/hooks'
import {
  formatNumber,
  formatStageRangeLabel,
  successRateToneClass,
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
    title: '对话并发 (峰值/个)',
    key: 'concurrency',
    align: 'right',
    width: 148,
    render: (row) => formatNumber(row.concurrency),
  },
  {
    title: '首 Token 延迟 / ms',
    key: 'ttftGroup',
    align: 'center',
    children: [
      {
        title: 'P50',
        key: 'ttft50',
        align: 'right',
        width: 74,
        render: (row) => formatNumber(row.ttft50),
      },
      {
        title: 'P90',
        key: 'ttft90',
        align: 'right',
        width: 74,
        render: (row) => formatNumber(row.ttft90),
      },
      {
        title: 'P95',
        key: 'ttft95',
        align: 'right',
        width: 74,
        render: (row) =>
          h('span', { class: 'font-semibold text-strong' }, formatNumber(row.ttft95)),
      },
      {
        title: 'P99',
        key: 'ttft99',
        align: 'right',
        width: 74,
        render: (row) => formatNumber(row.ttft99),
      },
    ],
  },
  {
    title: '平均生成速度 (tok/s)',
    key: 'speed',
    align: 'right',
    width: 154,
    render: (row) => formatNumber(row.speed, 1),
  },
  {
    title: '输出吞吐量 (tok/s)',
    key: 'tps',
    align: 'right',
    width: 144,
    render: (row) =>
      h('span', { class: 'font-semibold text-strong' }, formatNumber(row.tps, 1)),
  },
  {
    title: '成功率',
    key: 'success',
    align: 'right',
    width: 86,
    render: (row) =>
      h(
        'span',
        { class: ['font-medium', successRateToneClass(row.success)] },
        row.success == null ? '—' : `${formatNumber(row.success, 1)}%`,
      ),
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
      scrollX: 900,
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
