<script setup lang="ts">
import type { PlaygroundAudioSubMode } from '../types'

interface Props {
  /** 当前语音子能力，用于渲染对应语义的统一风格插画。 */
  subMode: PlaygroundAudioSubMode
  /** 主标题文案。 */
  title: string
  /** 说明文案(无模型时通常隐藏，与图像/视频工坊保持一致)。 */
  description?: string
  /** 是否展示说明文案。 */
  showDescription?: boolean
}

withDefaults(defineProps<Props>(), {
  description: '',
  showDescription: true,
})
</script>

<template>
  <div class="lm-audio-empty-wrap">
    <div class="lm-audio-empty">
      <div class="lm-audio-empty__hero">
        <div class="lm-audio-empty__icon">
          <svg
            class="lm-audio-studio__hero-svg"
            viewBox="0 0 120 96"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            aria-hidden="true"
          >
            <!-- 与图像/视频工坊统一的多层次底图框架：柔光底圆 + 投影 + 倾斜背卡 + 主白卡 -->
            <circle cx="60" cy="48" r="38" class="lm-hero-svg__glow" />
            <ellipse cx="59" cy="84" rx="34" ry="3.5" class="lm-hero-svg__shadow" />
            <g transform="rotate(-7 60 50)">
              <rect
                x="22"
                y="20"
                width="68"
                height="54"
                rx="9"
                class="lm-hero-svg__card-back"
              />
            </g>
            <rect x="26" y="18" width="68" height="58" rx="10" class="lm-hero-svg__card" />
            <rect x="32" y="24" width="56" height="38" rx="6" class="lm-hero-svg__viewport" />

            <!-- 1. 语音识别 (ASR)：柔和声波转写为文本行 -->
            <template v-if="subMode === 'asr'">
              <rect x="39" y="40" width="3.5" height="10" rx="1.75" class="lm-hero-svg__shape-soft" />
              <rect x="45.5" y="34" width="3.5" height="22" rx="1.75" class="lm-hero-svg__shape-mid" />
              <rect x="52" y="30" width="3.5" height="30" rx="1.75" class="lm-hero-svg__accent" />
              <rect x="58.5" y="37" width="3.5" height="16" rx="1.75" class="lm-hero-svg__shape-mid" />
              <rect x="66" y="36" width="16" height="3.2" rx="1.6" class="lm-hero-svg__shape-mid" />
              <rect x="66" y="43" width="12" height="3.2" rx="1.6" class="lm-hero-svg__shape-soft" />
              <rect x="66" y="50" width="15" height="3.2" rx="1.6" class="lm-hero-svg__shape-soft" />
            </template>

            <!-- 2. 语音合成 (TTS)：文本行输出为柔和扩散声波 -->
            <template v-else-if="subMode === 'tts'">
              <path d="M40 39 H46 L55 31.5 V54.5 L46 47 H40 Z" class="lm-hero-svg__shape-mid" />
              <path
                d="M61 37.5 C65 40.5 65 45.5 61 48.5"
                class="lm-hero-svg__stroke-accent"
                stroke-width="2.4"
                stroke-linecap="round"
              />
              <path
                d="M67 33.5 C73 38.5 73 47.5 67 52.5"
                class="lm-hero-svg__stroke-mid"
                stroke-width="2.4"
                stroke-linecap="round"
              />
              <path
                d="M73.5 30 C81 36.5 81 49.5 73.5 56"
                class="lm-hero-svg__stroke-soft"
                stroke-width="2.2"
                stroke-linecap="round"
              />
            </template>

            <!-- 3. 音色设计：三路音色均衡推子 + 定制星辉 -->
            <template v-else-if="subMode === 'voice-design'">
              <rect x="41" y="31" width="3" height="24" rx="1.5" class="lm-hero-svg__shape-soft" />
              <circle cx="42.5" cy="39" r="3.6" class="lm-hero-svg__accent" />
              <rect x="54.5" y="31" width="3" height="24" rx="1.5" class="lm-hero-svg__shape-soft" />
              <circle cx="56" cy="48" r="3.6" class="lm-hero-svg__shape-mid" />
              <rect x="68" y="31" width="3" height="24" rx="1.5" class="lm-hero-svg__shape-soft" />
              <circle cx="69.5" cy="36" r="3.6" class="lm-hero-svg__accent" />
              <path
                d="M79 44 C79.5 46.5 80.5 47.5 83 48 C80.5 48.5 79.5 49.5 79 52 C78.5 49.5 77.5 48.5 75 48 C77.5 47.5 78.5 46.5 79 44 Z"
                class="lm-hero-svg__shape-mid"
              />
            </template>

            <!-- 4. 音色复刻：双声纹对称映射 -->
            <template v-else>
              <circle cx="48" cy="43" r="11" class="lm-hero-svg__ring-mid" />
              <circle cx="48" cy="43" r="6" class="lm-hero-svg__shape-soft" />
              <circle cx="48" cy="43" r="2.6" class="lm-hero-svg__accent" />
              <circle cx="72" cy="43" r="11" class="lm-hero-svg__ring-soft" stroke-dasharray="3 2.5" />
              <circle cx="72" cy="43" r="6" class="lm-hero-svg__shape-mid" />
              <circle cx="72" cy="43" r="2.6" class="lm-hero-svg__accent" />
            </template>

            <!-- 卡片底栏微进度装饰条(与图像/视频工坊对齐) -->
            <rect x="33" y="67.5" width="24" height="3.2" rx="1.6" class="lm-hero-svg__bar-primary" />
            <rect x="61" y="67.5" width="12" height="3.2" rx="1.6" class="lm-hero-svg__bar-muted" />
            <circle cx="85" cy="69.1" r="2" class="lm-hero-svg__bar-muted" />

            <!-- 右上角星辉徽章与外围点缀 -->
            <circle cx="93" cy="22" r="13" class="lm-hero-svg__badge-bg" />
            <circle cx="93" cy="22" r="9.5" class="lm-hero-svg__badge-tint" />
            <path
              d="M 93 15.5 C 93.8 19.6 95.4 21.2 99.5 22 C 95.4 22.8 93.8 24.4 93 28.5 C 92.2 24.4 90.6 22.8 86.5 22 C 90.6 21.2 92.2 19.6 93 15.5 Z"
              class="lm-hero-svg__sparkle"
            />
            <path
              d="M 15 30.5 C 15.4 32.7 16.3 33.6 18.5 34 C 16.3 34.4 15.4 35.3 15 37.5 C 14.6 35.3 13.7 34.4 11.5 34 C 13.7 33.6 14.6 32.7 15 30.5 Z"
              class="lm-hero-svg__sparkle-soft"
            />
            <circle cx="105" cy="61" r="2.2" class="lm-hero-svg__sparkle-soft" />
            <circle cx="19" cy="68" r="2.5" class="lm-hero-svg__ring-soft" />
          </svg>
        </div>

        <h3 class="lm-audio-studio__hero-title">{{ title }}</h3>
        <p v-if="showDescription && description" class="lm-audio-studio__hero-desc">
          {{ description }}
        </p>
        <div v-if="$slots.cta" class="lm-audio-empty__cta">
          <slot name="cta" />
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.lm-audio-empty-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow-y: auto;
  padding: 2.4rem 2.4rem 3.2rem;
}
.lm-audio-empty {
  width: 100%;
  max-width: 58rem;
}
.lm-audio-empty__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  text-align: center;
}
.lm-audio-empty__icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 12rem;
  height: 9.6rem;
  margin-bottom: 0.4rem;
}
.lm-audio-studio__hero-svg {
  display: block;
  width: 100%;
  height: 100%;
}
.lm-audio-studio__hero-title {
  margin: 0;
  font-size: 1.55rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-audio-studio__hero-desc {
  max-width: 56rem;
  margin: 0;
  font-size: 1.3rem;
  line-height: 1.7;
  color: var(--c-default);
}
.lm-audio-empty__cta {
  margin-top: 0.8rem;
}

/* 与 ImageWorkspace / VideoWorkspace 完全一致的柔和色阶 */
.lm-hero-svg__glow {
  fill: rgba(var(--n-primary-color), 0.06);
}
.lm-hero-svg__shadow {
  fill: var(--c-line);
}
.lm-hero-svg__card-back {
  fill: var(--c-fill-4);
  stroke: var(--c-line-strong);
  stroke-width: 1.5;
}
.lm-hero-svg__card {
  fill: var(--c-fill-1);
  stroke: var(--c-line-strong);
  stroke-width: 1.5;
}
.lm-hero-svg__viewport {
  fill: rgba(var(--n-primary-color), 0.08);
}
.lm-hero-svg__accent {
  fill: rgba(var(--n-primary-color), 0.72);
}
.lm-hero-svg__shape-soft {
  fill: rgba(var(--n-primary-color), 0.22);
}
.lm-hero-svg__shape-mid {
  fill: rgba(var(--n-primary-color), 0.42);
}
.lm-hero-svg__stroke-accent {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.72);
}
.lm-hero-svg__stroke-mid {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.45);
}
.lm-hero-svg__stroke-soft {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.24);
}
.lm-hero-svg__bar-primary {
  fill: rgba(var(--n-primary-color), 0.3);
}
.lm-hero-svg__bar-muted {
  fill: var(--c-line-strong);
}
.lm-hero-svg__badge-bg {
  fill: var(--c-fill-1);
  stroke: rgba(var(--n-primary-color), 0.28);
  stroke-width: 1.5;
}
.lm-hero-svg__badge-tint {
  fill: rgba(var(--n-primary-color), 0.1);
}
.lm-hero-svg__sparkle {
  fill: var(--c-primary-text, rgb(var(--n-primary-color)));
}
.lm-hero-svg__sparkle-soft {
  fill: rgba(var(--n-primary-color), 0.42);
}
.lm-hero-svg__ring-mid {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.45);
  stroke-width: 1.5;
}
.lm-hero-svg__ring-soft {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.32);
  stroke-width: 1.4;
}
</style>
