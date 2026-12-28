// @vitest-environment happy-dom
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/auth', () => ({ login: vi.fn() }))
vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    goToPlatform: vi.fn(),
    message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
  }
})

import { login } from '@/api/auth'
import { HttpError } from '@repo/http-client'
import { goToPlatform, message, setPortalAuthNotice } from '@repo/hooks'
import LoginView from '@/views/login/index.vue'
import { useController } from '@/views/login/useController'

const LmLottieStub = {
  name: 'LmLottie',
  props: ['src', 'width', 'height', 'fit', 'loop', 'autoplay', 'trigger'],
  template: '<div data-testid="lm-lottie" :data-src="src" :data-fit="fit"><slot /></div>',
}

function mountLoginView() {
  return mount(LoginView, {
    attachTo: document.body,
    global: { stubs: { LmLottie: LmLottieStub } },
  })
}

async function fillCredentials(
  username: string,
  password: string,
  wrapper: ReturnType<typeof mountLoginView>,
) {
  await wrapper.find('input[name="username"]').setValue(username)
  await wrapper.find('input[name="password"]').setValue(password)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  window.history.replaceState(null, '', '/login')
  delete window.__LLMPOD_SETTINGS__
})

describe('portal login 记住我', () => {
  it('已记忆用户名:挂载时回填用户名并勾选记住我', () => {
    localStorage.setItem('portal-login-username', 'remembered-user')
    const wrapper = mountLoginView()
    const usernameInput = wrapper.find('input[name="username"]').element as HTMLInputElement
    const rememberBox = wrapper.find('input[type="checkbox"]').element as HTMLInputElement
    expect(usernameInput.value).toBe('remembered-user')
    expect(rememberBox.checked).toBe(true)
    wrapper.unmount()
  })

  it('未记忆:用户名为空且不勾选', () => {
    const wrapper = mountLoginView()
    const usernameInput = wrapper.find('input[name="username"]').element as HTMLInputElement
    const rememberBox = wrapper.find('input[type="checkbox"]').element as HTMLInputElement
    expect(usernameInput.value).toBe('')
    expect(rememberBox.checked).toBe(false)
    wrapper.unmount()
  })
})

describe('portal login 提交流程', () => {
  it('登录成功:access_domain=platform 落 admin token 并整页跳转', async () => {
    vi.mocked(login).mockResolvedValue({ platform: 'admin', accessToken: 'tok-admin' })
    const wrapper = mountLoginView()
    await fillCredentials('admin', 'secret', wrapper)

    await wrapper.find('form').trigger('submit')
    await vi.waitFor(() => expect(goToPlatform).toHaveBeenCalledWith('admin'))

    expect(login).toHaveBeenCalledWith({ username: 'admin', password: 'secret' })
    expect(localStorage.getItem('admin_access_token')).toBe('tok-admin')
    wrapper.unmount()
  })

  it('access_domain=tenant 落 tenant token 并跳租户端', async () => {
    vi.mocked(login).mockResolvedValue({ platform: 'tenant', accessToken: 'tok-tenant' })
    const wrapper = mountLoginView()
    await fillCredentials('user', 'secret', wrapper)

    await wrapper.find('form').trigger('submit')
    await vi.waitFor(() => expect(goToPlatform).toHaveBeenCalledWith('tenant'))

    expect(localStorage.getItem('tenant_access_token')).toBe('tok-tenant')
    wrapper.unmount()
  })

  it('勾选记住我:登录成功写入用户名;未勾选清除记忆', async () => {
    vi.mocked(login).mockResolvedValue({ platform: 'admin', accessToken: 'tok' })
    const wrapper = mountLoginView()
    await fillCredentials('zhangsan', 'secret', wrapper)
    await wrapper.find('input[type="checkbox"]').setValue(true)

    await wrapper.find('form').trigger('submit')
    await vi.waitFor(() => expect(goToPlatform).toHaveBeenCalledTimes(1))
    expect(localStorage.getItem('portal-login-username')).toBe('zhangsan')
    wrapper.unmount()

    // 未勾选:清除记忆
    localStorage.clear()
    vi.clearAllMocks()
    const wrapper2 = mountLoginView()
    await fillCredentials('lisi', 'secret', wrapper2)
    await wrapper2.find('form').trigger('submit')
    await vi.waitFor(() => expect(goToPlatform).toHaveBeenCalledTimes(1))
    expect(localStorage.getItem('portal-login-username')).toBeNull()
    wrapper2.unmount()
  })

  it('必填缺失:校验拦截不调登录接口不跳转,并渲染校验提示', async () => {
    const controller = useController()
    await expect(controller.submit()).rejects.toBeTruthy()
    expect(login).not.toHaveBeenCalled()
    expect(goToPlatform).not.toHaveBeenCalled()

    const wrapper = mountLoginView()
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('请输入用户名')
    expect(wrapper.text()).toContain('请输入密码')
    expect(login).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('登录成功:携带同平台 ?redirect= 时回跳目标子路径,跨平台 redirect 自动忽略', async () => {
    window.history.replaceState(null, '', '/login?redirect=%2Fadmin%2Flogs%3Fpage%3D2')
    vi.mocked(login).mockResolvedValueOnce({ platform: 'admin', accessToken: 'tok-admin' })
    const wrapper = mountLoginView()
    await fillCredentials('admin', 'secret', wrapper)
    await wrapper.find('form').trigger('submit')
    await vi.waitFor(() => expect(goToPlatform).toHaveBeenCalledWith('admin', '/logs?page=2'))
    wrapper.unmount()

    vi.clearAllMocks()
    window.history.replaceState(null, '', '/login?redirect=%2Fadmin%2Flogs')
    vi.mocked(login).mockResolvedValueOnce({ platform: 'tenant', accessToken: 'tok-tenant' })
    const wrapper2 = mountLoginView()
    await fillCredentials('user', 'secret', wrapper2)
    await wrapper2.find('form').trigger('submit')
    await vi.waitFor(() => expect(goToPlatform).toHaveBeenCalledWith('tenant'))
    wrapper2.unmount()
  })

  it('消费跨页认证提示:401/无权限跳回登录页后展示一次性 warning 提示', () => {
    setPortalAuthNotice('登录已失效,请重新登录')
    const wrapper = mountLoginView()
    expect(message.warning).toHaveBeenCalledWith('登录已失效,请重新登录')
    wrapper.unmount()

    vi.clearAllMocks()
    const wrapper2 = mountLoginView()
    expect(message.warning).not.toHaveBeenCalled()
    wrapper2.unmount()
  })

  it('忘记密码与 SSO 提示', async () => {
    const wrapper = mountLoginView()
    await wrapper.find('.login-link').trigger('click')
    expect(message.error).toHaveBeenCalledWith('请联系管理员重置密码')
    wrapper.unmount()

    const controller = useController()
    controller.handleSsoLogin()
    expect(message.info).toHaveBeenCalledWith('企业SSO登录即将上线')
  })
})

describe('portal login 维护感知', () => {
  it('注入种子维护开启:挂载即横幅常显,文案回落默认', () => {
    window.__LLMPOD_SETTINGS__ = {
      siteName: null,
      siteDescription: null,
      platformName: null,
      logo: null,
      footerText: null,
      themeColor: null,
      mode: null,
      loginBackground: null,
      loginPrimary: null,
      maintenanceMode: true,
      maintenanceMessage: null,
    }
    const wrapper = mountLoginView()

    expect(wrapper.find('.login-alert').exists()).toBe(true)
    expect(wrapper.find('.login-alert').text()).toContain('系统维护中')
    wrapper.unmount()
  })

  it('登录被拒 MAINTENANCE:横幅置位并采用后端文案,不跳转', async () => {
    vi.mocked(login).mockRejectedValue(
      new HttpError({
        type: 'http',
        message: '数据库升级,预计 30 分钟',
        code: 'MAINTENANCE',
        status: 503,
      }),
    )
    const controller = useController()
    controller.form.username = 'user'
    controller.form.password = 'secret'

    // 维护被拒走横幅分支,错误不向上抛(提示已由 http 中间件给出)
    await expect(controller.submit()).resolves.toBeUndefined()

    expect(controller.maintenanceActive.value).toBe(true)
    expect(controller.maintenanceMessage.value).toBe('数据库升级,预计 30 分钟')
    expect(goToPlatform).not.toHaveBeenCalled()
  })

  it('非维护错误(密码错):不置维护横幅', async () => {
    vi.mocked(login).mockRejectedValue(
      new HttpError({ type: 'http', message: '用户名或密码错误', status: 401 }),
    )
    const controller = useController()
    controller.form.username = 'user'
    controller.form.password = 'wrong'

    await expect(controller.submit()).resolves.toBeUndefined()

    expect(controller.maintenanceActive.value).toBe(false)
    expect(goToPlatform).not.toHaveBeenCalled()
  })
})

describe('portal login 自动填充与语义化控件', () => {
  it('凭据字段落在真实 input 上:稳定 name + autocomplete + required,密码可切换显隐', async () => {
    const wrapper = mountLoginView()

    const username = wrapper.find('input[placeholder="用户名"]')
    expect(username.attributes('name')).toBe('username')
    expect(username.attributes('autocomplete')).toBe('username')
    expect(username.attributes('spellcheck')).toBe('false')
    expect(username.attributes('required')).toBeDefined()

    const password = wrapper.find('input[name="password"]')
    expect(password.attributes('type')).toBe('password')
    expect(password.attributes('autocomplete')).toBe('current-password')
    expect(password.attributes('required')).toBeDefined()

    await wrapper.find('.login-eye-btn').trigger('click')
    expect(wrapper.find('input[name="password"]').attributes('type')).toBe('text')
    wrapper.unmount()
  })

  it('外层表单带 id 与 novalidate,提交按钮经 form 属性关联', () => {
    const wrapper = mountLoginView()

    const formEl = wrapper.find('form')
    expect(formEl.attributes('id')).toBe('portal-login-form')
    expect(formEl.attributes('novalidate')).toBeDefined()

    const submitBtn = wrapper.find('button[type="submit"]')
    expect(submitBtn.attributes('form')).toBe('portal-login-form')
    wrapper.unmount()
  })

  it('左侧品牌区启用 LmLottie 并保留静态矢量图回落插槽', () => {
    const wrapper = mountLoginView()

    const lottie = wrapper.find('[data-testid="lm-lottie"]')
    expect(lottie.exists()).toBe(true)
    expect(lottie.attributes('data-src')).toBe('/animations/login-dashboard.json')
    expect(lottie.attributes('data-fit')).toBe('slice')
    expect(lottie.find('img[src="/images/login-bg-left.svg"]').exists()).toBe(true)
    wrapper.unmount()
  })
})
