// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { dismissSplash } from '../../src/tools/splash'

describe('dismissSplash 首屏 splash 平滑退场', () => {
  const originalMatchMedia = window.matchMedia

  function mockReducedMotion(matches: boolean) {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: (query: string) => ({
        matches: query === '(prefers-reduced-motion: reduce)' && matches,
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => true,
      }),
    })
  }

  function setupSplashDom() {
    document.body.innerHTML =
      '<div id="app"></div><div class="app-splash"><div class="app-splash__stage"><div class="app-splash__logo"></div></div></div>'
    return {
      splash: document.querySelector<HTMLElement>('.app-splash')!,
      stage: document.querySelector<HTMLElement>('.app-splash__stage')!,
    }
  }

  beforeEach(() => {
    vi.useFakeTimers()
    mockReducedMotion(false)
  })

  afterEach(() => {
    vi.useRealTimers()
    document.body.innerHTML = ''
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: originalMatchMedia,
    })
  })

  it('调用瞬间放开交互,下一帧添加退场类,自身 transitionend 后移除节点', () => {
    const { splash, stage } = setupSplashDom()

    dismissSplash()
    // 立刻放开底层点击,但退场类推迟到下一帧保证首帧先绘制
    expect(splash.style.pointerEvents).toBe('none')
    expect(splash.classList.contains('app-splash--leaving')).toBe(false)

    vi.advanceTimersToNextFrame()
    expect(splash.classList.contains('app-splash--leaving')).toBe(true)
    expect(document.querySelector('.app-splash')).not.toBeNull()

    // 子元素(stage)冒泡的 transitionend 不得提前移除 splash
    stage.dispatchEvent(new Event('transitionend', { bubbles: true }))
    expect(document.querySelector('.app-splash')).not.toBeNull()

    // 自身 transitionend 触发后清理 DOM
    splash.dispatchEvent(new Event('transitionend', { bubbles: true }))
    expect(document.querySelector('.app-splash')).toBeNull()
  })

  it('transitionend 未触发时,到达 fallbackMs 兜底移除避免残留', () => {
    setupSplashDom()

    dismissSplash({ fallbackMs: 300 })
    vi.advanceTimersToNextFrame()
    expect(document.querySelector('.app-splash')).not.toBeNull()

    vi.advanceTimersByTime(299)
    expect(document.querySelector('.app-splash')).not.toBeNull()

    vi.advanceTimersByTime(1)
    expect(document.querySelector('.app-splash')).toBeNull()
  })

  it('prefers-reduced-motion: reduce 时跳过退场动画直接同步移除', () => {
    mockReducedMotion(true)
    setupSplashDom()

    dismissSplash()
    expect(document.querySelector('.app-splash')).toBeNull()
  })

  it('不存在 splash 节点或重复调用均幂等安全', () => {
    // 空 DOM 不抛错
    expect(() => dismissSplash()).not.toThrow()

    const { splash } = setupSplashDom()
    const addListenerSpy = vi.spyOn(splash, 'addEventListener')
    // 连续两次调用(在 rAF 触发前)只注册一次监听
    dismissSplash()
    dismissSplash()
    expect(addListenerSpy).toHaveBeenCalledTimes(1)

    // rAF 执行前若节点已被外部移除,不报错
    splash.remove()
    expect(() => vi.advanceTimersToNextFrame()).not.toThrow()
  })
})
