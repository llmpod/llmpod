<script setup lang="ts">
import type { AspectRatioOption } from '../types'

interface Props {
  modelValue: string
  options: readonly AspectRatioOption[]
  columns?: number
  disabled?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  columns: 5,
  disabled: false,
})

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

function handleSelect(value: string) {
  if (props.disabled) return
  emit('update:modelValue', value)
}
</script>

<template>
  <div
    class="lm-ratio-picker"
    :class="{ 'lm-ratio-picker--disabled': disabled }"
    :style="{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }"
  >
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      :disabled="disabled"
      class="lm-ratio-picker__card"
      :class="{ 'lm-ratio-picker__card--active': modelValue === option.value }"
      :title="`${option.label} (${option.caption})`"
      @click="handleSelect(option.value)"
    >
      <span class="lm-ratio-picker__frame-wrap">
        <span
          class="lm-ratio-picker__frame"
          :style="{ width: `${option.boxWidth}rem`, height: `${option.boxHeight}rem` }"
        />
      </span>
      <span class="lm-ratio-picker__label">{{ option.label }}</span>
    </button>
  </div>
</template>

<style scoped>
.lm-ratio-picker {
  display: grid;
  gap: 0.6rem;
}
.lm-ratio-picker__card {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0.45rem;
  padding: 0.65rem 0.4rem;
  font-size: 1.2rem;
  color: var(--c-secondary);
  cursor: pointer;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.6rem;
  transition: border-color 0.2s ease, background-color 0.2s ease, color 0.2s ease;
}
.lm-ratio-picker__card:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
  background: var(--c-fill-2);
  border-color: var(--c-line);
}
.lm-ratio-picker__card:hover:not(.lm-ratio-picker__card--active):not(:disabled) {
  color: var(--c-strong);
  border-color: rgba(var(--n-primary-color), 0.35);
}
.lm-ratio-picker__card--active:not(:disabled) {
  font-weight: 600;
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-ratio-picker__card--active:not(:disabled) .lm-ratio-picker__frame {
  background: rgba(var(--n-primary-color), 0.16);
  border-color: rgb(var(--n-primary-color));
}
.lm-ratio-picker__card--active:disabled {
  font-weight: 500;
  color: var(--c-secondary);
  background: var(--c-fill-4);
  border-color: var(--c-line-strong);
}
.lm-ratio-picker__card--active:disabled .lm-ratio-picker__frame {
  background: transparent;
  border-color: var(--c-secondary);
}
.lm-ratio-picker__frame-wrap {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 2.6rem;
}
.lm-ratio-picker__frame {
  display: block;
  border: 1.5px solid currentColor;
  border-radius: 0.3rem;
  opacity: 0.8;
  transition: background-color 0.2s ease, border-color 0.2s ease;
}
.lm-ratio-picker__label {
  line-height: 1.2;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
</style>
