<script setup lang="ts">
/**
 * 星空背景:深色渐变光晕 + 三层不同相位的纯 CSS GPU 合成呼吸星点。
 * 替代旧版 60-144fps Canvas requestAnimationFrame 循环(每帧 160 次 arc + 322 次 clientWidth/Height 读取),
 * 零主线程 JS 帧开销;尊重 prefers-reduced-motion(退化为静态星空)。
 */
interface StarLayer {
  shadows: string
  size: string
  duration: string
  delay: string
}

/** 确定性伪随机(LCG):无运行时抖动,三层共 150 颗星点以单一 box-shadow 绘制,仅 GPU opacity 动画 */
function generateLayerShadows(count: number, seed: number, maxAlpha: number): string {
  let state = seed
  const next = () => {
    state = (state * 1664525 + 1013904223) >>> 0
    return state / 0xffffffff
  }
  const parts: string[] = []
  for (let i = 0; i < count; i += 1) {
    const x = (next() * 100).toFixed(2)
    const y = (next() * 100).toFixed(2)
    const alpha = (0.25 + next() * maxAlpha).toFixed(2)
    parts.push(`${x}vw ${y}vh 0 rgba(255,255,255,${alpha})`)
  }
  return parts.join(',')
}

const layers: StarLayer[] = [
  { shadows: generateLayerShadows(70, 104729, 0.45), size: '1px', duration: '7s', delay: '0s' },
  { shadows: generateLayerShadows(50, 224737, 0.55), size: '1.5px', duration: '11s', delay: '-3.5s' },
  { shadows: generateLayerShadows(30, 350377, 0.65), size: '2px', duration: '15s', delay: '-7s' },
]
</script>

<template>
  <div class="starfield-background">
    <div
      v-for="(layer, idx) in layers"
      :key="idx"
      class="starfield-layer"
      :style="{
        width: layer.size,
        height: layer.size,
        boxShadow: layer.shadows,
        animationDuration: layer.duration,
        animationDelay: layer.delay,
      }"
    />
  </div>
</template>

<style scoped>
.starfield-background {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  /* 两层极淡的径向光晕,增加纵深又不喧宾夺主 */
  background:
    radial-gradient(ellipse 80% 60% at 70% 15%, rgb(64 96 180 / 16%), transparent),
    radial-gradient(ellipse 60% 55% at 20% 85%, rgb(110 80 170 / 12%), transparent);
}

.starfield-layer {
  position: absolute;
  top: 0;
  left: 0;
  border-radius: 50%;
  background: transparent;
  will-change: opacity;
  animation-name: starfield-twinkle;
  animation-timing-function: ease-in-out;
  animation-iteration-count: infinite;
}

@keyframes starfield-twinkle {
  0%,
  100% {
    opacity: 0.35;
  }
  50% {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .starfield-layer {
    animation: none;
    opacity: 0.75;
  }
}
</style>
