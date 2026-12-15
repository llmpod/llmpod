import { computed, watch, type Ref } from 'vue'
import {
  createSharedComposable,
  useColorMode,
  useCycleList,
  useStorage,
  type BasicColorSchema,
} from '@vueuse/core'

import {
  DEFAULT_THEME_CONFIG,
  HEX_COLOR_RE,
  REMOTE_THEME_STORAGE_KEY,
  THEME_CONFIG_STORAGE_KEY,
  THEME_MODE_LIST,
  THEME_STORAGE_KEY,
} from './constants'
import { addCssVarsToHtml } from './css-vars'
import { generatePalette } from './palette'
import type { RemoteThemeConfig, ThemeColorType, ThemeConfig, ThemeMode, ThemePalettes } from './types'

/** 兜底明暗模式(存储值非法时回落)。 */
const DEFAULT_THEME_MODE: ThemeMode = 'auto'

/**
 * 校验并净化后端主题配置:非法 primary/loginPrimary 直接丢弃,合法字段原样保留。
 * mode 不在消费范围(明暗为纯前端本地偏好,由 LmThemeModeCard / setThemeMode 持久化)。
 * 由 initRemoteTheme 与已有缓存合并后写入存储。
 */
function sanitizeRemoteTheme(config: RemoteThemeConfig): Partial<RemoteThemeConfig> {
  const next: Partial<RemoteThemeConfig> = {}
  if (config.primary && HEX_COLOR_RE.test(config.primary)) next.primary = config.primary
  if (typeof config.loginBackground === 'string') next.loginBackground = config.loginBackground
  // loginPrimary:空串=清空(回落 primary),非空必须合法 hex
  if (typeof config.loginPrimary === 'string') {
    if (!config.loginPrimary || HEX_COLOR_RE.test(config.loginPrimary)) {
      next.loginPrimary = config.loginPrimary
    }
  }
  return next
}

/**
 * 零 Naive UI 依赖的共享主题基础 Hook:
 * 负责明暗切换、html.dark/color-scheme 同步、远端主题配置以及 `--c-*`/`--n-*` CSS 变量注入。
 * 不渲染 Naive UI 组件的轻量入口(如 portal-web 登录页)直接消费本 Hook,避免打入 naive-ui darkTheme。
 */
export const useThemeBase = createSharedComposable(() => {
  const colorMode = useColorMode({
    initialValue: DEFAULT_THEME_MODE,
    emitAuto: true,
    storageKey: THEME_STORAGE_KEY,
  })
  const { state: mode, next } = useCycleList(THEME_MODE_LIST, {
    initialValue: colorMode.store as Ref<ThemeMode>,
  })

  watch(
    mode,
    (value) => {
      const resolvedMode = THEME_MODE_LIST.includes(value) ? value : DEFAULT_THEME_MODE
      if (resolvedMode !== value) mode.value = resolvedMode
      colorMode.value = resolvedMode as BasicColorSchema
    },
    { immediate: true },
  )

  watch(colorMode.store, (value) => {
    mode.value = THEME_MODE_LIST.includes(value) ? value : DEFAULT_THEME_MODE
  })

  const darkMode = computed(() =>
    mode.value === 'auto' ? colorMode.system.value === 'dark' : mode.value === 'dark',
  )

  watch(
    darkMode,
    (isDark) => {
      if (typeof document === 'undefined') return
      document.documentElement.style.colorScheme = isDark ? 'dark' : 'light'
    },
    { immediate: true },
  )

  const themeConfig = useStorage<ThemeConfig>(
    THEME_CONFIG_STORAGE_KEY,
    { ...DEFAULT_THEME_CONFIG },
    undefined,
    { mergeDefaults: true },
  )
  const remoteTheme = useStorage<RemoteThemeConfig>(REMOTE_THEME_STORAGE_KEY, {})
  const effectiveThemeConfig = computed<ThemeConfig>(() =>
    remoteTheme.value.primary
      ? { ...themeConfig.value, primary: remoteTheme.value.primary }
      : themeConfig.value,
  )
  const loginBackground = computed(() => remoteTheme.value.loginBackground ?? '')
  const loginPrimary = computed(
    () => remoteTheme.value.loginPrimary || effectiveThemeConfig.value.primary,
  )
  const themeColors = computed<ThemePalettes>(() => {
    const colors = {} as ThemePalettes
    for (const [key, value] of Object.entries(effectiveThemeConfig.value) as [
      ThemeColorType,
      string,
    ][]) {
      colors[key] = generatePalette(value, darkMode.value)
    }
    return colors
  })

  watch(
    [effectiveThemeConfig, darkMode],
    ([config, isDark]) => {
      addCssVarsToHtml(config, isDark)
    },
    { immediate: true },
  )

  function toggleDarkMode(): void {
    next()
  }

  function setThemeMode(value: ThemeMode): void {
    mode.value = value
  }

  function setThemeConfig(config: Partial<ThemeConfig>): void {
    themeConfig.value = { ...themeConfig.value, ...config }
  }

  function initRemoteTheme(config: RemoteThemeConfig | null | undefined): void {
    if (!config) return
    remoteTheme.value = { ...remoteTheme.value, ...sanitizeRemoteTheme(config) }
  }

  return {
    darkMode,
    effectiveThemeConfig,
    loginBackground,
    loginPrimary,
    mode,
    remoteTheme,
    themeConfig,
    themeColors,
    initRemoteTheme,
    setThemeConfig,
    setThemeMode,
    toggleDarkMode,
  }
})
