import {
  buildOpenAIHttpError,
  createPlaygroundEndpointResolver,
  fetchOpenAIJson,
  toMultipartFormData,
  type PlaygroundClientOptions,
} from '../shared/media-utils'
import type { PlaygroundVideoSender } from '../types'

export interface CreateVideoSenderOptions extends PlaygroundClientOptions {
  /** 轮询任务状态的间隔毫秒数,默认 2500ms。 */
  pollIntervalMs?: number
  /** 最长轮询超时毫秒数,默认 10 分钟。 */
  timeoutMs?: number
}

type VideoApiStatus = 'queued' | 'in_progress' | 'completed' | 'failed'

/** OpenAI 兼容视频任务响应结构(兼容网关扩展直出 URL 与 request_id)。 */
interface VideoApiResponse {
  id: string
  status: VideoApiStatus
  progress?: number | null
  url?: string
  video_url?: string
  request_id?: string
  error?: { message?: string; code?: string } | null
  [key: string]: unknown
}

function toRawSnapshot(
  video: VideoApiResponse,
  requestId?: string,
): Record<string, unknown> {
  return {
    ...(requestId && !video.request_id ? { request_id: requestId } : {}),
    ...video,
  }
}

/** 可中断延时:signal abort 时立即 reject,不悬挂定时器。 */
function sleepWithSignal(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('已取消', 'AbortError'))
      return
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException('已取消', 'AbortError'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function stageTextFor(status: VideoApiStatus, progress: number): string {
  if (status === 'queued') return '排队中，等待推理实例调度…'
  if (progress < 30) return '推理中 · 关键帧潜空间初始化'
  if (progress < 80) return '推理中 · 帧间扩散计算'
  return '推理中 · 封装导出 MP4'
}

/**
 * 创建异步视频生成发送器(原生 fetch,零 openai SDK 依赖):
 * 1) POST `/v1/videos` 创建任务;
 * 2) 轮询 GET `/v1/videos/{id}` 推送进度;
 * 3) 完成后读取直出 URL 或通过 `GET /v1/videos/{id}/content?variant=video` 拉取二进制并转为 objectURL。
 */
export function createVideoSender(options: CreateVideoSenderOptions): PlaygroundVideoSender {
  const resolveEndpoint = createPlaygroundEndpointResolver(options)
  const pollIntervalMs = options.pollIntervalMs ?? 2500
  const timeoutMs = options.timeoutMs ?? 10 * 60 * 1000

  return async ({ params, prompt, firstFrameBlob, lastFrameBlob }, { signal, onProgress }) => {
    const { baseURL, authorization } = resolveEndpoint()

    const parsedSeed = params.seed.trim() ? Number(params.seed.trim()) : undefined
    const validSeed = parsedSeed !== undefined && Number.isFinite(parsedSeed) ? parsedSeed : undefined

    const createFields: Record<string, unknown> = {
      model: params.model,
      prompt,
      seconds: String(params.duration),
      size: params.size,
      resolution: params.resolution,
      aspect_ratio: params.aspectRatio,
      generate_audio: params.generateAudio,
      motion_level: params.motionLevel,
      ...(params.cameraMotion !== 'auto' ? { camera_motion: params.cameraMotion } : {}),
      ...(validSeed !== undefined ? { seed: validSeed } : {}),
      ...(params.negativePrompt.trim() ? { negative_prompt: params.negativePrompt.trim() } : {}),
    }

    let hasFilePayload = false
    if (params.subMode === 'i2v') {
      if (firstFrameBlob) {
        const mime = firstFrameBlob.type || 'image/png'
        createFields.input_reference = new File([firstFrameBlob], 'first-frame.png', { type: mime })
        hasFilePayload = true
      } else if (params.firstFrame) {
        createFields.input_reference = { image_url: params.firstFrame }
      }
      if (lastFrameBlob) {
        const mime = lastFrameBlob.type || 'image/png'
        createFields.last_frame = new File([lastFrameBlob], 'last-frame.png', { type: mime })
        hasFilePayload = true
      } else if (params.lastFrame) {
        createFields.last_frame = { image_url: params.lastFrame }
      }
    }

    const created = await fetchOpenAIJson<VideoApiResponse>(`${baseURL}/videos`, {
      method: 'POST',
      authorization,
      body: hasFilePayload ? toMultipartFormData(createFields) : createFields,
      signal,
    })
    let current = created.data
    let latestRequestId = created.requestId ?? current.request_id

    const deadline = Date.now() + timeoutMs

    while (current.status === 'queued' || current.status === 'in_progress') {
      const progress = Math.max(0, Math.min(99, Math.round(current.progress ?? 0)))
      onProgress?.({
        remoteId: current.id,
        requestId: latestRequestId,
        status: current.status === 'queued' ? 'queued' : 'running',
        progress,
        stageText: stageTextFor(current.status, progress),
        rawResponse: toRawSnapshot(current, latestRequestId),
      })

      if (Date.now() > deadline) {
        throw new Error('视频生成轮询超时,请稍后在任务记录中查看')
      }

      await sleepWithSignal(pollIntervalMs, signal)
      const polled = await fetchOpenAIJson<VideoApiResponse>(
        `${baseURL}/videos/${encodeURIComponent(current.id)}`,
        { method: 'GET', authorization, signal },
      )
      current = polled.data
      if (polled.requestId ?? current.request_id) {
        latestRequestId = polled.requestId ?? current.request_id
      }
    }

    if (current.status === 'failed') {
      const errMessage = current.error?.message || '视频生成任务失败'
      const error = new Error(errMessage) as Error & {
        requestID?: string
        error?: { message: string; code?: string; job_id?: string; raw?: Record<string, unknown> }
      }
      error.requestID = latestRequestId
      error.error = {
        message: errMessage,
        code: current.error?.code,
        job_id: current.id,
        raw: toRawSnapshot(current, latestRequestId),
      }
      throw error
    }

    const directUrl = current.video_url || current.url
    const finalSnapshot = toRawSnapshot(current, latestRequestId)
    if (directUrl) {
      return {
        remoteId: current.id,
        ...(latestRequestId ? { requestId: latestRequestId } : {}),
        videoUrl: directUrl,
        isManagedBlobUrl: false,
        rawResponse: finalSnapshot,
      }
    }

    let contentResponse: Response
    try {
      contentResponse = await fetch(
        `${baseURL}/videos/${encodeURIComponent(current.id)}/content?variant=video`,
        {
          method: 'GET',
          headers: { Authorization: authorization },
          signal,
        },
      )
    } catch (error) {
      if (signal.aborted) throw error
      throw new Error('Connection error.', { cause: error })
    }
    if (!contentResponse.ok) {
      throw await buildOpenAIHttpError(contentResponse)
    }

    const videoBlob = await contentResponse.blob()
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
      throw new Error('当前环境不支持生成视频播放句柄')
    }
    return {
      remoteId: current.id,
      ...(latestRequestId ? { requestId: latestRequestId } : {}),
      videoUrl: URL.createObjectURL(videoBlob),
      isManagedBlobUrl: true,
      rawResponse: finalSnapshot,
    }
  }
}
