// @vitest-environment happy-dom
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick } from 'vue'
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
    cloneVoice: vi.fn(async () => ({ voiceId: 'vc_1', voiceName: '复刻', rawResponse: {} })),
    voiceCapabilities: {
      canQueryPresets: true,
      canDelete: true,
      sharedPlatformKey: false,
    },
    listVoices: vi.fn(async () => ({ voices: [], uploadedVoices: [] })),
    deleteVoice: vi.fn(async () => ({ success: true })),
    ...overrides,
  }
}

const ttsModels = [
  { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio' as const, modelType: 'tts' },
]

async function flushAll() {
  await flushPromises()
  await nextTick()
  await flushPromises()
}

function mountWorkspace(
  senderOverrides: Partial<PlaygroundAudioSender> = {},
  props: Record<string, unknown> = {},
) {
  const audioSender = createAudioSender(senderOverrides)
  const wrapper = mount(AudioWorkspace, {
    props: {
      models: ttsModels,
      sender: audioSender,
      apiKey: 'key-1',
      codeBaseUrl: 'http://192.0.2.10:3000/v1',
      ...props,
    },
  })
  return { wrapper, audioSender }
}

function findVoicePanelToggle(wrapper: ReturnType<typeof mount>) {
  return wrapper
    .findAll('.lm-audio-studio__voice-head-ops button')
    .find((btn) => btn.text().includes('自定义音色'))
}

beforeEach(() => {
  vi.clearAllMocks()
  hooksMock.confirm.mockResolvedValue(undefined)
})

describe('AudioWorkspace 音色管理与 API Key 隔离', () => {
  it('切换 apiKey 时清空上一个 Key 的自定义音色并重新拉取列表', async () => {
    const listVoices = vi
      .fn()
      .mockResolvedValueOnce({
        voices: [],
        uploadedVoices: [{ id: 'voice_old', name: '旧 Key 音色' }],
      })
      .mockResolvedValueOnce({ voices: [], uploadedVoices: [] })
    const { wrapper } = mountWorkspace({ listVoices })
    await flushAll()

    expect(listVoices).toHaveBeenCalled()
    const toggle = findVoicePanelToggle(wrapper)
    expect(toggle).toBeTruthy()
    await toggle!.trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).toContain('旧 Key 音色')

    await wrapper.setProps({ apiKey: 'key-2' })
    await flushAll()
    expect(listVoices.mock.calls.length).toBeGreaterThanOrEqual(2)
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).not.toContain('旧 Key 音色')
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).toContain(
      '当前模型暂无已上传的自定义音色',
    )
    wrapper.unmount()
  })

  it('管理端共享音色删除确认包含共享提示,取消确认不删除,确认后删除成功并提示', async () => {
    const listVoices = vi
      .fn()
      .mockResolvedValueOnce({
        voices: [],
        uploadedVoices: [{ id: 'voice-del-1', name: '待删音色' }],
      })
      .mockResolvedValueOnce({ voices: [], uploadedVoices: [] })
    const deleteVoice = vi.fn(async () => ({ success: true }))
    const { wrapper } = mountWorkspace(
      {
        listVoices,
        deleteVoice,
        voiceCapabilities: {
          canQueryPresets: true,
          canDelete: true,
          sharedPlatformKey: true,
        },
      },
      { models: ttsModels },
    )
    await flushAll()
    const toggle = findVoicePanelToggle(wrapper)
    await toggle!.trigger('click')
    await nextTick()
    const row = wrapper.find('.lm-audio-studio__voice-row')
    expect(row.text()).toContain('待删音色')
    expect(row.text()).toContain('voice-del-1')
    const opsButtons = row.findAll('.lm-audio-studio__voice-ops button')
    expect(opsButtons.length).toBe(2)

    // 取消确认:不调用删除接口,不发成功提示
    hooksMock.confirm.mockRejectedValueOnce(new Error('cancel'))
    await opsButtons[1].trigger('click')
    await flushAll()
    expect(hooksMock.confirm).toHaveBeenCalledTimes(1)
    const cancelContent = String(hooksMock.confirm.mock.calls[0][0]?.content ?? '')
    expect(cancelContent).toContain('待删音色')
    expect(cancelContent).toContain('voice-del-1')
    expect(cancelContent).toContain('不可恢复')
    expect(cancelContent).toContain('该音色由管理端共享，删除后其他管理员也将无法使用')
    expect(deleteVoice).not.toHaveBeenCalled()
    expect(hooksMock.message.success).not.toHaveBeenCalled()
    expect(wrapper.find('.lm-audio-studio__voice-row').exists()).toBe(true)

    // 再次点击并确认删除
    hooksMock.confirm.mockResolvedValueOnce(undefined)
    await opsButtons[1].trigger('click')
    await flushAll()
    expect(hooksMock.confirm).toHaveBeenCalledTimes(2)
    expect(deleteVoice).toHaveBeenCalledWith('voice-del-1')
    expect(hooksMock.message.success).toHaveBeenCalledWith(
      expect.stringContaining('voice-del-1'),
    )
    expect(hooksMock.message.warning).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('非管理端共享删除确认不出现管理端提示', async () => {
    const listVoices = vi.fn(async () => ({
      voices: [],
      uploadedVoices: [{ id: 'voice-tenant', name: '租户音色' }],
    }))
    const deleteVoice = vi.fn(async () => ({ success: true }))
    const { wrapper } = mountWorkspace({ listVoices, deleteVoice })
    await flushAll()
    await findVoicePanelToggle(wrapper)!.trigger('click')
    await nextTick()
    const row = wrapper.find('.lm-audio-studio__voice-row')
    const deleteBtn = row.findAll('.lm-audio-studio__voice-ops button')[1]
    await deleteBtn.trigger('click')
    await flushAll()
    const content = String(hooksMock.confirm.mock.calls[0][0]?.content ?? '')
    expect(content).not.toContain('该音色由管理端共享')
    expect(deleteVoice).toHaveBeenCalledWith('voice-tenant')
    wrapper.unmount()
  })

  it('窄侧栏自定义音色数量只显示一次且发音音色标题不拆字、无多余含 N 个自定义胶囊', async () => {
    const listVoices = vi.fn(async () => ({
      voices: ['preset-a'],
      uploadedVoices: [
        { id: 'up-1', name: '音色一' },
        { id: 'up-2', name: '音色二' },
      ],
    }))
    const { wrapper } = mountWorkspace({ listVoices })
    await flushAll()
    const panelText = wrapper.find('.lm-playground__panel').text()
    expect(panelText.match(/自定义音色/g)?.length).toBe(1)
    expect(panelText).toContain('自定义音色（2）')
    expect(panelText).not.toContain('含 2 个自定义')
    expect(wrapper.find('.lm-audio-studio__voice-count').exists()).toBe(false)
    const ops = wrapper.find('.lm-audio-studio__voice-head-ops')
    expect(ops.findAll('button')).toHaveLength(2)
    const label = wrapper.find('.lm-audio-studio__voice-label')
    expect(label.exists()).toBe(true)
    expect(label.text().trim()).toBe('发音音色')
    expect(label.classes()).toContain('lm-playground__label--required')
    wrapper.unmount()
  })

  it('空列表展示空态与快捷引导,请求失败展示失败原因且不伪造内置音色', async () => {
    const listVoices = vi.fn(async () => ({ voices: [], uploadedVoices: [] }))
    const { wrapper } = mountWorkspace({ listVoices })
    await flushAll()
    const emptyState = wrapper.find('.lm-audio-studio__voice-empty-state')
    expect(emptyState.exists()).toBe(true)
    expect(emptyState.text()).toContain('当前模型暂无可用音色')
    expect(emptyState.text()).toContain('手动输入')
    expect(wrapper.find('.lm-audio-studio__voice-fail-state').exists()).toBe(false)
    const actions = emptyState.findAll('button')
    expect(actions.map((b) => b.text().trim())).toEqual(['改用参考音频', '前往音色上传'])
    // 快捷引导「前往音色上传」切换到 voice-clone 子页签
    await actions[1].trigger('click')
    await nextTick()
    expect(
      wrapper.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')
    wrapper.unmount()

    // 请求失败
    const failingList = vi.fn().mockRejectedValueOnce(new Error('voice list exploded'))
    const failing = mountWorkspace({ listVoices: failingList })
    await flushAll()
    const failState = failing.wrapper.find('.lm-audio-studio__voice-fail-state')
    expect(failState.exists()).toBe(true)
    expect(failState.text()).toContain('voice list exploded')
    expect(failState.text()).toContain('手动输入')
    expect(failing.wrapper.find('.lm-audio-studio__voice-empty-state').exists()).toBe(false)
    // 不回落内置预设音色
    expect(failing.wrapper.find('.lm-audio-studio__voice-select').exists()).toBe(true)
    expect(failing.wrapper.text()).not.toContain('Alloy')
    // 刷新重试成功后空态出现
    failingList.mockResolvedValueOnce({ voices: [], uploadedVoices: [] })
    const refreshBtn = failing.wrapper.find('.lm-audio-studio__voice-head-ops button')
    await refreshBtn.trigger('click')
    await flushAll()
    expect(failingList).toHaveBeenCalledTimes(2)
    expect(failing.wrapper.find('.lm-audio-studio__voice-empty-state').exists()).toBe(true)
    failing.wrapper.unmount()
  })

  it('语音上传成功后「用于语音合成」回填模型与音色 ID 并切换页签,不自动发起合成', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clone-sample')
    const listVoices = vi.fn(async () => ({
      voices: ['preset-a'],
      uploadedVoices: [{ id: 'vc_use', name: '我的复刻音色' }],
    }))
    const cloneVoice = vi.fn(async () => ({
      voiceId: 'vc_use',
      voiceName: '我的复刻音色',
      requestId: 'req-clone',
      rawResponse: {},
    }))
    const synthesize = vi.fn(async () => ({ audioUrl: 'blob:tts' }))
    const { wrapper } = mountWorkspace({ listVoices, cloneVoice, synthesize })
    await flushAll()

    await wrapper.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').trigger('click')
    await nextTick()
    const fileInput = wrapper.find('.lm-audio-slot__input')
    const file = new File(['wav-data'], 'speaker.wav', { type: 'audio/wav' })
    Object.defineProperty(fileInput.element, 'files', { value: [file], configurable: true })
    await fileInput.trigger('change')
    await nextTick()
    expect(wrapper.find('.lm-audio-slot--filled').exists()).toBe(true)

    await wrapper.find('.lm-audio-studio__action-btn').trigger('click')
    await flushAll()
    expect(cloneVoice).toHaveBeenCalledTimes(1)

    const useBtn = wrapper
      .findAll('.lm-audio-card__ops button')
      .find((btn) => btn.text().includes('用于语音合成'))
    expect(useBtn).toBeTruthy()
    await useBtn!.trigger('click')
    await flushAll()

    expect(
      wrapper.find('.lm-audio-studio__subtab[data-submode="tts"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')
    expect(
      wrapper.find('.lm-audio-studio__mini-btn[data-synthesis-mode="custom-voice"]').classes(),
    ).toContain('lm-audio-studio__mini-btn--active')
    // 回填模型 qwen3-tts 并触发校验列表
    expect(listVoices.mock.calls.some((call) => call[0]?.model === 'qwen3-tts')).toBe(true)
    // 绝不自动调用合成
    expect(synthesize).not.toHaveBeenCalled()
    createSpy.mockRestore()
    wrapper.unmount()
  })

  it('切模型立即清空旧音色选项并校验新模型;进入 custom-voice/占位 codeBaseUrl 时不发无效请求', async () => {
    let resolveModelB!: (value: {
      voices: string[]
      uploadedVoices: Array<{ id: string; name: string }>
    }) => void
    const listVoices = vi.fn((request: { model?: string }) => {
      if (request.model === 'model-b') {
        return new Promise<{ voices: string[]; uploadedVoices: Array<{ id: string; name: string }> }>(
          (resolve) => {
            resolveModelB = resolve
          },
        )
      }
      return Promise.resolve({
        voices: ['a-voice'],
        uploadedVoices: [{ id: 'old-voice', name: '旧模型音色' }],
      })
    })
    const modelA = { label: 'model-a', value: 'model-a', mode: 'audio' as const, modelType: 'tts' }
    const modelB = { label: 'model-b', value: 'model-b', mode: 'audio' as const, modelType: 'tts' }
    const { wrapper } = mountWorkspace({ listVoices }, { models: [modelA, modelB] })
    await flushAll()
    expect(listVoices).toHaveBeenCalledTimes(1)
    expect(listVoices.mock.calls[0][0]).toMatchObject({ model: 'model-a' })
    await findVoicePanelToggle(wrapper)!.trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).toContain('旧模型音色')

    // 切换模型:立即清空旧选项并请求新模型;加载期间不保留旧模型选项
    await wrapper.setProps({ models: [modelB] })
    await flushAll()
    expect(listVoices).toHaveBeenCalledTimes(2)
    expect(listVoices.mock.calls[1][0]).toMatchObject({ model: 'model-b' })
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).not.toContain('旧模型音色')
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).toContain(
      '当前模型暂无已上传的自定义音色',
    )
    expect(
      wrapper.find('.lm-audio-studio__voice-select .n-base-selection').classes(),
    ).toContain('n-base-selection--disabled')
    resolveModelB({ voices: ['b-voice'], uploadedVoices: [] })
    await flushAll()
    expect(wrapper.find('.lm-audio-studio__voice-panel').text()).not.toContain('旧模型音色')
    wrapper.unmount()

    // 占位 codeBaseUrl:初始化/切合成方式进入 custom-voice/点击刷新都不发请求
    const placeholderList = vi.fn(async () => ({
      voices: ['should-not-request'],
      uploadedVoices: [],
    }))
    const placeholder = mountWorkspace(
      { listVoices: placeholderList },
      { codeBaseUrl: 'https://your-gateway/v1' },
    )
    await flushAll()
    expect(placeholderList).not.toHaveBeenCalled()
    await placeholder.wrapper.find('[data-synthesis-mode="base"]').trigger('click')
    await nextTick()
    await placeholder.wrapper.find('[data-synthesis-mode="custom-voice"]').trigger('click')
    await flushAll()
    expect(placeholderList).not.toHaveBeenCalled()
    const refreshButton = placeholder.wrapper.find('.lm-audio-studio__voice-head-ops button')
    await refreshButton.trigger('click')
    await flushAll()
    expect(placeholderList).not.toHaveBeenCalled()
    expect(hooksMock.message.warning).toHaveBeenCalledWith('数据面接入地址未加载，请稍后重试')
    placeholder.wrapper.unmount()

    // codeBaseUrl 从有效切为占位:立即清空旧选项且不再请求
    const baseList = vi.fn(async () => ({
      voices: [],
      uploadedVoices: [{ id: 'base-old', name: '旧选项' }],
    }))
    const valid = mountWorkspace({ listVoices: baseList })
    await flushAll()
    expect(baseList).toHaveBeenCalledTimes(1)
    await findVoicePanelToggle(valid.wrapper)!.trigger('click')
    await nextTick()
    expect(valid.wrapper.find('.lm-audio-studio__voice-panel').text()).toContain('旧选项')
    await valid.wrapper.setProps({ codeBaseUrl: 'https://your-gateway/v1' })
    await flushAll()
    expect(baseList).toHaveBeenCalledTimes(1)
    expect(valid.wrapper.find('.lm-audio-studio__voice-panel').text()).not.toContain('旧选项')
    expect(valid.wrapper.find('.lm-audio-studio__voice-panel').text()).toContain(
      '当前模型暂无已上传的自定义音色',
    )
    valid.wrapper.unmount()
  })
})
