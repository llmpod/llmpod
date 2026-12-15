// @vitest-environment happy-dom
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const hooksMock = vi.hoisted(() => ({
  message: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
  confirm: vi.fn(async () => undefined),
}))

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    message: hooksMock.message,
    useConfirm: hooksMock.confirm,
  }
})

import AudioWorkspace from '../../src/components/playground/AudioWorkspace.vue'
import type { PlaygroundAudioSender } from '../../src'

function createAudioSender(overrides: Partial<PlaygroundAudioSender> = {}): PlaygroundAudioSender {
  return {
    transcribe: vi.fn(async () => ({ text: '' })),
    synthesize: vi.fn(async () => ({ audioUrl: 'blob:tts' })),
    designVoice: vi.fn(async () => ({
      voiceId: 'vd_old_key',
      voiceName: '旧音色',
      audioUrl: '',
    })),
    cloneVoice: vi.fn(async () => ({ voiceId: 'vc_1', voiceName: '复刻', audioUrl: '' })),
    voiceCapabilities: { canQueryPresets: true, canDelete: true },
    listVoices: vi.fn(async () => ({ voices: [], uploadedVoices: [] })),
    deleteVoice: vi.fn(async () => ({ success: true })),
    ...overrides,
  }
}

const ttsModels = [
  { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio' as const, modelType: 'tts' },
]

beforeEach(() => {
  vi.clearAllMocks()
  hooksMock.confirm.mockResolvedValue(undefined)
})

describe('AudioWorkspace 音色管理与 API Key 隔离', () => {
  it('切换 apiKey 时清空上一个 Key 的会话内自定义音色', async () => {
    const apiKey = ref<string | null>('key-1')
    const audioSender = createAudioSender()
    const wrapper = mount(AudioWorkspace, {
      props: {
        models: ttsModels,
        sender: audioSender,
        apiKey: apiKey.value,
        codeBaseUrl: 'http://192.0.2.10:3000/v1',
      },
    })
    await flushPromises()

    // 创建一条会话内自定义音色
    await wrapper.find('.lm-audio-studio__subtab[data-submode="voice-design"]').trigger('click')
    await nextTick()
    await wrapper.find('.lm-audio-studio__dual-field textarea').setValue('温暖清晰的女声')
    await wrapper.find('.lm-audio-studio__action-btn').trigger('click')
    await flushPromises()
    expect(audioSender.designVoice).toHaveBeenCalledTimes(1)

    // 切回 TTS 并展开自定义音色列表可见旧音色
    await wrapper.find('.lm-audio-studio__subtab[data-submode="tts"]').trigger('click')
    await nextTick()
    const toggle = wrapper
      .findAll('.lm-audio-studio__voice-head-ops button')
      .find((btn) => btn.text().includes('自定义音色'))
    expect(toggle).toBeTruthy()
    await toggle!.trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).toContain('旧音色')

    // 切换 API Key:旧 Key 的自定义音色必须清空
    await wrapper.setProps({ apiKey: 'key-2' })
    await nextTick()
    await flushPromises()
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).toContain(
      '当前 Key 暂无已注册的自定义音色',
    )
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).not.toContain('旧音色')
    expect(audioSender.listVoices).toHaveBeenCalled()

    wrapper.unmount()
  })

  it('删除音色成功触发 message.success 且不触发 warning', async () => {
    const audioSender = createAudioSender({
      listVoices: vi.fn(async () => ({
        voices: [],
        uploadedVoices: [{ id: 'voice-del-1', name: '待删音色' }],
      })),
      deleteVoice: vi.fn(async () => ({ success: true })),
    })
    const wrapper = mount(AudioWorkspace, {
      props: {
        models: ttsModels,
        sender: audioSender,
        apiKey: 'key-1',
        codeBaseUrl: 'http://192.0.2.10:3000/v1',
      },
    })
    await flushPromises()

    const toggle = wrapper
      .findAll('.lm-audio-studio__voice-head-ops button')
      .find((btn) => btn.text().includes('自定义音色'))
    await toggle!.trigger('click')
    await nextTick()
    const row = wrapper.find('.lm-audio-studio__voice-row')
    expect(row.text()).toContain('待删音色')

    const opsButtons = row.findAll('.lm-audio-studio__voice-ops button')
    expect(opsButtons.length).toBe(2)
    await opsButtons[1].trigger('click')
    await flushPromises()

    expect(hooksMock.confirm).toHaveBeenCalledTimes(1)
    expect(audioSender.deleteVoice).toHaveBeenCalledWith('voice-del-1')
    expect(hooksMock.message.success).toHaveBeenCalledWith(expect.stringContaining('voice-del-1'))
    expect(hooksMock.message.warning).not.toHaveBeenCalled()

    wrapper.unmount()
  })
})
