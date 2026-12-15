import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  PLAYGROUND_DEFAULT_IMAGE_PARAMS,
  PLAYGROUND_DEFAULT_VIDEO_PARAMS,
  createImageSender,
  createVideoSender,
} from '../../src'
import type { PlaygroundImageParams, PlaygroundVideoParams } from '../../src'

function jsonResponse(payload: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { 'content-type': 'application/json', ...headers },
  })
}

function sseResponse(frames: string[], headers: Record<string, string> = {}): Response {
  const body = frames.length > 0 ? `${frames.join('\n\n')}\n\n` : ''
  return new Response(body, {
    status: 200,
    headers: { 'content-type': 'text/event-stream; charset=utf-8', ...headers },
  })
}

function dataFrame(payload: unknown): string {
  return `data: ${typeof payload === 'string' ? payload : JSON.stringify(payload)}`
}

function imageParams(overrides: Partial<PlaygroundImageParams> = {}): PlaygroundImageParams {
  return {
    model: 'flux-pro',
    ...PLAYGROUND_DEFAULT_IMAGE_PARAMS,
    referenceImage: null,
    referenceImages: [],
    maskImage: null,
    ...overrides,
  }
}

function videoParams(overrides: Partial<PlaygroundVideoParams> = {}): PlaygroundVideoParams {
  return {
    model: 'wan2.2-pro',
    ...PLAYGROUND_DEFAULT_VIDEO_PARAMS,
    firstFrame: null,
    lastFrame: null,
    ...overrides,
  }
}

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('createImageSender', () => {
  it('文生图调用 POST /images/generations 并兼容 url 与 b64_json 响应(保留 size 字段)', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          data: [
            { url: 'https://cdn.example.com/a.png', revised_prompt: 'refined', size: '1024x1024' },
            { b64_json: 'iVBORw0KGgo=' },
          ],
        },
        { 'x-request-id': 'req-img-1' },
      ),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })

    const onMeta = vi.fn()
    const result = await sender({
      params: imageParams({ count: 2, seed: '42', negativePrompt: 'blurry' }),
      prompt: '建筑光影',
      signal: new AbortController().signal,
      onMeta,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://gw:3000/v1/images/generations')
    expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer sk-img')
    const body = JSON.parse(String(init?.body))
    expect(body).toMatchObject({
      model: 'flux-pro',
      prompt: '建筑光影',
      n: 2,
      size: '1536x1024',
      seed: 42,
      negative_prompt: 'blurry',
    })
    expect(body).not.toHaveProperty('stream')
    expect(body).not.toHaveProperty('partial_images')
    expect(result).toHaveLength(2)
    expect(result[0]).toMatchObject({
      url: 'https://cdn.example.com/a.png',
      revisedPrompt: 'refined',
      size: '1024x1024',
    })
    expect(result[1].url).toBe('data:image/png;base64,iVBORw0KGgo=')
    expect(onMeta).toHaveBeenCalledTimes(1)
    expect(onMeta.mock.calls[0][0].requestId).toBe('req-img-1')
    expect(onMeta.mock.calls[0][0].rawResponse).toBeDefined()
  })

  it('流式文生图: size=auto 透传,stream=true 时传 stream 与 partial_images', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ data: [{ b64_json: 'AAAA', size: 'auto' }] }),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    await sender({
      params: imageParams({
        aspectRatio: 'auto',
        size: 'auto',
        stream: true,
        partialImages: 3,
      }),
      prompt: '自动尺寸',
      signal: new AbortController().signal,
    })
    const body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body))
    expect(body).toMatchObject({ size: 'auto', stream: true, partial_images: 3 })
  })

  it('图生图携带 referenceBlob 时走 POST /images/edits FormData 并透传管理员 token 头', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ data: [{ url: 'https://cdn.example.com/edited.png' }] }),
    )
    const sender = createImageSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-tok',
    })

    const blob = new Blob(['fake-png'], { type: 'image/png' })
    const result = await sender({
      params: imageParams({ subMode: 'i2i', strength: 0.7 }),
      prompt: '改成夜景',
      referenceBlob: blob,
      signal: new AbortController().signal,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/v1/admin/inference/images/edits')
    expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer admin-tok')
    expect(init?.body).toBeInstanceOf(FormData)
    const form = init?.body as FormData
    expect(form.get('model')).toBe('flux-pro')
    expect(form.get('prompt')).toBe('改成夜景')
    expect(form.get('strength')).toBe('0.7')
    expect(form.get('image')).toBeInstanceOf(Blob)
    expect(form.get('image[]')).toBeNull()
    expect(form.get('mask')).toBeNull()
    expect(result[0].url).toBe('https://cdn.example.com/edited.png')
  })

  it('多图编辑: 多张参考图重复使用 image[] 字段,附带 mask 与 size=auto/stream/partial_images', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ data: [{ url: 'https://cdn.example.com/multi-edit.png' }] }),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const refA = new Blob(['a'], { type: 'image/png' })
    const refB = new Blob(['b'], { type: 'image/jpeg' })
    const mask = new Blob(['mask'], { type: 'image/png' })

    await sender({
      params: imageParams({
        subMode: 'i2i',
        aspectRatio: 'auto',
        size: 'auto',
        stream: true,
        partialImages: 2,
        referenceImages: ['blob:ref-a', 'blob:ref-b'],
        referenceImage: 'blob:ref-a',
        maskImage: 'blob:mask',
      }),
      prompt: '合成两张参考图并重绘遮罩区域',
      referenceBlobs: [refA, refB],
      maskBlob: mask,
      signal: new AbortController().signal,
    })

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://gw:3000/v1/images/edits')
    const form = init?.body as FormData
    expect(form.get('model')).toBe('flux-pro')
    expect(form.get('size')).toBe('auto')
    expect(form.get('image')).toBeNull()
    expect(form.getAll('image[]')).toHaveLength(2)
    expect(form.get('mask')).toBeInstanceOf(Blob)
    expect(form.get('stream')).toBe('true')
    expect(form.get('partial_images')).toBe('2')
  })

  it('SSE 流式响应: 解析 partial_image 实时回调预览,收集 completed 终图并上报 meta', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse(
        [
          dataFrame({
            type: 'image_generation.partial_image',
            b64_json: 'UFJJTUFM',
            size: '1024x1024',
            partial_image_index: 0,
          }),
          dataFrame({
            type: 'image_generation.completed',
            b64_json: 'RklOQUw=',
            size: '1024x1024',
          }),
          dataFrame('[DONE]'),
        ],
        { 'x-request-id': 'req-img-sse' },
      ),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const partialEvents: unknown[] = []
    const onMeta = vi.fn()

    const result = await sender({
      params: imageParams({ stream: true, partialImages: 1 }),
      prompt: '流式生成',
      signal: new AbortController().signal,
      onMeta,
      onPartialImages: (images) => partialEvents.push(images),
    })

    expect(partialEvents.length).toBeGreaterThanOrEqual(1)
    const firstPartials = partialEvents[0] as Array<Record<string, unknown>>
    expect(firstPartials).toHaveLength(1)
    expect(firstPartials[0]).toMatchObject({
      url: 'data:image/png;base64,UFJJTUFM',
      size: '1024x1024',
      isPartial: true,
    })
    expect(result).toHaveLength(1)
    expect(result[0]).toMatchObject({
      url: 'data:image/png;base64,RklOQUw=',
      size: '1024x1024',
    })
    expect(result[0].isPartial).toBeUndefined()
    expect(onMeta).toHaveBeenCalledWith(
      expect.objectContaining({
        requestId: 'req-img-sse',
        rawResponse: expect.objectContaining({ stream: true }),
      }),
    )
  })

  it('SSE 流式响应: 兼容 object=image.edit.chunk & type=image 终图与 data[] 数组', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        dataFrame({
          object: 'image.edit.chunk',
          type: 'image',
          data: [{ url: 'https://cdn.example.com/chunk-final.png', size: '512x512' }],
        }),
        dataFrame('[DONE]'),
      ]),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const result = await sender({
      params: imageParams({ subMode: 'i2i', stream: true }),
      prompt: '编辑',
      referenceBlob: new Blob(['ref'], { type: 'image/png' }),
      signal: new AbortController().signal,
    })
    expect(result).toHaveLength(1)
    expect(result[0]).toMatchObject({
      url: 'https://cdn.example.com/chunk-final.png',
      size: '512x512',
    })
  })

  it('SSE completed 事件 data[] 单条缺少 size 时继承顶层 payload.size', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        dataFrame({
          type: 'image_generation.completed',
          size: '1024x1024',
          data: [{ b64_json: 'QUFB' }, { url: 'https://cdn.example.com/b.png' }],
        }),
        dataFrame('[DONE]'),
      ]),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const result = await sender({
      params: imageParams({ stream: true }),
      prompt: '继承顶层尺寸',
      signal: new AbortController().signal,
    })
    expect(result).toHaveLength(2)
    expect(result[0]).toMatchObject({
      url: 'data:image/png;base64,QUFB',
      size: '1024x1024',
    })
    expect(result[1]).toMatchObject({
      url: 'https://cdn.example.com/b.png',
      size: '1024x1024',
    })
  })

  it('SSE 严格校验: 仅 [DONE] 未交付终图报「模型未返回有效图像数据」;error 事件抛错', async () => {
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const req = {
      params: imageParams({ stream: true }),
      prompt: '空终图',
      signal: new AbortController().signal,
    }

    fetchMock.mockResolvedValueOnce(sseResponse([dataFrame('[DONE]')]))
    await expect(sender(req)).rejects.toThrow('模型未返回有效图像数据')

    fetchMock.mockResolvedValueOnce(
      sseResponse([dataFrame({ error: { message: 'sse image failed', code: 'server_error' } })]),
    )
    await expect(sender(req)).rejects.toThrow('sse image failed')

    fetchMock.mockResolvedValueOnce(
      sseResponse(['event: error\ndata: {"error":{"message":"stream event error"}}']),
    )
    await expect(sender(req)).rejects.toThrow('stream event error')
  })

  it('二进制图片响应: 解析 Content-Disposition 文件名并转为托管 blob URL', async () => {
    const createObjUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:bin-img-1')
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob(['png-bytes'], { type: 'image/png' }), {
        status: 200,
        headers: {
          'content-type': 'image/png',
          'content-disposition': 'attachment; filename="result.png"',
          'x-request-id': 'req-bin-img',
        },
      }),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const onMeta = vi.fn()
    const result = await sender({
      params: imageParams(),
      prompt: '二进制图片',
      signal: new AbortController().signal,
      onMeta,
    })

    expect(result).toHaveLength(1)
    expect(result[0]).toMatchObject({
      url: 'blob:bin-img-1',
      isManagedBlobUrl: true,
    })
    expect(result[0].isArchive).toBeUndefined()
    expect(onMeta.mock.calls[0][0]).toMatchObject({
      requestId: 'req-bin-img',
      rawResponse: expect.objectContaining({ format: 'binary', file_name: 'result.png' }),
    })
    createObjUrl.mockRestore()
  })

  it('ZIP 归档响应: 解析 filename*=UTF-8 文件名,标记 isArchive 并转托管 blob URL', async () => {
    const createObjUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:zip-archive-1')
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob(['zip-bytes'], { type: 'application/zip' }), {
        status: 200,
        headers: {
          'content-type': 'application/zip',
          'content-disposition': "attachment; filename*=UTF-8''%E5%9B%BE%E7%89%87.zip",
        },
      }),
    )
    const sender = createImageSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-img' })
    const onMeta = vi.fn()
    const result = await sender({
      params: imageParams(),
      prompt: '打包下载',
      signal: new AbortController().signal,
      onMeta,
    })

    expect(result).toHaveLength(1)
    expect(result[0]).toMatchObject({
      url: 'blob:zip-archive-1',
      fileName: '图片.zip',
      isArchive: true,
      isManagedBlobUrl: true,
    })
    expect(onMeta.mock.calls[0][0].rawResponse).toMatchObject({
      format: 'zip',
      file_name: '图片.zip',
    })
    createObjUrl.mockRestore()
  })
})

describe('createVideoSender', () => {
  it('创建任务并轮询 GET /videos/{id} 直到 completed,直出 video_url 时直接返回', async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ id: 'job-1', status: 'queued', progress: 0 }))
      .mockResolvedValueOnce(jsonResponse({ id: 'job-1', status: 'in_progress', progress: 55 }))
      .mockResolvedValueOnce(
        jsonResponse({
          id: 'job-1',
          status: 'completed',
          progress: 100,
          video_url: 'https://cdn.example.com/out.mp4',
        }),
      )

    const sender = createVideoSender({
      baseURL: 'http://gw:3000/v1',
      apiKey: 'sk-vid',
      pollIntervalMs: 1,
    })
    const progressEvents: number[] = []
    const result = await sender(
      { params: videoParams({ duration: 8 }), prompt: '航拍云海' },
      {
        signal: new AbortController().signal,
        onProgress: (u) => progressEvents.push(u.progress),
      },
    )

    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(fetchMock.mock.calls[0][0]).toBe('http://gw:3000/v1/videos')
    expect(fetchMock.mock.calls[1][0]).toBe('http://gw:3000/v1/videos/job-1')
    expect(fetchMock.mock.calls[2][0]).toBe('http://gw:3000/v1/videos/job-1')
    expect(progressEvents).toEqual([0, 55])
    expect(result).toMatchObject({
      remoteId: 'job-1',
      videoUrl: 'https://cdn.example.com/out.mp4',
      isManagedBlobUrl: false,
      rawResponse: {
        id: 'job-1',
        status: 'completed',
        progress: 100,
        video_url: 'https://cdn.example.com/out.mp4',
      },
    })
  })

  it('无直出 URL 时走 GET /videos/{id}/content 生成托管 blob URL;任务 failed 时抛错', async () => {
    const createObjUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:vid-123')
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ id: 'job-2', status: 'completed', progress: 100 }))
      .mockResolvedValueOnce(
        new Response(new Blob(['mp4'], { type: 'video/mp4' }), {
          status: 200,
          headers: { 'content-type': 'video/mp4' },
        }),
      )

    const sender = createVideoSender({
      baseURL: 'http://gw:3000/v1',
      apiKey: 'sk-vid',
      pollIntervalMs: 1,
    })
    const res = await sender(
      { params: videoParams(), prompt: '海浪' },
      { signal: new AbortController().signal },
    )
    expect(fetchMock.mock.calls[1][0]).toBe('http://gw:3000/v1/videos/job-2/content?variant=video')
    expect(res).toMatchObject({
      remoteId: 'job-2',
      videoUrl: 'blob:vid-123',
      isManagedBlobUrl: true,
      rawResponse: { id: 'job-2', status: 'completed', progress: 100 },
    })
    createObjUrl.mockRestore()

    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        id: 'job-3',
        status: 'failed',
        progress: 10,
        error: { code: 'content_policy', message: '触发安全拦截' },
      }),
    )
    await expect(
      sender({ params: videoParams(), prompt: 'bad' }, { signal: new AbortController().signal }),
    ).rejects.toThrow('触发安全拦截')
  })
})
