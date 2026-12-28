import type { Platform } from './types'

/** 跨应用整页跳回登录页的一次性提示存储键(portal- 前缀,sessionStorage 标签页隔离) */
export const PORTAL_AUTH_NOTICE_KEY = 'portal-auth-notice'

export interface GoToPortalLoginOptions {
  /** 登录成功后期望回跳的同源站内路径(须以 /admin 或 /tenant 开头) */
  redirect?: string
  /** 跳回登录页后需要向用户展示的一次性原因提示(如 401 失效 / 无菜单权限) */
  notice?: string
}

/** 写入待登录页消费的一次性认证提示 */
export function setPortalAuthNotice(notice: string): void {
  const trimmed = notice.trim()
  if (!trimmed || typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.setItem(PORTAL_AUTH_NOTICE_KEY, trimmed)
  } catch {
    // 隐私模式或配额受限时静默降级
  }
}

/** 读取并清除待展示的一次性认证提示 */
export function consumePortalAuthNotice(): string | null {
  if (typeof sessionStorage === 'undefined') return null
  try {
    const value = sessionStorage.getItem(PORTAL_AUTH_NOTICE_KEY)
    if (value !== null) sessionStorage.removeItem(PORTAL_AUTH_NOTICE_KEY)
    return value && value.trim() ? value.trim() : null
  } catch {
    return null
  }
}

/**
 * 校验并清洗站内回跳路径:仅接受 /admin 或 /tenant 开头的相对路径,
 * 拒绝协议相对路径(//)、反斜杠、控制字符及跨源 URL,防止开放重定向。
 */
export function sanitizeRedirectPath(redirect?: string | null): string | undefined {
  if (!redirect || typeof redirect !== 'string') return undefined
  const trimmed = redirect.trim()
  if (!trimmed.startsWith('/') || trimmed.startsWith('//')) return undefined
  if (/[\\\r\n\t]/.test(trimmed)) return undefined
  if (!/^\/(admin|tenant)(?:\/|\?|#|$)/.test(trimmed)) return undefined
  return trimmed
}

/**
 * 将安全 redirect 解析为目标平台内的子路径(供 goToPlatform 第二参消费):
 * - 仅当 redirect 归属当前登录成功的同一平台时生效(跨端账号不误跳无权限端);
 * - 剥离平台前缀后若为空或 '/' 则返回 undefined(走默认平台首页)。
 */
export function resolvePlatformRedirect(
  platform: Platform,
  redirect?: string | null,
): string | undefined {
  const safe = sanitizeRedirectPath(redirect)
  if (!safe) return undefined
  const base = platform === 'tenant' ? '/tenant' : '/admin'
  if (
    safe !== base &&
    !safe.startsWith(`${base}/`) &&
    !safe.startsWith(`${base}?`) &&
    !safe.startsWith(`${base}#`)
  ) {
    return undefined
  }
  const subPath = safe.slice(base.length)
  if (!subPath || subPath === '/') return undefined
  return subPath.startsWith('/') ? subPath : `/${subPath}`
}

/** 构造目标平台 URL（相对路径，开发期经 portal proxy、生产同域均同源）。 */
export function buildPlatformUrl(platform: Platform, path = '/dashboard'): string {
  const base = platform === 'tenant' ? '/tenant' : '/admin'
  return `${base}${path}`
}

/** 构造 portal 登录页 URL（可选附带经同源校验的站内 redirect 参数）。 */
export function buildPortalLoginUrl(
  origin: string = window.location.origin,
  redirect?: string,
): string {
  const url = new URL('/login', origin)
  const safeRedirect = sanitizeRedirectPath(redirect)
  if (safeRedirect) url.searchParams.set('redirect', safeRedirect)
  return url.href
}

/** 整页跳转到目标平台默认首页（或指定路径）。 */
export function goToPlatform(platform: Platform, path?: string): void {
  window.location.href = buildPlatformUrl(platform, path)
}

/** 整页跳转到 portal 登录页（可选携带一次性提示与站内 redirect）。 */
export function goToPortalLogin(options?: GoToPortalLoginOptions): void {
  if (options?.notice) setPortalAuthNotice(options.notice)
  window.location.href = buildPortalLoginUrl(window.location.origin, options?.redirect)
}
