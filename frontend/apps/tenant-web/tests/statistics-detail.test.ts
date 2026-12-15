// @vitest-environment happy-dom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/request-log', () => ({
  listTenantRequestLogs: vi.fn(),
  getTenantRequestLog: vi.fn(),
}))

import { getTenantRequestLog, type RequestLogDetailData } from '@/api/request-log'
import RequestLogDetail from '@/views/statistics/RequestLogDetail.vue'

function makeDetail(overrides: Partial<RequestLogDetailData> = {}): RequestLogDetailData {
  return {
    id: 1,
    request_id: 'req-tenant-detail-1',
    tenant_id: 7,
    api_key_id: 3,
    model_alias: 'whisper-large-v3',
    served_model: 'whisper-large-v3',
    operation: 'openai.audio_transcriptions',
    protocol: 'openai',
    engine: 'external',
    upstream_type: 'external',
    retry_count: 0,
    prompt_tokens: 0,
    completion_tokens: 0,
    total_tokens: 0,
    cached_tokens: null,
    cost: '0.025000',
    latency_ms: 800,
    status: 'success',
    http_status: 200,
    request_ref: null,
    response_ref: null,
    conv_prefix_hash: null,
    truncated: false,
    snapshot_disabled: false,
    error_message: null,
    usage_source: 'delivered',
    usage_estimated: false,
    image_count: null,
    image_size: null,
    image_size_tier: null,
    stt_seconds: '12.500000',
    request_body: {},
    response_body: null,
    created_at: '2026-08-26T02:30:00Z',
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('statistics RequestLogDetail 多模态计量', () => {
  it('展示用量来源/估算标识与 STT 识别时长', async () => {
    vi.mocked(getTenantRequestLog).mockResolvedValue(makeDetail())
    const wrapper = mount(RequestLogDetail, { props: { requestId: 'req-tenant-detail-1' } })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('已交付统计')
    expect(text).toContain('12.5 秒')
    expect(text).not.toContain('上游用量')
    wrapper.unmount()
  })

  it('图片计量字段与 local 估算来源展示', async () => {
    vi.mocked(getTenantRequestLog).mockResolvedValue(
      makeDetail({
        usage_source: 'estimated',
        usage_estimated: true,
        image_count: 2,
        image_size: '1024x1024',
        image_size_tier: 1024,
        stt_seconds: null,
      }),
    )
    const wrapper = mount(RequestLogDetail, { props: { requestId: 'req-tenant-detail-2' } })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('本地估算')
    expect(text).toContain('估算')
    expect(text).toContain('图片张数')
    expect(text).toContain('1024x1024')
    expect(text).toContain('1024 px')
    wrapper.unmount()
  })
})
