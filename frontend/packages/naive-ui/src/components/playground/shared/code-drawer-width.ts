/** 请求代码抽屉桌面端最小自动宽度(短代码片段不至于显得空洞)。 */
export const CODE_DRAWER_MIN_WIDTH = 640
/** 请求代码抽屉桌面端最大自动宽度上限。 */
export const CODE_DRAWER_MAX_AUTO_WIDTH = 1200
/** 请求代码抽屉手动拖拽的最小宽度。 */
export const CODE_DRAWER_MIN_RESIZE_WIDTH = 480
/** 左侧保留宽度(约等于 LmLayout sider 212px + content padding 16px + 参数面板 310px)。 */
export const CODE_DRAWER_LEFT_RESERVE = 540
/** 自动宽度按 40px 阶梯量化,避免实时预览输入提示词时逐键抖动。 */
export const CODE_DRAWER_WIDTH_STEP = 40
/** 抽屉内除代码文本外的固定占位(内边距 + 边框 + 行号槽 + 滚动条 + 缓冲)。 */
export const CODE_DRAWER_CHROME_PX = 140
/** 半角字符估算宽度。 */
export const HALF_WIDTH_CHAR_PX = 7.8
/** 全角/CJK 字符估算宽度。 */
export const FULL_WIDTH_CHAR_PX = 13
/** 无法读取视口时的兜底宽度。 */
export const DEFAULT_VIEWPORT_WIDTH = 1440

export interface CodeDrawerWidthBounds {
  minAutoWidth: number
  maxAutoWidth: number
  minResizeWidth: number
  maxResizeWidth: number
}

/** 按码点估算单行代码的像素宽度(全角/CJK 按全宽,其余按半宽,制表符按两个半宽)。 */
export function estimateLinePixelWidth(line: string): number {
  let width = 0
  for (const char of line) {
    if (char === '\t') {
      width += HALF_WIDTH_CHAR_PX * 2
      continue
    }
    const codePoint = char.codePointAt(0) ?? 0
    if (codePoint >= 0x2000 || (codePoint >= 0x1100 && codePoint <= 0x11ff)) {
      width += FULL_WIDTH_CHAR_PX
    } else {
      width += HALF_WIDTH_CHAR_PX
    }
  }
  return width
}

/** 取所有变体中跨越换行后的最长行,并折算为抽屉内容所需像素宽度。 */
export function estimateCodeContentWidth(codeTexts: readonly string[]): number {
  let maxLinePx = 0
  for (const text of codeTexts) {
    for (const line of text.split('\n')) {
      const linePx = estimateLinePixelWidth(line)
      if (linePx > maxLinePx) maxLinePx = linePx
    }
  }
  if (maxLinePx <= 0) return 0
  return Math.ceil(maxLinePx) + CODE_DRAWER_CHROME_PX
}

/** 结合当前视口计算自动宽度与手动拖拽的上下界。 */
export function resolveCodeDrawerBounds(viewportWidth: number): CodeDrawerWidthBounds {
  const safeViewport =
    Number.isFinite(viewportWidth) && viewportWidth > 0 ? viewportWidth : DEFAULT_VIEWPORT_WIDTH
  const maxResizeWidth = Math.max(360, Math.floor(safeViewport * 0.92))
  const minResizeWidth = Math.min(CODE_DRAWER_MIN_RESIZE_WIDTH, maxResizeWidth)
  const maxViewportAuto = Math.max(minResizeWidth, Math.floor(safeViewport * 0.88))
  const minAutoWidth = Math.min(CODE_DRAWER_MIN_WIDTH, maxViewportAuto)
  const availableRight = Math.min(safeViewport - CODE_DRAWER_LEFT_RESERVE, maxViewportAuto)
  const maxAutoWidth = Math.min(CODE_DRAWER_MAX_AUTO_WIDTH, Math.max(minAutoWidth, availableRight))
  return { minAutoWidth, maxAutoWidth, minResizeWidth, maxResizeWidth }
}

/** 按内容最长行自动计算桌面抽屉宽度,并量化到 40px 阶梯、收敛到视口安全范围。 */
export function resolveCodeDrawerAutoWidth(
  codeTexts: readonly string[],
  viewportWidth: number,
): number {
  const bounds = resolveCodeDrawerBounds(viewportWidth)
  const needed = estimateCodeContentWidth(codeTexts)
  const quantized =
    needed > 0
      ? Math.ceil(needed / CODE_DRAWER_WIDTH_STEP) * CODE_DRAWER_WIDTH_STEP
      : bounds.minAutoWidth
  return Math.min(bounds.maxAutoWidth, Math.max(bounds.minAutoWidth, quantized))
}

/** 将用户手动拖拽后的宽度收敛到当前视口的可拖拽范围内。 */
export function clampCodeDrawerWidth(width: number, viewportWidth: number): number {
  const bounds = resolveCodeDrawerBounds(viewportWidth)
  const safeWidth = Number.isFinite(width) ? Math.round(width) : bounds.minAutoWidth
  return Math.min(bounds.maxResizeWidth, Math.max(bounds.minResizeWidth, safeWidth))
}
