export type MaskTool = 'brush' | 'rect' | 'ellipse' | 'lasso' | 'polygon' | 'eraser' | 'pan'

export interface MaskPoint {
  x: number
  y: number
}

export interface MaskRect {
  x: number
  y: number
  width: number
  height: number
}

export type MaskDrawMode = 'add' | 'erase'

export type MaskOperation =
  | { kind: 'stroke'; mode: MaskDrawMode; size: number; points: MaskPoint[] }
  | { kind: 'rect'; mode: MaskDrawMode; rect: MaskRect }
  | { kind: 'ellipse'; mode: MaskDrawMode; rect: MaskRect }
  | { kind: 'polygon'; mode: MaskDrawMode; points: MaskPoint[] }
  | { kind: 'invert' }
  | { kind: 'clear' }

export interface MaskHistoryState {
  operations: MaskOperation[]
  index: number
}

export interface MaskToolOption {
  value: MaskTool
  label: string
  shortcut: string
  hint: string
}

export const MASK_BRUSH_MIN = 4
export const MASK_BRUSH_MAX = 200
export const MASK_BRUSH_DEFAULT = 36
export const MASK_BRUSH_STEP = 8

export const MASK_ZOOM_MIN = 0.25
export const MASK_ZOOM_MAX = 5
export const MASK_ZOOM_STEP = 0.25

/** 选区与辅助工具清单(按使用频率排布)。 */
export const MASK_TOOL_OPTIONS: readonly MaskToolOption[] = [
  {
    value: 'brush',
    label: '画笔涂抹',
    shortcut: 'B',
    hint: '按住左键自由涂抹重绘区域，[ / ] 调节画笔大小，按住空格可拖动画布',
  },
  {
    value: 'rect',
    label: '矩形框选',
    shortcut: 'R',
    hint: '拖拽框选矩形重绘区域，按住 Shift 锁定正方形',
  },
  {
    value: 'ellipse',
    label: '椭圆框选',
    shortcut: 'O',
    hint: '拖拽框选椭圆重绘区域，按住 Shift 锁定正圆',
  },
  {
    value: 'lasso',
    label: '自由套索',
    shortcut: 'L',
    hint: '按住左键自由圈选任意轮廓，松开自动闭合填充重绘区域',
  },
  {
    value: 'polygon',
    label: '多边形选区',
    shortcut: 'P',
    hint: '逐点点击绘制直边轮廓，点击起点、双击或按 Enter 闭合，Backspace 退点，Esc 取消',
  },
  {
    value: 'eraser',
    label: '橡皮擦',
    shortcut: 'E',
    hint: '擦除多余的遮罩区域，[ / ] 调节橡皮大小',
  },
  {
    value: 'pan',
    label: '拖动画布',
    shortcut: 'H',
    hint: '拖拽平移画布视野，滚轮可放大或缩小画面',
  },
]

export function clampBrushSize(size: number): number {
  if (!Number.isFinite(size)) return MASK_BRUSH_DEFAULT
  return Math.round(Math.min(MASK_BRUSH_MAX, Math.max(MASK_BRUSH_MIN, size)))
}

export function stepBrushSize(current: number, direction: 'up' | 'down'): number {
  const delta = direction === 'up' ? MASK_BRUSH_STEP : -MASK_BRUSH_STEP
  return clampBrushSize(current + delta)
}

export function clampMaskZoom(scale: number): number {
  if (!Number.isFinite(scale)) return 1
  const clamped = Math.min(MASK_ZOOM_MAX, Math.max(MASK_ZOOM_MIN, scale))
  return Math.round(clamped * 100) / 100
}

export function stepMaskZoom(current: number, direction: 'in' | 'out'): number {
  const delta = direction === 'in' ? MASK_ZOOM_STEP : -MASK_ZOOM_STEP
  return clampMaskZoom(current + delta)
}

export function formatMaskZoom(scale: number): string {
  return `${Math.round(clampMaskZoom(scale) * 100)}%`
}

export function createMaskHistory(initialOperations: readonly MaskOperation[] = []): MaskHistoryState {
  const cloned = initialOperations.map(cloneMaskOperation)
  return {
    operations: cloned,
    index: cloned.length,
  }
}

export function cloneMaskOperation(op: MaskOperation): MaskOperation {
  switch (op.kind) {
    case 'stroke':
      return {
        ...op,
        points: op.points.map((point) => ({ x: point.x, y: point.y })),
      }
    case 'rect':
    case 'ellipse':
      return {
        ...op,
        rect: { ...op.rect },
      }
    case 'polygon':
      return {
        ...op,
        points: op.points.map((point) => ({ x: point.x, y: point.y })),
      }
    case 'invert':
    case 'clear':
      return { kind: op.kind }
  }
}

export function getActiveMaskOperations(state: MaskHistoryState): MaskOperation[] {
  return state.operations.slice(0, state.index)
}

export function canUndoMask(state: MaskHistoryState): boolean {
  return state.index > 0
}

export function canRedoMask(state: MaskHistoryState): boolean {
  return state.index < state.operations.length
}

export function pushMaskOperation(state: MaskHistoryState, op: MaskOperation): MaskHistoryState {
  const nextOps = state.operations.slice(0, state.index)
  nextOps.push(cloneMaskOperation(op))
  return {
    operations: nextOps,
    index: nextOps.length,
  }
}

export function undoMaskHistory(state: MaskHistoryState): MaskHistoryState {
  if (!canUndoMask(state)) return state
  return {
    operations: state.operations,
    index: state.index - 1,
  }
}

export function redoMaskHistory(state: MaskHistoryState): MaskHistoryState {
  if (!canRedoMask(state)) return state
  return {
    operations: state.operations,
    index: state.index + 1,
  }
}

/** 限制坐标点在原图尺寸范围内。 */
export function clampMaskPoint(point: MaskPoint, width: number, height: number): MaskPoint {
  const safeW = Math.max(0, width)
  const safeH = Math.max(0, height)
  return {
    x: Math.min(safeW, Math.max(0, point.x)),
    y: Math.min(safeH, Math.max(0, point.y)),
  }
}

/** 将视口指针坐标映射到原图像素坐标系(自动兼容任意 CSS 缩放与平移)。 */
export function clientToImagePoint(
  clientX: number,
  clientY: number,
  canvasRect: Pick<DOMRect, 'left' | 'top' | 'width' | 'height'>,
  imageWidth: number,
  imageHeight: number,
): MaskPoint {
  if (canvasRect.width <= 0 || canvasRect.height <= 0 || imageWidth <= 0 || imageHeight <= 0) {
    return { x: 0, y: 0 }
  }
  const ratioX = (clientX - canvasRect.left) / canvasRect.width
  const ratioY = (clientY - canvasRect.top) / canvasRect.height
  return clampMaskPoint(
    {
      x: ratioX * imageWidth,
      y: ratioY * imageHeight,
    },
    imageWidth,
    imageHeight,
  )
}

/** 根据拖拽起止点计算规范化矩形;开启 square 时按起点方向锁定等比正方形。 */
export function computeDragRect(
  start: MaskPoint,
  end: MaskPoint,
  options: { square?: boolean; bounds?: { width: number; height: number } } = {},
): MaskRect {
  let targetX = end.x
  let targetY = end.y

  if (options.square) {
    const dx = targetX - start.x
    const dy = targetY - start.y
    const side = Math.max(Math.abs(dx), Math.abs(dy))
    targetX = start.x + (dx >= 0 ? side : -side)
    targetY = start.y + (dy >= 0 ? side : -side)
  }

  let x1 = Math.min(start.x, targetX)
  let y1 = Math.min(start.y, targetY)
  let x2 = Math.max(start.x, targetX)
  let y2 = Math.max(start.y, targetY)

  if (options.bounds) {
    const maxW = Math.max(0, options.bounds.width)
    const maxH = Math.max(0, options.bounds.height)
    x1 = Math.min(maxW, Math.max(0, x1))
    y1 = Math.min(maxH, Math.max(0, y1))
    x2 = Math.min(maxW, Math.max(0, x2))
    y2 = Math.min(maxH, Math.max(0, y2))
  }

  return {
    x: x1,
    y: y1,
    width: Math.max(0, x2 - x1),
    height: Math.max(0, y2 - y1),
  }
}

/** 判断新采样点与上一点距离是否达到阈值(避免鼠标抖动产生冗余点)。 */
export function shouldAppendMaskPoint(
  previous: MaskPoint | undefined,
  next: MaskPoint,
  minDistance = 1.5,
): boolean {
  if (!previous) return true
  const dx = next.x - previous.x
  const dy = next.y - previous.y
  return dx * dx + dy * dy >= minDistance * minDistance
}

/** 判断多边形绘制光标是否靠近起点(用于磁性吸附提示与点击闭合)。 */
export function isNearPolygonStart(
  points: readonly MaskPoint[],
  cursor: MaskPoint,
  threshold: number,
): boolean {
  if (points.length < 3) return false
  const first = points[0]
  const dx = cursor.x - first.x
  const dy = cursor.y - first.y
  return dx * dx + dy * dy <= threshold * threshold
}

/** 快速判断操作序列在语义上是否可能包含选区(精确结果以像素检测为准)。 */
export function hasPotentialMaskSelection(operations: readonly MaskOperation[]): boolean {
  let hasSelection = false
  for (const op of operations) {
    if (op.kind === 'clear') {
      hasSelection = false
    } else if (op.kind === 'invert') {
      hasSelection = true
    } else if (op.mode === 'add') {
      if (op.kind === 'stroke' && op.points.length > 0) hasSelection = true
      else if ((op.kind === 'rect' || op.kind === 'ellipse') && op.rect.width >= 1 && op.rect.height >= 1) {
        hasSelection = true
      } else if (op.kind === 'polygon' && op.points.length >= 3) {
        hasSelection = true
      }
    }
  }
  return hasSelection
}

/** 将矢量操作序列重放至透明底遮罩画布(纯白不透明表示重绘区域,透明表示保留区域)。 */
export function renderMaskOperations(
  ctx: CanvasRenderingContext2D,
  width: number,
  height: number,
  operations: readonly MaskOperation[],
): void {
  ctx.save()
  ctx.clearRect(0, 0, width, height)

  for (const op of operations) {
    if (op.kind === 'clear') {
      ctx.clearRect(0, 0, width, height)
      continue
    }

    if (op.kind === 'invert') {
      ctx.globalCompositeOperation = 'xor'
      ctx.fillStyle = '#ffffff'
      ctx.fillRect(0, 0, width, height)
      continue
    }

    ctx.globalCompositeOperation = op.mode === 'erase' ? 'destination-out' : 'source-over'
    ctx.fillStyle = '#ffffff'
    ctx.strokeStyle = '#ffffff'

    if (op.kind === 'stroke') {
      if (op.points.length === 0) continue
      const size = Math.max(1, op.size)
      if (op.points.length === 1) {
        ctx.beginPath()
        ctx.arc(op.points[0].x, op.points[0].y, size / 2, 0, Math.PI * 2)
        ctx.fill()
      } else {
        ctx.beginPath()
        ctx.lineCap = 'round'
        ctx.lineJoin = 'round'
        ctx.lineWidth = size
        ctx.moveTo(op.points[0].x, op.points[0].y)
        for (let idx = 1; idx < op.points.length; idx += 1) {
          ctx.lineTo(op.points[idx].x, op.points[idx].y)
        }
        ctx.stroke()
      }
      continue
    }

    if (op.kind === 'rect') {
      if (op.rect.width < 0.5 || op.rect.height < 0.5) continue
      ctx.fillRect(op.rect.x, op.rect.y, op.rect.width, op.rect.height)
      continue
    }

    if (op.kind === 'ellipse') {
      if (op.rect.width < 0.5 || op.rect.height < 0.5) continue
      const cx = op.rect.x + op.rect.width / 2
      const cy = op.rect.y + op.rect.height / 2
      const rx = op.rect.width / 2
      const ry = op.rect.height / 2
      ctx.beginPath()
      ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2)
      ctx.fill()
      continue
    }

    if (op.kind === 'polygon') {
      if (op.points.length < 3) continue
      ctx.beginPath()
      ctx.moveTo(op.points[0].x, op.points[0].y)
      for (let idx = 1; idx < op.points.length; idx += 1) {
        ctx.lineTo(op.points[idx].x, op.points[idx].y)
      }
      ctx.closePath()
      ctx.fill()
    }
  }

  ctx.restore()
}

/** 精确检测透明底遮罩画布是否至少存在一个选中像素(alpha > 0)。 */
export function hasSelectedMaskPixels(canvas: HTMLCanvasElement): boolean {
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  if (!ctx || canvas.width <= 0 || canvas.height <= 0) return false
  const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height)
  for (let i = 3; i < data.length; i += 4) {
    if (data[i] > 0) return true
  }
  return false
}

function canvasToPngBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob)
      else reject(new Error('导出遮罩图片失败'))
    }, 'image/png')
  })
}

/**
 * 将透明底遮罩画布导出为标准黑白 PNG(与参考图原始尺寸 1:1 一致):
 * - 白色(#FFFFFF):需要重绘的选中区域
 * - 黑色(#000000):保持不变的未选中区域
 */
export async function exportBinaryMaskBlob(alphaMaskCanvas: HTMLCanvasElement): Promise<Blob> {
  const out = document.createElement('canvas')
  out.width = alphaMaskCanvas.width
  out.height = alphaMaskCanvas.height
  const ctx = out.getContext('2d')
  if (!ctx) throw new Error('当前浏览器不支持 Canvas 2D 渲染')
  ctx.fillStyle = '#000000'
  ctx.fillRect(0, 0, out.width, out.height)
  ctx.drawImage(alphaMaskCanvas, 0, 0)
  return await canvasToPngBlob(out)
}

/**
 * 导出透明底彩色半透明遮罩叠加图(用于参考图缩略图直观高亮展示选区)。
 */
export async function exportMaskOverlayBlob(
  alphaMaskCanvas: HTMLCanvasElement,
  tintColor = 'rgba(244, 63, 94, 0.56)',
  maxPreviewEdge = 512,
): Promise<Blob> {
  const srcW = alphaMaskCanvas.width
  const srcH = alphaMaskCanvas.height
  const scale = Math.min(1, maxPreviewEdge / Math.max(1, srcW, srcH))
  const out = document.createElement('canvas')
  out.width = Math.max(1, Math.round(srcW * scale))
  out.height = Math.max(1, Math.round(srcH * scale))
  const ctx = out.getContext('2d')
  if (!ctx) throw new Error('当前浏览器不支持 Canvas 2D 渲染')
  ctx.drawImage(alphaMaskCanvas, 0, 0, out.width, out.height)
  ctx.globalCompositeOperation = 'source-in'
  ctx.fillStyle = tintColor
  ctx.fillRect(0, 0, out.width, out.height)
  return await canvasToPngBlob(out)
}
