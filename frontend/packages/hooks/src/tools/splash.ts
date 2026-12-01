/**
 * 首屏 splash 退场配置。
 */
export interface DismissSplashOptions {
  /** splash 根节点选择器,默认 `.app-splash` */
  selector?: string
  /** 触发退场过渡的类名,默认 `app-splash--leaving` */
  leavingClass?: string
  /** transitionend 未触发时的兜底清理时长(ms),默认 400 */
  fallbackMs?: number
}

/**
 * 首屏应用挂载后平滑退场并清理静态 splash 节点。
 * - `.app-splash` 位于 `#app` 外层同级,`app.mount('#app')` 不会硬切替换;
 * - 调用瞬间先置 `pointer-events: none` 放开底层交互,下一帧再加退场类触发淡出;
 * - 监听自身 `transitionend`(忽略子元素冒泡)或超时兜底后 `remove()`,避免常驻 DOM 与动画空转;
 * - 命中 `prefers-reduced-motion: reduce` 时跳过动画直接移除。
 */
export function dismissSplash(options: DismissSplashOptions = {}): void {
  if (typeof document === 'undefined') return
  const {
    selector = '.app-splash',
    leavingClass = 'app-splash--leaving',
    fallbackMs = 400,
  } = options

  const splash = document.querySelector<HTMLElement>(selector)
  if (!splash || splash.dataset.splashLeaving === '1' || splash.classList.contains(leavingClass)) {
    return
  }

  splash.dataset.splashLeaving = '1'
  splash.style.pointerEvents = 'none'

  const prefersReducedMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  if (prefersReducedMotion) {
    splash.remove()
    return
  }

  let removed = false
  let fallbackTimer: ReturnType<typeof setTimeout> | undefined

  const cleanup = () => {
    if (removed) return
    removed = true
    if (fallbackTimer !== undefined) {
      clearTimeout(fallbackTimer)
      fallbackTimer = undefined
    }
    splash.removeEventListener('transitionend', onTransitionEnd)
    splash.remove()
  }

  const onTransitionEnd = (event: TransitionEvent) => {
    if (event.target !== splash) return
    cleanup()
  }

  splash.addEventListener('transitionend', onTransitionEnd)

  const startLeave = () => {
    if (!splash.isConnected) {
      cleanup()
      return
    }
    splash.classList.add(leavingClass)
    fallbackTimer = setTimeout(cleanup, fallbackMs)
  }

  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    window.requestAnimationFrame(startLeave)
  } else {
    startLeave()
  }
}
