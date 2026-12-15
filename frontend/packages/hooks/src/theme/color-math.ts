/**
 * 零依赖色彩运算与命名工具:
 * 替代运行时 `colord` + `@ant-design/colors` + `lodash-es`(共 ~21KB raw / ~8KB gz),
 * 与 Ant Design v7 十阶色板算法和 WCAG 2.x 相对亮度/HSL 亮暗调节保持一致。
 */

export interface RgbColor {
  r: number
  g: number
  b: number
}

interface HsvColor {
  h: number
  s: number
  v: number
}

interface HslColor {
  h: number
  s: number
  l: number
}

/** Naive UI commonLight/commonDark 最小静态常量集,避免主题变量层拉入 naive-ui 运行时。 */
export const NAIVE_COMMON_LIGHT = {
  bodyColor: '#fff',
  baseColor: '#FFF',
  borderColor: 'rgb(224, 224, 230)',
  closeColorHover: 'rgba(0, 0, 0, .09)',
  closeColorPressed: 'rgba(0, 0, 0, .13)',
  closeIconColor: 'rgba(102, 102, 102, 1)',
  closeIconColorHover: 'rgba(102, 102, 102, 1)',
  closeIconColorPressed: 'rgba(102, 102, 102, 1)',
} as const

export const NAIVE_COMMON_DARK = {
  bodyColor: 'rgb(16, 16, 20)',
  textColor2: 'rgba(255, 255, 255, 0.82)',
  borderColor: 'rgba(255, 255, 255, 0.24)',
  closeColorHover: 'rgba(255, 255, 255, .12)',
  closeColorPressed: 'rgba(255, 255, 255, .08)',
  closeIconColor: 'rgba(255, 255, 255, 0.52)',
  closeIconColorHover: 'rgba(255, 255, 255, 0.52)',
  closeIconColorPressed: 'rgba(255, 255, 255, 0.52)',
} as const

function clamp(value: number, min: number, max: number): number {
  return value < min ? min : value > max ? max : value
}

/** 解析 `#rgb` / `#rrggbb` / `rgb(...)` / `rgba(...)` 为整型 RGB。 */
export function parseColorToRgb(input: string): RgbColor {
  const trimmed = input.trim()
  if (trimmed.startsWith('#')) {
    const hex = trimmed.slice(1)
    if (hex.length === 3) {
      return {
        r: parseInt(hex[0]! + hex[0]!, 16) || 0,
        g: parseInt(hex[1]! + hex[1]!, 16) || 0,
        b: parseInt(hex[2]! + hex[2]!, 16) || 0,
      }
    }
    if (hex.length >= 6) {
      return {
        r: parseInt(hex.slice(0, 2), 16) || 0,
        g: parseInt(hex.slice(2, 4), 16) || 0,
        b: parseInt(hex.slice(4, 6), 16) || 0,
      }
    }
  }
  const match = trimmed.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i)
  if (match) {
    return {
      r: clamp(Math.round(Number(match[1])), 0, 255),
      g: clamp(Math.round(Number(match[2])), 0, 255),
      b: clamp(Math.round(Number(match[3])), 0, 255),
    }
  }
  return { r: 0, g: 0, b: 0 }
}

/** RGB → 小写 6 位 `#rrggbb`。 */
export function rgbToHex({ r, g, b }: RgbColor): string {
  const hex = (channel: number) => clamp(Math.round(channel), 0, 255).toString(16).padStart(2, '0')
  return `#${hex(r)}${hex(g)}${hex(b)}`
}

/** 任意合法颜色串规范化为小写 6 位 hex。 */
export function normalizeHex(input: string): string {
  return rgbToHex(parseColorToRgb(input))
}

function rgbToHsv({ r, g, b }: RgbColor): HsvColor {
  const rn = r / 255
  const gn = g / 255
  const bn = b / 255
  const max = Math.max(rn, gn, bn)
  const min = Math.min(rn, gn, bn)
  const delta = max - min
  let h = 0
  if (delta !== 0) {
    if (max === rn) h = ((gn - bn) / delta + (gn < bn ? 6 : 0)) * 60
    else if (max === gn) h = ((bn - rn) / delta + 2) * 60
    else h = ((rn - gn) / delta + 4) * 60
  }
  const s = max === 0 ? 0 : delta / max
  return { h, s, v: max }
}

function hsvToRgb(h: number, s: number, v: number): RgbColor {
  const hn = ((h % 360) + 360) % 360
  const sector = Math.floor(hn / 60)
  const frac = hn / 60 - sector
  const p = v * (1 - s)
  const q = v * (1 - frac * s)
  const t = v * (1 - (1 - frac) * s)
  let rn = 0
  let gn = 0
  let bn = 0
  switch (sector % 6) {
    case 0:
      rn = v; gn = t; bn = p; break
    case 1:
      rn = q; gn = v; bn = p; break
    case 2:
      rn = p; gn = v; bn = t; break
    case 3:
      rn = p; gn = q; bn = v; break
    case 4:
      rn = t; gn = p; bn = v; break
    default:
      rn = v; gn = p; bn = q; break
  }
  return {
    r: Math.round(rn * 255),
    g: Math.round(gn * 255),
    b: Math.round(bn * 255),
  }
}

function rgbToHsl({ r, g, b }: RgbColor): HslColor {
  const rn = r / 255
  const gn = g / 255
  const bn = b / 255
  const max = Math.max(rn, gn, bn)
  const min = Math.min(rn, gn, bn)
  const l = (max + min) / 2
  const delta = max - min
  if (delta === 0) return { h: 0, s: 0, l }
  const s = l > 0.5 ? delta / (2 - max - min) : delta / (max + min)
  let h = 0
  if (max === rn) h = ((gn - bn) / delta + (gn < bn ? 6 : 0)) * 60
  else if (max === gn) h = ((bn - rn) / delta + 2) * 60
  else h = ((rn - gn) / delta + 4) * 60
  return { h, s, l }
}

function hslToRgb({ h, s, l }: HslColor): RgbColor {
  if (s === 0) {
    const gray = Math.round(l * 255)
    return { r: gray, g: gray, b: gray }
  }
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s
  const p = 2 * l - q
  const hk = ((h % 360) + 360) % 360 / 360
  const hueToChannel = (t: number) => {
    let tn = t
    if (tn < 0) tn += 1
    if (tn > 1) tn -= 1
    if (tn < 1 / 6) return p + (q - p) * 6 * tn
    if (tn < 1 / 2) return q
    if (tn < 2 / 3) return p + (q - p) * (2 / 3 - tn) * 6
    return p
  }
  return {
    r: Math.round(hueToChannel(hk + 1 / 3) * 255),
    g: Math.round(hueToChannel(hk) * 255),
    b: Math.round(hueToChannel(hk - 1 / 3) * 255),
  }
}

/** 沿 HSL 亮度轴调整 hex(delta > 0 提亮,< 0 压深,单位 0..1)。 */
export function shiftLightnessHex(input: string, delta: number): string {
  const hsl = rgbToHsl(parseColorToRgb(input))
  return rgbToHex(hslToRgb({ h: hsl.h, s: hsl.s, l: clamp(hsl.l + delta, 0, 1) }))
}

function mixRgb(base: RgbColor, target: RgbColor, amountPercent: number): RgbColor {
  const ratio = amountPercent / 100
  return {
    r: Math.round((target.r - base.r) * ratio + base.r),
    g: Math.round((target.g - base.g) * ratio + base.g),
    b: Math.round((target.b - base.b) * ratio + base.b),
  }
}

// Ant Design v7 十阶色板参数(与 @ant-design/colors generate.js 保持精确一致)
const HUE_STEP = 2
const SATURATION_STEP_LIGHT = 0.16
const SATURATION_STEP_DARK = 0.05
const BRIGHTNESS_STEP_LIGHT = 0.05
const BRIGHTNESS_STEP_DARK = 0.15
const LIGHT_COLOR_COUNT = 5
const DARK_COLOR_COUNT = 4

const DARK_COLOR_MAP: readonly { index: number; amount: number }[] = [
  { index: 7, amount: 15 },
  { index: 6, amount: 25 },
  { index: 5, amount: 30 },
  { index: 5, amount: 45 },
  { index: 5, amount: 65 },
  { index: 5, amount: 85 },
  { index: 4, amount: 90 },
  { index: 3, amount: 95 },
  { index: 2, amount: 97 },
  { index: 1, amount: 98 },
]

function getAntHue(hsv: HsvColor, step: number, isLight: boolean): number {
  const roundedHue = Math.round(hsv.h)
  let hue =
    roundedHue >= 60 && roundedHue <= 240
      ? isLight
        ? roundedHue - HUE_STEP * step
        : roundedHue + HUE_STEP * step
      : isLight
        ? roundedHue + HUE_STEP * step
        : roundedHue - HUE_STEP * step
  if (hue < 0) hue += 360
  else if (hue >= 360) hue -= 360
  return hue
}

function getAntSaturation(hsv: HsvColor, step: number, isLight: boolean): number {
  if (hsv.h === 0 && hsv.s === 0) return hsv.s
  let saturation = isLight
    ? hsv.s - SATURATION_STEP_LIGHT * step
    : step === DARK_COLOR_COUNT
      ? hsv.s + SATURATION_STEP_LIGHT
      : hsv.s + SATURATION_STEP_DARK * step
  if (saturation > 1) saturation = 1
  if (isLight && step === LIGHT_COLOR_COUNT && saturation > 0.1) saturation = 0.1
  if (saturation < 0.06) saturation = 0.06
  return Math.round(saturation * 100) / 100
}

function getAntValue(hsv: HsvColor, step: number, isLight: boolean): number {
  const raw = isLight
    ? hsv.v + BRIGHTNESS_STEP_LIGHT * step
    : hsv.v - BRIGHTNESS_STEP_DARK * step
  return Math.round(clamp(raw, 0, 1) * 100) / 100
}

/** 零依赖 Ant Design v7 十阶色板生成(明/暗模式)。 */
export function generateAntPalette(
  color: string,
  options: { dark?: boolean; backgroundColor?: string } = {},
): string[] {
  const baseRgb = parseColorToRgb(color)
  const hsv = rgbToHsv(baseRgb)
  const patterns: RgbColor[] = []
  for (let i = LIGHT_COLOR_COUNT; i > 0; i -= 1) {
    patterns.push(
      hsvToRgb(getAntHue(hsv, i, true), getAntSaturation(hsv, i, true), getAntValue(hsv, i, true)),
    )
  }
  patterns.push(baseRgb)
  for (let i = 1; i <= DARK_COLOR_COUNT; i += 1) {
    patterns.push(
      hsvToRgb(
        getAntHue(hsv, i, false),
        getAntSaturation(hsv, i, false),
        getAntValue(hsv, i, false),
      ),
    )
  }
  if (options.dark) {
    const bgRgb = parseColorToRgb(options.backgroundColor || '#141414')
    return DARK_COLOR_MAP.map(({ index, amount }) => rgbToHex(mixRgb(bgRgb, patterns[index]!, amount)))
  }
  return patterns.map(rgbToHex)
}

/** camelCase/PascalCase → kebab-case(替代 lodash-es kebabCase)。 */
export function toKebabCase(input: string): string {
  return input
    .replace(/([a-z0-9])([A-Z])/g, '$1-$2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1-$2')
    .toLowerCase()
}

/** 首字母大写(替代 lodash-es upperFirst)。 */
export function upperFirst(input: string): string {
  return input ? input[0]!.toUpperCase() + input.slice(1) : ''
}
