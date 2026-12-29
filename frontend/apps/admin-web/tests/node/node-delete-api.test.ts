import { beforeEach, describe, expect, it, vi } from 'vitest'

// request 链路(http/主题/message)与接口契约无关,整体 mock 掉,只断言真正发出去的配置
vi.mock('@/api/request', () => ({ request: vi.fn() }))

import {
  DELETE_NODE_CLEANUP_TIMEOUT_MS,
  DELETE_NODE_TIMEOUT_MS,
  deleteNode,
} from '@/api/node'
import { request } from '@/api/request'

const requestMock = vi.mocked(request)

beforeEach(() => {
  vi.clearAllMocks()
})

describe('注销节点接口:参数互斥、清理查询参数与超时配置', () => {
  it('普通注销不传清理参数，采用 60s 卸载等待超时', async () => {
    await deleteNode('n1')
    expect(requestMock).toHaveBeenCalledWith({
      url: '/admin/nodes/n1/delete',
      method: 'POST',
      params: undefined,
      timeout: DELETE_NODE_TIMEOUT_MS,
    })
  })

  it('全为 false 等价于普通注销，不传查询参数', async () => {
    await deleteNode('n1', {
      force: false,
      delete_models: false,
      delete_images: false,
      delete_all: false,
    })
    expect(requestMock.mock.calls[0][0]).toMatchObject({
      params: undefined,
      timeout: DELETE_NODE_TIMEOUT_MS,
    })
  })

  it('删除模型与删除推理镜像可单独或同时授权，并启用 165s 清理超时', async () => {
    await deleteNode('n1', { delete_models: true })
    expect(requestMock.mock.calls[0][0]).toMatchObject({
      params: { delete_models: true },
      timeout: DELETE_NODE_CLEANUP_TIMEOUT_MS,
    })

    await deleteNode('n1', { delete_images: true })
    expect(requestMock.mock.calls[1][0]).toMatchObject({
      params: { delete_images: true },
      timeout: DELETE_NODE_CLEANUP_TIMEOUT_MS,
    })

    await deleteNode('n1', { delete_models: true, delete_images: true })
    expect(requestMock.mock.calls[2][0]).toMatchObject({
      params: { delete_models: true, delete_images: true },
      timeout: DELETE_NODE_CLEANUP_TIMEOUT_MS,
    })
  })

  it('清理全部节点数据只传 delete_all=true，不重复传 delete_models/delete_images', async () => {
    await deleteNode('n1', {
      delete_all: true,
      delete_models: true,
      delete_images: true,
    })
    expect(requestMock.mock.calls[0][0]).toMatchObject({
      params: { delete_all: true },
      timeout: DELETE_NODE_CLEANUP_TIMEOUT_MS,
    })
  })

  it('强制移除单独传 force=true，绝不混入清理参数', async () => {
    await deleteNode('n1', {
      force: true,
      delete_all: true,
      delete_models: true,
      delete_images: true,
    })
    expect(requestMock.mock.calls[0][0]).toMatchObject({
      url: '/admin/nodes/n1/delete',
      method: 'POST',
      params: { force: true },
      timeout: DELETE_NODE_TIMEOUT_MS,
    })
  })

  it('透传可选 meta（如 silentError）', async () => {
    await deleteNode('n1', undefined, { silentError: true })
    expect(requestMock.mock.calls[0][0]).toMatchObject({
      meta: { silentError: true },
    })
  })
})
