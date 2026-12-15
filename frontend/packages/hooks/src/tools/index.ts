// 无副作用公共工具方法,按需从底层包转出;后续按需补充（date/bytes/number/string 等）
export { copyToClipboard } from '@repo/naive-ui/utils/clipboard'
export { formatDecimal, formatSignedAmount } from './decimal'
export { escapeHtml } from './html'
export { lazyRetryable } from './promise'
export { dismissSplash, type DismissSplashOptions } from './splash'
