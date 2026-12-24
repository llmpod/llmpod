<script setup lang="ts">
import { useDialogClose } from '@repo/hooks'
import { CheckmarkOutline, CopyOutline } from '@vicons/ionicons5'
import ModelApiAccessPanel from './ModelApiAccessPanel.vue'
import type { RouteData } from './useStore'

defineProps<{
  model: RouteData
}>()

const close = useDialogClose()
const router = useRouter()
const panelRef = ref<InstanceType<typeof ModelApiAccessPanel> | null>(null)

const copied = computed(() => Boolean(panelRef.value?.copiedSnippet))

function handleCopySnippet() {
  void panelRef.value?.copySnippet()
}

function goApiKey() {
  close?.()
  router.push({ name: 'api-key' })
}
</script>

<template>
  <div class="flex flex-col">
    <ModelApiAccessPanel
      ref="panelRef"
      :model="model"
    >
      <template #extra-hint>
        <n-button
          text
          type="primary"
          size="tiny"
          @click="goApiKey"
        >
          获取 API Key
        </n-button>
      </template>
    </ModelApiAccessPanel>

    <div class="mt-[1.6rem] flex items-center justify-end gap-[.8rem]">
      <n-button
        type="primary"
        round
        @click="handleCopySnippet"
      >
        <template #icon>
          <n-icon :component="copied ? CheckmarkOutline : CopyOutline" />
        </template>
        {{ copied ? '已复制' : '一键复制' }}
      </n-button>
      <n-button
        secondary
        round
        @click="close?.()"
      >
        关闭
      </n-button>
    </div>
  </div>
</template>
