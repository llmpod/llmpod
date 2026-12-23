import { computed, getCurrentScope, onScopeDispose, reactive, ref } from 'vue'
import { parsePlaygroundError } from '../shared/parse-error'
import { safeRevokeObjectUrl } from '../shared/media-utils'
import {
  PLAYGROUND_VIDEO_ASPECT_RATIOS,
  type AspectRatioOption,
  type PlaygroundVideoParams,
  type PlaygroundVideoResolution,
  type PlaygroundVideoSender,
  type PlaygroundVideoTask,
} from '../types'

export interface UseVideoPlaygroundOptions {
  sender?: PlaygroundVideoSender
  onError?: (message: string) => void
  onComplete?: (task: PlaygroundVideoTask) => void
  maxFrameMB?: number
}

/** 根据画幅比与分辨率档位解析输出尺寸(保证 1080p 与 720p 严格联动)。 */
export function resolveVideoSize(ratio: string, resolution: PlaygroundVideoResolution): string {
  if (resolution === '1080p') {
    if (ratio === '16:9') return '1920x1080'
    if (ratio === '9:16') return '1080x1920'
    return '1080x1080'
  }
  return (
    PLAYGROUND_VIDEO_ASPECT_RATIOS.find((item) => item.value === ratio)?.size ??
    PLAYGROUND_VIDEO_ASPECT_RATIOS[0].size
  )
}

/** 按当前分辨率档位动态生成视频画幅比例选项(回显像素与实际发包 size 严格一致)。 */
export function resolveVideoAspectRatioOptions(
  resolution: PlaygroundVideoResolution,
): AspectRatioOption[] {
  const orientationLabels: Record<string, string> = {
    '16:9': '横屏',
    '9:16': '竖屏',
    '1:1': '方形',
  }
  return PLAYGROUND_VIDEO_ASPECT_RATIOS.map((option) => {
    const size = resolveVideoSize(option.value, resolution)
    const [w, h] = size.split('x')
    const prefix = orientationLabels[option.value] ?? ''
    return {
      ...option,
      size,
      caption: prefix ? `${prefix} ${w}×${h}` : `${w}×${h}`,
    }
  })
}

/** 视频参数默认值(重置用,不含 model;size 与 resolution/aspectRatio 严格一致)。 */
export const PLAYGROUND_DEFAULT_VIDEO_PARAMS = {
  subMode: 't2v' as const,
  duration: 5,
  resolution: '1080p' as const,
  aspectRatio: '16:9',
  size: resolveVideoSize('16:9', '1080p'),
  generateAudio: true,
  motionLevel: 6,
  cameraMotion: 'auto' as const,
  seed: '',
  negativePrompt: '',
}

let taskSeq = 0

export function useVideoPlayground(options: UseVideoPlaygroundOptions = {}) {
  const maxFrameBytes = (options.maxFrameMB ?? 10) * 1024 * 1024

  const params = reactive<PlaygroundVideoParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_VIDEO_PARAMS,
    firstFrame: null,
    lastFrame: null,
  })

  const prompt = ref('')
  const seedLocked = ref(false)
  const tasks = ref<PlaygroundVideoTask[]>([])
  const selectedTaskId = ref<number | null>(null)

  const selectedTask = computed<PlaygroundVideoTask | null>(() => {
    if (tasks.value.length === 0) return null
    return tasks.value.find((task) => task.id === selectedTaskId.value) ?? tasks.value[0]
  })

  const activeCount = computed(
    () =>
      tasks.value.filter((task) => task.status === 'queued' || task.status === 'running').length,
  )

  let firstFrameBlob: Blob | null = null
  let lastFrameBlob: Blob | null = null
  let managedFirstUrl: string | null = null
  let managedLastUrl: string | null = null
  const managedVideoUrls = new Set<string>()
  const inflightControllers = new Map<number, AbortController>()
  const elapsedTimers = new Map<number, ReturnType<typeof setInterval>>()

  function stopTimer(taskId: number) {
    const timer = elapsedTimers.get(taskId)
    if (timer !== undefined) {
      clearInterval(timer)
      elapsedTimers.delete(taskId)
    }
  }

  function syncSize() {
    params.size = resolveVideoSize(params.aspectRatio, params.resolution)
  }

  function setAspectRatio(ratio: string) {
    params.aspectRatio = ratio
    syncSize()
  }

  function setResolution(resolution: '720p' | '1080p') {
    params.resolution = resolution
    syncSize()
  }

  function clearFirstFrame() {
    if (managedFirstUrl) {
      safeRevokeObjectUrl(managedFirstUrl)
      managedFirstUrl = null
    }
    firstFrameBlob = null
    params.firstFrame = null
  }

  function clearLastFrame() {
    if (managedLastUrl) {
      safeRevokeObjectUrl(managedLastUrl)
      managedLastUrl = null
    }
    lastFrameBlob = null
    params.lastFrame = null
  }

  function readFrameFile(file: File, target: 'first' | 'last'): boolean {
    if (!file.type.startsWith('image/')) {
      options.onError?.(`不支持的文件类型:${file.name}`)
      return false
    }
    if (file.size > maxFrameBytes) {
      options.onError?.(`关键帧图片超过 ${options.maxFrameMB ?? 10}MB 大小限制`)
      return false
    }

    const canObjectUrl =
      typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'
    const assign = (url: string, managed: boolean) => {
      if (target === 'first') {
        clearFirstFrame()
        firstFrameBlob = file
        managedFirstUrl = managed ? url : null
        params.firstFrame = url
      } else {
        clearLastFrame()
        lastFrameBlob = file
        managedLastUrl = managed ? url : null
        params.lastFrame = url
      }
      params.subMode = 'i2v'
    }

    if (canObjectUrl) {
      assign(URL.createObjectURL(file), true)
    } else {
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === 'string') assign(reader.result, false)
      }
      reader.readAsDataURL(file)
    }
    return true
  }

  function setFirstFrameFile(file: File): boolean {
    return readFrameFile(file, 'first')
  }

  function setLastFrameFile(file: File): boolean {
    return readFrameFile(file, 'last')
  }

  /** 将指定图片数据 URL(如视频尾帧截帧)直接填入首帧并切至图生视频。 */
  function setFirstFrameFromUrl(url: string, blob?: Blob | null) {
    clearFirstFrame()
    firstFrameBlob = blob ?? null
    params.firstFrame = url
    params.subMode = 'i2v'
  }

  function swapFrames() {
    const tmpUrl = params.firstFrame
    const tmpBlob = firstFrameBlob
    const tmpManaged = managedFirstUrl
    params.firstFrame = params.lastFrame
    firstFrameBlob = lastFrameBlob
    managedFirstUrl = managedLastUrl
    params.lastFrame = tmpUrl
    lastFrameBlob = tmpBlob
    managedLastUrl = tmpManaged
  }

  function resetParams() {
    clearFirstFrame()
    clearLastFrame()
    seedLocked.value = false
    Object.assign(params, PLAYGROUND_DEFAULT_VIDEO_PARAMS)
    syncSize()
  }

  function randomizeSeed() {
    params.seed = String(Math.floor(100000 + Math.random() * 899999))
  }

  /** 切换 Seed 锁定态:锁定时若当前为空则自动摇一个固定种子,方便 AB 对照测试。 */
  function toggleSeedLock() {
    if (seedLocked.value) {
      seedLocked.value = false
      return
    }
    if (!params.seed.trim()) randomizeSeed()
    seedLocked.value = true
  }

  /** 提交异步视频生成任务:入队后不阻塞继续编辑或切换工坊。 */
  async function submit(overridePrompt?: string) {
    const text = (overridePrompt ?? prompt.value).trim()
    if (!text || !params.model) return
    if (!options.sender) {
      options.onError?.('当前环境未配置视频生成发送器')
      return
    }

    syncSize()
    taskSeq += 1
    const taskId = taskSeq
    const snapshot: PlaygroundVideoParams = { ...params }
    const capturedFirstBlob = snapshot.subMode === 'i2v' ? firstFrameBlob : null
    const capturedLastBlob = snapshot.subMode === 'i2v' ? lastFrameBlob : null

    const task = reactive<PlaygroundVideoTask>({
      id: taskId,
      requestId: undefined,
      prompt: text,
      model: snapshot.model,
      subMode: snapshot.subMode,
      duration: snapshot.duration,
      resolution: snapshot.resolution,
      aspectRatio: snapshot.aspectRatio,
      size: snapshot.size,
      generateAudio: snapshot.generateAudio,
      motionLevel: snapshot.motionLevel,
      cameraMotion: snapshot.cameraMotion,
      seed: snapshot.seed,
      negativePrompt: snapshot.negativePrompt,
      status: 'queued',
      progress: 0,
      stageText: '排队中，正在提交异步任务…',
      elapsedSeconds: 0,
      videoUrl: '',
      posterUrl: snapshot.subMode === 'i2v' ? (snapshot.firstFrame ?? undefined) : undefined,
      rawResponse: null,
      error: '',
      errorDetail: null,
    })

    tasks.value.unshift(task)
    selectedTaskId.value = taskId
    if (!overridePrompt) prompt.value = ''

    const controller = new AbortController()
    inflightControllers.set(taskId, controller)

    const startTime = Date.now()
    const timer = setInterval(() => {
      task.elapsedSeconds = Math.floor((Date.now() - startTime) / 1000)
    }, 500)
    elapsedTimers.set(taskId, timer)

    try {
      const result = await options.sender(
        {
          params: snapshot,
          prompt: text,
          firstFrameBlob: capturedFirstBlob,
          lastFrameBlob: capturedLastBlob,
        },
        {
          signal: controller.signal,
          onProgress: (update) => {
            if (update.remoteId) task.remoteId = update.remoteId
            if (update.requestId) task.requestId = update.requestId
            if (update.rawResponse) task.rawResponse = update.rawResponse
            task.status = update.status
            task.progress = update.progress
            task.stageText = update.stageText
          },
        },
      )
      if (controller.signal.aborted) return
      if (result.remoteId) task.remoteId = result.remoteId
      if (result.requestId) task.requestId = result.requestId
      if (result.rawResponse) {
        task.rawResponse = result.rawResponse
      } else {
        task.rawResponse = {
          ...(task.remoteId ? { id: task.remoteId } : {}),
          ...(task.requestId ? { request_id: task.requestId } : {}),
          status: 'completed',
          model: task.model,
          size: task.size,
          resolution: task.resolution,
          seconds: String(task.duration),
          video_url: result.videoUrl.startsWith('blob:') ? '<blob-url>' : result.videoUrl,
        }
      }
      task.videoUrl = result.videoUrl
      if (result.isManagedBlobUrl) managedVideoUrls.add(result.videoUrl)
      task.progress = 100
      task.status = 'done'
      task.stageText = '生成完成'
      options.onComplete?.(task)
    } catch (error) {
      if (controller.signal.aborted) {
        task.status = 'cancelled'
        task.stageText = '已取消'
        return
      }
      const parsed = parsePlaygroundError(error)
      task.status = 'failed'
      task.stageText = '推理失败'
      task.error = parsed.message
      const stack = parsed.detail?.stack ?? (error instanceof Error ? error.stack : undefined)
      task.errorDetail = parsed.detail
        ? parsed.detail
        : stack
          ? { stack }
          : null
      if (parsed.detail?.requestId) task.requestId = parsed.detail.requestId
      task.rawResponse = parsed.detail?.raw ?? {
        ...(task.remoteId ? { id: task.remoteId } : {}),
        ...(task.requestId ? { request_id: task.requestId } : {}),
        status: 'failed',
        error: {
          message: parsed.message,
          ...(stack ? { stack } : {}),
        },
      }
    } finally {
      stopTimer(taskId)
      task.elapsedSeconds = Math.max(1, Math.round((Date.now() - startTime) / 1000))
      inflightControllers.delete(taskId)
    }
  }

  function cancelTask(taskId: number) {
    const controller = inflightControllers.get(taskId)
    if (controller) {
      controller.abort()
      inflightControllers.delete(taskId)
    }
    stopTimer(taskId)
    const target = tasks.value.find((item) => item.id === taskId)
    if (target && (target.status === 'queued' || target.status === 'running')) {
      target.status = 'cancelled'
      target.stageText = '已取消'
    }
  }

  function removeTask(taskId: number) {
    const controller = inflightControllers.get(taskId)
    if (controller) {
      controller.abort()
      inflightControllers.delete(taskId)
    }
    stopTimer(taskId)
    const target = tasks.value.find((item) => item.id === taskId)
    if (target?.videoUrl && managedVideoUrls.has(target.videoUrl)) {
      safeRevokeObjectUrl(target.videoUrl)
      managedVideoUrls.delete(target.videoUrl)
    }
    tasks.value = tasks.value.filter((item) => item.id !== taskId)
    if (selectedTaskId.value === taskId) {
      selectedTaskId.value = tasks.value[0]?.id ?? null
    }
  }

  function reuseTask(task: PlaygroundVideoTask) {
    prompt.value = task.prompt
    params.model = task.model
    params.subMode = task.subMode
    params.duration = task.duration
    params.resolution = task.resolution
    params.aspectRatio = task.aspectRatio
    syncSize()
    params.generateAudio = task.generateAudio
    params.motionLevel = task.motionLevel
    params.cameraMotion = task.cameraMotion
    params.seed = task.seed
    seedLocked.value = Boolean(task.seed)
    params.negativePrompt = task.negativePrompt ?? ''
  }

  /** 复用失败或历史任务参数并一键重新提交异步任务。 */
  async function retryTask(task: PlaygroundVideoTask) {
    reuseTask(task)
    await submit(task.prompt)
  }

  function clear() {
    for (const controller of inflightControllers.values()) controller.abort()
    inflightControllers.clear()
    for (const timer of elapsedTimers.values()) clearInterval(timer)
    elapsedTimers.clear()
    for (const url of managedVideoUrls) safeRevokeObjectUrl(url)
    managedVideoUrls.clear()
    tasks.value = []
    selectedTaskId.value = null
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      clear()
      clearFirstFrame()
      clearLastFrame()
    })
  }

  return {
    params,
    prompt,
    seedLocked,
    tasks,
    selectedTaskId,
    selectedTask,
    activeCount,
    setAspectRatio,
    setResolution,
    setFirstFrameFile,
    setLastFrameFile,
    setFirstFrameFromUrl,
    swapFrames,
    clearFirstFrame,
    clearLastFrame,
    resetParams,
    randomizeSeed,
    toggleSeedLock,
    submit,
    cancelTask,
    removeTask,
    reuseTask,
    retryTask,
    clear,
  }
}
