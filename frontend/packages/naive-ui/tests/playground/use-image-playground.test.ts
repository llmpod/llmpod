// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import {
  PLAYGROUND_DEFAULT_IMAGE_PARAMS,
  resolveImageSizeByRatio,
  useImagePlayground,
} from '../../src'
import type { PlaygroundImageRequest, PlaygroundImageSender } from '../../src'

describe('resolveImageSizeByRatio', () => {
  it('按画幅比例解析像素尺寸,支持 auto,未知比例回退 1:1', () => {
    expect(resolveImageSizeByRatio('1:1')).toBe('1024x1024')
    expect(resolveImageSizeByRatio('16:9')).toBe('1536x1024')
    expect(resolveImageSizeByRatio('9:16')).toBe('1024x1536')
    expect(resolveImageSizeByRatio('auto')).toBe('auto')
    expect(resolveImageSizeByRatio('unknown')).toBe('1024x1024')
  })
})

describe('useImagePlayground', () => {
  it('切换画幅同步更新 size,重置恢复默认值但保留 model', () => {
    const studio = useImagePlayground({ sender: vi.fn(async () => []) })
    studio.params.model = 'flux-pro'
    studio.setAspectRatio('9:16')
    studio.params.count = 4
    studio.params.seed = '123456'
    studio.params.stream = true

    expect(studio.params.aspectRatio).toBe('9:16')
    expect(studio.params.size).toBe('1024x1536')

    studio.setAspectRatio('auto')
    expect(studio.params.size).toBe('auto')

    studio.resetParams()
    expect(studio.params.model).toBe('flux-pro')
    expect(studio.params.aspectRatio).toBe(PLAYGROUND_DEFAULT_IMAGE_PARAMS.aspectRatio)
    expect(studio.params.count).toBe(PLAYGROUND_DEFAULT_IMAGE_PARAMS.count)
    expect(studio.params.seed).toBe('')
    expect(studio.params.stream).toBe(false)
    expect(studio.params.partialImages).toBe(2)
  })

  it('生成成功:新建批次置顶、记录结果并归零 activeCount', async () => {
    const sender: PlaygroundImageSender = vi.fn(async () => [
      { id: 'img-1', url: 'https://example.com/1.png' },
      { id: 'img-2', url: 'https://example.com/2.png' },
    ])
    const studio = useImagePlayground({ sender })
    studio.params.model = 'flux-pro'
    studio.prompt.value = '极简玻璃建筑'

    await studio.generate()

    expect(sender).toHaveBeenCalledTimes(1)
    expect(studio.batches.value).toHaveLength(1)
    expect(studio.batches.value[0]).toMatchObject({
      prompt: '极简玻璃建筑',
      model: 'flux-pro',
      status: 'done',
    })
    expect(studio.batches.value[0].images).toHaveLength(2)
    expect(studio.activeCount.value).toBe(0)
  })

  it('请求失败:解析结构化错误并记录到当前批次', async () => {
    const sender: PlaygroundImageSender = vi.fn(async () => {
      const err = new Error('quota exceeded') as Error & {
        status?: number
        error?: { message: string; type: string; code: string }
      }
      err.status = 429
      err.error = { message: '额度不足', type: 'rate_limit_error', code: 'insufficient_quota' }
      throw err
    })
    const studio = useImagePlayground({ sender })
    studio.params.model = 'flux-pro'
    studio.prompt.value = '山水画'

    await studio.generate()

    expect(studio.batches.value[0].status).toBe('error')
    expect(studio.batches.value[0].error).toBe('额度不足')
    expect(studio.batches.value[0].errorDetail).toMatchObject({
      status: 429,
      code: 'insufficient_quota',
    })
  })

  it('参考图校验与生命周期:拦截非法类型与超限大小,替换/清空时释放 objectURL', () => {
    const onError = vi.fn()
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-ref-1')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})

    const studio = useImagePlayground({ onError, maxReferenceMB: 1 })
    const badType = new File(['hello'], 'note.txt', { type: 'text/plain' })
    expect(studio.setReferenceFile(badType)).toBe(false)
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('不支持的文件类型'))

    const tooBig = new File([new Uint8Array(2 * 1024 * 1024)], 'big.png', { type: 'image/png' })
    expect(studio.setReferenceFile(tooBig)).toBe(false)
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('超过 1MB'))

    const valid = new File(['png'], 'ok.png', { type: 'image/png' })
    expect(studio.setReferenceFile(valid)).toBe(true)
    expect(studio.params.subMode).toBe('i2i')
    expect(studio.params.referenceImage).toBe('blob:mock-ref-1')
    expect(studio.params.referenceImages).toEqual(['blob:mock-ref-1'])

    studio.clearReferenceImage()
    expect(revokeSpy).toHaveBeenCalledWith('blob:mock-ref-1')
    expect(studio.params.referenceImage).toBeNull()
    expect(studio.params.referenceImages).toEqual([])

    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('多图参考与遮罩:referenceImages 同步第一张 referenceImage,generate 透传 referenceBlobs 与 maskBlob', async () => {
    const createSpy = vi
      .spyOn(URL, 'createObjectURL')
      .mockReturnValueOnce('blob:ref-1')
      .mockReturnValueOnce('blob:ref-2')
      .mockReturnValueOnce('blob:mask-1')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    let captured: PlaygroundImageRequest | null = null
    const sender: PlaygroundImageSender = vi.fn(async (req) => {
      captured = req
      return [{ id: 'img-1', url: 'https://example.com/multi.png' }]
    })
    const studio = useImagePlayground({ sender })
    studio.params.model = 'qwen-image-edit'
    studio.prompt.value = '多图融合编辑'

    expect(studio.addReferenceFile(new File(['a'], 'a.png', { type: 'image/png' }))).toBe(true)
    expect(studio.addReferenceFile(new File(['b'], 'b.png', { type: 'image/png' }))).toBe(true)
    expect(studio.params.subMode).toBe('i2i')
    expect(studio.params.referenceImages).toEqual(['blob:ref-1', 'blob:ref-2'])
    expect(studio.params.referenceImage).toBe('blob:ref-1')

    expect(studio.setMaskFile(new File(['m'], 'mask.png', { type: 'image/png' }))).toBe(true)
    expect(studio.params.maskImage).toBe('blob:mask-1')

    await studio.generate()
    expect(captured).not.toBeNull()
    const req = captured as unknown as PlaygroundImageRequest
    expect(req.referenceBlobs).toHaveLength(2)
    expect(req.maskBlob).toBeInstanceOf(Blob)
    expect(req.params.maskImage).toBe('blob:mask-1')
    expect(req.params.referenceImages).toEqual(['blob:ref-1', 'blob:ref-2'])

    studio.removeReferenceImage(0)
    expect(revokeSpy).toHaveBeenCalledWith('blob:ref-1')
    // 移除主参考图(第 1 张)时自动清空绑定在其上的旧遮罩并释放其 objectURL
    expect(revokeSpy).toHaveBeenCalledWith('blob:mask-1')
    expect(studio.params.maskImage).toBeNull()
    expect(studio.params.referenceImages).toEqual(['blob:ref-2'])
    expect(studio.params.referenceImage).toBe('blob:ref-2')

    studio.clearReferenceImages()
    expect(revokeSpy).toHaveBeenCalledWith('blob:ref-2')
    expect(studio.params.referenceImages).toEqual([])

    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('画板遮罩 setMaskBlob: 保存叠加预览与操作栈,删除次参考图保留遮罩,替换/清空主参考图自动清除并释放', () => {
    const createSpy = vi
      .spyOn(URL, 'createObjectURL')
      .mockReturnValueOnce('blob:primary-1')
      .mockReturnValueOnce('blob:secondary-2')
      .mockReturnValueOnce('blob:drawn-mask')
      .mockReturnValueOnce('blob:drawn-overlay')
      .mockReturnValueOnce('blob:primary-new')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})

    const studio = useImagePlayground()
    expect(studio.addReferenceFile(new File(['1'], 'a.png', { type: 'image/png' }))).toBe(true)
    expect(studio.addReferenceFile(new File(['2'], 'b.png', { type: 'image/png' }))).toBe(true)

    const maskBlob = new Blob(['mask-png'], { type: 'image/png' })
    const overlayBlob = new Blob(['overlay-png'], { type: 'image/png' })
    expect(
      studio.setMaskBlob(maskBlob, {
        overlayBlob,
        operations: [{ kind: 'rect', mode: 'add', rect: { x: 10, y: 20, width: 80, height: 60 } }],
      }),
    ).toBe(true)
    expect(studio.params.maskImage).toBe('blob:drawn-mask')
    expect(studio.maskOverlayUrl.value).toBe('blob:drawn-overlay')
    expect(studio.maskOperations.value).toHaveLength(1)

    // 移除第 2 张辅助参考图,不影响主参考图的遮罩
    studio.removeReferenceImage(1)
    expect(revokeSpy).toHaveBeenCalledWith('blob:secondary-2')
    expect(studio.params.maskImage).toBe('blob:drawn-mask')
    expect(studio.maskOverlayUrl.value).toBe('blob:drawn-overlay')
    expect(studio.maskOperations.value).toHaveLength(1)

    // 替换主参考图时自动清空旧遮罩与叠加预览并释放 objectURL
    expect(studio.setReferenceFile(new File(['3'], 'c.png', { type: 'image/png' }))).toBe(true)
    expect(revokeSpy).toHaveBeenCalledWith('blob:primary-1')
    expect(revokeSpy).toHaveBeenCalledWith('blob:drawn-mask')
    expect(revokeSpy).toHaveBeenCalledWith('blob:drawn-overlay')
    expect(studio.params.maskImage).toBeNull()
    expect(studio.maskOverlayUrl.value).toBeNull()
    expect(studio.maskOperations.value).toEqual([])

    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('多图混合 Blob 与远程 URL:生成时全部解析为 Blob 上传,不丢弃任何参考图', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mixed-local')
    const fetchSpy = vi.fn(
      async () => new Response(new Blob(['remote-png'], { type: 'image/png' }), { status: 200 }),
    )
    vi.stubGlobal('fetch', fetchSpy)
    let captured: PlaygroundImageRequest | null = null
    const sender: PlaygroundImageSender = vi.fn(async (req) => {
      captured = req
      return [{ id: 'img-mixed', url: 'https://example.com/mixed-out.png' }]
    })
    const studio = useImagePlayground({ sender })
    studio.params.model = 'qwen-image-edit'
    studio.prompt.value = '混合参考图编辑'

    studio.setReferenceFromUrl('https://cdn.example.com/remote-ref.png')
    expect(
      studio.addReferenceFile(new File(['local-png'], 'local.png', { type: 'image/png' })),
    ).toBe(true)
    expect(studio.params.referenceImages).toEqual([
      'https://cdn.example.com/remote-ref.png',
      'blob:mixed-local',
    ])

    await studio.generate()
    expect(fetchSpy).toHaveBeenCalledWith('https://cdn.example.com/remote-ref.png')
    const req = captured as unknown as PlaygroundImageRequest
    expect(req.referenceBlob).toBeNull()
    expect(req.referenceBlobs).toHaveLength(2)
    expect(req.referenceBlobs?.[0]).toBeInstanceOf(Blob)
    expect(req.referenceBlobs?.[1]).toBeInstanceOf(File)

    vi.unstubAllGlobals()
    createSpy.mockRestore()
  })

  it('设为参考图 / 复用参数 / 删除单图自动移除空批次 / 作用域卸载中断请求', async () => {
    let aborted = false
    const sender: PlaygroundImageSender = vi.fn(
      ({ signal }) =>
        new Promise((resolve) => {
          signal.addEventListener('abort', () => {
            aborted = true
            resolve([])
          })
        }),
    )

    const scope = effectScope()
    let studio!: ReturnType<typeof useImagePlayground>
    scope.run(() => {
      studio = useImagePlayground({ sender })
    })

    studio.params.model = 'flux-pro'
    studio.prompt.value = '测试'
    const pending = studio.generate()
    expect(studio.activeCount.value).toBe(1)

    studio.setReferenceFromUrl('https://example.com/gen.png')
    expect(studio.params.subMode).toBe('i2i')
    expect(studio.params.referenceImage).toBe('https://example.com/gen.png')
    expect(studio.params.referenceImages).toEqual(['https://example.com/gen.png'])

    scope.stop()
    await pending
    expect(aborted).toBe(true)
    expect(studio.batches.value).toHaveLength(0)
  })

  it('Seed 锁定、工程遥测元数据(onMeta)与复用参数重跑(rerunBatch)', async () => {
    const sender: PlaygroundImageSender = vi.fn(async ({ onMeta }) => {
      onMeta?.({
        requestId: 'req-img-001',
        seed: '998877',
        rawResponse: { request_id: 'req-img-001', seed: 998877, data: [{ url: 'https://a/1.png' }] },
      })
      return [{ id: 'img-1', url: 'https://a/1.png' }]
    })

    const studio = useImagePlayground({ sender })
    studio.params.model = 'flux-pro'
    studio.toggleSeedLock()
    expect(studio.seedLocked.value).toBe(true)
    expect(studio.params.seed).toMatch(/^\d+$/)

    studio.prompt.value = '产品白底图'
    await studio.generate()

    const first = studio.batches.value[0]
    expect(first.requestId).toBe('req-img-001')
    expect(first.actualSeed).toBe('998877')
    expect(first.rawResponse).toMatchObject({ request_id: 'req-img-001', seed: 998877 })

    await studio.rerunBatch(first)
    expect(sender).toHaveBeenCalledTimes(2)
    expect(studio.params.seed).toBe('998877')
    expect(studio.batches.value).toHaveLength(2)
  })

  it('流式预览: onPartialImages 实时更新批次 images,终图到达后替换', async () => {
    const seenDuringStream: number[] = []
    let studio!: ReturnType<typeof useImagePlayground>
    const sender: PlaygroundImageSender = vi.fn(async ({ onPartialImages }) => {
      onPartialImages?.([
        { id: 'partial-0', url: 'data:image/png;base64,UFJJTUFM', isPartial: true, size: '1024x1024' },
      ])
      seenDuringStream.push(studio.batches.value[0].images.length)
      onPartialImages?.([
        { id: 'partial-0', url: 'data:image/png;base64,UFJJTUFM2', isPartial: true },
        { id: 'partial-1', url: 'data:image/png;base64,U0VDT05E', isPartial: true },
      ])
      seenDuringStream.push(studio.batches.value[0].images.length)
      return [
        {
          id: 'img-final',
          url: 'https://cdn.example.com/final.png',
          size: '1024x1024',
          isPartial: false,
        },
      ]
    })
    studio = useImagePlayground({ sender })
    studio.params.model = 'flux-pro'
    studio.params.stream = true
    studio.params.partialImages = 2
    studio.prompt.value = '流式生图'
    await studio.generate()

    expect(seenDuringStream).toEqual([1, 2])
    expect(studio.batches.value[0].images).toHaveLength(1)
    expect(studio.batches.value[0].images).toHaveLength(1)
    expect(studio.batches.value[0].images[0]).toMatchObject({
      id: 'img-final',
      url: 'https://cdn.example.com/final.png',
      size: '1024x1024',
    })
    expect(studio.batches.value[0].status).toBe('done')
  })

  it('托管 objectURL 释放: 删除单图 / 取消批次 / 清空记录均调用 revokeObjectURL', async () => {
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    let counter = 0
    const sender: PlaygroundImageSender = vi.fn(async () => {
      counter += 1
      return [
        {
          id: `img-${counter}`,
          url: `blob:managed-${counter}`,
          isManagedBlobUrl: true,
        },
      ]
    })
    const studio = useImagePlayground({ sender })
    studio.params.model = 'flux-pro'
    studio.prompt.value = '释放测试'

    await studio.generate()
    await studio.generate()
    await studio.generate()
    expect(studio.batches.value).toHaveLength(3)

    // 删除单图 -> 批次空自动移除,释放对应 objectURL
    const newest = studio.batches.value[0]
    studio.removeImage(newest.id, newest.images[0].id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:managed-3')

    // 取消进行中批次也释放已收集的托管图
    const remaining = studio.batches.value[0]
    studio.cancelBatch(remaining.id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:managed-2')

    studio.clear()
    expect(revokeSpy).toHaveBeenCalledWith('blob:managed-1')
    revokeSpy.mockRestore()
  })

  it('retryBatch 原地重试失败批次:移除旧失败项并用新时间戳替换,不残留报错记录', async () => {
    let calls = 0
    const sender: PlaygroundImageSender = vi.fn(async () => {
      calls += 1
      if (calls === 1) throw new Error('上游推理服务超时')
      return [{ id: 'img-retried', url: 'https://example.com/retried.png' }]
    })
    const studio = useImagePlayground({ sender })
    studio.params.model = 'flux-pro'
    studio.prompt.value = '失败后重试验证'

    await studio.generate()
    expect(studio.batches.value).toHaveLength(1)
    const failed = studio.batches.value[0]
    expect(failed.status).toBe('error')
    expect(typeof failed.createdAt).toBe('number')

    await studio.retryBatch(failed)
    expect(sender).toHaveBeenCalledTimes(2)
    expect(studio.batches.value).toHaveLength(1)
    expect(studio.batches.value[0].id).not.toBe(failed.id)
    expect(studio.batches.value[0].status).toBe('done')
    expect(studio.batches.value[0].images[0].url).toBe('https://example.com/retried.png')
    expect(typeof studio.batches.value[0].createdAt).toBe('number')
  })
})
