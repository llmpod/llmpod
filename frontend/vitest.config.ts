import { defineConfig } from 'vitest/config'

/**
 * 根级统一 Vitest Workspace:
 * 用单个共享 Vite/线程池纳管全部 7 个包(避免 turbo run test 同时拉起 7 套独立 Vitest × 16 核 worker 踩踏)。
 * 各子包仍保留独立 vitest.config.ts,支持 pnpm --filter <pkg> test 单独运行。
 */
export default defineConfig({
  test: {
    // 持久化 Vue/TS 模块转译缓存到磁盘,重复运行单测跳过冷编译开销
    experimental: {
      fsModuleCache: true,
    },
    projects: [
      'apps/portal-web',
      'apps/tenant-web',
      'apps/admin-web',
      'packages/hooks',
      'packages/naive-ui',
      'packages/http-client',
      'packages/ui-automator',
    ],
  },
})
