import {
  buildOpenAIHttpError,
  consumeSseResponse,
  createPlaygroundEndpointResolver,
  readResponseRequestId,
  urlToBlob,
  type OpenAIGatewayErrorBody,
  type PlaygroundClientOptions,
} from '../shared/media-utils'
import type { PlaygroundGeneratedImage, PlaygroundImageResponseMeta, PlaygroundImageSender } from '../types'

export type CreateImageSenderOptions = PlaygroundClientOptions

interface ImageItemPayload {
  url?: string
  b64_json?: string
  revised_prompt?: string
  size?: string
  seed?: string | number
  [key: string]: unknown
}

interface ImagesApiResponse {
  created?: number
  id?: string
  request_id?: string
  seed?: string | number
  data?: ImageItemPayload[]
  error?: OpenAIGatewayErrorBody
  [key: string]: unknown
}

class ImageGatewayError extends Error {
  readonly error: OpenAIGatewayErrorBody
  readonly requestID?: string

  constructor(body: OpenAIGatewayErrorBody, requestId?: string) {
    super(typeof body.message === 'string' && body.message !== '' ? body.message : '图像生成失败')
    this.error = body
    this.requestID = requestId
  }
}

/** 将任意错误载荷归一化为标准网关错误体。 */
function toGatewayErrorBody(raw: unknown, fallback: string): OpenAIGatewayErrorBody {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const record = raw as Record<string, unknown>
    return {
      ...record,
      message: typeof record.message === 'string' && record.message ? record.message : fallback,
    }
  }
  if (typeof raw === 'string' && raw.trim()) return { message: raw.trim() }
  return { message: fallback }
}

/** 生成适合 JSON 检视器展示的脱敏响应副本(超长 base64 摘要截断,避免卡顿)。 */
function sanitizeImageRawResponse(
  response: ImagesApiResponse,
  requestId?: string,
): Record<string, unknown> {
  const items = Array.isArray(response.data)
    ? response.data.map((item) => {
        const clone: Record<string, unknown> = { ...item }
        if (typeof clone.b64_json === 'string' && clone.b64_json.length > 120) {
          const kb = Math.max(1, Math.round((clone.b64_json.length * 3) / 4 / 1024))
          clone.b64_json = `<base64 omitted: ~${kb} KB>`
        }
        return clone
      })
    : response.data

  return {
    ...(requestId && !response.request_id ? { request_id: requestId } : {}),
    ...response,
    data: items,
  }
}

/** 脱敏单个 SSE 事件载荷(供 rawResponse 留档,避免超长 base64 撑爆检视器)。 */
function sanitizeSseEventPayload(payload: Record<string, unknown>): Record<string, unknown> {
  const sanitizeItem = (item: unknown): unknown => {
    if (!item || typeof item !== 'object') return item
    const clone: Record<string, unknown> = { ...(item as Record<string, unknown>) }
    if (typeof clone.b64_json === 'string' && clone.b64_json.length > 120) {
      const kb = Math.max(1, Math.round((clone.b64_json.length * 3) / 4 / 1024))
      clone.b64_json = `<base64 omitted: ~${kb} KB>`
    }
    return clone
  }
  const clone: Record<string, unknown> = { ...payload }
  if (Array.isArray(clone.data)) clone.data = clone.data.map(sanitizeItem)
  if (typeof clone.b64_json === 'string' && clone.b64_json.length > 120) {
    const kb = Math.max(1, Math.round((clone.b64_json.length * 3) / 4 / 1024))
    clone.b64_json = `<base64 omitted: ~${kb} KB>`
  }
  return clone
}

/** 提取服务端返回的 Request ID 与实际 Seed。 */
function extractImageMeta(
  response: ImagesApiResponse,
  headerRequestId?: string,
): PlaygroundImageResponseMeta {
  const firstItem = response.data?.[0] ?? null
  const bodyRequestId =
    typeof response.request_id === 'string' && response.request_id
      ? response.request_id
      : typeof response.id === 'string' && response.id
        ? response.id
        : undefined
  const requestId = headerRequestId || bodyRequestId

  const rawSeed = response.seed ?? firstItem?.seed
  const seed =
    typeof rawSeed === 'number' || (typeof rawSeed === 'string' && rawSeed.trim() !== '')
      ? String(rawSeed)
      : undefined

  return {
    requestId,
    seed,
    rawResponse: sanitizeImageRawResponse(response, requestId),
  }
}

/** 将单条图像载荷转为组件统一结果项。 */
function imageFromPayload(
  item: Record<string, unknown>,
  seq: number,
  options: { partial?: boolean; partialIndex?: number } = {},
): PlaygroundGeneratedImage | null {
  const rawUrl = typeof item.url === 'string' ? item.url.trim() : ''
  const b64 = typeof item.b64_json === 'string' ? item.b64_json.trim() : ''
  const url = rawUrl || (b64 ? (b64.startsWith('data:') ? b64 : `data:image/png;base64,${b64}`) : '')
  if (!url) return null
  const image: PlaygroundGeneratedImage = {
    id: options.partial
      ? `partial-${options.partialIndex ?? seq}`
      : `img-${Date.now()}-${seq}`,
    url,
    ...(typeof item.revised_prompt === 'string' && item.revised_prompt
      ? { revisedPrompt: item.revised_prompt }
      : {}),
    ...(typeof item.seed === 'string' || typeof item.seed === 'number'
      ? { seed: item.seed }
      : {}),
    ...(typeof item.size === 'string' && item.size ? { size: item.size } : {}),
    ...(options.partial ? { isPartial: true } : {}),
  }
  return image
}

/** 将 OpenAI images 响应转为组件统一的展示列表(兼容 url 与 b64_json)。 */
function normalizeImageResponse(
  response: ImagesApiResponse,
  headerRequestId?: string,
): PlaygroundGeneratedImage[] {
  if (response.error) throw new ImageGatewayError(response.error, headerRequestId)

  const items = response.data ?? []
  const result: PlaygroundGeneratedImage[] = []
  items.forEach((item, index) => {
    const image = imageFromPayload(item, index)
    if (image) result.push(image)
  })
  if (result.length === 0) {
    throw new Error('模型未返回有效图像数据')
  }
  return result
}

/** 解析 Content-Disposition 中的文件名(兼容 filename="..." 与 filename*=UTF-8''...)。 */
function parseContentDispositionFileName(header: string | null | undefined): string | undefined {
  if (!header) return undefined
  const starMatch = /filename\*\s*=\s*([^;]+)/i.exec(header)
  if (starMatch) {
    let value = starMatch[1].trim().replace(/^["']|["']$/g, '')
    const encodedMatch = /^[^']*''(.*)$/.exec(value)
    if (encodedMatch) value = encodedMatch[1]
    try {
      value = decodeURIComponent(value)
    } catch {
      // 非法编码保留原值
    }
    if (value) return value
  }
  const quoted = /filename\s*=\s*"([^"]+)"/i.exec(header)
  if (quoted && quoted[1]) return quoted[1]
  const plain = /filename\s*=\s*([^;]+)/i.exec(header)
  if (plain && plain[1].trim()) return plain[1].trim()
  return undefined
}

/** 创建托管 blob objectURL(当前环境不支持时抛出明确错误)。 */
function createManagedObjectUrl(blob: Blob): string {
  const url =
    typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'
      ? URL.createObjectURL(blob)
      : ''
  if (!url) throw new Error('当前环境不支持创建托管文件地址')
  return url
}

/** 解析 SSE 流式生图响应(预览事件 + 终图事件)。 */
async function parseImageSseResponse(
  response: Response,
  requestId: string | undefined,
  onPartialImages?: (images: PlaygroundGeneratedImage[]) => void,
): Promise<{ images: PlaygroundGeneratedImage[]; rawResponse: Record<string, unknown>; seed?: string }> {
  const partialMap = new Map<number, PlaygroundGeneratedImage>()
  const finals: PlaygroundGeneratedImage[] = []
  const rawEvents: Record<string, unknown>[] = []
  let seq = 0
  let seed: string | undefined

  const emitPartials = () => {
    const list = [...partialMap.entries()].sort((a, b) => a[0] - b[0]).map((entry) => entry[1])
    onPartialImages?.(list)
  }

  const appendFinal = (item: Record<string, unknown>, inheritedSize?: string) => {
    const normalized =
      !item.size && inheritedSize ? { ...item, size: inheritedSize } : item
    const image = imageFromPayload(normalized, seq)
    seq += 1
    if (!image) return
    if (finals.some((existing) => existing.url === image.url)) return
    finals.push(image)
  }

  await consumeSseResponse(response, (frame) => {
    const rawData = frame.data.trim()
    if (!rawData) return
    if (rawData === '[DONE]') return false

    let payload: Record<string, unknown>
    try {
      payload = JSON.parse(rawData) as Record<string, unknown>
    } catch {
      if (frame.event === 'error') {
        throw new ImageGatewayError(toGatewayErrorBody(rawData, '图像生成失败'), requestId)
      }
      return
    }

    if (frame.event === 'error') {
      throw new ImageGatewayError(
        toGatewayErrorBody(payload.error ?? payload, '图像生成失败'),
        requestId,
      )
    }
    if (payload.error) {
      throw new ImageGatewayError(toGatewayErrorBody(payload.error, '图像生成失败'), requestId)
    }

    const type = typeof payload.type === 'string' ? payload.type : ''
    if (type.endsWith('.failed')) {
      throw new ImageGatewayError(
        toGatewayErrorBody(payload.error ?? payload, '图像生成失败'),
        requestId,
      )
    }

    rawEvents.push(sanitizeSseEventPayload(payload))
    if (typeof payload.seed === 'string' || typeof payload.seed === 'number') {
      seed = String(payload.seed)
    }

    if (type === 'image_generation.partial_image' || type === 'image_edit.partial_image') {
      const partialIndex =
        typeof payload.partial_image_index === 'number' && Number.isFinite(payload.partial_image_index)
          ? Math.trunc(payload.partial_image_index)
          : partialMap.size
      const dataItem =
        !payload.url &&
        !payload.b64_json &&
        Array.isArray(payload.data) &&
        payload.data[0] &&
        typeof payload.data[0] === 'object'
          ? (payload.data[0] as Record<string, unknown>)
          : null
      const source = dataItem
        ? {
            ...dataItem,
            ...(typeof payload.size === 'string' && !dataItem.size ? { size: payload.size } : {}),
          }
        : payload
      const image = imageFromPayload(source, seq, { partial: true, partialIndex })
      seq += 1
      if (image) {
        partialMap.set(partialIndex, image)
        emitPartials()
      }
      return
    }

    const isCompleted =
      type === 'image_generation.completed' ||
      type === 'image_edit.completed' ||
      (payload.object === 'image.edit.chunk' && type === 'image')
    if (!isCompleted) return

    const rootHasImage = typeof payload.url === 'string' || typeof payload.b64_json === 'string'
    if (rootHasImage) appendFinal(payload)
    if (Array.isArray(payload.data)) {
      const topLevelSize = typeof payload.size === 'string' ? payload.size : undefined
      for (const entry of payload.data) {
        if (entry && typeof entry === 'object') {
          appendFinal(entry as Record<string, unknown>, topLevelSize)
        }
      }
    }
  })

  if (finals.length === 0) {
    throw new Error('模型未返回有效图像数据')
  }
  return {
    images: finals,
    rawResponse: {
      ...(requestId ? { request_id: requestId } : {}),
      stream: true,
      events: rawEvents,
    },
    ...(seed ? { seed } : {}),
  }
}

/**
 * 创建图像生成发送器(原生 fetch,零 openai SDK 依赖):
 * - 文生图/流式生成走 `POST /v1/images/generations`
 * - 图生图/多图编辑(含可选遮罩)走 `POST /v1/images/edits` (multipart/form-data)
 * - 响应按 Content-Type 支持 JSON / text/event-stream / 二进制图片或 ZIP
 */
export function createImageSender(options: CreateImageSenderOptions): PlaygroundImageSender {
  const resolveEndpoint = createPlaygroundEndpointResolver(options)

  return async ({
    params,
    prompt,
    referenceBlob,
    referenceBlobs,
    maskBlob,
    signal,
    onMeta,
    onPartialImages,
  }) => {
    const { baseURL, authorization } = resolveEndpoint()

    const parsedSeed = params.seed.trim() ? Number(params.seed.trim()) : undefined
    const validSeed = parsedSeed !== undefined && Number.isFinite(parsedSeed) ? parsedSeed : undefined
    const stream = params.stream === true
    const partialImages = Math.max(0, Math.min(3, Math.trunc(params.partialImages ?? 2)))

    const sourceBlobs: Blob[] =
      Array.isArray(referenceBlobs) && referenceBlobs.length > 0
        ? referenceBlobs
        : referenceBlob
          ? [referenceBlob]
          : []
    const fallbackRefUrls =
      Array.isArray(params.referenceImages) && params.referenceImages.length > 0
        ? params.referenceImages
        : params.referenceImage
          ? [params.referenceImage]
          : []
    const isEdit = params.subMode === 'i2i' && (sourceBlobs.length > 0 || fallbackRefUrls.length > 0)

    const sendRequest = async (
      url: string,
      body: Record<string, unknown> | FormData,
      init: { method: 'POST' },
    ): Promise<Response> => {
      const isFormData = typeof FormData !== 'undefined' && body instanceof FormData
      const headers: Record<string, string> = { Authorization: authorization }
      if (!isFormData) headers['Content-Type'] = 'application/json'
      let response: Response
      try {
        response = await fetch(url, {
          method: init.method,
          headers,
          body: isFormData ? body : JSON.stringify(body),
          signal,
        })
      } catch (error) {
        if (signal.aborted) throw error
        throw new Error('Connection error.', { cause: error })
      }
      if (!response.ok) {
        throw await buildOpenAIHttpError(response)
      }
      return response
    }

    const handleResponse = async (response: Response): Promise<PlaygroundGeneratedImage[]> => {
      const headerRequestId = readResponseRequestId(response)
      const contentType = (response.headers?.get('content-type') ?? '').toLowerCase()

      if (contentType.includes('text/event-stream')) {
        const result = await parseImageSseResponse(response, headerRequestId, onPartialImages)
        onMeta?.({
          requestId: headerRequestId,
          ...(result.seed ? { seed: result.seed } : {}),
          rawResponse: result.rawResponse,
        })
        return result.images
      }

      if (contentType.includes('application/json')) {
        const data = (await response.json()) as ImagesApiResponse
        const images = normalizeImageResponse(data, headerRequestId)
        onMeta?.(extractImageMeta(data, headerRequestId))
        return images
      }

      const disposition = response.headers?.get('content-disposition') ?? null
      const fileName = parseContentDispositionFileName(disposition)
      const blob = await response.blob()
      if (blob.size === 0) {
        throw new Error('模型未返回有效图像数据')
      }
      const blobType = (blob.type || contentType).toLowerCase()
      const isZip =
        contentType.includes('application/zip') ||
        blobType.includes('zip') ||
        Boolean(fileName && fileName.toLowerCase().endsWith('.zip'))
      if (isZip) {
        const archiveBlob = blob.type ? blob : new Blob([blob], { type: 'application/zip' })
        const url = createManagedObjectUrl(archiveBlob)
        const archiveName = fileName || 'images.zip'
        onMeta?.({
          requestId: headerRequestId,
          rawResponse: {
            ...(headerRequestId ? { request_id: headerRequestId } : {}),
            content_type: 'application/zip',
            format: 'zip',
            file_name: archiveName,
            size_bytes: blob.size,
          },
        })
        return [
          {
            id: `zip-${Date.now()}`,
            url,
            fileName: archiveName,
            isArchive: true,
            isManagedBlobUrl: true,
          },
        ]
      }

      const mime = blob.type && blob.type.toLowerCase().startsWith('image/')
        ? blob.type
        : blobType.startsWith('image/')
          ? blobType
          : 'image/png'
      const imageBlob = blob.type === mime ? blob : new Blob([blob], { type: mime })
      const url = createManagedObjectUrl(imageBlob)
      onMeta?.({
        requestId: headerRequestId,
        rawResponse: {
          ...(headerRequestId ? { request_id: headerRequestId } : {}),
          content_type: mime,
          format: 'binary',
          ...(fileName ? { file_name: fileName } : {}),
          size_bytes: imageBlob.size,
        },
      })
      return [
        {
          id: `file-${Date.now()}`,
          url,
          isManagedBlobUrl: true,
          ...(fileName ? { fileName } : {}),
        },
      ]
    }

    if (isEdit) {
      const resolvedRefs: Blob[] =
        sourceBlobs.length > 0
          ? sourceBlobs
          : await Promise.all(fallbackRefUrls.map((url) => urlToBlob(url)))
      let resolvedMask: Blob | null = maskBlob ?? null
      if (!resolvedMask && params.maskImage) {
        resolvedMask = await urlToBlob(params.maskImage)
      }

      const form = new FormData()
      form.append('model', params.model)
      form.append('prompt', prompt)
      form.append('n', String(params.count))
      if (params.size) form.append('size', params.size)
      resolvedRefs.forEach((blob, index) => {
        const mime = blob.type || 'image/png'
        const ext = mime.split('/')[1]?.replace(/[^a-z0-9]/gi, '') || 'png'
        const file = new File([blob], `reference-${index + 1}.${ext}`, { type: mime })
        form.append(resolvedRefs.length > 1 ? 'image[]' : 'image', file)
      })
      if (resolvedMask) {
        const mime = resolvedMask.type || 'image/png'
        const ext = mime.split('/')[1]?.replace(/[^a-z0-9]/gi, '') || 'png'
        form.append('mask', new File([resolvedMask], `mask.${ext}`, { type: mime }))
      }
      if (params.quality) form.append('quality', params.quality)
      if (params.negativePrompt.trim()) form.append('negative_prompt', params.negativePrompt.trim())
      if (validSeed !== undefined) form.append('seed', String(validSeed))
      if (params.strength !== undefined) form.append('strength', String(params.strength))
      if (stream) {
        form.append('stream', 'true')
        form.append('partial_images', String(partialImages))
      }

      const response = await sendRequest(`${baseURL}/images/edits`, form, { method: 'POST' })
      return await handleResponse(response)
    }

    const generateBody: Record<string, unknown> = {
      model: params.model,
      prompt,
      n: params.count,
      ...(params.size ? { size: params.size } : {}),
      ...(params.quality ? { quality: params.quality } : {}),
      ...(stream ? { stream: true, partial_images: partialImages } : {}),
      ...(params.negativePrompt.trim() ? { negative_prompt: params.negativePrompt.trim() } : {}),
      ...(validSeed !== undefined ? { seed: validSeed } : {}),
      ...(params.guidanceScale > 0 ? { guidance_scale: params.guidanceScale } : {}),
    }

    const response = await sendRequest(`${baseURL}/images/generations`, generateBody, {
      method: 'POST',
    })
    return await handleResponse(response)
  }
}
