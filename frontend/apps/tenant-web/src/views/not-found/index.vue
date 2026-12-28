<script setup lang="ts">
import { useController } from './useController'

const { CompassOutline, currentPath, canGoBack, goHome, goBack } = useController()
</script>

<template>
  <LmCard
    class="flex-1"
    content-class="flex h-full min-h-[42rem] flex-col items-center justify-center py-[4.8rem] text-center"
  >
    <div
      class="flex h-[6.4rem] w-[6.4rem] items-center justify-center rounded-[1.6rem] bg-primary-soft text-primary"
    >
      <n-icon :size="32">
        <component :is="CompassOutline" />
      </n-icon>
    </div>

    <div class="mt-[1.6rem] font-mono text-2xl font-bold text-primary tabular-nums">
      404
    </div>
    <h1 class="mt-[.6rem] mb-0 text-lg font-semibold text-strong">
      页面不存在
    </h1>
    <p class="mt-[.8rem] mb-0 max-w-[42rem] break-all text-small text-secondary">
      未找到路径
      <code class="rounded-md bg-fill-4 px-[.6rem] py-[.2rem] font-mono text-xs text-default">{{
        currentPath
      }}</code>，请检查地址是否正确。
    </p>

    <div class="mt-[2.4rem] flex items-center justify-center gap-[1.2rem]">
      <n-button
        v-if="canGoBack"
        @click="goBack"
      >
        返回上一页
      </n-button>
      <n-button
        type="primary"
        @click="goHome"
      >
        返回首页
      </n-button>
    </div>
  </LmCard>
</template>
