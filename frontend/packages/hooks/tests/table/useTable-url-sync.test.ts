// @vitest-environment happy-dom
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', async () => {
  const { reactive } = await import('vue')
  const route = reactive({
    name: 'deploy' as string | undefined,
    query: {} as Record<string, string>,
  })
  const router = {
    replace: vi.fn(({ query }: { query: Record<string, string> }) => {
      route.query = { ...query }
      return Promise.resolve()
    }),
  }
  return {
    useRoute: () => route,
    useRouter: () => router,
    __route: route,
    __router: router,
  }
})

import * as vueRouterMock from 'vue-router'
import { useTable } from '../../src/components/table/useTable'

const route = (
  vueRouterMock as unknown as {
    __route: { name: string | undefined; query: Record<string, string> }
  }
).__route
const router = (
  vueRouterMock as unknown as {
    __router: { replace: ReturnType<typeof vi.fn> }
  }
).__router

afterEach(() => {
  route.name = 'deploy'
  route.query = {}
  router.replace.mockClear()
  document.body.innerHTML = ''
})

describe('useTable URL Query 状态同步', () => {
  it('初始化从 URL query 恢复页码与标量筛选参数,翻页/搜索/重置同步更新 URL 且保留无关 query', async () => {
    route.query = { tab: 'list', page: '3', keyword: 'qwen', status: 'running' }
    const request = vi.fn().mockResolvedValue({
      data: [{ id: 1, name: 'qwen' }],
      total: 50,
    })

    let api!: ReturnType<typeof useTable<{ id: number; name: string }, { keyword: string; status: string }>>
    const wrapper = mount(
      {
        setup() {
          api = useTable({
            request,
            param: { keyword: '', status: '' },
            columns: [{ title: '名称', key: 'name' }],
          })
          return () => h('div', [h(api.LmTable), h(api.LmPage)])
        },
      },
      { attachTo: document.body },
    )

    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(1))
    // 首刷直接携带从 URL 恢复的页码与筛选词
    expect(request.mock.calls[0][0]).toMatchObject({
      page: 3,
      keyword: 'qwen',
      status: 'running',
    })
    expect(api.hasActiveQuery.value).toBe(true)

    // 搜索新关键字:页码回 1,URL 移除默认 page=1 并保留 tab=list
    await api.search({ keyword: 'llama' })
    await nextTick()
    expect(route.query).toEqual({
      tab: 'list',
      keyword: 'llama',
      status: 'running',
    })

    // reset 重置:清空受管筛选与页码参数,仅保留页面自身 tab=list
    await api.reset()
    await nextTick()
    expect(route.query).toEqual({ tab: 'list' })

    wrapper.unmount()
  })
})
