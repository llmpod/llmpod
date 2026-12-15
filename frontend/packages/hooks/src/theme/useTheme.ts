import { computed } from 'vue'
import { createSharedComposable } from '@vueuse/core'
import { darkTheme } from 'naive-ui'

import { getThemeOverrides } from './overrides'
import { useThemeBase } from './useThemeBase'

/** 全局共享的主题状态和 Naive UI 主题配置 Hook(在 useThemeBase 上补充 darkTheme 与 themeOverrides)。 */
export const useTheme = createSharedComposable(() => {
  const base = useThemeBase()
  const theme = computed(() => (base.darkMode.value ? darkTheme : null))
  const themeOverrides = computed(() =>
    getThemeOverrides(base.effectiveThemeConfig.value, base.darkMode.value),
  )

  return {
    darkMode: base.darkMode,
    loginBackground: base.loginBackground,
    loginPrimary: base.loginPrimary,
    mode: base.mode,
    remoteTheme: base.remoteTheme,
    theme,
    themeConfig: base.themeConfig,
    themeColors: base.themeColors,
    themeOverrides,
    initRemoteTheme: base.initRemoteTheme,
    setThemeConfig: base.setThemeConfig,
    setThemeMode: base.setThemeMode,
    toggleDarkMode: base.toggleDarkMode,
  }
})
