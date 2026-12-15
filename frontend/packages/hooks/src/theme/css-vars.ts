import {
  NAIVE_COMMON_DARK,
  NAIVE_COMMON_LIGHT,
  parseColorToRgb,
  toKebabCase,
} from './color-math'
import { generatePalette, getPrimaryTextColor, getTextColor, getThemeColors } from './palette'
import type { ThemeColorKey, ThemeColorType, ThemeConfig } from './types'

type CssObject = Record<string, string>

/** 将 CSS style 文本解析为键值对象。 */
export function parseCssText(cssText: string): CssObject {
  const cssObject: CssObject = {}
  for (const rule of cssText.split(';')) {
    const separator = rule.indexOf(':')
    if (separator < 0) continue
    const key = rule.slice(0, separator).trim()
    const value = rule.slice(separator + 1).trim()
    if (key) cssObject[key] = value
  }
  return cssObject
}

/**
 * 将主题色板以 RGB CSS 变量写入文档根节点。
 * 这是 theme 模块唯一的 DOM 写入口,由 useTheme 在主题依赖变化时显式调用。
 */
export function addCssVarsToHtml(config: ThemeConfig, darkMode: boolean): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  const cssObject = parseCssText(root.style.cssText)
  const configCssObject: CssObject = {}

  // 文档根背景与文字色,供非 Naive 区域(body、原生控件)跟随主题
  const bodyColor = darkMode ? NAIVE_COMMON_DARK.bodyColor : NAIVE_COMMON_LIGHT.bodyColor
  const textColor = getTextColor(darkMode)
  const bodyRgb = parseColorToRgb(bodyColor)
  const textRgb = parseColorToRgb(textColor)
  configCssObject['--n-body-color'] = `${bodyRgb.r},${bodyRgb.g},${bodyRgb.b}`
  configCssObject['--n-text-color'] = `${textRgb.r},${textRgb.g},${textRgb.b}`
  // 全局默认边框色(完整色值),供 reset 的全元素 border 默认值与业务样式 var(--n-border-color) 消费;
  // 取 Naive UI common 的 borderColor,随明暗主题切换
  configCssObject['--n-border-color'] = darkMode
    ? NAIVE_COMMON_DARK.borderColor
    : NAIVE_COMMON_LIGHT.borderColor

  const themeColors = getThemeColors(config, darkMode)
  for (const [key, value] of Object.entries(themeColors) as [ThemeColorKey, string][]) {
    const { r, g, b } = parseColorToRgb(value)
    configCssObject[`--n-${toKebabCase(key)}`] = `${r},${g},${b}`
  }
  for (const [key, value] of Object.entries(config) as [ThemeColorType, string][]) {
    // 完整色值变量:供 UnoCSS 的 bg-primary/text-primary 等工具类直接消费。
    // --n-*-color 是逗号串 RGB,被 rgb() 包裹后 UnoCSS 会拆 opacity 生成非法语法,
    // 故另存一份完整 hex 到 --c-*,与 tokens.scss 的 --c-* (完整色值) 命名约定一致。
    configCssObject[`--c-${toKebabCase(key)}`] = value
    generatePalette(value, darkMode).forEach((color, index) => {
      const { r, g, b } = parseColorToRgb(color)
      configCssObject[`--n-${key}-color-${index + 1}`] = `${r},${g},${b}`
    })
  }

  // 正文级主色文字(菜单选中项标题、卡片内主色按钮):主色作文字色在暗底仅 2.3:1,
  // 必须由运行时按容器底求解 4.5:1 后才能用。这里的注入是该变量的唯一准确来源 ——
  // tokens.scss 的静态声明只是首屏兜底,硬编码固定色会让换主题色后文字不联动。
  configCssObject['--c-primary-text'] = getPrimaryTextColor(config.primary, darkMode)

  root.style.cssText = Object.entries({ ...cssObject, ...configCssObject })
    .map(([key, value]) => `${key}: ${value};`)
    .join(' ')
}
