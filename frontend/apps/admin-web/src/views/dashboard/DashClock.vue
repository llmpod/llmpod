<script setup lang="ts">
const WEEK_TEXT = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

function pad(value: number) {
  return String(value).padStart(2, '0')
}

/** 独立叶子时钟组件:每秒仅重渲染本节点,隔离 518 行 Dashboard 根模板免受 1Hz 全量 VNode diff */
const now = ref(new Date())
let clockTimer: ReturnType<typeof setInterval> | null = null

function clearClock() {
  if (clockTimer !== null) {
    window.clearInterval(clockTimer)
    clockTimer = null
  }
}

function startClock() {
  clearClock()
  if (typeof document !== 'undefined' && document.hidden) return
  clockTimer = window.setInterval(() => {
    now.value = new Date()
  }, 1000)
}

function onVisibilityChange() {
  if (document.hidden) clearClock()
  else {
    now.value = new Date()
    startClock()
  }
}

onMounted(() => {
  startClock()
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  clearClock()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

const timeText = computed(
  () => `${pad(now.value.getHours())}:${pad(now.value.getMinutes())}:${pad(now.value.getSeconds())}`,
)
const dateText = computed(
  () =>
    `${now.value.getFullYear()}/${pad(now.value.getMonth() + 1)}/${pad(now.value.getDate())} ${WEEK_TEXT[now.value.getDay()]}`,
)
</script>

<template>
  <div class="text-right shrink-0">
    <div class="dash-clock-time">{{ timeText }}</div>
    <div class="dash-clock-date">{{ dateText }}</div>
  </div>
</template>

<style scoped>
.dash-clock-time {
  font-size: 1.8rem;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--c-strong);
}

.dash-clock-date {
  font-size: 1.2rem;
  color: var(--c-secondary);
}
</style>
