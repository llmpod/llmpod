<script setup lang="ts">
import { MessageHost, useThemeBase } from '@repo/hooks'

// 仅同步明暗与 --c-*/--n-* CSS 变量,不挂载 NaiveProvider/DialogHost,
// 让门户入口保持零 naive-ui 组件运行时体积
useThemeBase()
</script>

<template>
  <RouterView />
  <MessageHost />
</template>
