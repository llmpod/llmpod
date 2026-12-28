<script setup lang="ts">
import { computed, useAttrs } from 'vue'
import { NSelect } from 'naive-ui'

defineOptions({ name: 'LmSelect', inheritAttrs: false })

/** 透传属性集合(v-model/选项/事件监听器等经 v-bind 原样转交 n-select;收宽类型以便归一化空值) */
const attrs = useAttrs() as Record<string, unknown>

// 业务约定：undefined、null 视为“未选择”；'' 仅在 options 未显式声明空串选项(如「全部状态」value:'')时归一为 null
const hasEmptyStringOption = (options: unknown): boolean =>
  Array.isArray(options) &&
  options.some(
    (opt) => opt !== null && typeof opt === 'object' && (opt as { value?: unknown }).value === '',
  )

const bindAttrs = computed(() => {
  // 显式标注:对象展开不保留 index signature,需收宽回透传记录类型
  const normalized: Record<string, unknown> = { consistentMenuWidth: false, ...attrs }
  const val = normalized.value
  const shouldNormalizeEmptyString =
    val === '' && (Boolean(normalized.multiple) || !hasEmptyStringOption(normalized.options))
  if (val === undefined || val === null || shouldNormalizeEmptyString) {
    normalized.value = normalized.multiple ? [] : null
  }
  return normalized
})
</script>

<template>
  <n-select v-bind="bindAttrs">
    <template
      v-for="(_, name) in $slots"
      #[name]="slotData"
      :key="name"
    >
      <slot
        :name="name"
        v-bind="slotData ?? {}"
      />
    </template>
  </n-select>
</template>
