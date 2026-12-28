import { beforeEach, describe, expect, it, vi } from 'vitest'

const routeMock = {
  fullPath: '/nonexistent?foo=1',
  path: '/nonexistent',
}

const routerMock = {
  options: { history: { state: { back: null as string | null } } },
  replace: vi.fn(),
  back: vi.fn(),
}

const authMock = {
  firstMenuName: vi.fn(() => 'dashboard'),
}

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRoute: () => routeMock,
    useRouter: () => routerMock,
  }
})

vi.mock('@/store/auth', () => ({
  useAuthStore: () => authMock,
}))

import { routes } from '@/router/routes'
import { useController } from '@/views/not-found/useController'

beforeEach(() => {
  vi.clearAllMocks()
  routeMock.fullPath = '/nonexistent?foo=1'
  routerMock.options.history.state.back = null
  authMock.firstMenuName.mockReturnValue('dashboard')
})

describe('admin not-found 404 页面与兜底路由', () => {
  it('routes.ts 在 BasicLayout 子路由末尾注册 :pathMatch(.*)* 兜底路由', () => {
    const children = routes[0]?.children ?? []
    const last = children[children.length - 1]
    expect(last?.name).toBe('not-found')
    expect(last?.path).toBe(':pathMatch(.*)*')
  })

  it('goHome:优先跳第一个可用菜单,无可用菜单时回退根路径', () => {
    const { currentPath, goHome } = useController()
    expect(currentPath.value).toBe('/nonexistent?foo=1')

    goHome()
    expect(routerMock.replace).toHaveBeenCalledWith({ name: 'dashboard' })

    authMock.firstMenuName.mockReturnValue('')
    goHome()
    expect(routerMock.replace).toHaveBeenLastCalledWith({ path: '/' })
  })

  it('goBack:有站内上一页时调 router.back,无上一页或上一页为 /login 时回退首页', () => {
    routerMock.options.history.state.back = '/deploy'
    const withBack = useController()
    expect(withBack.canGoBack.value).toBe(true)
    withBack.goBack()
    expect(routerMock.back).toHaveBeenCalledTimes(1)

    routerMock.options.history.state.back = '/login?redirect=%2Fadmin%2Ffoo'
    const fromLogin = useController()
    expect(fromLogin.canGoBack.value).toBe(false)
    fromLogin.goBack()
    expect(routerMock.back).toHaveBeenCalledTimes(1)
    expect(routerMock.replace).toHaveBeenCalledWith({ name: 'dashboard' })
  })
})
