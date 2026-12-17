<script setup lang="ts">
import { Pause, Play, VolumeHighOutline, VolumeMuteOutline } from '@vicons/ionicons5'
import { NIcon } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

interface Props {
  /** 音频播放地址(blob: objectURL / dataURL / http URL);流式接收中可为空串。 */
  src: string
  /** 紧凑模式(用于左侧参数栏样本槽或底部待识别条)。 */
  compact?: boolean
  /** 禁用交互。 */
  disabled?: boolean
  /** 流式 Web Audio 队列是否接管播放。 */
  liveActive?: boolean
  /** Web Audio 队列是否正在播放。 */
  livePlaying?: boolean
  /** Web Audio 队列是否静音。 */
  liveMuted?: boolean
  /** Web Audio 队列已播放秒数。 */
  liveCurrentTime?: number
  /** Web Audio 队列总时长(收完后由解析器给出)。 */
  liveTotalDuration?: number | null
  /** 全局停止试听令牌:变化时自动暂停静态 <audio>。 */
  stopToken?: number
}

const props = withDefaults(defineProps<Props>(), {
  src: '',
  compact: false,
  disabled: false,
  liveActive: false,
  livePlaying: false,
  liveMuted: false,
  liveCurrentTime: 0,
  liveTotalDuration: null,
  stopToken: 0,
})

const emit = defineEmits<{
  'toggle-live-play': []
  'toggle-live-mute': []
  'seek-live': [time: number]
}>()

const audioRef = ref<HTMLAudioElement | null>(null)
const playing = ref(false)
const muted = ref(false)
const currentTime = ref(0)
const duration = ref(0)
/** 用户拖动进度条后本地切至静态 <audio>,不再受 Web Audio live 状态覆盖。 */
const nativeMode = ref(false)
/** 切换原生音频时元数据未就绪,待 loadedmetadata 后补执行 seek。 */
const pendingSeekTime = ref<number | null>(null)

const isLive = computed(() => props.liveActive && !nativeMode.value)

const displayPlaying = computed(() => (isLive.value ? props.livePlaying : playing.value))
const displayMuted = computed(() => (isLive.value ? props.liveMuted : muted.value))

const liveKnownDuration = computed(() => {
  const total = props.liveTotalDuration
  if (typeof total === 'number' && Number.isFinite(total) && total > 0) return total
  if (Number.isFinite(duration.value) && duration.value > 0) return duration.value
  return 0
})

const displayDuration = computed(() => (isLive.value ? liveKnownDuration.value : duration.value))

const displayCurrentTime = computed(() => {
  if (!isLive.value) return currentTime.value
  const raw = Number.isFinite(props.liveCurrentTime) ? props.liveCurrentTime : 0
  const current = Math.max(0, raw)
  return displayDuration.value > 0
    ? Math.min(current, displayDuration.value)
    : current
})

const progressPercent = computed(() => {
  if (!Number.isFinite(displayDuration.value) || displayDuration.value <= 0) return 0
  return Math.max(0, Math.min(100, (displayCurrentTime.value / displayDuration.value) * 100))
})

const canSeek = computed(
  () => !props.disabled && displayDuration.value > 0 && (!isLive.value || Boolean(props.src)),
)
const liveDurationUnknown = computed(() => isLive.value && displayDuration.value <= 0)

function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '00:00'
  const total = Math.floor(seconds)
  const mins = Math.floor(total / 60)
  const secs = total % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

watch(
  () => props.src,
  () => {
    playing.value = false
    currentTime.value = 0
    duration.value = 0
    nativeMode.value = false
    pendingSeekTime.value = null
  },
)

watch(
  () => props.liveActive,
  (next, previous) => {
    if (!previous || next) return
    muted.value = Boolean(props.liveMuted)
    const el = audioRef.value
    if (el) el.muted = muted.value
  },
)

watch(
  () => props.stopToken,
  () => {
    const el = audioRef.value
    if (el) el.pause()
    playing.value = false
  },
)

function togglePlay() {
  if (props.disabled) return
  if (isLive.value) {
    emit('toggle-live-play')
    return
  }
  const el = audioRef.value
  if (!el) return
  if (playing.value) {
    el.pause()
    return
  }
  const maybePromise = el.play?.()
  if (maybePromise && typeof maybePromise.catch === 'function') {
    maybePromise.catch(() => {
      playing.value = false
    })
  }
}

function toggleMute() {
  if (props.disabled) return
  if (isLive.value) {
    emit('toggle-live-mute')
    return
  }
  const el = audioRef.value
  if (!el) return
  muted.value = !muted.value
  el.muted = muted.value
}

function handleSeek(event: Event) {
  if (props.disabled) return
  const input = event.target as HTMLInputElement
  const next = Number(input.value)
  if (!Number.isFinite(next)) return

  if (isLive.value) {
    if (!canSeek.value || displayDuration.value <= 0) return
    const target = Math.max(0, Math.min(next, displayDuration.value))
    const wasPlaying = Boolean(props.livePlaying)
    const wasMuted = Boolean(props.liveMuted)
    if (
      duration.value <= 0 &&
      typeof props.liveTotalDuration === 'number' &&
      Number.isFinite(props.liveTotalDuration) &&
      props.liveTotalDuration > 0
    ) {
      duration.value = props.liveTotalDuration
    }
    nativeMode.value = true
    pendingSeekTime.value = null
    muted.value = wasMuted
    playing.value = wasPlaying
    currentTime.value = target
    const el = audioRef.value
    if (el) {
      el.muted = wasMuted
      if (el.readyState < 1) {
        pendingSeekTime.value = target
      } else {
        try {
          el.currentTime = target
        } catch {
          pendingSeekTime.value = target
        }
      }
      if (wasPlaying) {
        const maybePromise = el.play?.()
        if (maybePromise && typeof maybePromise.catch === 'function') {
          maybePromise.catch(() => {
            playing.value = false
          })
        }
      }
    }
    emit('seek-live', target)
    return
  }

  const el = audioRef.value
  if (!el) return
  try {
    el.currentTime = next
  } catch {
    // 忽略未就绪的 seek
  }
  currentTime.value = next
}

function handleLoadedMetadata() {
  const el = audioRef.value
  if (!el) return
  duration.value = Number.isFinite(el.duration) ? el.duration : 0
  if (pendingSeekTime.value !== null) {
    const target = pendingSeekTime.value
    pendingSeekTime.value = null
    try {
      el.currentTime = target
    } catch {
      // 忽略浏览器 seek 异常
    }
    currentTime.value = target
  }
}

function handleTimeUpdate() {
  const el = audioRef.value
  if (!el) return
  currentTime.value = Number.isFinite(el.currentTime) ? el.currentTime : 0
  if (Number.isFinite(el.duration) && el.duration > 0) {
    duration.value = el.duration
  }
}

function handleEnded() {
  playing.value = false
}

onBeforeUnmount(() => {
  audioRef.value?.pause()
})
</script>

<template>
  <div
    class="lm-audio-player"
    :class="{
      'lm-audio-player--compact': compact,
      'lm-audio-player--disabled': disabled,
      'lm-audio-player--live': isLive,
    }"
  >
    <audio
      ref="audioRef"
      :src="src || undefined"
      preload="metadata"
      class="lm-audio-player__native"
      @loadedmetadata="handleLoadedMetadata"
      @durationchange="handleLoadedMetadata"
      @timeupdate="handleTimeUpdate"
      @play="playing = true"
      @pause="playing = false"
      @ended="handleEnded"
    />

    <button
      type="button"
      class="lm-audio-player__play"
      :disabled="disabled"
      :title="displayPlaying ? '暂停' : '播放'"
      :aria-label="displayPlaying ? '暂停音频' : '播放音频'"
      @click="togglePlay"
    >
      <n-icon :component="displayPlaying ? Pause : Play" />
    </button>

    <div class="lm-audio-player__track-wrap">
      <div class="lm-audio-player__track">
        <div class="lm-audio-player__fill" :style="{ width: `${progressPercent}%` }" />
      </div>
      <input
        type="range"
        class="lm-audio-player__range"
        min="0"
        :max="displayDuration > 0 ? displayDuration : 100"
        step="0.05"
        :value="displayCurrentTime"
        :disabled="!canSeek"
        aria-label="播放进度"
        @input="handleSeek"
      />
    </div>

    <span class="lm-audio-player__time">
      <template v-if="liveDurationUnknown">{{ formatClock(displayCurrentTime) }}</template>
      <template v-else>
        {{ formatClock(displayCurrentTime) }} / {{ formatClock(displayDuration) }}
      </template>
    </span>

    <button
      v-if="!compact"
      type="button"
      class="lm-audio-player__mute"
      :disabled="disabled"
      :title="displayMuted ? '取消静音' : '静音'"
      :aria-label="displayMuted ? '取消静音' : '静音'"
      @click="toggleMute"
    >
      <n-icon :component="displayMuted ? VolumeMuteOutline : VolumeHighOutline" />
    </button>
  </div>
</template>

<style scoped>
.lm-audio-player {
  display: flex;
  align-items: center;
  gap: 1rem;
  height: 3.8rem;
  padding: 0 1.2rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.6rem;
}
.lm-audio-player--compact {
  gap: 0.75rem;
  height: 3.2rem;
  padding: 0 0.85rem;
  background: var(--c-fill-2);
}
.lm-audio-player--disabled {
  cursor: not-allowed;
  background: var(--c-fill-2);
}
.lm-audio-player__native {
  display: none;
}
.lm-audio-player__play {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 2.6rem;
  height: 2.6rem;
  padding: 0;
  font-size: 1.35rem;
  color: var(--c-inverse);
  cursor: pointer;
  background: rgb(var(--n-primary-color));
  border: none;
  border-radius: 50%;
  transition: opacity 0.15s ease;
}
.lm-audio-player--compact .lm-audio-player__play {
  width: 2.2rem;
  height: 2.2rem;
  font-size: 1.2rem;
}
.lm-audio-player__play:hover:not(:disabled) {
  opacity: 0.86;
}
.lm-audio-player__play:disabled {
  cursor: not-allowed;
  background: var(--c-line-strong);
  color: var(--c-secondary);
}
.lm-audio-player__track-wrap {
  position: relative;
  display: flex;
  flex: 1;
  align-items: center;
  height: 1.8rem;
  min-width: 4rem;
}
.lm-audio-player__track {
  position: relative;
  width: 100%;
  height: 0.4rem;
  overflow: hidden;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line);
  border-radius: 99rem;
}
.lm-audio-player__fill {
  height: 100%;
  background: rgb(var(--n-primary-color));
  border-radius: 99rem;
  transition: width 0.08s linear;
}
.lm-audio-player--disabled .lm-audio-player__fill {
  background: var(--c-line-strong);
}
.lm-audio-player__range {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  cursor: pointer;
  opacity: 0;
}
.lm-audio-player__range:disabled {
  cursor: not-allowed;
}
.lm-audio-player__time {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
  white-space: nowrap;
}
.lm-audio-player__mute {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 2.6rem;
  height: 2.6rem;
  padding: 0;
  font-size: 1.5rem;
  color: var(--c-icon);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 0.5rem;
  transition: color 0.15s ease, background-color 0.15s ease;
}
.lm-audio-player__mute:hover:not(:disabled) {
  color: var(--c-strong);
  background: var(--c-fill-4);
}
.lm-audio-player__mute:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
}
</style>
