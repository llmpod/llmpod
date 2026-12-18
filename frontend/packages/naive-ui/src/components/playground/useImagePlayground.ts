import { computed, getCurrentScope, onScopeDispose, reactive, ref } from 'vue'
import { parsePlaygroundError } from './parse-error'
import { cloneMaskOperation, type MaskOperation } from './shared/image-mask-editor'
import { safeRevokeObjectUrl, urlToBlob } from './shared/media-utils'
import {
  PLAYGROUND_IMAGE_ASPECT_RATIOS,
  type PlaygroundGeneratedImage,
  type PlaygroundImageBatch,
  type PlaygroundImageParams,
  type PlaygroundImageSender,
} from './types'

export interface UseImagePlaygroundOptions {
  sender?: PlaygroundImageSender
  onError?: (message: string) => void
  /** 参考图(含遮罩)单文件最大体积(MB),默认 64MB(对齐 64 MiB 请求体上限)。 */
  maxReferenceMB?: number
}

/** 生图参数默认值(重置用,不含 model)。 */
export const PLAYGROUND_DEFAULT_IMAGE_PARAMS = {
  subMode: 't2i' as const,
  aspectRatio: '16:9',
  size: '1536x1024',
  count: 2,
  quality: 'hd' as const,
  stream: false,
  partialImages: 2,
  strength: 0.65,
  seed: '',
  guidanceScale: 7,
  negativePrompt: '',
}

let batchSeq = 0

/** 根据画幅比解析对应像素尺寸串。 */
export function resolveImageSizeByRatio(ratio: string): string {
  return (
    PLAYGROUND_IMAGE_ASPECT_RATIOS.find((item) => item.value === ratio)?.size ??
    PLAYGROUND_IMAGE_ASPECT_RATIOS[0].size
  )
}

interface ReferenceEntry {
  url: string
  blob?: Blob
  managed: boolean
}

export function useImagePlayground(options: UseImagePlaygroundOptions = {}) {
  const maxReferenceMB = options.maxReferenceMB ?? 64
  const maxReferenceBytes = maxReferenceMB * 1024 * 1024

  const params = reactive<PlaygroundImageParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_IMAGE_PARAMS,
    referenceImage: null,
    referenceImages: [],
    maskImage: null,
  })

  const prompt = ref('')
  const seedLocked = ref(false)
  const batches = ref<PlaygroundImageBatch[]>([])
  const activeCount = computed(
    () => batches.value.filter((batch) => batch.status === 'generating').length,
  )

  /** 参考图条目(多图编辑;同时同步 params.referenceImages 与第一张 referenceImage)。 */
  let referenceEntries: ReferenceEntry[] = []
  let maskBlob: Blob | null = null
  let managedMaskUrl: string | null = null
  let managedMaskOverlayUrl: string | null = null
  /** 参考图缩略图上叠加展示的半透明遮罩预览 URL。 */
  const maskOverlayUrl = ref<string | null>(null)
  /** 已应用的遮罩矢量操作记录(支持重新打开遮罩编辑器继续编辑与撤销)。 */
  const maskOperations = ref<MaskOperation[]>([])
  const inflightControllers = new Map<number, AbortController>()
  const elapsedTimers = new Map<number, ReturnType<typeof setInterval>>()

  function stopBatchTimer(batchId: number) {
    const timer = elapsedTimers.get(batchId)
    if (timer !== undefined) {
      clearInterval(timer)
      elapsedTimers.delete(batchId)
    }
  }

  function releaseImages(images: readonly PlaygroundGeneratedImage[]) {
    for (const image of images) {
      if (image.isManagedBlobUrl) safeRevokeObjectUrl(image.url)
    }
  }

  function syncReferenceParams() {
    const urls = referenceEntries.map((entry) => entry.url).filter((url) => url !== '')
    params.referenceImages = urls
    params.referenceImage = urls[0] ?? null
  }

  function setAspectRatio(ratio: string) {
    params.aspectRatio = ratio
    params.size = resolveImageSizeByRatio(ratio)
  }

  function clearReferenceImages() {
    for (const entry of referenceEntries) {
      if (entry.managed) safeRevokeObjectUrl(entry.url)
    }
    referenceEntries = []
    syncReferenceParams()
    clearMaskImage()
  }

  function clearReferenceImage() {
    clearReferenceImages()
  }

  function createFileEntry(file: File): ReferenceEntry {
    if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      const url = URL.createObjectURL(file)
      return { url, blob: file, managed: true }
    }
    const entry: ReferenceEntry = { url: '', blob: file, managed: false }
    if (typeof FileReader !== 'undefined') {
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === 'string') {
          entry.url = reader.result
          syncReferenceParams()
        }
      }
      reader.readAsDataURL(file)
    }
    return entry
  }

  function validateReferenceFile(file: File): boolean {
    if (!file.type.startsWith('image/')) {
      options.onError?.(`不支持的文件类型:${file.name}`)
      return false
    }
    if (file.size > maxReferenceBytes) {
      options.onError?.(`参考图超过 ${maxReferenceMB}MB 大小限制`)
      return false
    }
    return true
  }

  function setReferenceFile(file: File): boolean {
    if (!validateReferenceFile(file)) return false
    clearReferenceImages()
    referenceEntries = [createFileEntry(file)]
    syncReferenceParams()
    params.subMode = 'i2i'
    return true
  }

  /** 追加一张参考图(多图编辑)。 */
  function addReferenceFile(file: File): boolean {
    if (!validateReferenceFile(file)) return false
    referenceEntries = [...referenceEntries, createFileEntry(file)]
    syncReferenceParams()
    params.subMode = 'i2i'
    return true
  }

  /** 移除指定位置的参考图;移除主参考图(首张)时同步清空绑定在其上的遮罩。 */
  function removeReferenceImage(index: number) {
    const entry = referenceEntries[index]
    if (!entry) return
    if (entry.managed) safeRevokeObjectUrl(entry.url)
    referenceEntries = referenceEntries.filter((_, idx) => idx !== index)
    syncReferenceParams()
    if (index === 0) clearMaskImage()
  }

  /** 将已生成的某张图直接设为图生图参考底图。 */
  function setReferenceFromUrl(url: string) {
    clearReferenceImages()
    referenceEntries = [{ url, managed: false }]
    syncReferenceParams()
    params.subMode = 'i2i'
  }

  function createManagedPreviewUrl(
    blob: Blob,
    onFallbackDataUrl: (url: string) => void,
  ): { url: string | null; managed: string | null } {
    if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      const objectUrl = URL.createObjectURL(blob)
      return { url: objectUrl, managed: objectUrl }
    }
    if (typeof FileReader !== 'undefined') {
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === 'string') onFallbackDataUrl(reader.result)
      }
      reader.readAsDataURL(blob)
    }
    return { url: null, managed: null }
  }

  /** 应用画板生成的遮罩 Blob(含可选彩色半透明叠加预览与矢量操作历史)。 */
  function setMaskBlob(
    blob: Blob,
    meta: { overlayBlob?: Blob | null; operations?: readonly MaskOperation[] } = {},
  ): boolean {
    if (blob.type && !blob.type.startsWith('image/')) {
      options.onError?.('遮罩图格式不支持')
      return false
    }
    if (blob.size > maxReferenceBytes) {
      options.onError?.(`遮罩图超过 ${maxReferenceMB}MB 大小限制`)
      return false
    }
    clearMaskImage()
    maskBlob = blob
    const maskPreview = createManagedPreviewUrl(blob, (dataUrl) => {
      if (maskBlob === blob) params.maskImage = dataUrl
    })
    managedMaskUrl = maskPreview.managed
    if (maskPreview.url) params.maskImage = maskPreview.url

    if (meta.overlayBlob) {
      const overlayBlob = meta.overlayBlob
      const overlayPreview = createManagedPreviewUrl(overlayBlob, (dataUrl) => {
        if (maskBlob === blob) maskOverlayUrl.value = dataUrl
      })
      managedMaskOverlayUrl = overlayPreview.managed
      if (overlayPreview.url) maskOverlayUrl.value = overlayPreview.url
    }

    maskOperations.value = meta.operations ? meta.operations.map(cloneMaskOperation) : []
    return true
  }

  /** 设置编辑模式可选遮罩图(兼容文件形式)。 */
  function setMaskFile(file: File): boolean {
    if (!validateReferenceFile(file)) return false
    return setMaskBlob(file)
  }

  function clearMaskImage() {
    if (managedMaskUrl) {
      safeRevokeObjectUrl(managedMaskUrl)
      managedMaskUrl = null
    }
    if (managedMaskOverlayUrl) {
      safeRevokeObjectUrl(managedMaskOverlayUrl)
      managedMaskOverlayUrl = null
    }
    maskBlob = null
    params.maskImage = null
    maskOverlayUrl.value = null
    maskOperations.value = []
  }

  function resetParams() {
    clearReferenceImages()
    clearMaskImage()
    seedLocked.value = false
    Object.assign(params, PLAYGROUND_DEFAULT_IMAGE_PARAMS)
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

  async function generate(overridePrompt?: string) {
    const text = (overridePrompt ?? prompt.value).trim()
    if (!text || !params.model) return
    if (!options.sender) {
      options.onError?.('当前环境未配置图像生成发送器')
      return
    }

    batchSeq += 1
    const batchId = batchSeq
    const snapshot: PlaygroundImageParams = {
      ...params,
      referenceImages: [...params.referenceImages],
    }
    const entriesSnapshot = [...referenceEntries]
    const maskBlobSnapshot = maskBlob
    const batch = reactive<PlaygroundImageBatch>({
      id: batchId,
      prompt: text,
      model: snapshot.model,
      subMode: snapshot.subMode,
      aspectRatio: snapshot.aspectRatio,
      size: snapshot.size,
      count: snapshot.count,
      quality: snapshot.quality,
      seed: snapshot.seed,
      actualSeed: snapshot.seed || undefined,
      requestId: undefined,
      negativePrompt: snapshot.negativePrompt,
      guidanceScale: snapshot.guidanceScale,
      status: 'generating',
      createdAt: Date.now(),
      elapsedSeconds: 0,
      images: [],
      rawResponse: null,
      error: '',
      errorDetail: null,
    })

    batches.value.unshift(batch)
    const controller = new AbortController()
    inflightControllers.set(batchId, controller)

    const startTime = Date.now()
    const timer = setInterval(() => {
      batch.elapsedSeconds = Math.round(((Date.now() - startTime) / 1000) * 10) / 10
    }, 200)
    elapsedTimers.set(batchId, timer)

    const isEdit = snapshot.subMode === 'i2i' && entriesSnapshot.length > 0

    try {
      const resolvedReferenceBlobs = isEdit
        ? await Promise.all(
            entriesSnapshot.map(async (entry) => entry.blob ?? (await urlToBlob(entry.url))),
          )
        : []
      const generated = await options.sender({
        params: snapshot,
        prompt: text,
        referenceBlob:
          isEdit && entriesSnapshot.length === 1 ? (resolvedReferenceBlobs[0] ?? null) : null,
        ...(isEdit && resolvedReferenceBlobs.length > 0
          ? { referenceBlobs: resolvedReferenceBlobs }
          : {}),
        maskBlob: isEdit ? maskBlobSnapshot : null,
        signal: controller.signal,
        onMeta: (meta) => {
          if (meta.requestId) batch.requestId = meta.requestId
          if (meta.seed) batch.actualSeed = meta.seed
          if (meta.rawResponse) batch.rawResponse = meta.rawResponse
        },
        onPartialImages: (images) => {
          if (controller.signal.aborted) return
          releaseImages(batch.images)
          batch.images = images
        },
      })
      if (controller.signal.aborted) {
        releaseImages(generated)
        return
      }
      releaseImages(batch.images)
      batch.images = generated
      if (!batch.actualSeed && generated[0]?.seed !== undefined) {
        batch.actualSeed = String(generated[0].seed)
      }
      if (!batch.rawResponse) {
        batch.rawResponse = {
          model: batch.model,
          size: batch.size,
          quality: batch.quality,
          ...(batch.actualSeed ? { seed: batch.actualSeed } : {}),
          ...(batch.requestId ? { request_id: batch.requestId } : {}),
          data: generated.map((item) => ({
            id: item.id,
            url: item.url.startsWith('data:') ? '<data-url omitted>' : item.url,
            ...(item.revisedPrompt ? { revised_prompt: item.revisedPrompt } : {}),
            ...(item.size ? { size: item.size } : {}),
          })),
        }
      }
      batch.status = 'done'
    } catch (error) {
      if (controller.signal.aborted) return
      const parsed = parsePlaygroundError(error)
      batch.status = 'error'
      batch.error = parsed.message
      batch.errorDetail = parsed.detail
      if (parsed.detail?.requestId) batch.requestId = parsed.detail.requestId
      batch.rawResponse = parsed.detail?.raw ?? {
        error: {
          message: parsed.message,
          ...(error instanceof Error && error.stack ? { stack: error.stack } : {}),
        },
      }
    } finally {
      stopBatchTimer(batchId)
      batch.elapsedSeconds = Math.max(
        0.1,
        Math.round(((Date.now() - startTime) / 1000) * 10) / 10,
      )
      inflightControllers.delete(batchId)
    }
  }

  function cancelBatch(batchId: number) {
    const controller = inflightControllers.get(batchId)
    if (controller) {
      controller.abort()
      inflightControllers.delete(batchId)
    }
    stopBatchTimer(batchId)
    const target = batches.value.find((item) => item.id === batchId)
    if (target) releaseImages(target.images)
    batches.value = batches.value.filter((item) => item.id !== batchId)
  }

  function removeBatch(batchId: number) {
    cancelBatch(batchId)
  }

  function removeImage(batchId: number, imageId: string) {
    const target = batches.value.find((item) => item.id === batchId)
    if (!target) return
    const removed = target.images.find((img) => img.id === imageId)
    if (removed?.isManagedBlobUrl) safeRevokeObjectUrl(removed.url)
    target.images = target.images.filter((img) => img.id !== imageId)
    if (target.images.length === 0) {
      removeBatch(batchId)
    }
  }

  function reuseBatch(batch: PlaygroundImageBatch) {
    prompt.value = batch.prompt
    params.model = batch.model
    params.subMode = batch.subMode
    params.aspectRatio = batch.aspectRatio
    params.size = batch.size
    params.count = batch.count
    params.quality = batch.quality
    params.seed = batch.actualSeed || batch.seed
    seedLocked.value = Boolean(params.seed)
    params.negativePrompt = batch.negativePrompt
    params.guidanceScale = batch.guidanceScale
  }

  /** 复用批次全部参数并立即重新发起一轮生成。 */
  async function rerunBatch(batch: PlaygroundImageBatch) {
    reuseBatch(batch)
    await generate(batch.prompt)
  }

  /** 对失败批次执行原地重试:移除旧失败记录并复用参数重新发起生成,避免报错与新图混排。 */
  async function retryBatch(batch: PlaygroundImageBatch) {
    removeBatch(batch.id)
    await rerunBatch(batch)
  }

  function clear() {
    for (const controller of inflightControllers.values()) controller.abort()
    inflightControllers.clear()
    for (const timer of elapsedTimers.values()) clearInterval(timer)
    elapsedTimers.clear()
    for (const batch of batches.value) {
      releaseImages(batch.images)
    }
    batches.value = []
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      clear()
      clearReferenceImages()
      clearMaskImage()
    })
  }

  return {
    params,
    prompt,
    seedLocked,
    batches,
    activeCount,
    setAspectRatio,
    setReferenceFile,
    addReferenceFile,
    removeReferenceImage,
    setReferenceFromUrl,
    clearReferenceImage,
    clearReferenceImages,
    setMaskBlob,
    setMaskFile,
    clearMaskImage,
    maskOverlayUrl,
    maskOperations,
    resetParams,
    randomizeSeed,
    toggleSeedLock,
    generate,
    cancelBatch,
    removeBatch,
    removeImage,
    reuseBatch,
    rerunBatch,
    retryBatch,
    clear,
  }
}
