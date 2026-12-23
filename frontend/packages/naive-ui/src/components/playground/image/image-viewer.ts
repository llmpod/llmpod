/** 全屏图片预览:最小缩放倍率。 */
export const IMAGE_VIEWER_MIN_SCALE = 0.25

/** 全屏图片预览:最大缩放倍率。 */
export const IMAGE_VIEWER_MAX_SCALE = 5

/** 全屏图片预览:双击切换到的放大倍率。 */
export const IMAGE_VIEWER_DOUBLE_CLICK_SCALE = 2

/** 全屏图片预览:单次放大/缩小步进倍率。 */
export const IMAGE_VIEWER_SCALE_FACTOR = 1.25

/** 将缩放倍率限制在 [0.25, 5] 并保留 2 位小数,避免浮点抖动。 */
export function clampImageViewerScale(scale: number): number {
  if (!Number.isFinite(scale)) return 1
  const clamped = Math.min(IMAGE_VIEWER_MAX_SCALE, Math.max(IMAGE_VIEWER_MIN_SCALE, scale))
  return Math.round(clamped * 100) / 100
}

/** 按 1.25 倍率放大(in)或缩小(out),并收敛到合法区间。 */
export function stepImageViewerScale(current: number, direction: 'in' | 'out'): number {
  const base = Number.isFinite(current) ? current : 1
  const next =
    direction === 'in' ? base * IMAGE_VIEWER_SCALE_FACTOR : base / IMAGE_VIEWER_SCALE_FACTOR
  return clampImageViewerScale(next)
}

/** 双击缩放:当前非 100% 时回到 1,否则放大到 200%。 */
export function toggleDoubleClickScale(current: number): number {
  return Math.abs(current - 1) > 0.01 ? 1 : IMAGE_VIEWER_DOUBLE_CLICK_SCALE
}

/** 将图片索引规范化到 [0, total) 的循环区间;无图片时固定返回 0。 */
export function normalizeImageViewerIndex(index: number, total: number): number {
  if (total <= 0) return 0
  return ((index % total) + total) % total
}

/** 将缩放倍率格式化为百分比文案(如 1 -> 100%)。 */
export function formatImageViewerScale(scale: number): string {
  return `${Math.round(scale * 100)}%`
}
