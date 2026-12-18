// @vitest-environment happy-dom
import { flushPromises } from '@vue/test-utils'
import { h, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LmPlayground from '../../src/components/playground/LmPlayground.vue'
import {
  IMAGE_VIEWER_DOUBLE_CLICK_SCALE,
  IMAGE_VIEWER_MAX_SCALE,
  IMAGE_VIEWER_MIN_SCALE,
  clampImageViewerScale,
  formatImageViewerScale,
  normalizeImageViewerIndex,
  stepImageViewerScale,
  toggleDoubleClickScale,
} from '../../src/components/playground/shared/image-viewer'
import { mountWithProvider } from '../helpers/mount'

/** 等 Vue 与 naive popover/teleport 完成若干轮渲染。 */
async function flushTicks() {
  await nextTick()
  await nextTick()
  await nextTick()
}

const activeWrappers: Array<{ unmount: () => void }> = []

function trackWrapper<T extends { unmount: () => void }>(wrapper: T): T {
  activeWrappers.push(wrapper)
  return wrapper
}

afterEach(() => {
  while (activeWrappers.length > 0) {
    activeWrappers.pop()?.unmount()
  }
  document.body.innerHTML = ''
  document.body.style.overflow = ''
  vi.restoreAllMocks()
})

interface MockGeneratedImage {
  id: string
  url: string
  size?: string
  fileName?: string
  revisedPrompt?: string
}

const DEFAULT_IMAGES: MockGeneratedImage[] = [
  { id: 'img-a', url: 'https://img/a.png', size: '1536x1024' },
  { id: 'img-b', url: 'https://img/b.png', size: '1024x1024' },
]

function mountImagePlayground(images: MockGeneratedImage[] = DEFAULT_IMAGES) {
  const imageSender = vi.fn(async () => images)
  const wrapper = trackWrapper(
    mountWithProvider(() =>
      h(LmPlayground, {
        mode: 'image',
        models: [{ label: 'flux-pro', value: 'flux-pro', mode: 'image' }],
        sender: vi.fn(async () => {}),
        imageSender,
      }),
    ),
  )
  return { wrapper, imageSender }
}

/** 生成 2 张同批次图片并打开第一张的「生成结果详情」弹窗。 */
async function openDetailModal(images?: MockGeneratedImage[]) {
  const { wrapper, imageSender } = mountImagePlayground(images)
  await flushTicks()

  await wrapper.find('.lm-image-studio__input textarea').setValue('测试全屏预览')
  await wrapper.find('.lm-image-studio__gen-btn').trigger('click')
  await flushPromises()
  await flushTicks()

  await wrapper.find('.lm-image-card').trigger('click')
  await flushTicks()
  expect(imageSender).toHaveBeenCalledTimes(1)
  return { wrapper, imageSender }
}

function detailModal() {
  return document.querySelector<HTMLElement>('.lm-lightbox')
}

function detailImage() {
  return document.querySelector<HTMLImageElement>('.lm-lightbox__img')
}

function overlayRoot() {
  return document.querySelector<HTMLElement>('.lm-image-viewer')
}

function overlayImage() {
  return document.querySelector<HTMLImageElement>('.lm-image-viewer__img')
}

function overlayScaleText() {
  return document.querySelector<HTMLElement>('.lm-image-viewer__scale')?.textContent?.trim() ?? ''
}

function overlayToolbarButton(label: string) {
  return document.querySelector<HTMLButtonElement>(
    `.lm-image-viewer__toolbar button[aria-label="${label}"]`,
  )
}

function dispatchKey(key: string) {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
  document.body.dispatchEvent(event)
  return event
}

describe('image-viewer 纯函数', () => {
  it('clampImageViewerScale 收敛到 [0.25, 5] 并保留 2 位小数', () => {
    expect(IMAGE_VIEWER_MIN_SCALE).toBe(0.25)
    expect(IMAGE_VIEWER_MAX_SCALE).toBe(5)
    expect(clampImageViewerScale(1)).toBe(1)
    expect(clampImageViewerScale(0.1)).toBe(0.25)
    expect(clampImageViewerScale(9)).toBe(5)
    expect(clampImageViewerScale(1.23456)).toBe(1.23)
    expect(clampImageViewerScale(0.8 * 1.25)).toBe(1)
  })

  it('stepImageViewerScale 按 1.25 倍率步进并 clamp', () => {
    expect(stepImageViewerScale(1, 'in')).toBe(1.25)
    expect(stepImageViewerScale(1, 'out')).toBe(0.8)
    expect(stepImageViewerScale(5, 'in')).toBe(5)
    expect(stepImageViewerScale(0.25, 'out')).toBe(0.25)
    expect(IMAGE_VIEWER_MAX_SCALE).toBe(5)
  })

  it('toggleDoubleClickScale 在 100% 与 200% 之间切换', () => {
    expect(IMAGE_VIEWER_DOUBLE_CLICK_SCALE).toBe(2)
    expect(toggleDoubleClickScale(1)).toBe(2)
    expect(toggleDoubleClickScale(1.005)).toBe(2)
    expect(toggleDoubleClickScale(1.02)).toBe(1)
    expect(toggleDoubleClickScale(1.5)).toBe(1)
    expect(toggleDoubleClickScale(2)).toBe(1)
  })

  it('normalizeImageViewerIndex 做正向循环取模,无图片时返回 0', () => {
    expect(normalizeImageViewerIndex(0, 3)).toBe(0)
    expect(normalizeImageViewerIndex(3, 3)).toBe(0)
    expect(normalizeImageViewerIndex(-1, 3)).toBe(2)
    expect(normalizeImageViewerIndex(-4, 3)).toBe(2)
    expect(normalizeImageViewerIndex(5, 0)).toBe(0)
    expect(normalizeImageViewerIndex(2, -1)).toBe(0)
  })

  it('formatImageViewerScale 输出百分比文案', () => {
    expect(formatImageViewerScale(1)).toBe('100%')
    expect(formatImageViewerScale(1.25)).toBe('125%')
    expect(formatImageViewerScale(0.8)).toBe('80%')
    expect(formatImageViewerScale(1.234)).toBe('123%')
  })
})

describe('LmPlayground 图像结果全屏预览', () => {
  it('详情弹窗图片右上角常驻全屏按钮,点击打开全屏并支持缩放/旋转/重置/下载', async () => {
    await openDetailModal()

    const stage = document.querySelector('.lm-lightbox__img-stage')
    expect(stage).not.toBeNull()
    expect(stage?.querySelector('.lm-lightbox__img')).not.toBeNull()
    const fullscreenBtn = stage?.querySelector<HTMLButtonElement>('.lm-lightbox__fullscreen-btn')
    expect(fullscreenBtn).not.toBeNull()
    expect(fullscreenBtn?.getAttribute('aria-label')).toBe('全屏查看')
    expect(detailImage()?.getAttribute('title')).toBe('点击全屏查看')
    expect(detailImage()?.getAttribute('src')).toBe('https://img/a.png')

    // 未点击前未渲染全屏预览
    expect(overlayRoot()).toBeNull()

    const clickedLinks: HTMLAnchorElement[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clickedLinks.push(this)
    })

    fullscreenBtn!.click()
    await flushTicks()

    expect(overlayRoot()).not.toBeNull()
    expect(document.body.style.overflow).toBe('hidden')
    expect(overlayImage()?.getAttribute('src')).toBe('https://img/a.png')
    expect(overlayImage()?.getAttribute('style')).toContain(
      'transform: translate3d(0px, 0px, 0) scale(1) rotate(0deg)',
    )
    // 顶部胶囊同时展示序号与分辨率
    const meta = document.querySelector('.lm-image-viewer__meta')
    expect(meta?.textContent).toContain('1 / 2')
    expect(meta?.textContent).toContain('1536x1024')
    expect(overlayScaleText()).toBe('100%')

    // 按钮放大/缩小
    overlayToolbarButton('放大')!.click()
    await flushTicks()
    expect(overlayScaleText()).toBe('125%')
    overlayToolbarButton('缩小')!.click()
    await flushTicks()
    expect(overlayScaleText()).toBe('100%')

    // 滚轮缩放
    overlayRoot()!.dispatchEvent(
      new WheelEvent('wheel', { deltaY: -120, bubbles: true, cancelable: true }),
    )
    await flushTicks()
    expect(overlayScaleText()).toBe('125%')
    overlayRoot()!.dispatchEvent(
      new WheelEvent('wheel', { deltaY: 120, bubbles: true, cancelable: true }),
    )
    await flushTicks()
    expect(overlayScaleText()).toBe('100%')

    // 双击在 100% / 200% 之间切换
    overlayImage()!.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    await flushTicks()
    expect(overlayScaleText()).toBe('200%')
    expect(overlayImage()?.getAttribute('style')).toContain('scale(2)')
    overlayImage()!.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    await flushTicks()
    expect(overlayScaleText()).toBe('100%')

    // 缩放百分比按钮重置缩放
    overlayToolbarButton('放大')!.click()
    await flushTicks()
    expect(overlayScaleText()).toBe('125%')
    document.querySelector<HTMLButtonElement>('.lm-image-viewer__scale')!.click()
    await flushTicks()
    expect(overlayScaleText()).toBe('100%')

    // 顺/逆时针旋转
    overlayToolbarButton('顺时针旋转')!.click()
    await flushTicks()
    expect(overlayImage()?.getAttribute('style')).toContain('rotate(90deg)')
    overlayToolbarButton('逆时针旋转')!.click()
    await flushTicks()
    expect(overlayImage()?.getAttribute('style')).toContain('rotate(0deg)')

    // 键盘 + / - / 0 缩放与重置
    dispatchKey('+')
    await flushTicks()
    expect(overlayScaleText()).toBe('125%')
    dispatchKey('-')
    await flushTicks()
    expect(overlayScaleText()).toBe('100%')
    overlayToolbarButton('顺时针旋转')!.click()
    await flushTicks()
    expect(overlayImage()?.getAttribute('style')).toContain('rotate(90deg)')
    dispatchKey('0')
    await flushTicks()
    expect(overlayImage()?.getAttribute('style')).toContain('rotate(0deg)')

    // 下载原图触发当前图片下载
    overlayToolbarButton('下载原图')!.click()
    await flushTicks()
    expect(clickedLinks).toHaveLength(1)
    expect(clickedLinks[0].getAttribute('href')).toBe('https://img/a.png')
  })

  it('拖拽平移图片并切换拖拽态;点击图片不关闭,点击空白区关闭', async () => {
    await openDetailModal()
    document.querySelector<HTMLButtonElement>('.lm-lightbox__fullscreen-btn')!.click()
    await flushTicks()

    const img = overlayImage()!
    img.dispatchEvent(
      new MouseEvent('mousedown', { button: 0, clientX: 100, clientY: 100, bubbles: true }),
    )
    await flushTicks()
    expect(img.classList.contains('lm-image-viewer__img--dragging')).toBe(true)

    window.dispatchEvent(
      new MouseEvent('mousemove', { clientX: 140, clientY: 130, bubbles: true }),
    )
    await flushTicks()
    expect(img.getAttribute('style')).toContain('translate3d(40px, 30px, 0)')

    window.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
    await flushTicks()
    expect(img.classList.contains('lm-image-viewer__img--dragging')).toBe(false)

    // 点击图片本身不关闭
    img.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushTicks()
    expect(overlayRoot()).not.toBeNull()

    // 点击舞台空白区关闭
    document.querySelector('.lm-image-viewer__stage')!.dispatchEvent(
      new MouseEvent('click', { bubbles: true }),
    )
    await flushTicks()
    expect(overlayRoot()).toBeNull()
  })

  it('同批次多图左右切换(按钮与键盘),同步详情弹窗图片与尺寸元数据', async () => {
    await openDetailModal()
    document.querySelector<HTMLButtonElement>('.lm-lightbox__fullscreen-btn')!.click()
    await flushTicks()

    const clickedLinks: HTMLAnchorElement[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clickedLinks.push(this)
    })

    // 下一张
    document.querySelector<HTMLButtonElement>('.lm-image-viewer__nav--next')!.click()
    await flushTicks()
    expect(overlayImage()?.getAttribute('src')).toBe('https://img/b.png')
    expect(document.querySelector('.lm-image-viewer__meta')?.textContent).toContain('2 / 2')
    expect(document.querySelector('.lm-image-viewer__meta')?.textContent).toContain('1024x1024')
    // 底层详情弹窗同步更新
    expect(detailImage()?.getAttribute('src')).toBe('https://img/b.png')
    expect(document.querySelector('.lm-lightbox__meta')?.textContent).toContain('1024x1024')

    // 下载当前第二张
    overlayToolbarButton('下载原图')!.click()
    await flushTicks()
    expect(clickedLinks[0].getAttribute('href')).toBe('https://img/b.png')

    // 上一张按钮回到第一张
    document.querySelector<HTMLButtonElement>('.lm-image-viewer__nav--prev')!.click()
    await flushTicks()
    expect(overlayImage()?.getAttribute('src')).toBe('https://img/a.png')
    expect(detailImage()?.getAttribute('src')).toBe('https://img/a.png')

    // 键盘 ArrowLeft 正向循环到最后一张,ArrowRight 再回到第一张
    const leftEvent = dispatchKey('ArrowLeft')
    await flushTicks()
    expect(leftEvent.defaultPrevented).toBe(true)
    expect(overlayImage()?.getAttribute('src')).toBe('https://img/b.png')
    expect(detailImage()?.getAttribute('src')).toBe('https://img/b.png')
    expect(document.querySelector('.lm-lightbox__meta')?.textContent).toContain('1024x1024')

    dispatchKey('ArrowRight')
    await flushTicks()
    expect(overlayImage()?.getAttribute('src')).toBe('https://img/a.png')
    expect(detailImage()?.getAttribute('src')).toBe('https://img/a.png')
    expect(document.querySelector('.lm-lightbox__meta')?.textContent).toContain('1536x1024')
  })

  it('按 Escape 只关闭全屏预览,底层「生成结果详情」弹窗保持打开', async () => {
    await openDetailModal()
    document.querySelector<HTMLButtonElement>('.lm-lightbox__fullscreen-btn')!.click()
    await flushTicks()
    expect(overlayRoot()).not.toBeNull()
    expect(detailModal()).not.toBeNull()

    const escapeEvent = dispatchKey('Escape')
    await flushTicks()

    expect(escapeEvent.defaultPrevented).toBe(true)
    expect(overlayRoot()).toBeNull()
    expect(detailModal()).not.toBeNull()
    expect(document.body.style.overflow).not.toBe('hidden')
  })

  it('直接点击详情弹窗图片进入全屏,点击遮罩与关闭按钮可关闭', async () => {
    await openDetailModal()
    expect(overlayRoot()).toBeNull()

    // 点击图片本身打开全屏
    detailImage()!.click()
    await flushTicks()
    expect(overlayRoot()).not.toBeNull()

    // 点击遮罩关闭
    document.querySelector('.lm-image-viewer__mask')!.dispatchEvent(
      new MouseEvent('click', { bubbles: true }),
    )
    await flushTicks()
    expect(overlayRoot()).toBeNull()
    expect(detailModal()).not.toBeNull()

    // 再次点击图片打开,点击右上角关闭按钮关闭
    detailImage()!.click()
    await flushTicks()
    expect(overlayRoot()).not.toBeNull()
    document.querySelector<HTMLButtonElement>('.lm-image-viewer__close')!.click()
    await flushTicks()
    expect(overlayRoot()).toBeNull()
    expect(detailModal()).not.toBeNull()
  })

  it('单图对象无 size 时全屏胶囊回退展示批次分辨率,且 alt 透传批次提示词', async () => {
    await openDetailModal([{ id: 'img-no-size', url: 'https://img/no-size.png' }])
    document.querySelector<HTMLButtonElement>('.lm-lightbox__fullscreen-btn')!.click()
    await flushTicks()

    const img = overlayImage()
    expect(img).not.toBeNull()
    expect(img?.getAttribute('alt')).toBe('测试全屏预览')

    const meta = document.querySelector('.lm-image-viewer__meta')
    expect(meta).not.toBeNull()
    expect(meta?.textContent).toContain('1536x1024')
    expect(meta?.textContent).not.toContain('/')
  })

  it('超长提示词与改写提示词下,详情弹窗主体滚动区与吸底操作区分层且复制按钮可用', async () => {
    const longPrompt = `超长提示词场景描述:${'细腻光影与复杂材质叠加,构图层次丰富。'.repeat(40)}`
    const revisedPrompt = `模型改写提示词:${'写实摄影风格,高动态范围,精细纹理表现。'.repeat(35)}`
    const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    try {
      const { wrapper, imageSender } = mountImagePlayground([
        {
          id: 'img-long',
          url: 'https://img/long.png',
          size: '1536x1024',
          revisedPrompt,
        },
      ])
      await flushTicks()

      await wrapper.find('.lm-image-studio__input textarea').setValue(longPrompt)
      await wrapper.find('.lm-image-studio__gen-btn').trigger('click')
      await flushPromises()
      await flushTicks()

      await wrapper.find('.lm-image-card').trigger('click')
      await flushTicks()
      expect(imageSender).toHaveBeenCalledTimes(1)

      const side = document.querySelector<HTMLElement>('.lm-lightbox__side')
      const sideBody = side?.querySelector<HTMLElement>('.lm-lightbox__side-body')
      const actions = side?.querySelector<HTMLElement>('.lm-lightbox__actions')
      expect(side).not.toBeNull()
      expect(sideBody).not.toBeNull()
      expect(actions).not.toBeNull()

      // 提示词与改写提示词文本块、元信息均在主体滚动区内
      const textBlocks = sideBody?.querySelectorAll<HTMLElement>('.lm-lightbox__text')
      expect(textBlocks?.length).toBe(2)
      expect(textBlocks?.[0].textContent).toBe(longPrompt)
      expect(textBlocks?.[1].textContent).toBe(revisedPrompt)
      expect(sideBody?.querySelector('.lm-lightbox__meta')).not.toBeNull()

      // 操作区作为独立吸底区域位于主体滚动区之外
      expect(actions?.parentElement).toBe(side)
      expect(sideBody?.contains(actions!)).toBe(false)

      // 提示词与改写提示词复制按钮均可正确写入剪贴板
      const promptCopyBtn = side?.querySelector<HTMLButtonElement>(
        '.lm-lightbox__copy-btn[aria-label="复制提示词"]',
      )
      const revisedCopyBtn = side?.querySelector<HTMLButtonElement>(
        '.lm-lightbox__copy-btn[aria-label="复制改写提示词"]',
      )
      expect(promptCopyBtn).not.toBeNull()
      expect(revisedCopyBtn).not.toBeNull()

      promptCopyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenCalledWith(longPrompt)

      revisedCopyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenCalledWith(revisedPrompt)
      expect(writeText).toHaveBeenCalledTimes(2)
    } finally {
      if (originalClipboardDescriptor) {
        Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
      } else {
        delete (navigator as unknown as Record<string, unknown>).clipboard
      }
    }
  })

  it('详情弹窗支持复制 Seed / Request ID / 反向提示词,并可复用参数重跑', async () => {
    const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    try {
      const imageSender = vi.fn(async ({ onMeta }) => {
        onMeta?.({
          requestId: 'req-detail-copy',
          seed: '123456',
          rawResponse: { request_id: 'req-detail-copy', seed: 123456 },
        })
        return [{ id: 'img-detail', url: 'https://img/detail.png', size: '1536x1024' }]
      })
      const wrapper = trackWrapper(
        mountWithProvider(() =>
          h(LmPlayground, {
            mode: 'image',
            models: [{ label: 'flux-pro', value: 'flux-pro', mode: 'image' }],
            sender: vi.fn(async () => {}),
            imageSender,
          }),
        ),
      )
      await flushTicks()

      // 填写反向提示词与主提示词
      const panelTextareas = wrapper.findAll('.lm-playground__panel textarea')
      await panelTextareas[panelTextareas.length - 1].setValue('模糊、低画质')
      await wrapper.find('.lm-image-studio__input textarea').setValue('极简建筑光影')
      await wrapper.find('.lm-image-studio__gen-btn').trigger('click')
      await flushPromises()
      await flushTicks()

      await wrapper.find('.lm-image-card').trigger('click')
      await flushTicks()

      const side = document.querySelector<HTMLElement>('.lm-lightbox__side')
      expect(side?.textContent).toContain('反向提示词')
      expect(side?.textContent).toContain('模糊、低画质')

      const negCopyBtn = side?.querySelector<HTMLButtonElement>(
        '.lm-lightbox__copy-btn[aria-label="复制反向提示词"]',
      )
      const seedCopyBtn = side?.querySelector<HTMLButtonElement>(
        '.lm-lightbox__meta-copy[aria-label="复制 Seed"]',
      )
      const reqCopyBtn = side?.querySelector<HTMLButtonElement>(
        '.lm-lightbox__meta-copy[aria-label="复制 Request ID"]',
      )
      expect(negCopyBtn).not.toBeNull()
      expect(seedCopyBtn).not.toBeNull()
      expect(reqCopyBtn).not.toBeNull()

      negCopyBtn!.click()
      seedCopyBtn!.click()
      reqCopyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenNthCalledWith(1, '模糊、低画质')
      expect(writeText).toHaveBeenNthCalledWith(2, '123456')
      expect(writeText).toHaveBeenNthCalledWith(3, 'req-detail-copy')

      // 点击「复用参数重跑」触发二次生成并关闭详情弹窗
      const rerunBtn = Array.from(
        document.querySelectorAll<HTMLButtonElement>('.lm-lightbox__actions button'),
      ).find((btn) => btn.textContent?.includes('复用参数重跑'))
      expect(rerunBtn).toBeTruthy()
      rerunBtn!.click()
      await flushPromises()
      await flushTicks()

      expect(imageSender).toHaveBeenCalledTimes(2)
      expect(wrapper.findComponent({ name: 'Modal' }).props('show')).toBe(false)
      expect(wrapper.findAll('.lm-image-batch')).toHaveLength(2)
    } finally {
      if (originalClipboardDescriptor) {
        Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
      } else {
        delete (navigator as unknown as Record<string, unknown>).clipboard
      }
    }
  })

  it('按图数切换居中单图/双图并排/多图网格,单批次垂直居中,且按真实尺寸或 auto 计算比例', async () => {
    // 1) 1 张 9:16(1024x1536) 图:单批次居中流 + cols-1 + 精确 --lm-card-ratio
    const single = mountImagePlayground([
      { id: 'one', url: 'https://img/one.png', size: '1024x1536' },
    ])
    await flushTicks()
    await single.wrapper.find('.lm-image-studio__input textarea').setValue('单张竖图')
    await single.wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(single.wrapper.find('.lm-image-studio__scroll-wrap').exists()).toBe(true)
    expect(single.wrapper.find('.lm-image-studio__stream--single').exists()).toBe(true)
    expect(single.wrapper.find('.lm-image-batch__grid--cols-1').exists()).toBe(true)
    const singleStyle = single.wrapper.find('.lm-image-card').attributes('style') ?? ''
    expect(singleStyle).toContain('--lm-card-ratio: 0.6667')

    // 再生成第 2 批次后退出单批次垂直居中态,改为顶部流式排列
    await single.wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushPromises()
    await flushTicks()
    expect(single.wrapper.findAll('.lm-image-batch')).toHaveLength(2)
    expect(single.wrapper.find('.lm-image-studio__stream--single').exists()).toBe(false)

    // 2) 2 张图:cols-2 左右并排
    const pair = mountImagePlayground([
      { id: 'p1', url: 'https://img/p1.png', size: '1536x1024' },
      { id: 'p2', url: 'https://img/p2.png', size: '1536x1024' },
    ])
    await flushTicks()
    await pair.wrapper.find('.lm-image-studio__input textarea').setValue('双图并排')
    await pair.wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushPromises()
    await flushTicks()
    expect(pair.wrapper.find('.lm-image-batch__grid--cols-2').exists()).toBe(true)
    expect(pair.wrapper.find('.lm-image-card').attributes('style')).toContain('--lm-card-ratio: 1.5')

    // 3) 4 张图 + auto 画幅无 size:cols-many 2x2 网格 + lm-image-card--auto
    const quad = mountImagePlayground([
      { id: 'q1', url: 'https://img/q1.png' },
      { id: 'q2', url: 'https://img/q2.png' },
      { id: 'q3', url: 'https://img/q3.png' },
      { id: 'q4', url: 'https://img/q4.png' },
    ])
    await flushTicks()
    const autoRatioBtn = quad.wrapper
      .findAll('.lm-ratio-picker__card')
      .find((btn) => btn.text().includes('自动'))
    expect(autoRatioBtn).toBeTruthy()
    await autoRatioBtn!.trigger('click')
    await quad.wrapper.find('.lm-image-studio__input textarea').setValue('四张自动比例')
    await quad.wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(quad.wrapper.find('.lm-image-batch__grid--cols-many').exists()).toBe(true)
    const quadCards = quad.wrapper.findAll('.lm-image-card')
    expect(quadCards).toHaveLength(4)
    expect(quadCards[0].classes()).toContain('lm-image-card--auto')
    expect(quadCards[0].attributes('style') ?? '').not.toContain('--lm-card-ratio')
  })

  it('失败态以居中轻卡片展示,点击重试原地替换为新图不残留报错,多批次展示时间先后分隔线', async () => {
    let calls = 0
    const imageSender = vi.fn(async () => {
      calls += 1
      if (calls === 1) {
        const err = new Error('推理服务繁忙，请稍后重试') as Error & {
          status?: number
          code?: string
        }
        err.status = 503
        err.code = 'service_unavailable'
        throw err
      }
      return [{ id: `img-${calls}`, url: `https://img/${calls}.png`, size: '1024x1536' }]
    })

    const wrapper = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          mode: 'image',
          models: [{ label: 'flux-pro', value: 'flux-pro', mode: 'image' }],
          sender: vi.fn(async () => {}),
          imageSender,
        }),
      ),
    )
    await flushTicks()

    // 首次失败:渲染居中失败轻卡片(非全宽 alert),单批次不渲染时间分隔线
    await wrapper.find('.lm-image-studio__input textarea').setValue('海边灯塔')
    await wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(wrapper.find('.lm-image-batch__error-card').exists()).toBe(true)
    expect(wrapper.find('.lm-image-batch__error').exists()).toBe(false)
    expect(wrapper.find('.lm-image-batch__error-msg').text()).toContain('推理服务繁忙')
    expect(wrapper.find('.lm-image-batch__error-tags').text()).toContain('HTTP 503')
    expect(wrapper.find('.lm-image-batch__timeline').exists()).toBe(false)

    // 点击「重试」:原地替换失败卡片为新图,不残留旧报错与图片混排
    const retryBtn = wrapper
      .findAll('.lm-image-batch__error-actions button')
      .find((btn) => btn.text().includes('重试'))
    expect(retryBtn).toBeTruthy()
    await retryBtn!.trigger('click')
    await flushPromises()
    await flushTicks()

    expect(imageSender).toHaveBeenCalledTimes(2)
    expect(wrapper.findAll('.lm-image-batch')).toHaveLength(1)
    expect(wrapper.find('.lm-image-batch__error-card').exists()).toBe(false)
    expect(wrapper.find('.lm-image-card__img').attributes('src')).toBe('https://img/2.png')
    expect(wrapper.find('.lm-image-studio__stream--single').exists()).toBe(true)
    expect(wrapper.find('.lm-image-batch__timeline').exists()).toBe(false)

    // 再生成一轮形成多批次:展示极简时间分隔线并标注顶部为「最新」
    await wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(wrapper.findAll('.lm-image-batch')).toHaveLength(2)
    const timelines = wrapper.findAll('.lm-image-batch__timeline-label')
    expect(timelines).toHaveLength(2)
    expect(timelines[0].text()).toMatch(/最新\s*·\s*\d{2}:\d{2}:\d{2}/)
    expect(timelines[1].text()).toMatch(/^\d{2}:\d{2}:\d{2}$/)
  })
})
