<script setup lang="ts">
import { computed } from 'vue'
import { IMAGE_LOGO_RE, useBrand } from '@repo/hooks'

defineOptions({ name: 'LmLogo' })

interface Props {
  /** 图标尺寸(px) */
  size?: number | string
  /** 是否带 shine 扫光动画(loading 场景) */
  shine?: boolean
}

const props = withDefaults(defineProps<Props>(), { size: 22, shine: false })

// 品牌接管:配置 logo(emoji/图片)时渲染品牌标识,未配置回落产品默认 SVG。
// about 页由外层 v-if 自行渲染品牌 logo,未配置时才进入本组件的默认分支,语义不冲突。
const { brandConfig } = useBrand()

const brandLogo = computed(() => brandConfig.value.logo?.trim() || '')
const isImageLogo = computed(() => IMAGE_LOGO_RE.test(brandLogo.value))
/** emoji/文本字号:size 数字按 px,字符串(css 长度)原样使用 */
const logoFontSize = computed(() =>
  typeof props.size === 'number' ? `${props.size}px` : props.size,
)
</script>

<template>
  <!-- 品牌 logo:图片形态(URL/data:image/相对路径)直挂 img -->
  <img
    v-if="brandLogo && isImageLogo"
    :src="brandLogo"
    alt="Logo"
    :width="size"
    :height="size"
    class="shrink-0 object-contain"
  >
  <!-- 品牌 logo:emoji/文本继承外层文字色(与默认 SVG 的 currentColor 语义一致) -->
  <span
    v-else-if="brandLogo"
    class="leading-none shrink-0"
    :style="{ fontSize: logoFontSize }"
  >{{ brandLogo }}</span>
  <!-- 默认产品 logo(单 path + <use> 复用,9.9KB → 0.9KB) -->
  <svg v-else xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 350.8" :width="size" :height="size" fill="#0473F6">
    <defs>
      <path
        id="lm-logo-p"
        d="M159 0.4L171.4 0.4L181.8 3.2L304.8 71.6L311.6 78.6L319.9 96.5L318 114.6L313.2 125.6L301.2 138L194.6 193.2L182.3 205.5L180 222.6L180.4 331L178.8 339.7L170.2 348.3L152.2 350.4L82.4 315.6L73.7 308.4L17.2 278.2L6.8 267L2 258.2L0 248.2L0 105L4.8 85L15.2 74.4L144.6 4.4L159 0.4ZM163 39L136 49L67 88L48 96L39 107L37 117L38 241L42 248L50 255L117 292L119 291L132 300L139 299L144 295L144 234L142 217L146 195L148 195L150 186L163 169L175 160L217 140L233 131L233 129L244 126L244 124L274 109L277 104L275 98L249 82L244 81L217 64L212 64L213 62L172 40L163 39ZM93 104.8L104.2 106.2L113.5 115.1L114 255L112.4 258.4L108.6 258.8L85.4 246L77.2 237.3L75.6 230.6L75.6 121.8L80 111.6L93 104.8ZM296.2 175.6L310.8 178.8L317.6 187L320 193.8L318.8 208.5L304.6 221.2L252.4 247.6L246.3 257.5L246.4 303L242.4 313.8L235.8 320.8L208.2 334.4L206 332.8L206 254.6L213.2 231.6L219.6 222.4L235 211.2L277.2 190.2L289 176.8L296.2 175.6Z"
      />
      <clipPath v-if="shine" id="lm-logo-clip" clipPathUnits="userSpaceOnUse">
        <use href="#lm-logo-p" />
      </clipPath>
    </defs>
    <use href="#lm-logo-p" fill-rule="evenodd" />
    <g v-if="shine" clip-path="url(#lm-logo-clip)">
      <rect class="lm-logo__shine" x="-160" y="-40" width="120" height="440" fill="rgba(255, 255, 255, 0.55)" />
    </g>
  </svg>
</template>

<style scoped>
.lm-logo__shine {
  transform: translateX(0) skewX(-20deg);
  animation: lm-logo-shine 1.6s ease-in-out infinite;
}

@keyframes lm-logo-shine {
  0% {
    transform: translateX(0) skewX(-20deg);
  }
  60%,
  100% {
    transform: translateX(560px) skewX(-20deg);
  }
}
</style>
