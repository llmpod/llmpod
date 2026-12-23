import { expect, it, vi } from 'vitest'
import { createEndpoints, testEndpoint, updateEndpoint } from '@/api/endpoint'
import { request } from '@/api/request'

vi.mock('@/api/request', () => ({ request: vi.fn() }))

it('登记、测试和更新端点均等待图片探测完成，含按已存端点配置探测', async () => {
  await createEndpoints({
    protocol: 'openai',
    api_base: 'https://example.com/v1',
    models: [{ served_model: 'image', operations: ['openai.images_generations'] }],
  })
  await testEndpoint({ endpoint_id: 1 })
  await updateEndpoint(1, { api_base: 'https://example.org/v1' })

  const calls = vi.mocked(request).mock.calls
  expect(calls).toHaveLength(3)
  for (const [config] of calls) {
    expect(config.timeout).toBeGreaterThan(135_000)
  }
})
