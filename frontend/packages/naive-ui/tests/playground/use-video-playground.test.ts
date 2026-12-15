// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import {
  PLAYGROUND_DEFAULT_VIDEO_PARAMS,
  resolveVideoAspectRatioOptions,
  resolveVideoSize,
  useVideoPlayground,
} from '../../src'
import type { PlaygroundVideoSender } from '../../src'

describe('resolveVideoSize 与分辨率画幅联动', () => {
  it('默认参数 1080p + 16:9 严格对应 1920x1080,并按分辨率动态生成画幅选项', () => {
    expect(PLAYGROUND_DEFAULT_VIDEO_PARAMS.resolution).toBe('1080p')
    expect(PLAYGROUND_DEFAULT_VIDEO_PARAMS.aspectRatio).toBe('16:9')
    expect(PLAYGROUND_DEFAULT_VIDEO_PARAMS.size).toBe('1920x1080')

    expect(resolveVideoSize('16:9', '720p')).toBe('1280x720')
    expect(resolveVideoSize('16:9', '1080p')).toBe('1920x1080')
    expect(resolveVideoSize('9:16', '1080p')).toBe('1080x1920')
    expect(resolveVideoSize('1:1', '720p')).toBe('1024x1024')

    const opts1080 = resolveVideoAspectRatioOptions('1080p')
    expect(opts1080.map((item) => item.size)).toEqual(['1920x1080', '1080x1920', '1080x1080'])
    expect(opts1080[0].caption).toContain('1920×1080')

    const opts720 = resolveVideoAspectRatioOptions('720p')
    expect(opts720.map((item) => item.size)).toEqual(['1280x720', '720x1280', '1024x1024'])
    expect(opts720[0].caption).toContain('1280×720')
  })
})

describe('useVideoPlayground', () => {
  it('异步提交任务:推送进度、完成后更新状态并触发 onComplete 回调', async () => {
    const onComplete = vi.fn()
    const sender: PlaygroundVideoSender = vi.fn(async (_req, { onProgress }) => {
      onProgress?.({ remoteId: 'vid-99', status: 'queued', progress: 10, stageText: '排队中' })
      onProgress?.({ remoteId: 'vid-99', status: 'running', progress: 70, stageText: '渲染中' })
      return { remoteId: 'vid-99', videoUrl: 'https://example.com/demo.mp4' }
    })

    const studio = useVideoPlayground({ sender, onComplete })
    studio.params.model = 'wan2.2-pro'
    studio.prompt.value = '雪山云海日出'

    await studio.submit()

    expect(studio.prompt.value).toBe('')
    expect(studio.tasks.value).toHaveLength(1)
    expect(studio.selectedTask.value).toMatchObject({
      remoteId: 'vid-99',
      status: 'done',
      progress: 100,
      videoUrl: 'https://example.com/demo.mp4',
    })
    expect(studio.activeCount.value).toBe(0)
    expect(onComplete).toHaveBeenCalledTimes(1)
  })

  it('取消进行中的任务:触发 signal abort 并标记 cancelled', async () => {
    let seenAborted = false
    const sender: PlaygroundVideoSender = vi.fn(
      (_req, { signal }) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener('abort', () => {
            seenAborted = true
            reject(new DOMException('aborted', 'AbortError'))
          })
        }),
    )

    const studio = useVideoPlayground({ sender })
    studio.params.model = 'wan2.2-pro'
    studio.prompt.value = '霓虹雨夜'

    const running = studio.submit()
    expect(studio.activeCount.value).toBe(1)
    const id = studio.tasks.value[0].id

    studio.cancelTask(id)
    await running

    expect(seenAborted).toBe(true)
    expect(studio.tasks.value[0].status).toBe('cancelled')
    expect(studio.activeCount.value).toBe(0)
  })

  it('删除托管 blob 视频句柄时自动 revokeObjectURL,首尾帧支持互换与复用参数', async () => {
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const sender: PlaygroundVideoSender = vi.fn(async () => ({
      remoteId: 'vid-blob',
      videoUrl: 'blob:video-handle-1',
      isManagedBlobUrl: true,
    }))

    const scope = effectScope()
    let studio!: ReturnType<typeof useVideoPlayground>
    scope.run(() => {
      studio = useVideoPlayground({ sender })
    })

    studio.setFirstFrameFromUrl('data:image/png;base64,AAA')
    studio.swapFrames()
    expect(studio.params.firstFrame).toBeNull()
    expect(studio.params.lastFrame).toBe('data:image/png;base64,AAA')

    studio.params.model = 'sora-2'
    studio.params.duration = 8
    studio.prompt.value = '海雾灯塔'
    await studio.submit()

    const task = studio.tasks.value[0]
    studio.reuseTask(task)
    expect(studio.prompt.value).toBe('海雾灯塔')
    expect(studio.params.duration).toBe(8)

    studio.removeTask(task.id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:video-handle-1')
    expect(studio.tasks.value).toHaveLength(0)

    scope.stop()
    revokeSpy.mockRestore()
  })

  it('Seed 锁定自动生成固定种子,失败任务记录堆栈与原始响应并支持一键重试', async () => {
    let attempts = 0
    const sender: PlaygroundVideoSender = vi.fn(async () => {
      attempts += 1
      if (attempts === 1) {
        const err = new Error('GPU OOM') as Error & {
          status?: number
          requestID?: string
          error?: { message: string; code: string; type: string }
        }
        err.status = 500
        err.requestID = 'req-vid-fail-1'
        err.error = { message: 'GPU OOM', code: 'oom_error', type: 'server_error' }
        throw err
      }
      return {
        remoteId: 'vid-retry-ok',
        requestId: 'req-vid-ok-2',
        videoUrl: 'https://example.com/ok.mp4',
        rawResponse: { id: 'vid-retry-ok', status: 'completed' },
      }
    })

    const studio = useVideoPlayground({ sender })
    studio.params.model = 'wan2.2-pro'
    expect(studio.seedLocked.value).toBe(false)
    studio.toggleSeedLock()
    expect(studio.seedLocked.value).toBe(true)
    expect(studio.params.seed).toMatch(/^\d+$/)

    studio.prompt.value = '高速运镜测试'
    await studio.submit()

    const failedTask = studio.tasks.value[0]
    expect(failedTask.status).toBe('failed')
    expect(failedTask.requestId).toBe('req-vid-fail-1')
    expect(failedTask.errorDetail).toMatchObject({ status: 500, code: 'oom_error' })
    expect(failedTask.errorDetail?.stack).toContain('GPU OOM')
    expect(failedTask.rawResponse).toMatchObject({ status: 500, request_id: 'req-vid-fail-1' })

    await studio.retryTask(failedTask)
    expect(studio.tasks.value).toHaveLength(2)
    expect(studio.tasks.value[0]).toMatchObject({
      status: 'done',
      remoteId: 'vid-retry-ok',
      requestId: 'req-vid-ok-2',
    })
  })
})
