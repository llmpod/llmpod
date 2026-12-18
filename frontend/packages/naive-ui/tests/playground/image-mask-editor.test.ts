import { describe, expect, it, vi } from 'vitest'
import {
  MASK_BRUSH_DEFAULT,
  MASK_BRUSH_MAX,
  MASK_BRUSH_MIN,
  MASK_TOOL_OPTIONS,
  MASK_ZOOM_MAX,
  MASK_ZOOM_MIN,
  canRedoMask,
  canUndoMask,
  clampBrushSize,
  clampMaskPoint,
  clampMaskZoom,
  clientToImagePoint,
  computeDragRect,
  createMaskHistory,
  formatMaskZoom,
  getActiveMaskOperations,
  hasPotentialMaskSelection,
  isNearPolygonStart,
  pushMaskOperation,
  redoMaskHistory,
  renderMaskOperations,
  shouldAppendMaskPoint,
  stepBrushSize,
  stepMaskZoom,
  undoMaskHistory,
  type MaskOperation,
} from '../../src'

describe('image-mask-editor 纯逻辑工具', () => {
  it('工具清单覆盖画笔/矩形/椭圆/套索/多边形/橡皮擦/抓手 7 种能力', () => {
    const values = MASK_TOOL_OPTIONS.map((item) => item.value)
    expect(values).toEqual(['brush', 'rect', 'ellipse', 'lasso', 'polygon', 'eraser', 'pan'])
  })

  it('笔刷大小与画布缩放边界约束及步进正确', () => {
    expect(clampBrushSize(Number.NaN)).toBe(MASK_BRUSH_DEFAULT)
    expect(clampBrushSize(1)).toBe(MASK_BRUSH_MIN)
    expect(clampBrushSize(999)).toBe(MASK_BRUSH_MAX)
    expect(stepBrushSize(20, 'up')).toBe(28)
    expect(stepBrushSize(MASK_BRUSH_MIN, 'down')).toBe(MASK_BRUSH_MIN)

    expect(clampMaskZoom(Number.NaN)).toBe(1)
    expect(clampMaskZoom(0.01)).toBe(MASK_ZOOM_MIN)
    expect(clampMaskZoom(99)).toBe(MASK_ZOOM_MAX)
    expect(stepMaskZoom(1, 'in')).toBe(1.25)
    expect(stepMaskZoom(1, 'out')).toBe(0.75)
    expect(formatMaskZoom(1.5)).toBe('150%')
  })

  it('clientToImagePoint 正确处理缩放平移后的视口坐标并裁切到原图范围', () => {
    const rect = { left: 100, top: 50, width: 400, height: 200 }
    expect(clientToImagePoint(300, 150, rect, 1024, 512)).toEqual({ x: 512, y: 256 })
    // 超出边界时自动钳制在 [0, width] x [0, height]
    expect(clientToImagePoint(20, 999, rect, 1024, 512)).toEqual({ x: 0, y: 512 })
    expect(clientToImagePoint(999, 10, rect, 1024, 512)).toEqual({ x: 1024, y: 0 })
    expect(clientToImagePoint(100, 50, { left: 0, top: 0, width: 0, height: 0 }, 100, 100)).toEqual({
      x: 0,
      y: 0,
    })
    expect(clampMaskPoint({ x: -5, y: 200 }, 100, 100)).toEqual({ x: 0, y: 100 })
  })

  it('computeDragRect 支持反向拖拽、Shift 锁定正方形与边界裁切', () => {
    // 反向拖拽(右下到左上)
    expect(computeDragRect({ x: 200, y: 180 }, { x: 80, y: 60 })).toEqual({
      x: 80,
      y: 60,
      width: 120,
      height: 120,
    })

    // Shift 锁定正方形(取长边)
    expect(computeDragRect({ x: 100, y: 100 }, { x: 180, y: 130 }, { square: true })).toEqual({
      x: 100,
      y: 100,
      width: 80,
      height: 80,
    })

    // 反向 + Shift + 边界裁剪
    expect(
      computeDragRect(
        { x: 50, y: 50 },
        { x: -30, y: 20 },
        { square: true, bounds: { width: 200, height: 200 } },
      ),
    ).toEqual({
      x: 0,
      y: 0,
      width: 50,
      height: 50,
    })
  })

  it('采样点去抖与多边形起点磁性吸附判断准确', () => {
    expect(shouldAppendMaskPoint(undefined, { x: 10, y: 10 })).toBe(true)
    expect(shouldAppendMaskPoint({ x: 10, y: 10 }, { x: 11, y: 10 }, 2)).toBe(false)
    expect(shouldAppendMaskPoint({ x: 10, y: 10 }, { x: 13, y: 10 }, 2)).toBe(true)

    const twoPts = [
      { x: 0, y: 0 },
      { x: 50, y: 0 },
    ]
    // 不足 3 个顶点不吸附闭合
    expect(isNearPolygonStart(twoPts, { x: 1, y: 1 }, 10)).toBe(false)

    const threePts = [...twoPts, { x: 50, y: 50 }]
    expect(isNearPolygonStart(threePts, { x: 6, y: 8 }, 10)).toBe(true)
    expect(isNearPolygonStart(threePts, { x: 12, y: 12 }, 10)).toBe(false)
  })

  it('历史操作栈支持撤销/重做、分支截断与防外部修改隔离', () => {
    const stroke: MaskOperation = {
      kind: 'stroke',
      mode: 'add',
      size: 24,
      points: [{ x: 10, y: 20 }],
    }
    const rectOp: MaskOperation = {
      kind: 'rect',
      mode: 'add',
      rect: { x: 0, y: 0, width: 40, height: 30 },
    }
    const invertOp: MaskOperation = { kind: 'invert' }

    let history = createMaskHistory()
    expect(canUndoMask(history)).toBe(false)
    expect(canRedoMask(history)).toBe(false)

    history = pushMaskOperation(history, stroke)
    // 修改原始引用不影响栈内快照
    stroke.points.push({ x: 99, y: 99 })
    expect((getActiveMaskOperations(history)[0] as Extract<MaskOperation, { kind: 'stroke' }>).points).toEqual([
      { x: 10, y: 20 },
    ])

    history = pushMaskOperation(history, rectOp)
    expect(getActiveMaskOperations(history)).toHaveLength(2)
    expect(canUndoMask(history)).toBe(true)

    history = undoMaskHistory(history)
    expect(getActiveMaskOperations(history)).toHaveLength(1)
    expect(canRedoMask(history)).toBe(true)

    history = redoMaskHistory(history)
    expect(getActiveMaskOperations(history)).toHaveLength(2)

    // 撤销后推入新操作应截断旧 redo 分支
    history = undoMaskHistory(history)
    history = pushMaskOperation(history, invertOp)
    expect(canRedoMask(history)).toBe(false)
    expect(getActiveMaskOperations(history).map((op) => op.kind)).toEqual(['stroke', 'invert'])
  })

  it('hasPotentialMaskSelection 正确判断选区存在状态', () => {
    expect(hasPotentialMaskSelection([])).toBe(false)
    expect(
      hasPotentialMaskSelection([
        { kind: 'rect', mode: 'add', rect: { x: 10, y: 10, width: 50, height: 50 } },
      ]),
    ).toBe(true)
    expect(
      hasPotentialMaskSelection([
        { kind: 'rect', mode: 'add', rect: { x: 10, y: 10, width: 50, height: 50 } },
        { kind: 'clear' },
      ]),
    ).toBe(false)
    expect(hasPotentialMaskSelection([{ kind: 'invert' }])).toBe(true)
  })

  it('renderMaskOperations 正确调度 Canvas 2D 原语绘制各类选区、橡皮擦、反选与清空', () => {
    const compositeHistory: string[] = []
    let currentComposite = 'source-over'
    const ctx = {
      save: vi.fn(),
      restore: vi.fn(),
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      beginPath: vi.fn(),
      closePath: vi.fn(),
      arc: vi.fn(),
      ellipse: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      fill: vi.fn(),
      stroke: vi.fn(),
      fillStyle: '',
      strokeStyle: '',
      lineCap: 'butt',
      lineJoin: 'miter',
      lineWidth: 1,
      get globalCompositeOperation() {
        return currentComposite
      },
      set globalCompositeOperation(val: string) {
        currentComposite = val
        compositeHistory.push(val)
      },
    } as unknown as CanvasRenderingContext2D

    const operations: MaskOperation[] = [
      { kind: 'stroke', mode: 'add', size: 20, points: [{ x: 10, y: 10 }] },
      {
        kind: 'stroke',
        mode: 'erase',
        size: 16,
        points: [
          { x: 10, y: 10 },
          { x: 30, y: 40 },
        ],
      },
      { kind: 'rect', mode: 'add', rect: { x: 5, y: 5, width: 50, height: 60 } },
      { kind: 'ellipse', mode: 'add', rect: { x: 20, y: 20, width: 40, height: 20 } },
      {
        kind: 'polygon',
        mode: 'add',
        points: [
          { x: 0, y: 0 },
          { x: 100, y: 0 },
          { x: 50, y: 80 },
        ],
      },
      { kind: 'invert' },
      { kind: 'clear' },
    ]

    renderMaskOperations(ctx, 200, 150, operations)

    expect(ctx.arc).toHaveBeenCalledWith(10, 10, 10, 0, Math.PI * 2)
    expect(ctx.stroke).toHaveBeenCalledTimes(1)
    expect(ctx.fillRect).toHaveBeenCalledWith(5, 5, 50, 60)
    expect(ctx.ellipse).toHaveBeenCalledWith(40, 30, 20, 10, 0, 0, Math.PI * 2)
    expect(ctx.closePath).toHaveBeenCalledTimes(1)
    expect(ctx.clearRect).toHaveBeenCalledTimes(2)
    expect(compositeHistory).toContain('destination-out')
    expect(compositeHistory).toContain('xor')
  })
})
