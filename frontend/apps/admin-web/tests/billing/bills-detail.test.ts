// @vitest-environment happy-dom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/request-log', () => ({
  listRequestLogs: vi.fn(),
  getRequestLog: vi.fn(),
}))

import { getRequestLog, type RequestLogDetailData } from '@/api/request-log'
import RequestLogDetail from '@/views/bills/RequestLogDetail.vue'

function makeDetail(overrides: Partial<RequestLogDetailData> = {}): RequestLogDetailData {
  return {
    id: 1,
    request_id: 'req-detail-1',
    tenant_id: 7,
    api_key_id: 3,
    model_alias: 'gpt-image-1',
    served_model: 'gpt-image-1',
    operation: 'openai.images_generations',
    protocol: 'openai',
    engine: 'external',
    upstream_type: 'external',
    provider_name: 'OpenAI',
    endpoint_id: 10,
    retry_count: 0,
    prompt_tokens: 0,
    completion_tokens: 0,
    total_tokens: 0,
    cached_tokens: null,
    cost: '0.300000',
    latency_ms: 1200,
    status: 'success',
    http_status: 200,
    request_ref: null,
    response_ref: null,
    conv_prefix_hash: null,
    truncated: false,
    snapshot_disabled: false,
    error_message: null,
    error_detail: null,
    usage_source: 'media',
    usage_estimated: true,
    image_count: 2,
    image_size: '1024x1024',
    image_size_tier: 1024,
    stt_seconds: '12.500000',
    upstream_usage: { prompt_tokens: 12, total_tokens: 34 },
    route_reason: 'primary_endpoint',
    request_body: { prompt: 'cat' },
    response_body: {},
    created_at: '2026-08-26T02:30:00Z',
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('bills RequestLogDetail 多模态计量', () => {
  it('展示用量来源/估算标识/图片与 STT 计量字段,以及管理端上游用量 JSON', async () => {
    vi.mocked(getRequestLog).mockResolvedValue(makeDetail())
    const wrapper = mount(RequestLogDetail, { props: { requestId: 'req-detail-1' } })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('媒体计费')
    expect(text).toContain('估算')
    expect(text).toContain('图片张数')
    expect(text).toContain('1024x1024')
    expect(text).toContain('1024 px')
    expect(text).toContain('12.5 秒')
    expect(text).toContain('primary_endpoint')
    expect(text).toContain('上游用量')
    const virtual = wrapper.findComponent({ name: 'LmVirtualText' })
    expect(virtual.exists()).toBe(true)
    wrapper.unmount()
  })

  it('无用量来源时展示破折号,usage_source 覆盖全部中文映射', async () => {
    vi.mocked(getRequestLog).mockResolvedValue(
      makeDetail({
        usage_source: 'missing',
        usage_estimated: false,
        image_count: null,
        image_size: null,
        image_size_tier: null,
        stt_seconds: null,
        upstream_usage: null,
      }),
    )
    const wrapper = mount(RequestLogDetail, { props: { requestId: 'req-detail-2' } })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('缺失')
    expect(text).not.toContain('上游用量')
    wrapper.unmount()
  })
})
