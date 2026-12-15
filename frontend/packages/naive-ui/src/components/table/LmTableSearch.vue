<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { NInput, NIcon } from 'naive-ui'
import { SearchOutline } from '@vicons/ionicons5'

defineOptions({ name: 'LmTableSearch', inheritAttrs: false })

interface Props {
  /** 输入值(v-model) */
  modelValue?: string
  /** 防抖毫秒;<= 0 表示仅回车/图标触发 */
  debounce?: number
  /** 占位文案 */
  placeholder?: string
  /** 是否可清空 */
  clearable?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  modelValue: '',
  debounce: 300,
  placeholder: '请输入关键字',
  clearable: true,
})

const emit = defineEmits<{
  'update:modelValue': [value: string]
  search: [value: string]
}>()

const inner = ref(props.modelValue)

// 外部受控变更(如 reset 清空)同步到内部输入框
watch(
  () => props.modelValue,
  (value) => {
    if (value !== inner.value) inner.value = value
  },
)

let timer: ReturnType<typeof setTimeout> | null = null

function commit(value: string) {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
  emit('update:modelValue', value)
  emit('search', value)
}

function onInput(value: string) {
  inner.value = value
  if (props.debounce <= 0) return
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => commit(value), props.debounce)
}

function onEnter(event?: KeyboardEvent) {
  // 中文输入法组词期间按回车确认候选词,不应误触发搜索
  if (event && (event.isComposing || event.keyCode === 229)) return
  commit(inner.value)
}

function onClear() {
  inner.value = ''
  commit('')
}

onBeforeUnmount(() => {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
})
</script>

<template>
  <n-input
    v-bind="$attrs"
    v-model:value="inner"
    :placeholder="placeholder"
    :clearable="clearable"
    @input="onInput"
    @keyup.enter="onEnter"
    @clear="onClear"
  >
    <template #suffix>
      <div class="search-warpper">
        <n-icon class="cursor-pointer" @click="() => onEnter()">
          <SearchOutline />
        </n-icon>
      </div>
    </template>
  </n-input>
</template>

<style scoped>
:deep(.n-input-wrapper) {
  padding-right: 0;
}
.search-warpper {
  /* 搜索按钮底:亮色与 Line-2 同值(#e9e9e9),暗色改用 token 以免手写的 #2a2a2a 与
     --c-line-strong 的暗色档各自漂移 */
  @apply w-[3.2rem] h-full flex items-center justify-center bg-[var(--c-line-strong)] cursor-pointer;
}
</style>
