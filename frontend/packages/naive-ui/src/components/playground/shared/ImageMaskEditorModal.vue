<script setup lang="ts">
import {
  AddOutline,
  ArrowRedoOutline,
  ArrowUndoOutline,
  BackspaceOutline,
  BrushOutline,
  CheckmarkOutline,
  CloseOutline,
  ContrastOutline,
  EllipseOutline,
  EyeOffOutline,
  EyeOutline,
  HandLeftOutline,
  PencilOutline,
  RemoveOutline,
  ScanOutline,
  ShapesOutline,
  SquareOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NSlider, NTooltip } from 'naive-ui'
import { computed, nextTick, onBeforeUnmount, ref, watch, type Component } from 'vue'
import {
  MASK_BRUSH_DEFAULT,
  MASK_BRUSH_MAX,
  MASK_BRUSH_MIN,
  MASK_TOOL_OPTIONS,
  MASK_ZOOM_MAX,
  MASK_ZOOM_MIN,
  canRedoMask,
  canUndoMask,
  clientToImagePoint,
  computeDragRect,
  createMaskHistory,
  exportBinaryMaskBlob,
  exportMaskOverlayBlob,
  formatMaskZoom,
  getActiveMaskOperations,
  hasPotentialMaskSelection,
  hasSelectedMaskPixels,
  isNearPolygonStart,
  pushMaskOperation,
  redoMaskHistory,
  renderMaskOperations,
  shouldAppendMaskPoint,
  stepBrushSize,
  stepMaskZoom,
  undoMaskHistory,
  type MaskHistoryState,
  type MaskOperation,
  type MaskPoint,
  type MaskRect,
  type MaskTool,
} from './image-mask-editor'

export interface MaskApplyPayload {
  /** 是否包含有效选区;false 表示用户清空了遮罩。 */
  hasMask: boolean
  maskBlob: Blob | null
  overlayBlob: Blob | null
  operations: MaskOperation[]
}

interface Props {
  show: boolean
  imageUrl: string | null
  initialOperations?: readonly MaskOperation[]
}

const props = withDefaults(defineProps<Props>(), {
  initialOperations: () => [],
})

const emit = defineEmits<{
  'update:show': [value: boolean]
  apply: [payload: MaskApplyPayload]
}>()

const TOOL_ICONS: Record<MaskTool, Component> = {
  brush: BrushOutline,
  rect: SquareOutline,
  ellipse: EllipseOutline,
  lasso: PencilOutline,
  polygon: ShapesOutline,
  eraser: BackspaceOutline,
  pan: HandLeftOutline,
}

const MASK_TINT_COLOR = 'rgba(244, 63, 94, 0.54)'
const MASK_PREVIEW_FILL = 'rgba(244, 63, 94, 0.34)'
const MASK_ERASE_PREVIEW_FILL = 'rgba(15, 23, 42, 0.45)'

const stageRef = ref<HTMLElement | null>(null)
const displayCanvasRef = ref<HTMLCanvasElement | null>(null)
const previewCanvasRef = ref<HTMLCanvasElement | null>(null)

const imageLoaded = ref(false)
const imageLoadError = ref(false)
const naturalWidth = ref(0)
const naturalHeight = ref(0)
const fitWidth = ref(0)
const fitHeight = ref(0)

const activeTool = ref<MaskTool>('brush')
const brushSize = ref(MASK_BRUSH_DEFAULT)
const zoom = ref(1)
const offsetX = ref(0)
const offsetY = ref(0)
const previewBinary = ref(false)
const applying = ref(false)

const spacePressed = ref(false)
const isPanning = ref(false)
const history = ref<MaskHistoryState>(createMaskHistory())

// 进行中的草稿绘制状态
const activeStrokePoints = ref<MaskPoint[]>([])
const activeDragRect = ref<MaskRect | null>(null)
const activeLassoPoints = ref<MaskPoint[]>([])
const polygonPoints = ref<MaskPoint[]>([])
const polygonHoverPoint = ref<MaskPoint | null>(null)

// 悬浮圆形笔刷光标状态(基于视口坐标)
const cursorVisible = ref(false)
const cursorClientX = ref(0)
const cursorClientY = ref(0)
const cursorDiameterPx = ref(36)

/** 离屏纯白/透明遮罩画布(始终保持原图 1:1 像素尺寸,绝不绘制外部图片以免污染)。 */
let alphaMaskCanvas: HTMLCanvasElement | null = null
let activePointerId: number | null = null
let dragStartPoint: MaskPoint | null = null
let panDragState: { startX: number; startY: number; originX: number; originY: number } | null = null

const effectiveTool = computed<MaskTool>(() => (spacePressed.value ? 'pan' : activeTool.value))
const activeToolMeta = computed(
  () => MASK_TOOL_OPTIONS.find((item) => item.value === effectiveTool.value) ?? MASK_TOOL_OPTIONS[0],
)
const isBrushLikeTool = computed(
  () => effectiveTool.value === 'brush' || effectiveTool.value === 'eraser',
)
const canUndo = computed(() => canUndoMask(history.value))
const canRedo = computed(() => canRedoMask(history.value))
const activeOperations = computed(() => getActiveMaskOperations(history.value))
const hasSelectionHint = computed(() => hasPotentialMaskSelection(activeOperations.value))
const canZoomOut = computed(() => zoom.value > MASK_ZOOM_MIN)
const canZoomIn = computed(() => zoom.value < MASK_ZOOM_MAX)
const polygonSnapActive = computed(() => {
  if (effectiveTool.value !== 'polygon' || !polygonHoverPoint.value) return false
  return isNearPolygonStart(
    polygonPoints.value,
    polygonHoverPoint.value,
    resolvePolygonSnapThreshold(),
  )
})

const canvasBoxStyle = computed(() => ({
  width: `${fitWidth.value}px`,
  height: `${fitHeight.value}px`,
  transform: `translate3d(${offsetX.value}px, ${offsetY.value}px, 0) scale(${zoom.value})`,
}))

const canvasCursorClass = computed(() => {
  if (isPanning.value) return 'lm-mask-editor__canvas-box--grabbing'
  if (effectiveTool.value === 'pan') return 'lm-mask-editor__canvas-box--grab'
  if (isBrushLikeTool.value && cursorVisible.value) return 'lm-mask-editor__canvas-box--none'
  return 'lm-mask-editor__canvas-box--crosshair'
})

const brushCursorStyle = computed(() => ({
  width: `${Math.max(6, cursorDiameterPx.value)}px`,
  height: `${Math.max(6, cursorDiameterPx.value)}px`,
  transform: `translate3d(${cursorClientX.value}px, ${cursorClientY.value}px, 0) translate(-50%, -50%)`,
}))

function ensureAlphaCanvas(width: number, height: number): HTMLCanvasElement | null {
  if (typeof document === 'undefined' || width <= 0 || height <= 0) return null
  if (!alphaMaskCanvas) {
    alphaMaskCanvas = document.createElement('canvas')
  }
  if (alphaMaskCanvas.width !== width || alphaMaskCanvas.height !== height) {
    alphaMaskCanvas.width = width
    alphaMaskCanvas.height = height
  }
  return alphaMaskCanvas
}

/** 计算参考图在中央舞台中的最佳适配展示尺寸。 */
function computeFitSize() {
  const stage = stageRef.value
  const imgW = naturalWidth.value
  const imgH = naturalHeight.value
  if (!stage || imgW <= 0 || imgH <= 0) return
  const rect = stage.getBoundingClientRect()
  const paddingX = 96
  const paddingY = 64
  const availW = Math.max(240, rect.width - paddingX)
  const availH = Math.max(200, rect.height - paddingY)
  const ratio = Math.min(availW / imgW, availH / imgH, 1.5)
  fitWidth.value = Math.max(1, Math.round(imgW * ratio))
  fitHeight.value = Math.max(1, Math.round(imgH * ratio))
}

function resetView() {
  zoom.value = 1
  offsetX.value = 0
  offsetY.value = 0
}

function zoomIn() {
  zoom.value = stepMaskZoom(zoom.value, 'in')
}

function zoomOut() {
  zoom.value = stepMaskZoom(zoom.value, 'out')
}

function handleWheel(event: WheelEvent) {
  if (!imageLoaded.value || event.deltaY === 0) return
  zoom.value = stepMaskZoom(zoom.value, event.deltaY < 0 ? 'in' : 'out')
}

/** 将屏幕像素阈值换算为原图像素阈值(确保吸附圈与虚线在不同缩放下视觉一致)。 */
function screenPxToImagePx(screenPx: number): number {
  const display = displayCanvasRef.value
  if (!display || naturalWidth.value <= 0) return screenPx
  const rect = display.getBoundingClientRect()
  if (rect.width <= 0) return screenPx
  return screenPx * (naturalWidth.value / rect.width)
}

function resolvePolygonSnapThreshold(): number {
  return Math.max(8, screenPxToImagePx(14))
}

function updateBrushCursorDiameter() {
  const display = displayCanvasRef.value
  if (!display || naturalWidth.value <= 0) {
    cursorDiameterPx.value = brushSize.value
    return
  }
  const rect = display.getBoundingClientRect()
  if (rect.width <= 0) return
  cursorDiameterPx.value = brushSize.value * (rect.width / naturalWidth.value)
}

/** 重绘已提交的遮罩层(透明离屏 alphaCanvas -> 展示层 displayCanvas)。 */
function syncCommittedMaskCanvas() {
  const width = naturalWidth.value
  const height = naturalHeight.value
  if (width <= 0 || height <= 0) return
  const alphaCanvas = ensureAlphaCanvas(width, height)
  const displayCanvas = displayCanvasRef.value
  if (!alphaCanvas || !displayCanvas) return

  if (displayCanvas.width !== width || displayCanvas.height !== height) {
    displayCanvas.width = width
    displayCanvas.height = height
  }
  const alphaCtx = alphaCanvas.getContext('2d')
  const displayCtx = displayCanvas.getContext('2d')
  if (!alphaCtx || !displayCtx) return

  renderMaskOperations(alphaCtx, width, height, activeOperations.value)

  displayCtx.save()
  displayCtx.clearRect(0, 0, width, height)
  if (previewBinary.value) {
    displayCtx.fillStyle = '#000000'
    displayCtx.fillRect(0, 0, width, height)
    displayCtx.drawImage(alphaCanvas, 0, 0)
  } else {
    displayCtx.drawImage(alphaCanvas, 0, 0)
    displayCtx.globalCompositeOperation = 'source-in'
    displayCtx.fillStyle = MASK_TINT_COLOR
    displayCtx.fillRect(0, 0, width, height)
  }
  displayCtx.restore()
}

/** 渲染正在拖拽或逐点绘制中的交互预览层(previewCanvas)。 */
function syncPreviewCanvas() {
  const width = naturalWidth.value
  const height = naturalHeight.value
  const previewCanvas = previewCanvasRef.value
  if (!previewCanvas || width <= 0 || height <= 0) return
  if (previewCanvas.width !== width || previewCanvas.height !== height) {
    previewCanvas.width = width
    previewCanvas.height = height
  }
  const ctx = previewCanvas.getContext('2d')
  if (!ctx) return

  ctx.save()
  ctx.clearRect(0, 0, width, height)

  const lineW = Math.max(1.5, screenPxToImagePx(2))
  const dashLen = Math.max(4, screenPxToImagePx(6))

  // 1. 画笔/橡皮实时轨迹预览
  if (activeStrokePoints.value.length > 0) {
    const pts = activeStrokePoints.value
    const isErase = effectiveTool.value === 'eraser'
    const strokeColor = previewBinary.value
      ? isErase
        ? '#000000'
        : '#ffffff'
      : isErase
        ? MASK_ERASE_PREVIEW_FILL
        : MASK_TINT_COLOR
    ctx.fillStyle = strokeColor
    ctx.strokeStyle = strokeColor
    const size = Math.max(1, brushSize.value)
    if (pts.length === 1) {
      ctx.beginPath()
      ctx.arc(pts[0].x, pts[0].y, size / 2, 0, Math.PI * 2)
      ctx.fill()
    } else {
      ctx.beginPath()
      ctx.lineCap = 'round'
      ctx.lineJoin = 'round'
      ctx.lineWidth = size
      ctx.moveTo(pts[0].x, pts[0].y)
      for (let idx = 1; idx < pts.length; idx += 1) {
        ctx.lineTo(pts[idx].x, pts[idx].y)
      }
      ctx.stroke()
    }
  }

  // 2. 矩形 / 椭圆拖拽预览
  if (activeDragRect.value) {
    const rect = activeDragRect.value
    ctx.fillStyle = MASK_PREVIEW_FILL
    if (effectiveTool.value === 'ellipse') {
      ctx.beginPath()
      ctx.ellipse(
        rect.x + rect.width / 2,
        rect.y + rect.height / 2,
        rect.width / 2,
        rect.height / 2,
        0,
        0,
        Math.PI * 2,
      )
      ctx.fill()
      ctx.strokeStyle = '#ffffff'
      ctx.lineWidth = lineW
      ctx.setLineDash([dashLen, dashLen])
      ctx.stroke()
    } else {
      ctx.fillRect(rect.x, rect.y, rect.width, rect.height)
      ctx.strokeStyle = '#ffffff'
      ctx.lineWidth = lineW
      ctx.setLineDash([dashLen, dashLen])
      ctx.strokeRect(rect.x, rect.y, rect.width, rect.height)
    }

    // 实时像素尺寸标签
    const label = `${Math.round(rect.width)} × ${Math.round(rect.height)}`
    const fontSize = Math.max(11, screenPxToImagePx(12))
    ctx.setLineDash([])
    ctx.font = `600 ${fontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`
    const padX = fontSize * 0.55
    const padY = fontSize * 0.35
    const textW = ctx.measureText(label).width
    const boxW = textW + padX * 2
    const boxH = fontSize + padY * 2
    const labelX = Math.min(Math.max(4, rect.x), Math.max(4, width - boxW - 4))
    const labelY = rect.y - boxH - 6 >= 4 ? rect.y - boxH - 6 : Math.min(height - boxH - 4, rect.y + 6)
    ctx.fillStyle = 'rgba(15, 23, 42, 0.84)'
    ctx.fillRect(labelX, labelY, boxW, boxH)
    ctx.fillStyle = '#ffffff'
    ctx.textBaseline = 'middle'
    ctx.fillText(label, labelX + padX, labelY + boxH / 2)
  }

  // 3. 自由套索实时轮廓预览
  if (activeLassoPoints.value.length > 1) {
    const pts = activeLassoPoints.value
    ctx.beginPath()
    ctx.moveTo(pts[0].x, pts[0].y)
    for (let idx = 1; idx < pts.length; idx += 1) {
      ctx.lineTo(pts[idx].x, pts[idx].y)
    }
    ctx.closePath()
    ctx.fillStyle = MASK_PREVIEW_FILL
    ctx.fill()
    ctx.strokeStyle = '#ffffff'
    ctx.lineWidth = lineW
    ctx.setLineDash([dashLen, dashLen])
    ctx.stroke()
  }

  // 4. 多边形逐点选区预览
  if (polygonPoints.value.length > 0) {
    const pts = polygonPoints.value
    const hover = polygonHoverPoint.value
    ctx.beginPath()
    ctx.moveTo(pts[0].x, pts[0].y)
    for (let idx = 1; idx < pts.length; idx += 1) {
      ctx.lineTo(pts[idx].x, pts[idx].y)
    }
    if (hover) {
      ctx.lineTo(hover.x, hover.y)
    }
    if (pts.length >= 2) {
      ctx.fillStyle = 'rgba(244, 63, 94, 0.24)'
      ctx.fill()
    }
    ctx.setLineDash([dashLen, dashLen])
    ctx.strokeStyle = '#ffffff'
    ctx.lineWidth = lineW
    ctx.stroke()

    ctx.setLineDash([])
    const nodeRadius = Math.max(3.5, screenPxToImagePx(4.5))
    pts.forEach((pt, idx) => {
      const isStart = idx === 0
      const highlightSnap = isStart && polygonSnapActive.value
      ctx.beginPath()
      ctx.arc(pt.x, pt.y, highlightSnap ? nodeRadius * 1.65 : nodeRadius, 0, Math.PI * 2)
      ctx.fillStyle = highlightSnap ? '#f43f5e' : isStart ? '#ffffff' : 'rgba(244, 63, 94, 0.92)'
      ctx.fill()
      ctx.lineWidth = Math.max(1.2, screenPxToImagePx(1.8))
      ctx.strokeStyle = highlightSnap ? '#ffffff' : '#0f172a'
      ctx.stroke()
    })
  }

  ctx.restore()
}

function clearDraftShapes() {
  activeStrokePoints.value = []
  activeDragRect.value = null
  activeLassoPoints.value = []
  polygonPoints.value = []
  polygonHoverPoint.value = null
  dragStartPoint = null
  syncPreviewCanvas()
}

function commitOperation(op: MaskOperation) {
  history.value = pushMaskOperation(history.value, op)
  syncCommittedMaskCanvas()
}

function selectTool(tool: MaskTool) {
  if (activeTool.value === tool) return
  clearDraftShapes()
  activeTool.value = tool
}

function handleUndo() {
  if (!canUndo.value) return
  clearDraftShapes()
  history.value = undoMaskHistory(history.value)
  syncCommittedMaskCanvas()
}

function handleRedo() {
  if (!canRedo.value) return
  clearDraftShapes()
  history.value = redoMaskHistory(history.value)
  syncCommittedMaskCanvas()
}

function handleInvertMask() {
  clearDraftShapes()
  commitOperation({ kind: 'invert' })
}

function handleClearMask() {
  clearDraftShapes()
  if (!hasSelectionHint.value) return
  commitOperation({ kind: 'clear' })
}

function finishPolygonSelection() {
  if (polygonPoints.value.length < 3) return
  commitOperation({
    kind: 'polygon',
    mode: 'add',
    points: polygonPoints.value.map((pt) => ({ x: pt.x, y: pt.y })),
  })
  polygonPoints.value = []
  polygonHoverPoint.value = null
  syncPreviewCanvas()
}

function undoPolygonVertex() {
  if (polygonPoints.value.length === 0) return
  polygonPoints.value = polygonPoints.value.slice(0, -1)
  syncPreviewCanvas()
}

function cancelPolygonSelection() {
  if (polygonPoints.value.length === 0) return
  polygonPoints.value = []
  polygonHoverPoint.value = null
  syncPreviewCanvas()
}

function resolvePointerImagePoint(event: PointerEvent): MaskPoint | null {
  const display = displayCanvasRef.value
  if (!display || !imageLoaded.value) return null
  return clientToImagePoint(
    event.clientX,
    event.clientY,
    display.getBoundingClientRect(),
    naturalWidth.value,
    naturalHeight.value,
  )
}

function handleCanvasPointerDown(event: PointerEvent) {
  if (!imageLoaded.value) return
  // 鼠标中键或抓手模式执行平移
  if (event.button === 1 || (event.button === 0 && effectiveTool.value === 'pan')) {
    event.preventDefault()
    isPanning.value = true
    activePointerId = event.pointerId
    panDragState = {
      startX: event.clientX,
      startY: event.clientY,
      originX: offsetX.value,
      originY: offsetY.value,
    }
    ;(event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId)
    return
  }

  if (event.button !== 0) return
  const pt = resolvePointerImagePoint(event)
  if (!pt) return

  const tool = effectiveTool.value
  if (tool === 'polygon') {
    event.preventDefault()
    if (isNearPolygonStart(polygonPoints.value, pt, resolvePolygonSnapThreshold())) {
      finishPolygonSelection()
      return
    }
    const last = polygonPoints.value[polygonPoints.value.length - 1]
    if (last && !shouldAppendMaskPoint(last, pt, Math.max(2, screenPxToImagePx(4)))) {
      return
    }
    polygonPoints.value = [...polygonPoints.value, pt]
    polygonHoverPoint.value = pt
    syncPreviewCanvas()
    return
  }

  event.preventDefault()
  activePointerId = event.pointerId
  ;(event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId)

  if (tool === 'brush' || tool === 'eraser') {
    activeStrokePoints.value = [pt]
    syncPreviewCanvas()
    return
  }

  if (tool === 'rect' || tool === 'ellipse') {
    dragStartPoint = pt
    activeDragRect.value = { x: pt.x, y: pt.y, width: 0, height: 0 }
    syncPreviewCanvas()
    return
  }

  if (tool === 'lasso') {
    activeLassoPoints.value = [pt]
    syncPreviewCanvas()
  }
}

function handleCanvasPointerMove(event: PointerEvent) {
  cursorClientX.value = event.clientX
  cursorClientY.value = event.clientY
  if (isBrushLikeTool.value && imageLoaded.value) {
    cursorVisible.value = true
    updateBrushCursorDiameter()
  }

  if (isPanning.value && panDragState) {
    offsetX.value = panDragState.originX + (event.clientX - panDragState.startX)
    offsetY.value = panDragState.originY + (event.clientY - panDragState.startY)
    return
  }

  if (!imageLoaded.value) return
  const pt = resolvePointerImagePoint(event)
  if (!pt) return

  if (effectiveTool.value === 'polygon') {
    if (polygonPoints.value.length > 0) {
      polygonHoverPoint.value = pt
      syncPreviewCanvas()
    }
    return
  }

  if (activePointerId !== event.pointerId) return

  const tool = effectiveTool.value
  if (tool === 'brush' || tool === 'eraser') {
    const last = activeStrokePoints.value[activeStrokePoints.value.length - 1]
    const minStep = Math.max(1, Math.min(brushSize.value * 0.15, 4))
    if (shouldAppendMaskPoint(last, pt, minStep)) {
      activeStrokePoints.value.push(pt)
      syncPreviewCanvas()
    }
    return
  }

  if ((tool === 'rect' || tool === 'ellipse') && dragStartPoint) {
    activeDragRect.value = computeDragRect(dragStartPoint, pt, {
      square: event.shiftKey,
      bounds: { width: naturalWidth.value, height: naturalHeight.value },
    })
    syncPreviewCanvas()
    return
  }

  if (tool === 'lasso') {
    const last = activeLassoPoints.value[activeLassoPoints.value.length - 1]
    if (shouldAppendMaskPoint(last, pt, Math.max(1.5, screenPxToImagePx(2.5)))) {
      activeLassoPoints.value.push(pt)
      syncPreviewCanvas()
    }
  }
}

function handleCanvasPointerUp(event: PointerEvent) {
  if (isPanning.value && activePointerId === event.pointerId) {
    isPanning.value = false
    panDragState = null
    activePointerId = null
    ;(event.currentTarget as HTMLElement | null)?.releasePointerCapture?.(event.pointerId)
    return
  }

  if (activePointerId !== event.pointerId) return
  activePointerId = null
  ;(event.currentTarget as HTMLElement | null)?.releasePointerCapture?.(event.pointerId)

  const tool = effectiveTool.value
  if (tool === 'brush' || tool === 'eraser') {
    const pts = activeStrokePoints.value
    activeStrokePoints.value = []
    syncPreviewCanvas()
    if (pts.length > 0) {
      commitOperation({
        kind: 'stroke',
        mode: tool === 'eraser' ? 'erase' : 'add',
        size: brushSize.value,
        points: pts,
      })
    }
    return
  }

  if (tool === 'rect' || tool === 'ellipse') {
    const rect = activeDragRect.value
    dragStartPoint = null
    activeDragRect.value = null
    syncPreviewCanvas()
    if (rect && rect.width >= 2 && rect.height >= 2) {
      commitOperation({
        kind: tool,
        mode: 'add',
        rect,
      })
    }
    return
  }

  if (tool === 'lasso') {
    const pts = activeLassoPoints.value
    activeLassoPoints.value = []
    syncPreviewCanvas()
    if (pts.length >= 3) {
      commitOperation({
        kind: 'polygon',
        mode: 'add',
        points: pts,
      })
    }
  }
}

function handleCanvasDoubleClick() {
  if (effectiveTool.value === 'polygon' && polygonPoints.value.length >= 3) {
    finishPolygonSelection()
  }
}

function handleCanvasPointerLeave() {
  cursorVisible.value = false
}

function handleImageLoad(event: Event) {
  const img = event.target as HTMLImageElement | null
  if (!img || !img.naturalWidth || !img.naturalHeight) return
  naturalWidth.value = img.naturalWidth
  naturalHeight.value = img.naturalHeight
  imageLoaded.value = true
  imageLoadError.value = false
  nextTick(() => {
    computeFitSize()
    resetView()
    syncCommittedMaskCanvas()
    syncPreviewCanvas()
  })
}

function handleImageError() {
  imageLoaded.value = false
  imageLoadError.value = true
}

function handleClose() {
  if (applying.value) return
  clearDraftShapes()
  emit('update:show', false)
}

async function handleApply() {
  if (applying.value || !imageLoaded.value) return
  // 若有未闭合且 >= 3 个顶点的多边形草稿,应用前自动闭合提交
  if (polygonPoints.value.length >= 3) {
    finishPolygonSelection()
  } else {
    clearDraftShapes()
  }

  const width = naturalWidth.value
  const height = naturalHeight.value
  const alphaCanvas = ensureAlphaCanvas(width, height)
  if (!alphaCanvas) return

  applying.value = true
  try {
    syncCommittedMaskCanvas()
    const hasPixels = hasSelectedMaskPixels(alphaCanvas)
    if (!hasPixels) {
      emit('apply', {
        hasMask: false,
        maskBlob: null,
        overlayBlob: null,
        operations: [],
      })
      emit('update:show', false)
      return
    }

    const [maskBlob, overlayBlob] = await Promise.all([
      exportBinaryMaskBlob(alphaCanvas),
      exportMaskOverlayBlob(alphaCanvas, MASK_TINT_COLOR),
    ])
    emit('apply', {
      hasMask: true,
      maskBlob,
      overlayBlob,
      operations: activeOperations.value,
    })
    emit('update:show', false)
  } finally {
    applying.value = false
  }
}

// ===== 键盘快捷键与窗口缩放监听 =====
function handleKeydown(event: KeyboardEvent) {
  if (!props.show) return
  const target = event.target as HTMLElement | null
  const isEditable =
    target?.tagName === 'INPUT' || target?.tagName === 'TEXTAREA' || target?.isContentEditable
  if (isEditable) return

  const key = event.key
  const lower = key.toLowerCase()

  if (key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    if (polygonPoints.value.length > 0) {
      cancelPolygonSelection()
    } else {
      handleClose()
    }
    return
  }

  if ((event.ctrlKey || event.metaKey) && lower === 'z') {
    event.preventDefault()
    if (event.shiftKey) handleRedo()
    else handleUndo()
    return
  }
  if ((event.ctrlKey || event.metaKey) && lower === 'y') {
    event.preventDefault()
    handleRedo()
    return
  }

  if (event.ctrlKey || event.metaKey || event.altKey) return

  if (key === ' ') {
    event.preventDefault()
    spacePressed.value = true
    return
  }

  if (key === 'Enter' && effectiveTool.value === 'polygon' && polygonPoints.value.length >= 3) {
    event.preventDefault()
    finishPolygonSelection()
    return
  }

  if (key === 'Backspace' && effectiveTool.value === 'polygon' && polygonPoints.value.length > 0) {
    event.preventDefault()
    undoPolygonVertex()
    return
  }

  switch (lower) {
    case 'b':
      selectTool('brush')
      break
    case 'r':
      selectTool('rect')
      break
    case 'o':
      selectTool('ellipse')
      break
    case 'l':
      selectTool('lasso')
      break
    case 'p':
      selectTool('polygon')
      break
    case 'e':
      selectTool('eraser')
      break
    case 'h':
      selectTool('pan')
      break
    case '[':
      brushSize.value = stepBrushSize(brushSize.value, 'down')
      updateBrushCursorDiameter()
      break
    case ']':
      brushSize.value = stepBrushSize(brushSize.value, 'up')
      updateBrushCursorDiameter()
      break
    case '+':
    case '=':
      event.preventDefault()
      zoomIn()
      break
    case '-':
      event.preventDefault()
      zoomOut()
      break
    case '0':
      event.preventDefault()
      resetView()
      break
    default:
      break
  }
}

function handleKeyup(event: KeyboardEvent) {
  if (event.key === ' ') {
    spacePressed.value = false
  }
}

function handleWindowResize() {
  if (!props.show || !imageLoaded.value) return
  computeFitSize()
  updateBrushCursorDiameter()
}

let previousBodyOverflow: string | null = null

function lockBodyScroll() {
  if (typeof document === 'undefined' || previousBodyOverflow !== null) return
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
}

function restoreBodyScroll() {
  if (typeof document === 'undefined' || previousBodyOverflow === null) return
  document.body.style.overflow = previousBodyOverflow
  previousBodyOverflow = null
}

function attachGlobalListeners() {
  if (typeof window === 'undefined') return
  window.addEventListener('keydown', handleKeydown, true)
  window.addEventListener('keyup', handleKeyup, true)
  window.addEventListener('resize', handleWindowResize)
}

function detachGlobalListeners() {
  if (typeof window === 'undefined') return
  window.removeEventListener('keydown', handleKeydown, true)
  window.removeEventListener('keyup', handleKeyup, true)
  window.removeEventListener('resize', handleWindowResize)
}

watch(previewBinary, () => {
  syncCommittedMaskCanvas()
})

watch([brushSize, zoom], () => {
  updateBrushCursorDiameter()
})

watch(
  () => props.show,
  (visible) => {
    if (visible) {
      history.value = createMaskHistory(props.initialOperations)
      imageLoadError.value = false
      previewBinary.value = false
      spacePressed.value = false
      isPanning.value = false
      clearDraftShapes()
      lockBodyScroll()
      attachGlobalListeners()
      if (imageLoaded.value && naturalWidth.value > 0) {
        nextTick(() => {
          computeFitSize()
          resetView()
          syncCommittedMaskCanvas()
          syncPreviewCanvas()
        })
      }
    } else {
      restoreBodyScroll()
      detachGlobalListeners()
      spacePressed.value = false
      isPanning.value = false
      cursorVisible.value = false
      panDragState = null
      activePointerId = null
    }
  },
  { immediate: true },
)

watch(
  () => props.imageUrl,
  () => {
    imageLoaded.value = false
    imageLoadError.value = false
    naturalWidth.value = 0
    naturalHeight.value = 0
    fitWidth.value = 0
    fitHeight.value = 0
    clearDraftShapes()
  },
)

onBeforeUnmount(() => {
  restoreBodyScroll()
  detachGlobalListeners()
  alphaMaskCanvas = null
})
</script>

<template>
  <Teleport to="body">
    <Transition name="lm-mask-editor-fade">
      <div
        v-if="show"
        class="lm-mask-editor"
        role="dialog"
        aria-modal="true"
        aria-label="绘制局部重绘遮罩"
      >
        <!-- 顶部工具栏:标题、历史/反选/预览、确认取消 -->
        <header class="lm-mask-editor__header">
          <div class="lm-mask-editor__title-group">
            <h3 class="lm-mask-editor__title">绘制局部重绘遮罩</h3>
            <span v-if="imageLoaded" class="lm-mask-editor__dim-badge">
              {{ naturalWidth }} × {{ naturalHeight }}
            </span>
            <span class="lm-mask-editor__legend">
              <i class="lm-mask-editor__legend-dot lm-mask-editor__legend-dot--paint" />
              重绘区(白)
              <i class="lm-mask-editor__legend-dot lm-mask-editor__legend-dot--keep" />
              保留区(黑)
            </span>
          </div>

          <div class="lm-mask-editor__head-ops">
            <n-tooltip placement="bottom">
              <template #trigger>
                <button
                  type="button"
                  class="lm-mask-editor__icon-btn"
                  aria-label="撤销"
                  :disabled="!canUndo"
                  @click="handleUndo"
                >
                  <n-icon :size="18" :component="ArrowUndoOutline" />
                </button>
              </template>
              撤销 (Ctrl+Z)
            </n-tooltip>

            <n-tooltip placement="bottom">
              <template #trigger>
                <button
                  type="button"
                  class="lm-mask-editor__icon-btn"
                  aria-label="重做"
                  :disabled="!canRedo"
                  @click="handleRedo"
                >
                  <n-icon :size="18" :component="ArrowRedoOutline" />
                </button>
              </template>
              重做 (Ctrl+Shift+Z)
            </n-tooltip>

            <span class="lm-mask-editor__divider" aria-hidden="true" />

            <n-tooltip placement="bottom">
              <template #trigger>
                <button
                  type="button"
                  class="lm-mask-editor__text-btn"
                  :disabled="!imageLoaded"
                  @click="handleInvertMask"
                >
                  <n-icon :size="16" :component="ContrastOutline" />
                  <span>反选</span>
                </button>
              </template>
              反转选中与保留区域（例如保留主体、重绘背景）
            </n-tooltip>

            <n-tooltip placement="bottom">
              <template #trigger>
                <button
                  type="button"
                  class="lm-mask-editor__text-btn"
                  :disabled="!imageLoaded || !hasSelectionHint"
                  @click="handleClearMask"
                >
                  <n-icon :size="16" :component="TrashOutline" />
                  <span>清空</span>
                </button>
              </template>
              清空已绘制区域（可撤销）
            </n-tooltip>

            <n-tooltip placement="bottom">
              <template #trigger>
                <button
                  type="button"
                  class="lm-mask-editor__text-btn"
                  :class="{ 'lm-mask-editor__text-btn--active': previewBinary }"
                  :disabled="!imageLoaded"
                  @click="previewBinary = !previewBinary"
                >
                  <n-icon :size="16" :component="previewBinary ? EyeOutline : EyeOffOutline" />
                  <span>黑白预览</span>
                </button>
              </template>
              {{ previewBinary ? '切回参考图叠加视图' : '预览提交给模型的黑白遮罩图' }}
            </n-tooltip>
          </div>

          <div class="lm-mask-editor__actions">
            <n-button quaternary size="small" class="lm-mask-editor__cancel-btn" @click="handleClose">
              取消
            </n-button>
            <n-button
              type="primary"
              size="small"
              :loading="applying"
              :disabled="!imageLoaded"
              @click="handleApply"
            >
              <template #icon>
                <n-icon :component="CheckmarkOutline" />
              </template>
              应用遮罩
            </n-button>
          </div>
        </header>

        <!-- 主体区:左侧选区工具栏 + 中央交互画布 -->
        <div class="lm-mask-editor__body">
          <aside class="lm-mask-editor__tools" aria-label="选区工具栏">
            <template v-for="(item, idx) in MASK_TOOL_OPTIONS" :key="item.value">
              <span
                v-if="idx === 5"
                class="lm-mask-editor__tool-sep"
                aria-hidden="true"
              />
              <n-tooltip placement="right">
                <template #trigger>
                  <button
                    type="button"
                    class="lm-mask-editor__tool-btn"
                    :class="{ 'lm-mask-editor__tool-btn--active': effectiveTool === item.value }"
                    :aria-label="item.label"
                    :aria-pressed="effectiveTool === item.value"
                    @click="selectTool(item.value)"
                  >
                    <n-icon :size="20" :component="TOOL_ICONS[item.value]" />
                    <span class="lm-mask-editor__tool-label">{{ item.label.slice(0, 2) }}</span>
                  </button>
                </template>
                {{ item.label }} ({{ item.shortcut }})
              </n-tooltip>
            </template>
          </aside>

          <main
            ref="stageRef"
            class="lm-mask-editor__stage"
            @wheel.prevent="handleWheel"
          >
            <div v-if="imageLoadError" class="lm-mask-editor__error">
              参考图加载失败，请检查图片后重试
            </div>

            <div
              v-if="imageUrl"
              v-show="imageLoaded"
              class="lm-mask-editor__canvas-box"
              :class="canvasCursorClass"
              :style="canvasBoxStyle"
              @pointerdown="handleCanvasPointerDown"
              @pointermove="handleCanvasPointerMove"
              @pointerup="handleCanvasPointerUp"
              @pointercancel="handleCanvasPointerUp"
              @pointerleave="handleCanvasPointerLeave"
              @dblclick.prevent="handleCanvasDoubleClick"
            >
              <img
                :src="imageUrl"
                alt="参考底图"
                class="lm-mask-editor__base-img"
                draggable="false"
                @load="handleImageLoad"
                @error="handleImageError"
                @dragstart.prevent
              />
              <canvas
                ref="displayCanvasRef"
                class="lm-mask-editor__layer"
              />
              <canvas
                ref="previewCanvasRef"
                class="lm-mask-editor__layer lm-mask-editor__layer--preview"
              />
            </div>

            <!-- 笔刷/橡皮实时圆形光标 -->
            <div
              v-if="cursorVisible && isBrushLikeTool && imageLoaded"
              class="lm-mask-editor__brush-cursor"
              :class="{ 'lm-mask-editor__brush-cursor--eraser': effectiveTool === 'eraser' }"
              :style="brushCursorStyle"
              aria-hidden="true"
            />
          </main>
        </div>

        <!-- 底部参数与缩放栏 -->
        <footer class="lm-mask-editor__footer">
          <div class="lm-mask-editor__footer-left">
            <template v-if="isBrushLikeTool">
              <span class="lm-mask-editor__brush-label">
                {{ effectiveTool === 'eraser' ? '橡皮大小' : '画笔大小' }}
              </span>
              <n-slider
                v-model:value="brushSize"
                class="lm-mask-editor__brush-slider"
                :min="MASK_BRUSH_MIN"
                :max="MASK_BRUSH_MAX"
                :step="2"
                :tooltip="false"
              />
              <span class="lm-mask-editor__brush-val">{{ brushSize }}px</span>
            </template>

            <template v-else-if="effectiveTool === 'polygon' && polygonPoints.length > 0">
              <span class="lm-mask-editor__poly-count">已添加 {{ polygonPoints.length }} 个顶点</span>
              <n-button
                size="tiny"
                type="primary"
                :disabled="polygonPoints.length < 3"
                @click="finishPolygonSelection"
              >
                闭合选区
              </n-button>
              <n-button size="tiny" quaternary class="lm-mask-editor__footer-ghost" @click="undoPolygonVertex">
                退一步
              </n-button>
              <n-button size="tiny" quaternary class="lm-mask-editor__footer-ghost" @click="cancelPolygonSelection">
                取消
              </n-button>
            </template>

            <span v-else class="lm-mask-editor__hint">{{ activeToolMeta.hint }}</span>
          </div>

          <div class="lm-mask-editor__footer-mid">
            <span v-if="isBrushLikeTool" class="lm-mask-editor__hint">{{ activeToolMeta.hint }}</span>
          </div>

          <div class="lm-mask-editor__zoom">
            <button
              type="button"
              class="lm-mask-editor__zoom-btn"
              aria-label="缩小"
              title="缩小 (-)"
              :disabled="!canZoomOut"
              @click="zoomOut"
            >
              <n-icon :size="16" :component="RemoveOutline" />
            </button>
            <button
              type="button"
              class="lm-mask-editor__zoom-btn lm-mask-editor__zoom-val"
              aria-label="重置缩放"
              title="适应窗口 (0)"
              @click="resetView"
            >
              {{ formatMaskZoom(zoom) }}
            </button>
            <button
              type="button"
              class="lm-mask-editor__zoom-btn"
              aria-label="放大"
              title="放大 (+)"
              :disabled="!canZoomIn"
              @click="zoomIn"
            >
              <n-icon :size="16" :component="AddOutline" />
            </button>
            <button
              type="button"
              class="lm-mask-editor__zoom-btn"
              aria-label="适应窗口"
              title="适应窗口 (0)"
              @click="resetView"
            >
              <n-icon :size="16" :component="ScanOutline" />
            </button>
            <button
              type="button"
              class="lm-mask-editor__zoom-btn"
              aria-label="关闭编辑器"
              title="关闭 (Esc)"
              @click="handleClose"
            >
              <n-icon :size="16" :component="CloseOutline" />
            </button>
          </div>
        </footer>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.lm-mask-editor {
  position: fixed;
  inset: 0;
  z-index: 3300;
  display: flex;
  flex-direction: column;
  color: var(--c-terminal-text);
  background: rgba(12, 14, 18, 0.96);
  backdrop-filter: blur(0.8rem);
  user-select: none;
}

.lm-mask-editor__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1.2rem;
  height: 5.4rem;
  padding: 0 1.8rem;
  background: rgba(22, 25, 32, 0.92);
  border-bottom: 1px solid rgba(255, 255, 255, 0.1);
}

.lm-mask-editor__title-group {
  display: flex;
  align-items: center;
  gap: 1rem;
  min-width: 0;
}

.lm-mask-editor__title {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 600;
  white-space: nowrap;
  color: var(--c-terminal-text);
}

.lm-mask-editor__dim-badge {
  padding: 0.25rem 0.7rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: rgba(255, 255, 255, 0.78);
  background: rgba(255, 255, 255, 0.08);
  border-radius: 99rem;
}

.lm-mask-editor__legend {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 1.2rem;
  color: rgba(255, 255, 255, 0.68);
  white-space: nowrap;
}

.lm-mask-editor__legend-dot {
  display: inline-block;
  width: 0.9rem;
  height: 0.9rem;
  border-radius: 50%;
}

.lm-mask-editor__legend-dot--paint {
  background: rgba(244, 63, 94, 0.88);
  box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.35);
}

.lm-mask-editor__legend-dot--keep {
  margin-left: 0.6rem;
  background: rgba(15, 23, 42, 0.9);
  box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.35);
}

.lm-mask-editor__head-ops {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}

.lm-mask-editor__icon-btn,
.lm-mask-editor__text-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.45rem;
  height: 3.2rem;
  padding: 0 0.9rem;
  font-size: 1.25rem;
  color: rgba(255, 255, 255, 0.88);
  cursor: pointer;
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 0.6rem;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.lm-mask-editor__icon-btn {
  width: 3.2rem;
  padding: 0;
}

.lm-mask-editor__icon-btn:hover:not(:disabled),
.lm-mask-editor__text-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.14);
  border-color: rgba(255, 255, 255, 0.22);
}

.lm-mask-editor__icon-btn:disabled,
.lm-mask-editor__text-btn:disabled {
  color: rgba(255, 255, 255, 0.28);
  cursor: not-allowed;
  background: rgba(255, 255, 255, 0.03);
}

.lm-mask-editor__text-btn--active {
  color: var(--c-terminal-text);
  background: rgba(var(--n-primary-color), 0.28);
  border-color: rgba(var(--n-primary-color), 0.72);
}

.lm-mask-editor__divider {
  width: 1px;
  height: 1.8rem;
  margin: 0 0.4rem;
  background: rgba(255, 255, 255, 0.14);
}

.lm-mask-editor__actions {
  display: flex;
  align-items: center;
  gap: 0.8rem;
}

.lm-mask-editor__cancel-btn {
  color: rgba(255, 255, 255, 0.84);
}

.lm-mask-editor__body {
  position: relative;
  display: flex;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.lm-mask-editor__tools {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.5rem;
  width: 6.4rem;
  padding: 1.2rem 0.6rem;
  background: rgba(22, 25, 32, 0.86);
  border-right: 1px solid rgba(255, 255, 255, 0.09);
  overflow-y: auto;
}

.lm-mask-editor__tool-sep {
  width: 3.2rem;
  height: 1px;
  margin: 0.4rem 0;
  background: rgba(255, 255, 255, 0.14);
}

.lm-mask-editor__tool-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0.25rem;
  width: 4.8rem;
  height: 4.8rem;
  padding: 0.4rem 0.2rem;
  color: rgba(255, 255, 255, 0.72);
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 0.8rem;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}

.lm-mask-editor__tool-btn:hover {
  color: var(--c-terminal-text);
  background: rgba(255, 255, 255, 0.08);
}

.lm-mask-editor__tool-btn--active {
  color: var(--c-terminal-text);
  background: rgba(var(--n-primary-color), 0.28);
  border-color: rgba(var(--n-primary-color), 0.75);
}

.lm-mask-editor__tool-label {
  font-size: 1.05rem;
  line-height: 1.1;
}

.lm-mask-editor__stage {
  position: relative;
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background-image:
    linear-gradient(45deg, rgba(255, 255, 255, 0.03) 25%, transparent 25%),
    linear-gradient(-45deg, rgba(255, 255, 255, 0.03) 25%, transparent 25%),
    linear-gradient(45deg, transparent 75%, rgba(255, 255, 255, 0.03) 75%),
    linear-gradient(-45deg, transparent 75%, rgba(255, 255, 255, 0.03) 75%);
  background-position: 0 0, 0 1rem, 1rem -1rem, -1rem 0;
  background-size: 2rem 2rem;
}

.lm-mask-editor__error {
  padding: 1.2rem 1.8rem;
  font-size: 1.35rem;
  color: rgba(255, 255, 255, 0.82);
  background: rgba(239, 68, 68, 0.16);
  border: 1px solid rgba(239, 68, 68, 0.35);
  border-radius: 0.8rem;
}

.lm-mask-editor__canvas-box {
  position: relative;
  flex-shrink: 0;
  overflow: hidden;
  border-radius: 0.4rem;
  box-shadow: 0 1.2rem 3.6rem rgba(0, 0, 0, 0.55), 0 0 0 1px rgba(255, 255, 255, 0.16);
  transform-origin: center center;
  touch-action: none;
  will-change: transform;
}

.lm-mask-editor__canvas-box--crosshair {
  cursor: crosshair;
}

.lm-mask-editor__canvas-box--none {
  cursor: none;
}

.lm-mask-editor__canvas-box--grab {
  cursor: grab;
}

.lm-mask-editor__canvas-box--grabbing {
  cursor: grabbing;
}

.lm-mask-editor__base-img,
.lm-mask-editor__layer {
  position: absolute;
  inset: 0;
  display: block;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

.lm-mask-editor__base-img {
  object-fit: fill;
}

.lm-mask-editor__layer--preview {
  z-index: 2;
}

.lm-mask-editor__brush-cursor {
  position: fixed;
  top: 0;
  left: 0;
  z-index: 20;
  pointer-events: none;
  background: rgba(244, 63, 94, 0.18);
  border: 1.5px solid rgba(255, 255, 255, 0.94);
  border-radius: 50%;
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.65);
}

.lm-mask-editor__brush-cursor--eraser {
  background: rgba(255, 255, 255, 0.14);
  border-style: dashed;
}

.lm-mask-editor__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1.2rem;
  height: 5rem;
  padding: 0 1.8rem;
  background: rgba(22, 25, 32, 0.92);
  border-top: 1px solid rgba(255, 255, 255, 0.1);
}

.lm-mask-editor__footer-left {
  display: flex;
  align-items: center;
  gap: 1rem;
  min-width: 0;
}

.lm-mask-editor__footer-mid {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-align: center;
}

.lm-mask-editor__brush-label {
  font-size: 1.25rem;
  color: rgba(255, 255, 255, 0.8);
  white-space: nowrap;
}

.lm-mask-editor__brush-slider {
  width: 16rem;
}

.lm-mask-editor__brush-val {
  min-width: 4.4rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: rgba(255, 255, 255, 0.85);
}

.lm-mask-editor__poly-count {
  font-size: 1.25rem;
  color: rgba(255, 255, 255, 0.85);
  white-space: nowrap;
}

.lm-mask-editor__footer-ghost {
  color: rgba(255, 255, 255, 0.8);
}

.lm-mask-editor__hint {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  font-size: 1.2rem;
  color: rgba(255, 255, 255, 0.64);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lm-mask-editor__zoom {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
}

.lm-mask-editor__zoom-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 3rem;
  height: 3rem;
  padding: 0 0.5rem;
  color: rgba(255, 255, 255, 0.82);
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 0.5rem;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.lm-mask-editor__zoom-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.12);
}

.lm-mask-editor__zoom-btn:disabled {
  color: rgba(255, 255, 255, 0.25);
  cursor: not-allowed;
}

.lm-mask-editor__zoom-val {
  min-width: 5.2rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
}

.lm-mask-editor-fade-enter-active,
.lm-mask-editor-fade-leave-active {
  transition: opacity 0.18s ease;
}

.lm-mask-editor-fade-enter-from,
.lm-mask-editor-fade-leave-to {
  opacity: 0;
}

@media (max-width: 960px) {
  .lm-mask-editor__legend,
  .lm-mask-editor__footer-mid {
    display: none;
  }
}
</style>
