// @vitest-environment happy-dom
import { h, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import LmPlayground from '../../src/components/playground/LmPlayground.vue'
import { resolvePlaygroundMode } from '../../src/components/playground/types'
import type { PlaygroundCodeSnapshot } from '../../src/components/playground/types'
import CodePreviewModal from '../../src/components/playground/shared/CodePreviewModal.vue'
import { resolveCodeDrawerAutoWidth } from '../../src/components/playground/shared/code-drawer-width'
import { mountWithProvider } from '../helpers/mount'

/** 挂载完整 LmPlayground,返回 wrapper 与 sender spy。 */
function mountPlayground(props: Record<string, unknown> = {}) {
  const sender = vi.fn(async () => {})
  const wrapper = mountWithProvider(() =>
    h(LmPlayground, {
      models: [{ label: 'm1', value: 'm1' }],
      sender,
      ...props,
    }),
  )
  return { wrapper, sender }
}

/** 原因 tooltip 是否可见(内容传送 body;隐藏后节点残留 display:none,不能只查 textContent)。 */
function tipVisible(text: string) {
  return Array.from(document.querySelectorAll('.n-popover')).some(
    (el) => (el as HTMLElement).style.display !== 'none' && (el.textContent ?? '').includes(text),
  )
}

/** 等 naive popover 受控 show 渲染到 body。 */
async function flushTicks() {
  await nextTick()
  await nextTick()
  await nextTick()
}

/** 底部输入框 textarea(排除左侧系统提示词的那一个)。 */
function composerTextarea(wrapper: ReturnType<typeof mount>) {
  return wrapper.find('.lm-playground__input textarea')
}

describe('LmPlayground 发送禁用提示', () => {
  it('未选 API Key:hover 发送按钮出现原因提示,移开消失', async () => {
    const { wrapper } = mountPlayground({
      apiKeys: [{ label: 'k1', value: '1' }],
      apiKey: null,
    })

    const btn = wrapper.find('.lm-playground__send-btn')
    expect(btn.classes()).toContain('lm-playground__send-btn--disabled')

    await wrapper.find('.lm-playground__send-wrap').trigger('mouseenter')
    await flushTicks()
    expect(tipVisible('请先选择 API Key')).toBe(true)

    await wrapper.find('.lm-playground__send-wrap').trigger('mouseleave')
    await flushTicks()
    expect(tipVisible('请先选择 API Key')).toBe(false)

    wrapper.unmount()
  })

  it('输入为空:Enter 触发原因提示,不调用 sender', async () => {
    const { wrapper, sender } = mountPlayground()

    await composerTextarea(wrapper).trigger('keydown', { key: 'Enter' })
    await flushTicks()
    expect(tipVisible('请输入消息内容')).toBe(true)
    expect(sender).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('可发送:hover 不出现原因提示,Enter 正常发送', async () => {
    const { wrapper, sender } = mountPlayground()

    await composerTextarea(wrapper).setValue('你好')
    expect(wrapper.find('.lm-playground__send-btn').classes()).not.toContain(
      'lm-playground__send-btn--disabled',
    )

    await wrapper.find('.lm-playground__send-wrap').trigger('mouseenter')
    await flushTicks()
    expect(tipVisible('请输入消息内容')).toBe(false)

    await composerTextarea(wrapper).trigger('keydown', { key: 'Enter' })
    expect(sender).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })

  it('requireApiKey:Key 列表为空也禁用发送,Enter 提示创建;未开启时空列表可发送', async () => {
    // 开启(租户端):空列表 + 已有输入,按钮仍禁用,Enter 提示创建 Key 且不调用 sender
    const required = mountPlayground({ requireApiKey: true })
    await composerTextarea(required.wrapper).setValue('你好')
    expect(required.wrapper.find('.lm-playground__send-btn').classes()).toContain(
      'lm-playground__send-btn--disabled',
    )

    await composerTextarea(required.wrapper).trigger('keydown', { key: 'Enter' })
    await flushTicks()
    expect(tipVisible('请先创建 API Key')).toBe(true)
    expect(required.sender).not.toHaveBeenCalled()
    required.wrapper.unmount()

    // 未开启(默认,admin token 模式):空列表 + 有输入即可正常发送
    const plain = mountPlayground()
    await composerTextarea(plain.wrapper).setValue('你好')
    expect(plain.wrapper.find('.lm-playground__send-btn').classes()).not.toContain(
      'lm-playground__send-btn--disabled',
    )

    await composerTextarea(plain.wrapper).trigger('keydown', { key: 'Enter' })
    expect(plain.sender).toHaveBeenCalledTimes(1)
    plain.wrapper.unmount()
  })
})

describe('LmPlayground 初始模型选中', () => {
  /**
   * 当前选中模型值。apiKeys 为空时第一个 Select 即「模型」(其后是思考强度);
   * 直接读组件 value prop,绕开 filterable select 的 input 展示差异。
   * 未选中时 LmSelect 会把空值归一化为 null(见 form-fields.test.ts)。
   */
  function selectedModel(wrapper: ReturnType<typeof mount>) {
    return wrapper.findAllComponents({ name: 'Select' })[0].props('value') as string | null
  }

  it('未传 initialModel:默认选中第一个模型', () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'm1', value: 'm1' },
        { label: 'm2', value: 'm2' },
      ],
    })
    expect(selectedModel(wrapper)).toBe('m1')
    wrapper.unmount()
  })

  it('initialModel 匹配选项:优先选中该模型(而非第一个)', () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'm1', value: 'm1' },
        { label: 'm2', value: 'm2' },
      ],
      initialModel: 'm2',
    })
    expect(selectedModel(wrapper)).toBe('m2')
    wrapper.unmount()
  })

  it('模型列表异步加载完成后:选中 initialModel 对应模型', async () => {
    const models = ref<{ label: string; value: string }[]>([])
    const wrapper = mountWithProvider(() =>
      h(LmPlayground, {
        models: models.value,
        sender: vi.fn(async () => {}),
        initialModel: 'm2',
      }),
    )
    await nextTick()
    // 模型列表为空:params.model 为空值,经 LmSelect 归一化为 null 传给内部 select
    expect(selectedModel(wrapper)).toBeNull()

    models.value = [
      { label: 'm1', value: 'm1' },
      { label: 'm2', value: 'm2' },
    ]
    await nextTick()
    expect(selectedModel(wrapper)).toBe('m2')
    wrapper.unmount()
  })

  it('initialModel 不在选项中:回退选第一个', () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'm1', value: 'm1' },
        { label: 'm2', value: 'm2' },
      ],
      initialModel: 'not-exist',
    })
    expect(selectedModel(wrapper)).toBe('m1')
    wrapper.unmount()
  })
})

describe('LmPlayground 必填星号与错误态', () => {
  /** 左侧面板全部 n-select 根节点(顺序:API Key → 模型 → 思考强度)。 */
  function selectNodes(wrapper: ReturnType<typeof mount>) {
    return wrapper.findAll('.lm-playground .n-base-selection')
  }

  it('星号:模型恒必填;API Key 字段展示时(列表非空)同样必填', () => {
    // 无 API Key 字段:第一个 label 是模型,恒带星号
    const plain = mountPlayground()
    const plainLabels = plain.wrapper.findAll('.lm-playground__label')
    expect(plainLabels[0].classes()).toContain('lm-playground__label--required')
    plain.wrapper.unmount()

    // 有 API Key 字段:两个字段都带星号
    const withKeys = mountPlayground({ apiKeys: [{ label: 'k1', value: '1' }], apiKey: null })
    const keyLabels = withKeys.wrapper.findAll('.lm-playground__label')
    expect(keyLabels[0].classes()).toContain('lm-playground__label--required')
    expect(keyLabels[1].classes()).toContain('lm-playground__label--required')
    withKeys.wrapper.unmount()
  })

  it('Enter 被拦:未选 API Key 的 select 变红,已选模型的 select 不红', async () => {
    const { wrapper } = mountPlayground({ apiKeys: [{ label: 'k1', value: '1' }], apiKey: null })
    await composerTextarea(wrapper).setValue('你好')

    await composerTextarea(wrapper).trigger('keydown', { key: 'Enter' })
    await flushTicks()
    const selects = selectNodes(wrapper)
    expect(selects[0].classes()).toContain('n-base-selection--error-status')
    expect(selects[1].classes()).not.toContain('n-base-selection--error-status')
    expect(tipVisible('请先选择 API Key')).toBe(true)

    wrapper.unmount()
  })

  it('点击禁用发送按钮:同样触发红框与原因提示,不调用 sender', async () => {
    const { wrapper, sender } = mountPlayground({ apiKeys: [{ label: 'k1', value: '1' }], apiKey: null })
    await composerTextarea(wrapper).setValue('你好')

    await wrapper.find('.lm-playground__send-btn').trigger('click')
    await flushTicks()
    expect(selectNodes(wrapper)[0].classes()).toContain('n-base-selection--error-status')
    expect(tipVisible('请先选择 API Key')).toBe(true)
    expect(sender).not.toHaveBeenCalled()

    wrapper.unmount()
  })
})

describe('LmPlayground 窄屏(≤767px)参数面板抽屉', () => {
  /** 可控 matchMedia 桩(精确匹配 useBreakpoint 的 MOBILE_QUERY) */
  function mockMatchMedia(matches: boolean) {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: (query: string) => ({
        matches: query === '(max-width: 767px)' && matches,
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => true,
      }),
    })
  }

  it('窄屏渲染「参数」开关,点击展开面板(带 --open 类)与遮罩;点遮罩收起', async () => {
    mockMatchMedia(true)
    const { wrapper } = mountPlayground()

    const toggle = wrapper.find('.lm-playground__panel-toggle')
    expect(toggle.exists()).toBe(true)
    expect(wrapper.find('.lm-playground__panel--open').exists()).toBe(false)

    await toggle.trigger('click')
    expect(wrapper.find('.lm-playground__panel--open').exists()).toBe(true)
    const mask = wrapper.find('.lm-playground__mask')
    expect(mask.exists()).toBe(true)

    await mask.trigger('click')
    expect(wrapper.find('.lm-playground__panel--open').exists()).toBe(false)
    expect(wrapper.find('.lm-playground__mask').exists()).toBe(false)

    wrapper.unmount()
  })

  it('宽屏不渲染「参数」开关,面板始终常驻(无 --open 类)', () => {
    mockMatchMedia(false)
    const { wrapper } = mountPlayground()
    expect(wrapper.find('.lm-playground__panel-toggle').exists()).toBe(false)
    expect(wrapper.find('.lm-playground__panel').exists()).toBe(true)
    expect(wrapper.find('.lm-playground__panel--open').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('LmPlayground 多模态工坊切换与路由自动定位', () => {
  it('resolvePlaygroundMode:精确映射 llm/multimodal/image/stt/tts/embedding/rerank,隐藏 video', () => {
    expect(resolvePlaygroundMode('llm')).toBe('chat')
    expect(resolvePlaygroundMode('multimodal')).toBe('chat')
    expect(resolvePlaygroundMode('image')).toBe('image')
    expect(resolvePlaygroundMode('stt')).toBe('audio')
    expect(resolvePlaygroundMode('tts')).toBe('audio')
    expect(resolvePlaygroundMode('embedding')).toBe('embedding')
    expect(resolvePlaygroundMode('rerank')).toBe('rerank')
    expect(resolvePlaygroundMode('video')).toBeNull()
  })

  it('默认顶栏展示文本对话/图像生成/语音调试/向量调试/重排调试(隐藏视频生成),图像页默认开放图生图/编辑入口', async () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'deepseek-r1', value: 'deepseek-r1', mode: 'chat' },
        { label: 'flux-pro', value: 'flux-pro', mode: 'image' },
        { label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' },
        { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' },
      ],
    })

    // 顶栏不含「视频生成」页签
    const tabNames = wrapper.findAll('.n-tabs-tab').map((el) => el.attributes('data-name'))
    expect(tabNames).toEqual(['chat', 'image', 'audio', 'embedding', 'rerank'])

    await composerTextarea(wrapper).setValue('保留这段草稿')

    // 图像页默认开放「图生图 / 编辑」分段开关与参考底图入口
    await wrapper.find('.n-tabs-tab[data-name="image"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-image-studio').exists()).toBe(true)
    expect(wrapper.find('.lm-image-studio__segment').exists()).toBe(true)
    expect(wrapper.text()).toContain('图生图 / 编辑')

    // 语音调试页渲染三大子能力导航(语音识别 / 语音合成 / 音色上传)与 STT/TTS 模型类别微标
    await wrapper.find('.n-tabs-tab[data-name="audio"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-audio-studio').exists()).toBe(true)
    const subTabLabels = wrapper
      .findAll('.lm-audio-studio__subtab-text')
      .map((el) => el.text().trim())
    expect(subTabLabels).toEqual(['语音识别', '语音合成', '音色上传'])
    const subTabTags = wrapper
      .findAll('.lm-audio-studio__subtab-tag')
      .map((el) => el.text().trim())
    expect(subTabTags).toEqual(['STT', 'TTS', 'TTS'])

    // 切回对话保留原输入
    await wrapper.find('.n-tabs-tab[data-name="chat"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-chat-studio').exists()).toBe(true)
    expect((composerTextarea(wrapper).element as HTMLTextAreaElement).value).toBe('保留这段草稿')

    wrapper.unmount()
  })

  it('显式传 enableImageEdit=false 时隐藏图生图/编辑入口', async () => {
    const { wrapper } = mountPlayground({
      enableImageEdit: false,
      models: [{ label: 'flux-pro', value: 'flux-pro', mode: 'image' }],
      mode: 'image',
    })
    await flushTicks()
    expect(wrapper.find('.lm-image-studio').exists()).toBe(true)
    expect(wrapper.find('.lm-image-studio__segment').exists()).toBe(false)
    wrapper.unmount()
  })

  it('语音调试查看请求代码抽屉随子能力与合成方式实时同步(音色上传为单步 multipart)', async () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'gpt-4o-transcribe', value: 'gpt-4o-transcribe', mode: 'audio', modelType: 'stt' },
        { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' },
      ],
      mode: 'audio',
    })
    await flushTicks()

    await wrapper.find('.lm-playground__code-btn').trigger('click')
    await flushTicks()
    const drawerText = () => document.querySelector('.lm-code-drawer')?.textContent ?? ''
    expect(drawerText()).toContain('/audio/transcriptions')

    await wrapper.find('.lm-audio-studio__subtab[data-submode="tts"]').trigger('click')
    await flushTicks()
    expect(drawerText()).toContain('/audio/speech')

    await wrapper.find('.lm-audio-studio__mini-btn[data-synthesis-mode="voice-design"]').trigger('click')
    await flushTicks()
    expect(drawerText()).toContain('/audio/speech')
    expect(drawerText()).toContain('VoiceDesign')

    await wrapper.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').trigger('click')
    await flushTicks()
    expect(drawerText()).toContain('/audio/voices')
    expect(drawerText()).toContain('audio_sample')
    expect(drawerText()).not.toContain('/audio/speech')
    expect(drawerText()).not.toContain('/audio/voices/clone')

    wrapper.unmount()
  })

  it('语音调试能力切签融合进右栏顶栏且无模型时仍可切换,音色上传参考槽在左栏,TTS 渲染自研音频条', async () => {
    const audioSender = {
      transcribe: vi.fn(),
      synthesize: vi.fn(async () => ({
        audioUrl: 'blob:tts-preview',
        audioSizeBytes: 12345,
        isManagedBlobUrl: false,
        requestId: 'req-tts-1',
        rawResponse: { ok: true },
      })),
      cloneVoice: vi.fn(),
      listVoices: vi.fn(async () => ({ voices: ['alloy'], uploadedVoices: [] })),
      voiceCapabilities: { canQueryPresets: true, canDelete: true },
    }

    const { wrapper } = mountPlayground({
      models: [{ label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' }],
      mode: 'audio',
      audioSender,
      codeBaseUrl: 'http://192.0.2.10:3000/v1',
    })
    await flushTicks()

    // 无独立二级导航条，3 项极简切签原位融合在右侧 4rem 顶栏中，左栏首行直接是纯参数
    expect(wrapper.find('.lm-audio-studio__subbar').exists()).toBe(false)
    expect(wrapper.findAll('.lm-audio-studio__header .lm-audio-studio__subtab')).toHaveLength(3)
    expect(wrapper.findAll('.lm-playground__panel .lm-audio-studio__subtab')).toHaveLength(0)

    // 切到无模型的语音识别子能力，能力选择器按钮仍保持可点击切换
    await wrapper.find('.lm-audio-studio__subtab[data-submode="asr"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    expect(wrapper.find('.lm-audio-studio__hero-title').text()).toBe('暂无已发布的语音识别 (STT) 模型')
    // 语音识别侧栏含 转写/翻译为英文 任务切换与流式开关
    expect(wrapper.find('.lm-playground__panel').text()).toContain('翻译为英文')
    expect(wrapper.find('.lm-playground__panel').text()).toContain('流式输出 (stream)')
    const ttsTab = wrapper.find('.lm-audio-studio__subtab[data-submode="tts"]')
    expect((ttsTab.element as HTMLButtonElement).disabled).toBe(false)

    // 切回语音合成并执行一次合成：渲染自研主题联动 AudioPlayerBar，不再裸用原生 controls
    await ttsTab.trigger('click')
    await flushTicks()
    expect(wrapper.find('.lm-playground__panel').text()).toContain('传输方式')
    expect(wrapper.find('.lm-audio-studio__voice-head-ops').exists()).toBe(true)
    expect(wrapper.find('.lm-playground__panel').text()).toContain('合成方式')
    await wrapper.find('.lm-audio-studio__input textarea').setValue('测试自研播放器')
    await wrapper.find('.lm-audio-studio__action-btn').trigger('click')
    await flushTicks()
    expect(audioSender.synthesize).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.lm-audio-player').exists()).toBe(true)
    expect(wrapper.find('audio[controls]').exists()).toBe(false)

    // 切到文字描述合成方式：快捷声线标签与高级设置均默认折叠(箭头朝右)，点击展开后切换为「收起」且箭头朝下
    await wrapper.find('.lm-audio-studio__mini-btn[data-synthesis-mode="voice-design"]').trigger('click')
    await nextTick()
    const traitsTrigger = wrapper.find('.lm-audio-studio__collapse-trigger')
    expect(traitsTrigger.text()).toContain('快捷声线标签')
    expect(traitsTrigger.attributes('aria-expanded')).toBe('false')
    expect(traitsTrigger.find('.lm-audio-studio__collapse-arrow').classes()).toContain(
      'lm-audio-studio__collapse-arrow--collapsed',
    )
    expect(wrapper.find('.lm-audio-studio__collapse-body').exists()).toBe(false)
    await traitsTrigger.trigger('click')
    await nextTick()
    expect(traitsTrigger.text()).toBe('收起')
    expect(traitsTrigger.attributes('aria-expanded')).toBe('true')
    expect(traitsTrigger.find('.lm-audio-studio__collapse-arrow').classes()).not.toContain(
      'lm-audio-studio__collapse-arrow--collapsed',
    )
    expect(wrapper.find('.lm-audio-studio__collapse-body').exists()).toBe(true)

    const advancedTrigger = wrapper.find('.lm-audio-studio__advanced-trigger')
    expect(advancedTrigger.text()).toBe('高级设置')
    expect(advancedTrigger.attributes('aria-expanded')).toBe('false')
    expect(advancedTrigger.find('.lm-audio-studio__collapse-arrow').classes()).toContain(
      'lm-audio-studio__collapse-arrow--collapsed',
    )
    await advancedTrigger.trigger('click')
    await nextTick()
    expect(advancedTrigger.text()).toBe('收起')
    expect(advancedTrigger.attributes('aria-expanded')).toBe('true')
    expect(advancedTrigger.find('.lm-audio-studio__collapse-arrow').classes()).not.toContain(
      'lm-audio-studio__collapse-arrow--collapsed',
    )

    // 切到音色上传：参考人声上传槽位于左侧参数面板内
    await wrapper.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__panel .lm-audio-slot').exists()).toBe(true)

    wrapper.unmount()
  })

  it('语音调试子页签内联展示 STT/TTS 微标并与左栏推理模型类别徽标联动', async () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' },
        { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' },
      ],
      mode: 'audio',
    })
    await flushTicks()

    const cases: Array<{ subMode: string; category: 'STT' | 'TTS'; mod: 'stt' | 'tts' }> = [
      { subMode: 'asr', category: 'STT', mod: 'stt' },
      { subMode: 'tts', category: 'TTS', mod: 'tts' },
      { subMode: 'voice-clone', category: 'TTS', mod: 'tts' },
    ]

    for (const item of cases) {
      await wrapper.find(`.lm-audio-studio__subtab[data-submode="${item.subMode}"]`).trigger('click')
      await nextTick()

      // 仅当前激活页签的微标带激活态，且归属类与文案准确
      const activeTags = wrapper.findAll('.lm-audio-studio__subtab-tag--active')
      expect(activeTags).toHaveLength(1)
      expect(activeTags[0].text().trim()).toBe(item.category)
      expect(activeTags[0].classes()).toContain(`lm-audio-studio__subtab-tag--${item.mod}`)

      // 左侧「推理模型」行联动徽标同步更新
      const modelBadge = wrapper.find('.lm-audio-studio__model-badge')
      expect(modelBadge.exists()).toBe(true)
      expect(modelBadge.text().trim()).toBe(`${item.category} 模型`)
      expect(modelBadge.classes()).toContain(`lm-audio-studio__model-badge--${item.mod}`)
    }

    wrapper.unmount()
  })

  it('audioSubModeKey: 记住上次退出的语音子页面,重进且模型异步到达后不覆盖,但显式 initialModel 优先', async () => {
    const storageKey = 'llmpod:test:playground:audio-sub-mode-ui'
    localStorage.removeItem(storageKey)

    const first = mountPlayground({
      mode: 'audio',
      audioSubModeKey: storageKey,
      models: [{ label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' }],
    })
    await flushTicks()

    // 切换到音色复刻并卸载，验证持久化写入
    await first.wrapper.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').trigger('click')
    await nextTick()
    expect(localStorage.getItem(storageKey)).toBe('voice-clone')
    first.wrapper.unmount()

    // 再次进入（模拟模型列表初始为空、随后异步加载 STT 模型）：保持记忆的音色复刻子页，不被 STT 默认规则覆盖
    const asyncModels = ref<Array<{ label: string; value: string; mode: 'audio'; modelType: string }>>([])
    const second = mountWithProvider(() =>
      h(LmPlayground, {
        mode: 'audio',
        audioSubModeKey: storageKey,
        models: asyncModels.value,
        sender: vi.fn(async () => {}),
      }),
    )
    await flushTicks()
    expect(
      second.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')

    asyncModels.value = [{ label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' }]
    await flushTicks()
    expect(
      second.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')
    second.unmount()

    // 显式携带 initialModel 跳转时优先定位对应模型能力（STT -> asr）
    const deepLink = mountPlayground({
      mode: 'audio',
      audioSubModeKey: storageKey,
      initialModel: 'whisper-v3',
      models: [{ label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' }],
    })
    await flushTicks()
    expect(
      deepLink.wrapper.find('.lm-audio-studio__subtab[data-submode="asr"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')
    deepLink.wrapper.unmount()

    // 旧值 voice-design 映射到 tts,且延迟到达的 STT 模型不能抢回页签
    localStorage.setItem(storageKey, 'voice-design')
    const legacyModels = ref<Array<{ label: string; value: string; mode: 'audio'; modelType: string }>>([])
    const legacy = mountWithProvider(() =>
      h(LmPlayground, {
        mode: 'audio',
        audioSubModeKey: storageKey,
        models: legacyModels.value,
        sender: vi.fn(async () => {}),
      }),
    )
    await flushTicks()
    expect(
      legacy.find('.lm-audio-studio__subtab[data-submode="tts"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')
    legacyModels.value = [{ label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' }]
    await flushTicks()
    expect(
      legacy.find('.lm-audio-studio__subtab[data-submode="tts"]').classes(),
    ).toContain('lm-audio-studio__subtab--active')
    legacy.unmount()

    localStorage.removeItem(storageKey)
  })

  it('显式开启 video 模态时保留视频工坊兼容能力', async () => {
    const { wrapper } = mountPlayground({
      modes: ['chat', 'image', 'audio', 'video'],
      models: [
        { label: 'deepseek-r1', value: 'deepseek-r1', mode: 'chat' },
        { label: 'wan2.2', value: 'wan2.2', mode: 'video' },
      ],
    })

    await wrapper.find('.n-tabs-tab[data-name="video"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-video-studio').exists()).toBe(true)

    wrapper.unmount()
  })

  it('initialModel 指向图像模型时自动切入图像工坊并选中该模型', async () => {
    const { wrapper } = mountPlayground({
      models: [
        { label: 'deepseek-r1', value: 'deepseek-r1', mode: 'chat' },
        { label: 'flux-pro', value: 'flux-pro', mode: 'image' },
      ],
      initialModel: 'flux-pro',
    })
    await nextTick()

    expect(wrapper.find('.lm-image-studio').exists()).toBe(true)
    const select = wrapper.findComponent({ name: 'Select' })
    expect(select.props('value')).toBe('flux-pro')

    wrapper.unmount()
  })

  it('图像与视频工坊(有模型):展示单行 4 个冒烟测试 Chips,点击填入提示词并高亮选中态,且视频分辨率联动一致', async () => {
    const { wrapper } = mountPlayground({
      modes: ['chat', 'image', 'audio', 'video'],
      models: [
        { label: 'flux-pro', value: 'flux-pro', mode: 'image', healthStatus: 'healthy', framework: 'ComfyUI' },
        { label: 'wan2.2', value: 'wan2.2', mode: 'video', healthStatus: 'healthy', framework: 'Diffusers' },
      ],
    })

    await wrapper.find('.n-tabs-tab[data-name="image"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-image-studio__header-title').text()).toBe('调试输出 / 生成记录')
    expect(wrapper.find('.lm-image-studio__badge').text()).toBe('0')
    expect(wrapper.find('.lm-image-studio__summary').exists()).toBe(false)
    const imageChips = wrapper.findAll('.lm-image-studio__smoke-chip')
    expect(imageChips).toHaveLength(4)
    await imageChips[1].trigger('click')
    await nextTick()
    expect(imageChips[1].classes()).toContain('lm-image-studio__smoke-chip--active')

    await wrapper.find('.n-tabs-tab[data-name="video"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-video-studio__header-title').text()).toBe('异步任务队列')
    expect(wrapper.find('.lm-video-studio__badge').text()).toBe('0')
    expect(wrapper.find('.lm-video-studio__summary').exists()).toBe(false)
    // 默认 1080p + 16:9 回显 1920x1080,不再出现 1280x720 穿帮
    expect(wrapper.find('.lm-video-studio .lm-playground__value').text()).toBe('1920x1080')
    const videoChips = wrapper.findAll('.lm-video-studio__smoke-chip')
    expect(videoChips).toHaveLength(4)
    await videoChips[3].trigger('click')
    await nextTick()
    expect(videoChips[3].classes()).toContain('lm-video-studio__smoke-chip--active')

    wrapper.unmount()
  })

  it('无可用图像/语音/视频模型时:隐藏冒烟测试 Chips,左侧参数栏保持可交互,底部输入框仍禁用', async () => {
    const { wrapper } = mountPlayground({
      modes: ['chat', 'image', 'audio', 'video'],
      models: [{ label: 'deepseek-r1', value: 'deepseek-r1', mode: 'chat' }],
    })

    await wrapper.find('.n-tabs-tab[data-name="image"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-image-studio__smoke-bar').exists()).toBe(false)
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    expect(wrapper.find('.lm-image-studio__composer-box--disabled').exists()).toBe(true)
    expect(wrapper.find('.lm-image-studio__hero-svg').exists()).toBe(true)
    expect(wrapper.find('.lm-image-studio__hero-title').text()).toBe('暂无已发布的图像生成模型')
    expect(wrapper.find('.lm-image-studio__hero-desc').exists()).toBe(false)

    // 图像：无模型时仍可切换图生图、调整生成张数并重置回默认值
    const i2iBtn = wrapper
      .findAll('.lm-image-studio__segment-btn')
      .find((btn) => btn.text().trim() === '图生图 / 编辑')
    expect(i2iBtn).toBeTruthy()
    await i2iBtn!.trigger('click')
    expect(i2iBtn!.classes()).toContain('lm-image-studio__segment-btn--active')
    expect(wrapper.find('.lm-image-studio__ref-add').exists()).toBe(true)
    expect(wrapper.find('.lm-image-studio__ref-add').classes()).not.toContain(
      'lm-upload-slot--disabled',
    )
    // 空态参考图上传槽占满整行，上传后展示缩略图并退出整行态
    expect(wrapper.find('.lm-image-studio__ref-add').classes()).toContain(
      'lm-image-studio__ref-add--full',
    )
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-ref-1')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    try {
      const fileInput = wrapper.find('.lm-image-studio__ref-add input[type="file"]')
      const file = new File(['png'], 'ref.png', { type: 'image/png' })
      Object.defineProperty(fileInput.element, 'files', {
        value: [file],
        configurable: true,
      })
      await fileInput.trigger('change')
      await nextTick()
      expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(1)
      expect(wrapper.find('.lm-image-studio__ref-add').classes()).not.toContain(
        'lm-image-studio__ref-add--full',
      )
      // 标题行直接提供明确的「清空」按钮，不再额外渲染冗余文字提示行
      expect(wrapper.find('.lm-image-studio__ref-hint').exists()).toBe(false)
      expect(wrapper.find('.lm-image-studio__ref-add .lm-upload-slot__sub').exists()).toBe(false)
      const clearRefBtn = wrapper.find('.lm-image-studio__ref-clear')
      expect(clearRefBtn.exists()).toBe(true)
      expect(clearRefBtn.text().trim()).toBe('清空')
      await clearRefBtn.trigger('click')
      await nextTick()
      expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(0)
      expect(wrapper.find('.lm-image-studio__ref-add').classes()).toContain(
        'lm-image-studio__ref-add--full',
      )
      expect(wrapper.find('.lm-image-studio__ref-clear').exists()).toBe(false)

      // 再次上传以便后续验证重置参数清空参考图
      await fileInput.trigger('change')
      await nextTick()
      expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(1)
    } finally {
      createSpy.mockRestore()
      revokeSpy.mockRestore()
    }

    const imageCountBtn = (label: string) =>
      wrapper.findAll('.lm-image-studio__mini-btn').find((btn) => btn.text().trim() === label)
    await imageCountBtn('1 张')!.trigger('click')
    expect(imageCountBtn('1 张')!.classes()).toContain('lm-image-studio__mini-btn--active')

    await wrapper.find('.lm-playground__panel-head button').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-image-studio__segment-btn--active').text().trim()).toBe('文生图')
    expect(imageCountBtn('2 张')!.classes()).toContain('lm-image-studio__mini-btn--active')
    expect(imageCountBtn('1 张')!.classes()).not.toContain('lm-image-studio__mini-btn--active')

    // 重置参数清空参考图，重新切回图生图时上传槽恢复整行空态
    const i2iBtnAfterReset = wrapper
      .findAll('.lm-image-studio__segment-btn')
      .find((btn) => btn.text().trim() === '图生图 / 编辑')
    await i2iBtnAfterReset!.trigger('click')
    await nextTick()
    expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(0)
    expect(wrapper.find('.lm-image-studio__ref-add').classes()).toContain(
      'lm-image-studio__ref-add--full',
    )

    await wrapper.find('.n-tabs-tab[data-name="audio"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    expect(wrapper.find('.lm-audio-studio__hero-title').text()).toBe('暂无已发布的语音识别 (STT) 模型')

    // 语音识别：无 STT 模型时仍可切换任务类型并重置回转写
    const asrTaskBtn = (label: string) =>
      wrapper.findAll('.lm-audio-studio__mini-btn').find((btn) => btn.text().trim() === label)
    await asrTaskBtn('翻译为英文')!.trigger('click')
    expect(asrTaskBtn('翻译为英文')!.classes()).toContain('lm-audio-studio__mini-btn--active')
    await wrapper.find('.lm-playground__panel-head button').trigger('click')
    await nextTick()
    expect(asrTaskBtn('转写')!.classes()).toContain('lm-audio-studio__mini-btn--active')
    expect(asrTaskBtn('翻译为英文')!.classes()).not.toContain(
      'lm-audio-studio__mini-btn--active',
    )

    // 语音合成：语速预设芯片可点击
    await wrapper.find('.lm-audio-studio__subtab[data-submode="tts"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    const speedChip = wrapper
      .findAll('.lm-audio-studio__speed-chips .lm-audio-studio__chip-btn')
      .find((btn) => btn.text().trim() === '1.25x')
    expect(speedChip).toBeTruthy()
    expect((speedChip!.element as HTMLButtonElement).disabled).toBe(false)
    await speedChip!.trigger('click')
    expect(speedChip!.classes()).toContain('lm-audio-studio__chip-btn--active')

    // 语音合成文字描述方式：展开快捷声线标签后特征芯片可点击
    await wrapper.find('.lm-audio-studio__mini-btn[data-synthesis-mode="voice-design"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    await wrapper.find('.lm-audio-studio__collapse-trigger').trigger('click')
    await nextTick()
    const traitChip = wrapper.find('.lm-audio-studio__trait-chips .lm-audio-studio__chip-btn')
    expect(traitChip.exists()).toBe(true)
    expect((traitChip.element as HTMLButtonElement).disabled).toBe(false)
    await traitChip.trigger('click')
    expect(traitChip.classes()).toContain('lm-audio-studio__chip-btn--active')

    // 音色上传：参考音频上传槽不处于禁用态
    await wrapper.find('.lm-audio-studio__subtab[data-submode="voice-clone"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    expect(wrapper.find('.lm-audio-slot').exists()).toBe(true)
    expect(wrapper.find('.lm-audio-slot--disabled').exists()).toBe(false)

    await wrapper.find('.n-tabs-tab[data-name="video"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-video-studio__smoke-bar').exists()).toBe(false)
    expect(wrapper.find('.lm-playground__panel--disabled').exists()).toBe(false)
    expect(wrapper.find('.lm-video-studio__composer-box--disabled').exists()).toBe(true)
    expect(wrapper.find('.lm-video-studio__hero-svg').exists()).toBe(true)
    expect(wrapper.find('.lm-video-studio__hero-title').text()).toBe('暂无已发布的视频生成模型')
    expect(wrapper.find('.lm-video-studio__hero-desc').exists()).toBe(false)

    // 视频：无模型时仍可切换图生视频与分辨率，并重置回默认 1080p
    const i2vBtn = wrapper
      .findAll('.lm-video-studio__segment-btn')
      .find((btn) => btn.text().trim() === '图生视频')
    expect(i2vBtn).toBeTruthy()
    await i2vBtn!.trigger('click')
    expect(i2vBtn!.classes()).toContain('lm-video-studio__segment-btn--active')
    expect(wrapper.findAll('.lm-video-studio__frames .lm-upload-slot')).toHaveLength(2)
    expect(wrapper.find('.lm-video-studio__frames .lm-upload-slot--disabled').exists()).toBe(false)

    const videoMiniBtn = (label: string) =>
      wrapper.findAll('.lm-video-studio__mini-btn').find((btn) => btn.text().trim() === label)
    await videoMiniBtn('720p')!.trigger('click')
    expect(wrapper.find('.lm-video-studio .lm-playground__value').text()).toBe('1280x720')
    expect(videoMiniBtn('720p')!.classes()).toContain('lm-video-studio__mini-btn--active')
    await wrapper.find('.lm-playground__panel-head button').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-video-studio .lm-playground__value').text()).toBe('1920x1080')
    expect(videoMiniBtn('1080p')!.classes()).toContain('lm-video-studio__mini-btn--active')

    wrapper.unmount()
  })

  it('查看请求代码抽屉随左侧参数与提示词修改实时同步,并包含 JSON Payload', async () => {
    const { wrapper } = mountPlayground({
      modes: ['chat', 'image', 'audio', 'video'],
      models: [{ label: 'wan2.2', value: 'wan2.2', mode: 'video', healthStatus: 'healthy' }],
      mode: 'video',
    })
    await flushTicks()

    expect(wrapper.find('.lm-playground__code-btn').text()).toContain('查看请求代码')
    await wrapper.find('.lm-playground__code-btn').trigger('click')
    await flushTicks()

    // 抽屉传送至 body,检查默认 1080p -> 1920x1080 已映射进请求代码
    const drawerText = () => document.querySelector('.lm-code-drawer')?.textContent ?? ''
    expect(drawerText()).toContain('1920x1080')
    expect(drawerText()).toContain('JSON Payload')

    // 切换左侧分辨率到 720p 并修改提示词,抽屉代码毫秒级实时同步
    const resButtons = wrapper.findAll('.lm-video-studio__mini-btn')
    const btn720 = resButtons.find((btn) => btn.text().trim() === '720p')
    expect(btn720).toBeTruthy()
    await btn720!.trigger('click')
    await wrapper.find('.lm-video-studio__input textarea').setValue('实时联动测试脚本')
    await flushTicks()

    expect(drawerText()).toContain('1280x720')
    expect(drawerText()).toContain('实时联动测试脚本')

    wrapper.unmount()
  })

  it('图像结果卡片以纯图片为主、细节与操作收纳在详情弹窗,视频失败队列支持展开堆栈与一键重试', async () => {
    const imageSender = vi.fn(async ({ onMeta }) => {
      onMeta?.({
        requestId: 'req-img-tele',
        seed: '667788',
        rawResponse: { request_id: 'req-img-tele', seed: 667788, data: [{ url: 'https://img/a.png' }] },
      })
      return [{ id: 'img-a', url: 'https://img/a.png' }]
    })

    let videoCalls = 0
    const videoSender = vi.fn(async () => {
      videoCalls += 1
      if (videoCalls === 1) {
        const err = new Error('模型推理超时') as Error & {
          status?: number
          code?: string
          error?: { message: string; code: string }
        }
        err.status = 504
        err.code = 'inference_timeout'
        err.error = { message: '模型推理超时', code: 'inference_timeout' }
        throw err
      }
      return {
        remoteId: 'job-ok-2',
        videoUrl: 'https://vid/ok.mp4',
        rawResponse: { id: 'job-ok-2', status: 'completed' },
      }
    })

    const { wrapper } = mountPlayground({
      modes: ['chat', 'image', 'audio', 'video'],
      models: [
        { label: 'flux-pro', value: 'flux-pro', mode: 'image', healthStatus: 'healthy' },
        { label: 'wan2.2', value: 'wan2.2', mode: 'video', healthStatus: 'healthy' },
      ],
      imageSender,
      videoSender,
    })
    await wrapper.find('.n-tabs-tab[data-name="image"]').trigger('click')
    await flushTicks()

    await wrapper.find('.lm-image-studio__input textarea').setValue('人像细节验证')
    await wrapper.find('.lm-image-studio__gen-btn').trigger('click')
    await flushTicks()

    // 卡片外层以纯图片为主:不外显提示词/类型/耗时/遥测栏/分辨率角标
    const batchCard = wrapper.find('.lm-image-batch')
    expect(batchCard.exists()).toBe(true)
    expect(batchCard.find('.lm-image-batch__head').exists()).toBe(false)
    expect(batchCard.find('.lm-image-batch__telemetry').exists()).toBe(false)
    expect(batchCard.find('.lm-image-card__size').exists()).toBe(false)
    expect(batchCard.text()).not.toContain('人像细节验证')
    expect(batchCard.text()).not.toContain('667788')
    expect(batchCard.text()).not.toContain('req-img-tele')
    expect(batchCard.find('.lm-image-card__img').attributes('src')).toBe('https://img/a.png')

    // 点击图片进入结果详情弹窗:全部参数、遥测指标与操作按钮集中在此展示
    await wrapper.find('.lm-image-card').trigger('click')
    await flushTicks()
    const detailText = document.querySelector('.lm-lightbox')?.textContent ?? ''
    expect(detailText).toContain('人像细节验证')
    expect(detailText).toContain('flux-pro')
    expect(detailText).toContain('文生图')
    expect(detailText).toContain('高清')
    expect(detailText).toContain('1536x1024')
    expect(detailText).toContain('667788')
    expect(detailText).toContain('req-img-tele')
    expect(detailText).toContain('复用参数重跑')
    expect(detailText).toContain('完整 JSON')

    // 从详情弹窗可直接打开完整 JSON 响应抽屉
    const jsonBtn = document.querySelector<HTMLButtonElement>(
      '.lm-lightbox__actions button[aria-label="查看完整 JSON 响应"]',
    )
    expect(jsonBtn).not.toBeNull()
    jsonBtn!.click()
    await flushTicks()
    expect(document.querySelector('.lm-json-drawer')?.textContent ?? '').toContain('req-img-tele')

    // 切到视频工坊触发失败 -> 展开堆栈 -> 一键重试成功
    await wrapper.find('.n-tabs-tab[data-name="video"]').trigger('click')
    await flushTicks()
    await wrapper.find('.lm-video-studio__input textarea').setValue('航拍大场景测试')
    await wrapper.find('.lm-video-studio__gen-btn').trigger('click')
    await flushTicks()

    expect(wrapper.find('.lm-video-task__error-msg').text()).toBe('模型推理超时')
    expect(wrapper.find('.lm-video-task__error-tags').text()).toContain('HTTP 504')
    expect(wrapper.find('.lm-video-task__error-tags').text()).toContain('inference_timeout')

    const expandBtn = wrapper
      .findAll('.lm-video-task__error-actions button')
      .find((btn) => btn.text().includes('展开报错堆栈'))
    expect(expandBtn).toBeTruthy()
    await expandBtn!.trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-video-task__stack-pre').text()).toContain('模型推理超时')

    const retryBtn = wrapper
      .findAll('.lm-video-task__error-actions button')
      .find((btn) => btn.text().includes('一键重试'))
    expect(retryBtn).toBeTruthy()
    await retryBtn!.trigger('click')
    await flushTicks()

    expect(videoSender).toHaveBeenCalledTimes(2)
    expect(wrapper.findAll('.lm-video-task')).toHaveLength(2)
    expect(wrapper.find('.lm-video-task__video').exists()).toBe(true)

    wrapper.unmount()
  })

  it('切页签按方向切换过渡动画名:向右为 lm-mode-next,向左为 lm-mode-prev', async () => {
    const { wrapper } = mountPlayground()

    const transition = () =>
      wrapper
        .findAllComponents({ name: 'Transition' })
        .find((item) => item.props('mode') === 'out-in')
    await wrapper.find('.n-tabs-tab[data-name="image"]').trigger('click')
    await nextTick()
    expect(transition()?.props('name')).toBe('lm-mode-next')

    await wrapper.find('.n-tabs-tab[data-name="audio"]').trigger('click')
    await nextTick()
    expect(transition()?.props('name')).toBe('lm-mode-next')

    await wrapper.find('.n-tabs-tab[data-name="chat"]').trigger('click')
    await nextTick()
    expect(transition()?.props('name')).toBe('lm-mode-prev')

    wrapper.unmount()
  })

  it('视频后台轮询提示不在顶栏常驻，仅在任务生成过程中于进度面板内展示', async () => {
    let resolveVideo!: (res: { remoteId: string; videoUrl: string }) => void
    const videoSender = vi.fn(
      () =>
        new Promise<{ remoteId: string; videoUrl: string }>((resolve) => {
          resolveVideo = resolve
        }),
    )

    const { wrapper } = mountPlayground({
      modes: ['chat', 'image', 'audio', 'video'],
      models: [{ label: 'wan2.2', value: 'wan2.2', mode: 'video', healthStatus: 'healthy' }],
      mode: 'video',
      videoSender,
    })
    await flushTicks()

    // 空闲态：顶栏不展示静态提示，进度提示也不存在
    expect(wrapper.find('.lm-video-studio__header-hint').exists()).toBe(false)
    expect(wrapper.find('.lm-video-studio__header').text()).not.toContain('切页不中断渲染')
    expect(wrapper.find('.lm-video-task__progress-hint').exists()).toBe(false)

    // 提交进入生成过程（queued/running）：进度面板内展示后台轮询提示
    await wrapper.find('.lm-video-studio__input textarea').setValue('海浪拍打礁石')
    await wrapper.find('.lm-video-studio__gen-btn').trigger('click')
    await flushTicks()

    const progressHint = wrapper.find('.lm-video-task__progress-hint')
    expect(progressHint.exists()).toBe(true)
    expect(progressHint.text()).toContain('不会中断推理进度')

    // 生成完成：进度面板连同提示一起收起
    resolveVideo({ remoteId: 'job-done-1', videoUrl: 'https://vid/done.mp4' })
    await flushTicks()
    expect(wrapper.find('.lm-video-task__progress-hint').exists()).toBe(false)
    expect(wrapper.find('.lm-video-task__video').exists()).toBe(true)

    wrapper.unmount()
  })

  it('对话区交互增强:上滑浮现回到底部按钮、嵌套拖拽不闪烁、支持点击按钮上传图片', async () => {
    const { wrapper } = mountPlayground()

    // 1) 上滑距底 >= 60px 时展示「回到底部」浮动按钮,点击后隐藏
    const scrollContainer = wrapper.find('.lm-playground__messages .n-scrollbar-container')
    expect(wrapper.find('.lm-playground__scroll-bottom').exists()).toBe(false)
    Object.defineProperty(scrollContainer.element, 'scrollHeight', { value: 2000, configurable: true })
    Object.defineProperty(scrollContainer.element, 'clientHeight', { value: 400, configurable: true })
    Object.defineProperty(scrollContainer.element, 'scrollTop', {
      value: 200,
      writable: true,
      configurable: true,
    })
    await scrollContainer.trigger('scroll')
    await nextTick()
    const bottomBtn = wrapper.find('.lm-playground__scroll-bottom')
    expect(bottomBtn.exists()).toBe(true)
    await bottomBtn.trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-playground__scroll-bottom').exists()).toBe(false)

    // 2) 嵌套 dragenter/dragleave 计数防闪烁
    const chatSection = wrapper.find('.lm-playground__chat')
    await chatSection.trigger('dragenter')
    await chatSection.trigger('dragenter')
    expect(chatSection.classes()).toContain('lm-playground__chat--dragging')
    await chatSection.trigger('dragleave')
    expect(chatSection.classes()).toContain('lm-playground__chat--dragging')
    await chatSection.trigger('dragleave')
    expect(chatSection.classes()).not.toContain('lm-playground__chat--dragging')

    // 3) 上传图片按钮存在且点击触发隐藏 file input
    const uploadBtn = wrapper.find('.lm-playground__upload-btn')
    expect(uploadBtn.exists()).toBe(true)
    const fileInput = wrapper.find<HTMLInputElement>('.lm-playground__file-input')
    const clickSpy = vi.spyOn(fileInput.element, 'click')
    await uploadBtn.trigger('click')
    expect(clickSpy).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })
})

describe('LmPlayground 请求代码抽屉桌面自适应宽度与拖拽', () => {
  /** 长中文提示词:与真实图片 / TTS 代码片段同样会产生超宽单行,用于触发自适应扩宽。 */
  const longPrompt = '请帮我分析一下这张图片中的全部细节，并给出专业摄影风格建议。'.repeat(3)

  /** 可控 matchMedia 桩(与 useBreakpoint 的 MOBILE_QUERY 保持一致)。 */
  function mockMatchMedia(matches: boolean) {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: (query: string) => ({
        matches: query === '(max-width: 767px)' && matches,
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => true,
      }),
    })
  }

  function setViewportWidth(width: number) {
    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      writable: true,
      value: width,
    })
  }

  function restoreWindow(originalWidth: number, originalMatchMedia: typeof window.matchMedia) {
    setViewportWidth(originalWidth)
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: originalMatchMedia,
    })
  }

  /** 打开请求代码抽屉并等待传送至 body 的 drawer DOM 渲染完成。 */
  async function openCodeDrawer(wrapper: ReturnType<typeof mount>, prompt: string) {
    await composerTextarea(wrapper).setValue(prompt)
    await flushTicks()
    await wrapper.find('.lm-playground__code-btn').trigger('click')
    await flushTicks()
  }

  function codeDrawerElement() {
    return document.querySelector<HTMLElement>('.lm-code-drawer')
  }

  function codeDrawerWidthValue() {
    const el = codeDrawerElement()
    if (!el) return ''
    return getComputedStyle(el).width || el.style.width
  }

  function codeDrawerWidthPx() {
    return Number.parseFloat(codeDrawerWidthValue())
  }

  /** 从 LmPlayground 传入抽屉的 snapshot 中取出所有变体代码,用于独立复算期望宽度。 */
  function snapshotCodeTexts(wrapper: ReturnType<typeof mount>) {
    const snapshot = wrapper.findComponent(CodePreviewModal).props('snapshot') as PlaygroundCodeSnapshot
    return snapshot.variants?.length ? snapshot.variants.map((item) => item.code) : [snapshot.code]
  }

  it('宽屏桌面(1920):长提示词自动扩宽并渲染拖拽手柄', async () => {
    const originalWidth = window.innerWidth
    const originalMatchMedia = window.matchMedia
    try {
      setViewportWidth(1920)
      mockMatchMedia(false)
      const { wrapper } = mountPlayground()
      await openCodeDrawer(wrapper, longPrompt)

      const expectedWidth = resolveCodeDrawerAutoWidth(snapshotCodeTexts(wrapper), 1920)
      expect(expectedWidth).toBeGreaterThan(580)
      expect(codeDrawerElement()).not.toBeNull()
      expect(codeDrawerWidthPx()).toBe(expectedWidth)
      expect(codeDrawerWidthPx()).toBeGreaterThan(580)
      expect(document.querySelector('.n-drawer__resize-trigger')).not.toBeNull()

      wrapper.unmount()
    } finally {
      restoreWindow(originalWidth, originalMatchMedia)
    }
  })

  it('窗口 resize 到 1280:抽屉宽度随视口收窄并保留左侧参数面板', async () => {
    const originalWidth = window.innerWidth
    const originalMatchMedia = window.matchMedia
    try {
      setViewportWidth(1920)
      mockMatchMedia(false)
      const { wrapper } = mountPlayground()
      await openCodeDrawer(wrapper, longPrompt)
      expect(codeDrawerWidthPx()).toBeGreaterThan(740)

      setViewportWidth(1280)
      window.dispatchEvent(new Event('resize'))
      await flushTicks()

      const expectedWidth = resolveCodeDrawerAutoWidth(snapshotCodeTexts(wrapper), 1280)
      expect(expectedWidth).toBe(740)
      expect(codeDrawerWidthPx()).toBe(expectedWidth)
      expect(codeDrawerWidthPx()).toBeLessThanOrEqual(740)

      wrapper.unmount()
    } finally {
      restoreWindow(originalWidth, originalMatchMedia)
    }
  })

  it('移动端:抽屉保持 94vw 且不渲染拖拽手柄', async () => {
    const originalWidth = window.innerWidth
    const originalMatchMedia = window.matchMedia
    try {
      setViewportWidth(390)
      mockMatchMedia(true)
      const { wrapper } = mountPlayground()
      await openCodeDrawer(wrapper, longPrompt)

      const el = codeDrawerElement()
      expect(el).not.toBeNull()
      // happy-dom 会把 vw 换算成 px,直接校验内联宽度保留 94vw
      expect(el!.style.width).toBe('94vw')
      expect(document.querySelector('.n-drawer__resize-trigger')).toBeNull()

      wrapper.unmount()
    } finally {
      restoreWindow(originalWidth, originalMatchMedia)
    }
  })

  it('代码块右上角悬浮复制按钮固定在滚动容器外,复制态与切页签重置正确', async () => {
    const originalWidth = window.innerWidth
    const originalMatchMedia = window.matchMedia
    const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    let wrapper: ReturnType<typeof mount> | undefined
    try {
      setViewportWidth(1920)
      mockMatchMedia(false)
      const mounted = mountPlayground()
      wrapper = mounted.wrapper
      await openCodeDrawer(wrapper, longPrompt)

      const viewer = document.querySelector<HTMLElement>('.lm-code-drawer__viewer')
      const copyBtn = viewer?.querySelector<HTMLButtonElement>('.lm-code-drawer__copy-btn')
      const scroll = viewer?.querySelector<HTMLElement>('.lm-code-drawer__scroll')
      expect(viewer).not.toBeNull()
      expect(copyBtn).not.toBeNull()
      expect(scroll).not.toBeNull()
      // 复制按钮与滚动容器同为 viewer 直接子元素,固定在滚动区之外不随代码滚动
      expect(copyBtn!.parentElement).toBe(viewer)
      expect(scroll!.parentElement).toBe(viewer)
      expect(scroll!.querySelector('pre.lm-code-drawer__pre')).not.toBeNull()

      // 初始态:未复制文案与 aria-label,无 copied 类
      expect(copyBtn!.getAttribute('aria-label')).toBe('复制代码')
      expect(copyBtn!.getAttribute('title')).toBe('复制代码')
      expect(copyBtn!.textContent?.trim()).toBe('')
      expect(copyBtn!.classList.contains('lm-code-drawer__copy-btn--copied')).toBe(false)

      const variants = snapshotCodeTexts(wrapper)
      copyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenCalledWith(variants[0])
      expect(copyBtn!.classList.contains('lm-code-drawer__copy-btn--copied')).toBe(true)
      expect(copyBtn!.getAttribute('title')).toBe('已复制')
      expect(copyBtn!.getAttribute('aria-label')).toBe('已复制代码')
      expect(copyBtn!.textContent?.trim()).toBe('')

      // 切换代码变体页签后重置回未复制态
      const tabs = Array.from(
        document.querySelectorAll<HTMLElement>('.lm-code-drawer__tabs .n-tabs-tab'),
      )
      expect(tabs.length).toBeGreaterThan(1)
      tabs[1].click()
      await flushTicks()
      expect(copyBtn!.classList.contains('lm-code-drawer__copy-btn--copied')).toBe(false)
      expect(copyBtn!.getAttribute('title')).toBe('复制代码')
      expect(copyBtn!.getAttribute('aria-label')).toBe('复制代码')
      expect(copyBtn!.textContent?.trim()).toBe('')
    } finally {
      if (originalClipboardDescriptor) {
        Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
      } else {
        delete (navigator as unknown as Record<string, unknown>).clipboard
      }
      wrapper?.unmount()
      restoreWindow(originalWidth, originalMatchMedia)
    }
  })
})

describe('LmPlayground 图像生成与语音生成 Enter 快捷键统一', () => {
  it('图像生成输入区: Enter 发送生成, Shift+Enter 换行不触发发送', async () => {
    const imageSender = vi.fn(async () => [{ id: 'img-1', url: 'https://example.com/1.png' }])
    const { wrapper } = mountPlayground({
      initialModel: 'flux-pro',
      models: [{ label: 'flux-pro', value: 'flux-pro', mode: 'image' }],
      imageSender,
    })
    await flushTicks()

    const textarea = wrapper.find('.lm-image-studio__input textarea')
    expect(textarea.exists()).toBe(true)
    expect(wrapper.find('.lm-image-studio__shortcut').text()).toContain('Enter')
    expect(wrapper.find('.lm-image-studio__shortcut').text()).not.toContain('Ctrl')

    await textarea.setValue('海边灯塔黄昏')
    await textarea.trigger('keydown', { key: 'Enter', shiftKey: true })
    await flushTicks()
    expect(imageSender).not.toHaveBeenCalled()

    await textarea.trigger('keydown', { key: 'Enter' })
    await flushTicks()
    expect(imageSender).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('语音生成(TTS)输入区: Enter 发送合成, Shift+Enter 换行不触发发送', async () => {
    const audioSender = {
      transcribe: vi.fn(),
      synthesize: vi.fn(async () => ({
        audioUrl: 'blob:tts-1',
        mimeType: 'audio/mpeg',
      })),
      listVoices: vi.fn(async () => ({
        voices: ['serena'],
        uploadedVoices: [],
      })),
    }
    const { wrapper } = mountPlayground({
      initialModel: 'qwen3-tts',
      models: [{ label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' }],
      codeBaseUrl: 'http://192.0.2.10:3000/v1',
      audioSender,
    })
    await flushTicks()
    await flushTicks()

    const textarea = wrapper.find('.lm-audio-studio__input textarea')
    expect(textarea.exists()).toBe(true)
    expect(wrapper.find('.lm-audio-studio__shortcut').text()).toContain('Enter')
    expect(wrapper.find('.lm-audio-studio__shortcut').text()).not.toContain('Ctrl')

    await textarea.setValue('你好，欢迎使用语音合成。')
    await textarea.trigger('keydown', { key: 'Enter', shiftKey: true })
    await flushTicks()
    expect(audioSender.synthesize).not.toHaveBeenCalled()

    await textarea.trigger('keydown', { key: 'Enter' })
    await flushTicks()
    expect(audioSender.synthesize).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('图像工坊自定义画幅比例: 支持展开自定义输入、按比例换算、宽高互换并透传 size', async () => {
    const imageSender = vi.fn(async () => [{ id: 'img-1', url: 'https://example.com/custom.png' }])
    const { wrapper } = mountPlayground({
      initialModel: 'flux-pro',
      models: [{ label: 'flux-pro', value: 'flux-pro', mode: 'image' }],
      imageSender,
    })
    await flushTicks()

    const ratioCards = wrapper.findAll('.lm-ratio-picker__card')
    expect(ratioCards.map((btn) => btn.text().trim())).toEqual(['1:1', '16:9', '9:16', '自动', '自定义'])
    const customBtn = ratioCards.find((btn) => btn.text().trim() === '自定义')
    expect(customBtn).toBeTruthy()
    await customBtn!.trigger('click')
    await nextTick()

    expect(wrapper.find('.lm-image-studio__custom-size').exists()).toBe(true)

    const ratioInput = wrapper.find('.lm-image-studio__ratio-input input')
    expect(ratioInput.exists()).toBe(true)
    await ratioInput.setValue('21:9')
    await ratioInput.trigger('keydown', { key: 'Enter' })
    await nextTick()

    await wrapper.find('.lm-image-studio__swap-btn').trigger('click')
    await nextTick()

    const textarea = wrapper.find('.lm-image-studio__input textarea')
    await textarea.setValue('自定义竖幅海报')
    await textarea.trigger('keydown', { key: 'Enter' })
    await flushTicks()

    expect(imageSender).toHaveBeenCalledTimes(1)
    const sentReq = (imageSender.mock.calls as unknown[][])[0][0] as { params: { size: string; aspectRatio: string } }
    expect(sentReq.params.aspectRatio).toBe('custom')
    expect(sentReq.params.size).toBe('640x1536')

    wrapper.unmount()
  })

  it('图生图参考图支持 Ctrl+V 粘贴填入,切到其他模态(KeepAlive 保活)时不误收粘贴事件', async () => {
    const createSpy = vi
      .spyOn(URL, 'createObjectURL')
      .mockReturnValueOnce('blob:pasted-ref-1')
      .mockReturnValueOnce('blob:pasted-ref-2')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    try {
      const { wrapper } = mountPlayground({
        modes: ['chat', 'image'],
        initialModel: 'flux-pro',
        models: [
          { label: 'deepseek-r1', value: 'deepseek-r1', mode: 'chat' },
          { label: 'flux-pro', value: 'flux-pro', mode: 'image' },
        ],
      })
      await flushTicks()

      // 切到图生图子模式
      const i2iBtn = wrapper
        .findAll('.lm-image-studio__segment-btn')
        .find((btn) => btn.text().trim() === '图生图 / 编辑')
      expect(i2iBtn).toBeTruthy()
      await i2iBtn!.trigger('click')
      await nextTick()

      const dispatchPasteImage = (name: string) => {
        const file = new File(['png-bytes'], name, { type: 'image/png' })
        const event = new Event('paste', { bubbles: true, cancelable: true }) as ClipboardEvent
        Object.defineProperty(event, 'clipboardData', {
          value: {
            items: [{ kind: 'file', type: 'image/png', getAsFile: () => file }],
            files: [file],
            getData: () => '',
          },
        })
        window.dispatchEvent(event)
      }

      dispatchPasteImage('clip-1.png')
      await nextTick()
      expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(1)

      // 切回文本对话模态(KeepAlive 使 ImageWorkspace 失活),粘贴图片不应写入图生图参考图
      await wrapper.find('.n-tabs-tab[data-name="chat"]').trigger('click')
      await flushTicks()
      dispatchPasteImage('clip-ignored.png')
      await flushTicks()

      // 再切回图像模态,确认仍只有 1 张参考图,且重新激活后可继续粘贴追加
      await wrapper.find('.n-tabs-tab[data-name="image"]').trigger('click')
      await flushTicks()
      expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(1)

      dispatchPasteImage('clip-2.png')
      await nextTick()
      expect(wrapper.findAll('.lm-image-studio__ref-item')).toHaveLength(2)

      wrapper.unmount()
    } finally {
      createSpy.mockRestore()
      revokeSpy.mockRestore()
    }
  })
})
