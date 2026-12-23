// @vitest-environment happy-dom
import { flushPromises } from '@vue/test-utils'
import { h, nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  LmPlayground,
  buildEmbeddingPayload,
  buildRerankPayload,
  createEmbeddingSender,
  createRerankSender,
  decodeBase64Float32,
  parseEmbeddingInputLines,
  parseRawJsonPayload,
  parseRerankDocumentLines,
  useEmbeddingPlayground,
  useRerankPlayground,
  type PlaygroundEmbeddingSender,
  type PlaygroundRerankSender,
} from '../../src'
import {
  computeCosineSimilarity,
  computeL2Norm,
  computeRankDelta,
  resolveRerankScoreScale,
} from '../../src/components/playground/shared/vector-math'
import {
  buildDisplayJsonRows,
  computeJsonGutterDigits,
  computeVirtualLineWindow,
  detectFoldableRegions,
  formatJsonByteSize,
  serializeJsonPayload,
  splitLeadingIndent,
  tokenizeJsonLine,
} from '../../src/components/playground/shared/json-inspector'
import { mountWithProvider } from '../helpers/mount'

/** 将浮点数组编码为小端序 IEEE 754 float32 的 base64 字符串。 */
function encodeFloat32Base64(values: number[]): string {
  const buffer = new ArrayBuffer(values.length * 4)
  const view = new DataView(buffer)
  values.forEach((value, idx) => view.setFloat32(idx * 4, value, true))
  const bytes = new Uint8Array(buffer)
  let binary = ''
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i])
  }
  return btoa(binary)
}

function jsonResponse(
  payload: unknown,
  options: { status?: number; headers?: Record<string, string> } = {},
): Response {
  return new Response(JSON.stringify(payload), {
    status: options.status ?? 200,
    headers: { 'content-type': 'application/json', ...(options.headers ?? {}) },
  })
}

async function flushTicks() {
  await nextTick()
  await nextTick()
  await nextTick()
}

const fetchMock = vi.fn<typeof fetch>()
const activeWrappers: Array<{ unmount: () => void }> = []

function trackWrapper<T extends { unmount: () => void }>(wrapper: T): T {
  activeWrappers.push(wrapper)
  return wrapper
}

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  while (activeWrappers.length > 0) {
    activeWrappers.pop()?.unmount()
  }
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('向量/重排纯函数与解析工具', () => {
  it('decodeBase64Float32: 正确解码小端序 float32 数组,非法输入返回 null', () => {
    const src = [0.25, -1.5, 0, 3.125, -0.0625]
    const b64 = encodeFloat32Base64(src)
    const decoded = decodeBase64Float32(b64)
    expect(decoded).not.toBeNull()
    expect(decoded).toHaveLength(src.length)
    decoded!.forEach((val, idx) => expect(val).toBeCloseTo(src[idx], 5))

    expect(decodeBase64Float32('')).toBeNull()
    expect(decodeBase64Float32('not-valid-base64!!!')).toBeNull()
    // 3 字节(非 4 字节对齐) -> null
    expect(decodeBase64Float32(btoa('abc'))).toBeNull()
  })

  it('buildEmbeddingPayload: 单行发 string、多行发 string[],空行忽略,可选参数留空不传', () => {
    expect(parseEmbeddingInputLines(' \n 第一行 \n\n  第二行  \n ')).toEqual(['第一行', '第二行'])

    const single = buildEmbeddingPayload(
      { model: 'bge-m3', encodingFormat: 'default', dimensions: null },
      '\n  单行文本  \n',
    )
    expect(single).toEqual({ model: 'bge-m3', input: '单行文本' })
    expect(single).not.toHaveProperty('encoding_format')
    expect(single).not.toHaveProperty('dimensions')

    const multi = buildEmbeddingPayload(
      { model: 'bge-m3', encodingFormat: 'base64', dimensions: 512 },
      '第一行\n\n第二行\n第三行',
    )
    expect(multi).toEqual({
      model: 'bge-m3',
      input: ['第一行', '第二行', '第三行'],
      encoding_format: 'base64',
      dimensions: 512,
    })
  })

  it('buildRerankPayload: query 去空白、多行文档忽略空行,top_n / return_documents 留空不传', () => {
    expect(parseRerankDocumentLines(' 文档A \n\n 文档B ')).toEqual(['文档A', '文档B'])

    const minimal = buildRerankPayload(
      { model: 'bge-reranker-v2-m3', topN: null, returnDocuments: 'default' },
      '  什么是向量检索  ',
      '文档A\n\n文档B',
    )
    expect(minimal).toEqual({
      model: 'bge-reranker-v2-m3',
      query: '什么是向量检索',
      documents: ['文档A', '文档B'],
    })
    expect(minimal).not.toHaveProperty('top_n')
    expect(minimal).not.toHaveProperty('return_documents')

    const full = buildRerankPayload(
      { model: 'bge-reranker-v2-m3', topN: 3, returnDocuments: 'false' },
      'query',
      'doc1\ndoc2',
    )
    expect(full).toEqual({
      model: 'bge-reranker-v2-m3',
      query: 'query',
      documents: ['doc1', 'doc2'],
      top_n: 3,
      return_documents: false,
    })
  })

  it('parseRawJsonPayload: 空串回退表单,非法 JSON 或数组报错', () => {
    expect(parseRawJsonPayload('   ')).toEqual({ ok: true, payload: null })
    expect(parseRawJsonPayload('{"model":"m1","input":"hi"}')).toEqual({
      ok: true,
      payload: { model: 'm1', input: 'hi' },
    })
    expect(parseRawJsonPayload('[1, 2]').ok).toBe(false)
    expect(parseRawJsonPayload('{broken').ok).toBe(false)
  })
})

describe('createEmbeddingSender & createRerankSender', () => {
  it('createEmbeddingSender: 租户端与管理端基址/鉴权、base64 解码、失败回退、按 index 排序与缺失 usage 兼容', async () => {
    const vec0 = encodeFloat32Base64([0.5, -0.25, 1.0])
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          model: 'bge-m3',
          data: [
            { index: 1, embedding: '!!!invalid-base64!!!' },
            { index: 0, embedding: vec0 },
          ],
          // 刻意省略 usage 验证容错
        },
        { headers: { 'x-request-id': 'req-emb-1' } },
      ),
    )

    const tenantSender = createEmbeddingSender({
      baseURL: 'http://gw:3000/v1',
      apiKey: 'sk-tenant-emb',
    })
    const res = await tenantSender({
      payload: { model: 'bge-m3', input: ['第一句', '第二句'], encoding_format: 'base64' },
      signal: new AbortController().signal,
    })

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://gw:3000/v1/embeddings')
    expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer sk-tenant-emb')
    expect(res.requestId).toBe('req-emb-1')
    expect(res.usage).toBeUndefined()
    // 已按 index 升序对齐
    expect(res.items.map((item) => item.index)).toEqual([0, 1])
    expect(res.items[0].decodeFailed).toBe(false)
    expect(res.items[0].values).toEqual([0.5, -0.25, 1.0])
    expect(res.items[1].decodeFailed).toBe(true)
    expect(res.items[1].values).toBeNull()
    expect(res.items[1].rawBase64).toBe('!!!invalid-base64!!!')

    // 管理端转发路径与会话 token 鉴权 + OpenAI 标准错误解析
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          error: {
            message: 'dimensions must be positive',
            type: 'invalid_request_error',
            param: 'dimensions',
            code: 'invalid_dimensions',
          },
        },
        { status: 400, headers: { 'x-request-id': 'req-emb-err' } },
      ),
    )
    const adminSender = createEmbeddingSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-jwt',
    })
    await expect(
      adminSender({
        payload: { model: 'bge-m3', input: 'hi', dimensions: -1 },
        signal: new AbortController().signal,
      }),
    ).rejects.toMatchObject({
      status: 400,
      type: 'invalid_request_error',
      param: 'dimensions',
      code: 'invalid_dimensions',
      requestID: 'req-emb-err',
    })
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/admin/inference/embeddings')
    expect((fetchMock.mock.calls[1][1]?.headers as Record<string, string>).Authorization).toBe(
      'Bearer admin-jwt',
    )
  })

  it('createRerankSender: 降序排列 relevance_score,兼容无 document / 无 usage 与管理端路径', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          model: 'bge-reranker-v2-m3',
          results: [
            { index: 0, relevance_score: 0.2156 },
            { index: 2, relevance_score: 0.9412, document: { text: '最相关文档' } },
            { index: 1, relevance_score: 0.6001 },
          ],
          usage: { prompt_tokens: 48, total_tokens: 48 },
        },
        { headers: { 'x-request-id': 'req-rr-1' } },
      ),
    )

    const sender = createRerankSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-tok',
    })
    const res = await sender({
      payload: { model: 'bge-reranker-v2-m3', query: 'q', documents: ['d0', 'd1', 'd2'] },
      signal: new AbortController().signal,
    })

    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/admin/inference/rerank')
    expect(res.requestId).toBe('req-rr-1')
    expect(res.usage).toEqual({ promptTokens: 48, totalTokens: 48 })
    expect(res.results.map((r) => r.index)).toEqual([2, 1, 0])
    expect(res.results[0].documentText).toBe('最相关文档')
    expect(res.results[1].documentText).toBeUndefined()
  })
})

describe('useEmbeddingPlayground & useRerankPlayground 逻辑层', () => {
  it('向量调试: 只保留最新结果、发送中可 AbortController 停止、原始 JSON 覆盖与非法 JSON 拦截', async () => {
    let abortSignalSeen: AbortSignal | null = null
    let resolvePending: ((val: Awaited<ReturnType<PlaygroundEmbeddingSender>>) => void) | null = null

    const sender = vi.fn<PlaygroundEmbeddingSender>(async ({ payload, signal }) => {
      abortSignalSeen = signal
      if (payload.input === 'hang') {
        return await new Promise((resolve, reject) => {
          resolvePending = resolve
          signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        })
      }
      return {
        model: String(payload.model),
        items: [{ index: 0, values: [0.1, 0.2], decodeFailed: false }],
        requestId: `req-${String(payload.input)}`,
        rawResponse: { model: payload.model, data: [] },
      }
    })

    const onError = vi.fn()
    const onInfo = vi.fn()
    const pg = useEmbeddingPlayground({ sender, onError, onInfo })
    pg.params.model = 'bge-m3'
    pg.inputText.value = 'first'

    // 第 1 次成功
    await pg.send()
    expect(pg.latestRun.value?.requestId).toBe('req-first')

    // 第 2 次覆盖第 1 次(只保留最新一次)
    pg.inputText.value = 'second'
    await pg.send()
    expect(pg.latestRun.value?.requestId).toBe('req-second')

    // 第 3 次发送中手动停止:触发 AbortController,不覆写为错误态
    pg.inputText.value = 'hang'
    const inflight = pg.send()
    expect(pg.running.value).toBe(true)
    pg.stop()
    await inflight
    expect(abortSignalSeen?.aborted).toBe(true)
    expect(pg.running.value).toBe(false)
    expect(pg.latestRun.value?.status).toBe('done')
    expect(pg.latestRun.value?.requestId).toBe('req-second')
    expect(onInfo).toHaveBeenCalledWith('已停止生成')
    expect(resolvePending).not.toBeNull()

    // 原始 JSON 折叠区:展开自动填入 -> 非法 JSON 阻止发送 -> 编辑覆盖表单 -> 用当前表单重填
    pg.inputText.value = 'form-line'
    pg.setRawJsonOpen(true)
    expect(JSON.parse(pg.rawJsonText.value)).toEqual({ model: 'bge-m3', input: 'form-line' })

    pg.updateRawJson('{invalid-json')
    expect(pg.rawJsonError.value).not.toBe('')
    const callsBefore = sender.mock.calls.length
    await pg.send()
    expect(sender.mock.calls.length).toBe(callsBefore)
    expect(onError).toHaveBeenCalled()

    pg.updateRawJson('{"model":"custom-emb","input":"override-text","encoding_format":"float"}')
    expect(pg.rawJsonError.value).toBe('')
    await pg.send()
    expect(sender.mock.calls[sender.mock.calls.length - 1][0].payload).toEqual({
      model: 'custom-emb',
      input: 'override-text',
      encoding_format: 'float',
    })

    pg.refillRawJsonFromForm()
    expect(pg.isRawJsonOverride.value).toBe(false)
    expect(JSON.parse(pg.rawJsonText.value)).toEqual({ model: 'bge-m3', input: 'form-line' })
  })

  it('重排调试: 错误解析保留原始 JSON、原始 JSON 覆盖发送与停止请求', async () => {
    const err = Object.assign(new Error('422 Invalid query'), {
      status: 422,
      type: 'invalid_request_error',
      param: 'query',
      code: 'empty_query',
      requestID: 'req-rr-err',
      error: {
        message: 'query cannot be empty',
        type: 'invalid_request_error',
        param: 'query',
        code: 'empty_query',
      },
    })
    const sender = vi.fn<PlaygroundRerankSender>().mockRejectedValueOnce(err)
    const pg = useRerankPlayground({ sender })
    pg.params.model = 'bge-reranker-v2-m3'
    pg.query.value = '如何学习向量检索'
    pg.documentsText.value = '文档1\n文档2'

    await pg.send()
    expect(pg.latestRun.value?.status).toBe('error')
    expect(pg.latestRun.value?.error).toBe('query cannot be empty')
    expect(pg.latestRun.value?.errorDetail).toMatchObject({
      status: 422,
      type: 'invalid_request_error',
      param: 'query',
      code: 'empty_query',
      requestId: 'req-rr-err',
    })
    expect(pg.latestRun.value?.rawResponse).toBeTruthy()
  })
})

describe('LmPlayground 向量调试 / 重排调试集成渲染', () => {
  it('两端共用 5 顶栏页签,按模态过滤模型,initialModel 自动落到 embedding / rerank 页签', async () => {
    const models = [
      { label: 'deepseek-r1', value: 'deepseek-r1', mode: 'chat' as const },
      { label: 'bge-m3', value: 'bge-m3', mode: 'embedding' as const, modelType: 'embedding' },
      {
        label: 'bge-reranker-v2-m3',
        value: 'bge-reranker-v2-m3',
        mode: 'rerank' as const,
        modelType: 'rerank',
      },
    ]

    const embWrap = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          models,
          initialModel: 'bge-m3',
          sender: vi.fn(async () => {}),
        }),
      ),
    )
    await flushTicks()
    expect(embWrap.findAll('.n-tabs-tab').map((el) => el.attributes('data-name'))).toEqual([
      'chat',
      'image',
      'audio',
      'embedding',
      'rerank',
    ])
    expect(embWrap.find('.lm-embedding-studio').exists()).toBe(true)
    expect(embWrap.findComponent({ name: 'Select' }).props('value')).toBe('bge-m3')

    const rrWrap = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          models,
          initialModel: 'bge-reranker-v2-m3',
          sender: vi.fn(async () => {}),
        }),
      ),
    )
    await flushTicks()
    expect(rrWrap.find('.lm-rerank-studio').exists()).toBe(true)
    expect(rrWrap.findComponent({ name: 'Select' }).props('value')).toBe('bge-reranker-v2-m3')
  })

  it('向量调试 UI: 发送多行渲染卡片(前 8 位预览 + 展开全部)、代码抽屉随原始 JSON 实时同步且无密钥泄露', async () => {
    const vec12 = Array.from({ length: 12 }, (_, idx) => Number(((idx + 1) * 0.1).toFixed(4)))
    const embeddingSender = vi.fn<PlaygroundEmbeddingSender>(async ({ payload }) => ({
      model: String(payload.model),
      items: [
        { index: 0, values: vec12, decodeFailed: false },
        { index: 1, values: null, rawBase64: 'RAW_B64_FALLBACK', decodeFailed: true },
      ],
      usage: { promptTokens: 12, totalTokens: 12 },
      requestId: 'req-ui-emb',
      rawResponse: { model: payload.model, data: [] },
    }))

    const wrapper = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          mode: 'embedding',
          models: [{ label: 'bge-m3', value: 'bge-m3', mode: 'embedding' }],
          sender: vi.fn(async () => {}),
          embeddingSender,
          apiKeys: [{ label: 'prod', value: 'key-1' }],
          apiKey: 'key-1',
          codeBaseUrl: 'https://api.example.com/v1',
        }),
      ),
    )
    await flushTicks()

    // 填入两行文本发送
    await wrapper.find('.lm-embedding-studio__input textarea').setValue('第一行文本\n\n第二行文本')
    await wrapper.find('.lm-embedding-studio__send-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(embeddingSender).toHaveBeenCalledTimes(1)
    expect(embeddingSender.mock.calls[0][0].payload).toEqual({
      model: 'bge-m3',
      input: ['第一行文本', '第二行文本'],
    })

    const cards = wrapper.findAll('.lm-embedding-card')
    expect(cards).toHaveLength(2)
    expect(cards[0].text()).toContain('#0')
    expect(cards[0].text()).toContain('第一行文本')
    expect(cards[0].text()).toContain('12 维')
    expect(cards[0].find('.lm-embedding-card__more').text()).toContain('展开全部 12 个数值')

    // 点击展开全部数值 -> 切换为「收起」
    await cards[0].find('.lm-embedding-card__more').trigger('click')
    await nextTick()
    expect(cards[0].find('.lm-embedding-card__more').text()).toBe('收起')
    expect(cards[0].find('.lm-embedding-card__values').text()).toContain('1.200000')

    // 第 2 张卡为 base64 解码失败回退原始串
    expect(cards[1].text()).toContain('RAW_B64_FALLBACK')
    expect(cards[1].text()).toContain('第二行文本')

    // 默认折叠仅展示「高级参数」且箭头朝右,展开后切换为「收起」且箭头朝下,并渲染「原始请求 JSON」表单项
    const collapseTrigger = wrapper.find('.lm-embedding-studio__collapse-trigger')
    expect(collapseTrigger.text()).toBe('高级参数')
    expect(collapseTrigger.attributes('aria-expanded')).toBe('false')
    expect(collapseTrigger.find('.lm-embedding-studio__collapse-arrow').classes()).toContain(
      'lm-embedding-studio__collapse-arrow--collapsed',
    )
    expect(wrapper.find('.lm-embedding-studio__raw-field').exists()).toBe(false)
    await collapseTrigger.trigger('click')
    await nextTick()
    expect(collapseTrigger.text()).toBe('收起')
    expect(collapseTrigger.attributes('aria-expanded')).toBe('true')
    expect(collapseTrigger.find('.lm-embedding-studio__collapse-arrow').classes()).not.toContain(
      'lm-embedding-studio__collapse-arrow--collapsed',
    )
    expect(wrapper.find('.lm-embedding-studio__raw-field').text()).toContain('原始请求 JSON')
    const rawArea = wrapper.find('.lm-embedding-studio__raw-json textarea')
    await rawArea.setValue('{"model":"bge-m3","input":"custom-raw","dimensions":256}')
    await nextTick()

    await wrapper.find('.lm-playground__code-btn').trigger('click')
    await flushTicks()
    const drawerText = document.querySelector('.lm-code-drawer')?.textContent ?? ''
    expect(drawerText).toContain('POST /v1/embeddings')
    expect(drawerText).toContain('custom-raw')
    expect(drawerText).toContain('256')
    expect(drawerText).toContain('LLMPOD_API_KEY')
    expect(drawerText).not.toContain('key-1')
  })

  it('重排调试 UI: 按相关性分数降序展示、无 document 回退输入原文、4 位小数分数展示', async () => {
    const rerankSender = vi.fn<PlaygroundRerankSender>(async ({ payload }) => ({
      model: String(payload.model),
      results: [
        { index: 1, relevanceScore: 0.91234 },
        { index: 0, relevanceScore: 0.34561, documentText: '服务端返回的文档 0' },
      ],
      requestId: 'req-ui-rr',
      rawResponse: { model: payload.model, results: [] },
    }))

    const wrapper = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          mode: 'rerank',
          models: [{ label: 'bge-reranker-v2-m3', value: 'bge-reranker-v2-m3', mode: 'rerank' }],
          sender: vi.fn(async () => {}),
          rerankSender,
          codeBaseUrl: 'https://api.example.com/v1',
        }),
      ),
    )
    await flushTicks()

    await wrapper.find('.lm-rerank-studio__query-input input').setValue('向量检索')
    await wrapper.find('.lm-rerank-studio__docs-input textarea').setValue('候选文档零\n候选文档一')
    await wrapper.find('.lm-rerank-studio__send-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(rerankSender).toHaveBeenCalledTimes(1)
    const rows = wrapper.findAll('.lm-rerank-row')
    expect(rows).toHaveLength(2)
    // 第一名高亮,无 document 字段时按 index=1 回退「候选文档一」,4 位小数
    expect(rows[0].classes()).toContain('lm-rerank-row--top')
    expect(rows[0].find('.lm-rerank-row__no').text()).toBe('1')
    expect(rows[0].find('.lm-rerank-row__text').text()).toBe('候选文档一')
    expect(rows[0].find('.lm-rerank-row__origin').text()).toBe('原 #1')
    expect(rows[0].find('.lm-rerank-row__score').text()).toBe('0.9123')

    // 第二名使用后端返回 document.text
    expect(rows[1].find('.lm-rerank-row__no').text()).toBe('2')
    expect(rows[1].find('.lm-rerank-row__text').text()).toBe('服务端返回的文档 0')
    expect(rows[1].find('.lm-rerank-row__score').text()).toBe('0.3456')

    // 高级参数默认折叠仅显示「高级参数」且箭头朝右,展开后切换为「收起」且箭头朝下,并显示「原始请求 JSON」表单项
    const rrCollapseTrigger = wrapper.find('.lm-rerank-studio__collapse-trigger')
    expect(rrCollapseTrigger.text()).toBe('高级参数')
    expect(rrCollapseTrigger.attributes('aria-expanded')).toBe('false')
    expect(rrCollapseTrigger.find('.lm-rerank-studio__collapse-arrow').classes()).toContain(
      'lm-rerank-studio__collapse-arrow--collapsed',
    )
    expect(wrapper.find('.lm-rerank-studio__raw-field').exists()).toBe(false)
    await rrCollapseTrigger.trigger('click')
    await nextTick()
    expect(rrCollapseTrigger.text()).toBe('收起')
    expect(rrCollapseTrigger.attributes('aria-expanded')).toBe('true')
    expect(rrCollapseTrigger.find('.lm-rerank-studio__collapse-arrow').classes()).not.toContain(
      'lm-rerank-studio__collapse-arrow--collapsed',
    )
    expect(wrapper.find('.lm-rerank-studio__raw-field').text()).toContain('原始请求 JSON')

    // 打开代码抽屉验证端点与请求体同步
    await wrapper.find('.lm-playground__code-btn').trigger('click')
    await flushTicks()
    const drawerText = document.querySelector('.lm-code-drawer')?.textContent ?? ''
    expect(drawerText).toContain('POST /v1/rerank')
    expect(drawerText).toContain('向量检索')
    expect(drawerText).toContain('LLMPOD_API_KEY')
  })

  it('vector-math 工具函数: 余弦相似度、L2 范数、绝对/Logit 分数尺度与排名位次差', () => {
    expect(computeL2Norm([3, 4])).toBeCloseTo(5, 6)
    expect(computeCosineSimilarity([1, 0], [1, 0])).toBeCloseTo(1, 6)
    expect(computeCosineSimilarity([1, 0], [0, 1])).toBeCloseTo(0, 6)
    expect(computeCosineSimilarity([1, 0], [-1, 0])).toBeCloseTo(-1, 6)
    expect(computeCosineSimilarity([1, 0], [1, 0, 0])).toBeNull()
    expect(computeCosineSimilarity([0, 0], [1, 0])).toBeNull()

    // 概率区间 [0, 1] 使用绝对映射，极低高分不会虚高成 100%
    const lowScale = resolveRerankScoreScale([0.08, 0.02])
    expect(lowScale.mode).toBe('absolute')
    expect(lowScale.toPercent(0.08)).toBe(8)
    expect(lowScale.level(0.08)).toBe('low')

    // 含负分 / >1 原始 logit 时自动切为 min-max 相对占比
    const logitScale = resolveRerankScoreScale([2.5, -1.5, -3.5])
    expect(logitScale.mode).toBe('logit')
    expect(logitScale.toPercent(2.5)).toBe(100)
    expect(logitScale.toPercent(-3.5)).toBe(6)

    expect(computeRankDelta(3, 0)).toBe(3)
    expect(computeRankDelta(0, 2)).toBe(-2)
    expect(computeRankDelta(1, 1)).toBe(0)
  })

  it('向量调试优化 UX: 多条有效向量渲染余弦相似度矩阵/L2 范数，JSON 覆盖在输入区显式提醒并可一键切回', async () => {
    const embeddingSender = vi.fn<PlaygroundEmbeddingSender>(async ({ payload }) => ({
      model: String(payload.model),
      items: [
        { index: 0, values: [1, 0, 0, 0], decodeFailed: false },
        { index: 1, values: [0.8, 0.6, 0, 0], decodeFailed: false },
        { index: 2, values: [0, 0, 1, 0], decodeFailed: false },
      ],
      requestId: 'req-sim-1',
      rawResponse: { model: payload.model, data: [] },
    }))

    const wrapper = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          mode: 'embedding',
          models: [{ label: 'bge-m3', value: 'bge-m3', mode: 'embedding' }],
          sender: vi.fn(async () => {}),
          embeddingSender,
        }),
      ),
    )
    await flushTicks()

    // 点击分段按钮切换 base64 与快捷维度 256
    const segBtns = wrapper.findAll('.lm-embedding-studio__mini-btn')
    await segBtns[2].trigger('click')
    const dimChips = wrapper.findAll('.lm-embedding-studio__dim-chip')
    await dimChips[0].trigger('click')

    // 点击场景预设并发送
    await wrapper.find('.lm-embedding-studio__smoke-chip').trigger('click')
    await wrapper.find('.lm-embedding-studio__send-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    expect(embeddingSender.mock.calls[0][0].payload).toMatchObject({
      model: 'bge-m3',
      encoding_format: 'base64',
      dimensions: 256,
    })

    // 渲染余弦相似度矩阵 + 基准对比 + L2 范数
    expect(wrapper.find('.lm-embedding-sim').exists()).toBe(true)
    expect(wrapper.find('.lm-embedding-sim__table').text()).toContain('0.8000')
    expect(wrapper.find('.lm-embedding-card__norm').text()).toContain('‖v‖ 1.000')

    // 切换基准向量到 #1
    const baseBtns = wrapper.findAll('.lm-embedding-sim__base-btn')
    await baseBtns[1].trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-embedding-sim__hint').text()).toContain('当前基准 #1')

    // 编辑原始 JSON 后底部出现覆盖提醒条，点击「切回表单模式」清除覆盖
    await wrapper.find('.lm-embedding-studio__collapse-trigger').trigger('click')
    await nextTick()
    await wrapper
      .find('.lm-embedding-studio__raw-json textarea')
      .setValue('{"model":"bge-m3","input":"override"}')
    await nextTick()
    expect(wrapper.find('.lm-embedding-studio__override-banner').exists()).toBe(true)
    await wrapper.find('.lm-embedding-studio__override-banner button').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-embedding-studio__override-banner').exists()).toBe(false)
  })

  it('重排调试优化 UX: 位次升降标识、独立 Query 展示、top_n 未入选折叠与 Logit 相对占比提示', async () => {
    const rerankSender = vi.fn<PlaygroundRerankSender>(async ({ payload }) => ({
      model: String(payload.model),
      results: [
        { index: 2, relevanceScore: 1.85 },
        { index: 0, relevanceScore: -0.45 },
      ],
      requestId: 'req-rr-opt',
      rawResponse: { model: payload.model, results: [] },
    }))

    const wrapper = trackWrapper(
      mountWithProvider(() =>
        h(LmPlayground, {
          mode: 'rerank',
          models: [{ label: 'bge-reranker-v2-m3', value: 'bge-reranker-v2-m3', mode: 'rerank' }],
          sender: vi.fn(async () => {}),
          rerankSender,
        }),
      ),
    )
    await flushTicks()

    await wrapper.find('.lm-rerank-studio__query-input input').setValue('KV cache 原理')
    await wrapper
      .find('.lm-rerank-studio__docs-input textarea')
      .setValue('文档零\n文档一（被 top_n 过滤）\n文档二（最相关）')
    await wrapper.find('.lm-rerank-studio__send-btn').trigger('click')
    await flushPromises()
    await flushTicks()

    // 独立 Query 上下文条 + Logit 尺度提示
    expect(wrapper.find('.lm-rerank-studio__query-banner').text()).toContain('KV cache 原理')
    expect(wrapper.find('.lm-rerank-studio__scale-tag').text()).toContain('Logit 相对占比')

    // 位次变化：原 #2 -> 第 1 名 (↑2)，原 #0 -> 第 2 名 (↓1)
    const rows = wrapper.findAll('.lm-rerank-row')
    expect(rows[0].find('.lm-rerank-row__delta').text()).toBe('↑2')
    expect(rows[1].find('.lm-rerank-row__delta').text()).toBe('↓1')

    // top_n 截断未入选区折叠 -> 展开看到 原 #1
    expect(wrapper.find('.lm-rerank-studio__filtered').text()).toContain('1 篇未入选')
    await wrapper.find('.lm-rerank-studio__filtered-toggle').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-rerank-studio__filtered-list').text()).toContain('文档一（被 top_n 过滤）')
  })
})

describe('原始响应完整 JSON 保留、检视抽屉性能与一键复制', () => {
  it('createEmbeddingSender / createRerankSender 完整保留原始响应与非标准错误 JSON,不截断不注入额外字段', async () => {
    const longFloatVec = Array.from({ length: 64 }, (_, idx) => Number(((idx - 32) * 0.0125).toFixed(4)))
    const longBase64 = encodeFloat32Base64(longFloatVec)
    expect(longBase64.length).toBeGreaterThan(120)

    const rawEmbeddingBody = {
      object: 'list',
      model: 'bge-m3',
      data: [
        { object: 'embedding', index: 0, embedding: longFloatVec },
        { object: 'embedding', index: 1, embedding: longBase64 },
      ],
      usage: { prompt_tokens: 18, total_tokens: 18 },
    }
    fetchMock.mockResolvedValueOnce(
      jsonResponse(rawEmbeddingBody, { headers: { 'x-request-id': 'req-emb-full' } }),
    )

    const embSender = createEmbeddingSender({
      baseURL: 'http://gw:3000/v1',
      apiKey: 'sk-emb-full',
    })
    const embRes = await embSender({
      payload: { model: 'bge-m3', input: ['a', 'b'] },
      signal: new AbortController().signal,
    })

    // 100% 原样保留完整向量数组与完整 base64,不注入响应体原本没有的 request_id
    expect(embRes.requestId).toBe('req-emb-full')
    expect(embRes.rawResponse).toEqual(rawEmbeddingBody)
    expect(embRes.rawResponse).not.toHaveProperty('request_id')
    expect(
      ((embRes.rawResponse?.data as Array<{ embedding: unknown }>)[0].embedding as number[]).length,
    ).toBe(64)
    expect((embRes.rawResponse?.data as Array<{ embedding: unknown }>)[1].embedding).toBe(longBase64)

    // Rerank 同样原样保留完整响应体
    const rawRerankBody = {
      id: 'rr-full-1',
      model: 'bge-reranker-v2-m3',
      results: [{ index: 0, relevance_score: 0.9234, document: { text: '完整文档内容' } }],
      usage: { prompt_tokens: 20, total_tokens: 20 },
    }
    fetchMock.mockResolvedValueOnce(
      jsonResponse(rawRerankBody, { headers: { 'x-request-id': 'req-rr-header-only' } }),
    )
    const rrSender = createRerankSender({
      baseURL: 'http://gw:3000/v1',
      apiKey: 'sk-rr-full',
    })
    const rrRes = await rrSender({
      payload: { model: 'bge-reranker-v2-m3', query: 'q', documents: ['完整文档内容'] },
      signal: new AbortController().signal,
    })
    expect(rrRes.requestId).toBe('req-rr-header-only')
    expect(rrRes.rawResponse).toEqual(rawRerankBody)
    expect(rrRes.rawResponse).not.toHaveProperty('request_id')

    // 非标准 JSON 错误响应(如 422 detail 数组)完整保留到 latestRun.rawResponse
    const raw422Error = {
      detail: [{ loc: ['body', 'input'], msg: 'Field required', type: 'missing' }],
      trace_id: 'trace-422-full',
    }
    fetchMock.mockResolvedValueOnce(
      jsonResponse(raw422Error, { status: 422, headers: { 'x-request-id': 'req-err-422' } }),
    )
    const embPg = useEmbeddingPlayground({ sender: embSender })
    embPg.params.model = 'bge-m3'
    embPg.inputText.value = 'test'
    await embPg.send()
    expect(embPg.latestRun.value?.status).toBe('error')
    expect(embPg.latestRun.value?.rawResponse).toEqual(raw422Error)
  })

  it('json-inspector 纯函数: 序列化、UTF-8 体积、行号位数、虚拟窗口与 O(n) 负数/超长行分词', () => {
    expect(serializeJsonPayload({ a: 1 }, 'pretty')).toBe('{\n  "a": 1\n}')
    expect(serializeJsonPayload({ a: 1 }, 'compact')).toBe('{"a":1}')
    expect(serializeJsonPayload(null)).toBe('{}')

    expect(formatJsonByteSize('abc')).toBe('3 B')
    expect(formatJsonByteSize('中文')).toBe('6 B')
    expect(formatJsonByteSize('x'.repeat(2048))).toBe('2.0 KB')

    expect(computeJsonGutterDigits(9)).toBe(2)
    expect(computeJsonGutterDigits(1000)).toBe(4)
    expect(computeJsonGutterDigits(25000)).toBe(5)

    const win = computeVirtualLineWindow({
      totalLines: 10000,
      scrollTop: 2100,
      viewportHeight: 420,
      lineHeightPx: 21,
      overscan: 10,
    })
    expect(win).toEqual({
      startIndex: 90,
      endIndex: 130,
      offsetTopPx: 1890,
      totalHeightPx: 210000,
    })

    // 负浮点数与科学计数法整体作为 number token
    const negTokens = tokenizeJsonLine('    -0.045612,')
    expect(negTokens.find((token) => token.kind === 'number')?.text).toBe('-0.045612')
    const sciTokens = tokenizeJsonLine('    -1.25e-5,')
    expect(sciTokens.find((token) => token.kind === 'number')?.text).toBe('-1.25e-5')

    // 超长单键值对(>8000 字符 base64)走快路径保留 key/string 高亮且仅有极少 token
    const hugeBase64Line = `      "embedding": "${'A'.repeat(9000)}",`
    const hugeKeyTokens = tokenizeJsonLine(hugeBase64Line)
    expect(hugeKeyTokens.length).toBeLessThanOrEqual(5)
    expect(hugeKeyTokens.some((token) => token.kind === 'attr' && token.text === '"embedding"')).toBe(true)
    expect(hugeKeyTokens.some((token) => token.kind === 'string' && token.text.length === 9002)).toBe(true)

    // 超长压缩单行降级为单 plain token 避免海量 DOM
    const hugeCompactLine = `[${Array.from({ length: 2000 }, () => '0.1234').join(',')}]`
    expect(tokenizeJsonLine(hugeCompactLine)).toEqual([{ kind: 'plain', text: hugeCompactLine }])

    // 折叠检测: 仅折叠纯标量长数组与超长单行字符串,保留 data/results 对象数组骨架展开
    const samplePayload = {
      model: 'bge-m3',
      data: [
        { index: 0, embedding: Array.from({ length: 32 }, (_, idx) => Number((idx * 0.01).toFixed(4))) },
        { index: 1, embedding: 'B'.repeat(400) },
      ],
      usage: { prompt_tokens: 10 },
    }
    const sampleLines = serializeJsonPayload(samplePayload, 'pretty').split('\n')
    const regions = detectFoldableRegions(sampleLines)
    expect(regions).toHaveLength(2)
    expect(regions[0].kind).toBe('array')
    expect(regions[0].summary).toContain('32')
    expect(regions[1].kind).toBe('string')
    expect(regions[1].summary).toContain('400')

    const collapsedRows = buildDisplayJsonRows(
      sampleLines,
      regions,
      new Set(regions.map((item) => item.id)),
    )
    expect(collapsedRows.length).toBeLessThan(20)
    expect(collapsedRows.some((row) => row.body.includes('"usage"'))).toBe(true)
    expect(splitLeadingIndent('    "model": "bge-m3"')).toEqual({
      indent: '    ',
      body: '"model": "bge-m3"',
    })
  })

  it('向量调试抽屉: 512 维完整 JSON 默认折叠长数组保留骨架,展开全部启用虚拟滚动,任意态均 100% 完整复制', async () => {
    const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })

    const vec512 = Array.from({ length: 512 }, (_, idx) => Number(((idx - 256) * 0.001).toFixed(4)))
    const fullRawResponse = {
      object: 'list',
      model: 'bge-m3',
      data: [{ object: 'embedding', index: 0, embedding: vec512 }],
      usage: { prompt_tokens: 8, total_tokens: 8 },
    }
    const embeddingSender = vi.fn<PlaygroundEmbeddingSender>(async () => ({
      model: 'bge-m3',
      items: [{ index: 0, values: vec512, decodeFailed: false }],
      usage: { promptTokens: 8, totalTokens: 8 },
      requestId: 'req-emb-drawer',
      rawResponse: fullRawResponse,
    }))

    try {
      const wrapper = trackWrapper(
        mountWithProvider(() =>
          h(LmPlayground, {
            mode: 'embedding',
            models: [{ label: 'bge-m3', value: 'bge-m3', mode: 'embedding' }],
            sender: vi.fn(async () => {}),
            embeddingSender,
          }),
        ),
      )
      await flushTicks()

      await wrapper.find('.lm-embedding-studio__input textarea').setValue('完整向量测试')
      await wrapper.find('.lm-embedding-studio__send-btn').trigger('click')
      await flushPromises()
      await flushTicks()

      await wrapper.find('.lm-embedding-studio__json-btn').trigger('click')
      await flushTicks()

      const drawer = document.querySelector<HTMLElement>('.lm-json-drawer')
      expect(drawer).not.toBeNull()
      // 默认折叠 512 维纯数字数组,第一屏清爽展示完整骨架(含 usage)与折叠徽章,无旧截断误导文案
      expect(drawer!.textContent).not.toContain('已自动摘要截断')
      expect(drawer!.textContent).toContain('共 512 项')
      expect(drawer!.textContent).toContain('"usage"')
      expect(drawer!.querySelector('.lm-json-drawer__fold-pill')).not.toBeNull()

      // 折叠态下点击代码区右上角悬浮复制按钮 -> 依然复制 100% 完整 512 维美化 JSON
      const floatCopyBtn = drawer!.querySelector<HTMLButtonElement>('.lm-json-drawer__copy-btn')
      expect(floatCopyBtn).not.toBeNull()
      floatCopyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenCalledTimes(1)
      const copiedPretty = writeText.mock.calls[0][0]
      expect(copiedPretty).toBe(JSON.stringify(fullRawResponse, null, 2))
      expect(JSON.parse(copiedPretty).data[0].embedding).toHaveLength(512)
      expect(floatCopyBtn!.classList.contains('lm-json-drawer__copy-btn--copied')).toBe(true)

      // 点击工具栏图标按钮「展开全部」 -> 展开 520+ 行并自动切换定高虚拟滚动
      const expandAllBtn = drawer!.querySelector<HTMLButtonElement>('.lm-json-drawer__expand-all-btn')
      expect(expandAllBtn?.getAttribute('aria-label')).toBe('展开全部')
      expect(expandAllBtn?.textContent?.trim()).toBe('')
      expandAllBtn!.click()
      await flushTicks()
      expect(expandAllBtn?.getAttribute('aria-label')).toBe('收起长字段')
      expect(drawer!.querySelector('.lm-json-drawer__virtual-spacer')).not.toBeNull()
      const mountedLines = drawer!.querySelectorAll('.lm-json-drawer__line')
      expect(mountedLines.length).toBeGreaterThan(0)
      expect(mountedLines.length).toBeLessThan(200)

      // 切换为「压缩」模式 -> 变为 1 行并完整复制压缩 JSON
      const segButtons = Array.from(
        drawer!.querySelectorAll<HTMLButtonElement>('.lm-json-drawer__seg-btn'),
      )
      const compactBtn = segButtons.find((btn) => btn.textContent?.trim() === '压缩')
      expect(compactBtn).toBeTruthy()
      compactBtn!.click()
      await flushTicks()
      expect(drawer!.querySelector('.lm-json-drawer__virtual-spacer')).toBeNull()
      expect(drawer!.querySelectorAll('.lm-json-drawer__line')).toHaveLength(1)

      const footerCopyBtn = drawer!.querySelector<HTMLButtonElement>('.lm-json-drawer__footer-copy')
      expect(footerCopyBtn).not.toBeNull()
      footerCopyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenCalledTimes(2)
      expect(writeText.mock.calls[1][0]).toBe(JSON.stringify(fullRawResponse))
    } finally {
      if (originalClipboardDescriptor) {
        Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
      } else {
        delete (navigator as unknown as Record<string, unknown>).clipboard
      }
    }
  })

  it('重排调试抽屉: 展示完整原始响应 JSON、默认自动换行可切换并支持一键复制', async () => {
    const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })

    const longDoc = '这是一段非常长的重排候选文档内容，用于验证重排原始响应 JSON 检视抽屉完整展示与自动换行能力。'.repeat(4)
    const fullRawResponse = {
      id: 'rr-drawer-1',
      model: 'bge-reranker-v2-m3',
      results: [
        { index: 0, relevance_score: 0.9876, document: { text: longDoc } },
      ],
      usage: { prompt_tokens: 66, total_tokens: 66 },
    }
    const rerankSender = vi.fn<PlaygroundRerankSender>(async () => ({
      model: 'bge-reranker-v2-m3',
      results: [{ index: 0, relevanceScore: 0.9876, documentText: longDoc }],
      usage: { promptTokens: 66, totalTokens: 66 },
      requestId: 'req-rr-drawer',
      rawResponse: fullRawResponse,
    }))

    try {
      const wrapper = trackWrapper(
        mountWithProvider(() =>
          h(LmPlayground, {
            mode: 'rerank',
            models: [{ label: 'bge-reranker-v2-m3', value: 'bge-reranker-v2-m3', mode: 'rerank' }],
            sender: vi.fn(async () => {}),
            rerankSender,
          }),
        ),
      )
      await flushTicks()

      await wrapper.find('.lm-rerank-studio__query-input input').setValue('自动换行测试')
      await wrapper.find('.lm-rerank-studio__docs-input textarea').setValue(longDoc)
      await wrapper.find('.lm-rerank-studio__send-btn').trigger('click')
      await flushPromises()
      await flushTicks()

      await wrapper.find('.lm-rerank-studio__json-btn').trigger('click')
      await flushTicks()

      const drawer = document.querySelector<HTMLElement>('.lm-json-drawer')
      expect(drawer).not.toBeNull()
      expect(drawer!.textContent).toContain('rr-drawer-1')
      expect(drawer!.textContent).toContain(longDoc)
      // 默认开启自动换行,点击按钮可关闭
      const pre = drawer!.querySelector<HTMLElement>('.lm-json-drawer__pre')
      const wrapBtn = drawer!.querySelector<HTMLButtonElement>('.lm-json-drawer__wrap-btn')
      expect(pre?.classList.contains('lm-json-drawer__pre--wrap')).toBe(true)
      expect(wrapBtn?.getAttribute('aria-pressed')).toBe('true')
      wrapBtn!.click()
      await flushTicks()
      expect(pre?.classList.contains('lm-json-drawer__pre--wrap')).toBe(false)
      expect(wrapBtn?.getAttribute('aria-pressed')).toBe('false')

      // 底部主按钮一键复制完整 JSON
      const footerCopyBtn = drawer!.querySelector<HTMLButtonElement>('.lm-json-drawer__footer-copy')
      footerCopyBtn!.click()
      await flushTicks()
      expect(writeText).toHaveBeenCalledWith(JSON.stringify(fullRawResponse, null, 2))
      expect(footerCopyBtn!.textContent).toContain('已复制')
    } finally {
      if (originalClipboardDescriptor) {
        Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
      } else {
        delete (navigator as unknown as Record<string, unknown>).clipboard
      }
    }
  })
})
