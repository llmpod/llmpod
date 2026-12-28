import { createRequest } from '@repo/http-client'
import { goToPortalLogin, message } from '@repo/hooks'
import { useAuthStore } from '@/store/auth'

// 接口报错统一走 @repo/hooks 的 message(挂全局 MessageHost):
// 长错误信息自动换行可读,且超 50 字默认不自动关闭,由用户读完后手动关闭
export const { request } = createRequest({
  baseURL: import.meta.env.VITE_TENANT_API_BASE_URL,
  getToken: () => useAuthStore().token,
  onUnauthorized: () => {
    const notice = '登录已失效,请重新登录'
    useAuthStore().clearToken()
    message.warning(notice)
    goToPortalLogin({
      notice,
      redirect: `${window.location.pathname}${window.location.search}${window.location.hash}`,
    })
  },
  onForbidden: () => {
    message.error('无操作权限')
  },
  onError: (msg) => {
    message.error(msg)
  },
})
