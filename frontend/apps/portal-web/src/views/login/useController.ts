import { reactive, ref } from 'vue'
import {
  consumePortalAuthNotice,
  goToPlatform,
  message,
  resolvePlatformRedirect,
  setToken,
} from '@repo/hooks'
import { isHttpError } from '@repo/http-client'
import { login } from '@/api/auth'

const REMEMBER_KEY = 'portal-login-username'
/** 登录表单 id:提交按钮通过 form 属性关联,浏览器/密码管理器据此识别为可保存凭据的登录表单 */
const LOGIN_FORM_ID = 'portal-login-form'

export interface LoginFormModel {
  username: string
  password: string
  remember: boolean
}

export type LoginField = 'username' | 'password'

export function useController() {
  const remembered = localStorage.getItem(REMEMBER_KEY) ?? ''

  // 消费被 401/无菜单权限踢回登录页时携带的一次性原因提示,避免整页刷新吞掉原页 toast
  const pendingNotice = consumePortalAuthNotice()
  if (pendingNotice) {
    message.warning?.(pendingNotice)
  }

  // 维护感知(零接口):首屏横幅读服务端注入的设置种子,被拒后由 catch 分支置位刷新文案
  const maintenanceActive = ref(window.__LLMPOD_SETTINGS__?.maintenanceMode === true)
  const maintenanceMessage = ref(window.__LLMPOD_SETTINGS__?.maintenanceMessage || '系统维护中')

  const form = reactive<LoginFormModel>({
    username: remembered,
    password: '',
    remember: Boolean(remembered),
  })
  const errors = reactive<Record<LoginField, string>>({
    username: '',
    password: '',
  })
  const passwordVisible = ref(false)
  const submitting = ref(false)

  function validateField(field: LoginField): boolean {
    if (field === 'username') {
      errors.username = form.username ? '' : '请输入用户名'
      return !errors.username
    }
    errors.password = form.password ? '' : '请输入密码'
    return !errors.password
  }

  function clearFieldError(field: LoginField): void {
    if (errors[field]) errors[field] = ''
  }

  function validate(): void {
    const usernameValid = validateField('username')
    const passwordValid = validateField('password')
    if (!usernameValid || !passwordValid) {
      throw new Error(errors.username || errors.password)
    }
  }

  async function submit(): Promise<void> {
    if (submitting.value) return
    submitting.value = true
    try {
      validate()
      let result: Awaited<ReturnType<typeof login>>
      try {
        result = await login({
          username: form.username,
          password: form.password,
        })
      } catch (error) {
        // 维护期被拒:按 error_code 分支(勿匹配 message),横幅常显;失败提示已由 http 中间件给出
        if (isHttpError(error) && error.code === 'MAINTENANCE') {
          maintenanceActive.value = true
          maintenanceMessage.value = error.message || '系统维护中'
        }
        return
      }
      setToken(result.platform, result.accessToken)
      // 记住我:仅本地记忆用户名,登录成功后回填
      if (form.remember) localStorage.setItem(REMEMBER_KEY, form.username)
      else localStorage.removeItem(REMEMBER_KEY)
      // 优先回跳同平台的受保护深链接(?redirect=),不匹配或未指定时回账号所属平台默认首页
      const rawRedirect = new URLSearchParams(window.location.search).get('redirect')
      const targetPath = resolvePlatformRedirect(result.platform, rawRedirect)
      if (targetPath) goToPlatform(result.platform, targetPath)
      else goToPlatform(result.platform)
    } finally {
      submitting.value = false
    }
  }

  function togglePasswordVisible(): void {
    passwordVisible.value = !passwordVisible.value
  }

  function handleForgotPassword(): void {
    message.error('请联系管理员重置密码')
  }

  function handleSsoLogin(): void {
    message.info('企业SSO登录即将上线')
  }

  return {
    form,
    errors,
    passwordVisible,
    submitting,
    formId: LOGIN_FORM_ID,
    validateField,
    clearFieldError,
    togglePasswordVisible,
    submit,
    handleForgotPassword,
    handleSsoLogin,
    maintenanceActive,
    maintenanceMessage,
  }
}
