import { cp, mkdir, readdir, readFile, rename, rm, stat, writeFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { brotliCompress, constants as zlibConstants, gzip } from 'node:zlib'
import { promisify } from 'node:util'
import { build, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import vueJsx from '@vitejs/plugin-vue-jsx'
import UnoCSS from 'unocss/vite'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { NaiveUiResolver } from 'unplugin-vue-components/resolvers'
import { createStaticPinyinPlugin, injectThemeBootPlugin } from '../vite.plugins.ts'

const brotliAsync = promisify(brotliCompress)
const gzipAsync = promisify(gzip)

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const distRoot = resolve(root, 'dist')
const APPS = ['portal-web', 'tenant-web', 'admin-web']

const modeArgIndex = process.argv.indexOf('--mode')
const mode =
  modeArgIndex >= 0 && process.argv[modeArgIndex + 1]
    ? process.argv[modeArgIndex + 1]
    : 'production'

/** 合并根与三个 app 的 VITE_* 环境变量(三端前缀互相隔离,无命名冲突)。 */
function collectMergedViteEnv(buildMode) {
  const merged = { ...loadEnv(buildMode, root, 'VITE_') }
  for (const app of APPS) {
    Object.assign(merged, loadEnv(buildMode, resolve(root, 'apps', app), 'VITE_'))
  }
  const define = {}
  for (const [key, value] of Object.entries(merged)) {
    define[`import.meta.env.${key}`] = JSON.stringify(value)
  }
  return define
}

/** 按调用方所在 app 目录把 `@/` 路由到对应 `apps/<app>/src/`,实现单次构建编译三端。 */
function createPerAppAliasPlugin() {
  return {
    name: 'llmpod-per-app-alias',
    enforce: 'pre',
    resolveId: {
      filter: { id: /^@\// },
      async handler(source, importer, options) {
        if (!importer) return null
        const normalized = importer.replace(/\\/g, '/')
        for (const app of APPS) {
          if (normalized.includes(`/apps/${app}/`)) {
            const target = resolve(root, 'apps', app, 'src', source.slice(2))
            return this.resolve(target, importer, { ...options, skipSelf: true })
          }
        }
        if (normalized.includes('/packages/naive-ui/')) {
          const target = resolve(root, 'packages/naive-ui/src', source.slice(2))
          return this.resolve(target, importer, { ...options, skipSelf: true })
        }
        return null
      },
    },
  }
}

/** 把各 app index.html 内的 `/src/main.ts` 改写为根相对 `/apps/<app>/src/main.ts`。 */
function createMultiEntryHtmlPlugin() {
  return {
    name: 'llmpod-multi-entry-html',
    transformIndexHtml: {
      order: 'pre',
      handler(html, ctx) {
        const normalized = (ctx.filename || '').replace(/\\/g, '/')
        for (const app of APPS) {
          if (normalized.endsWith(`/apps/${app}/index.html`)) {
            return html.replace(
              /(<script\b[^>]*\bsrc=["'])\/src\/main\.ts(["'])/,
              `$1/apps/${app}/src/main.ts$2`,
            )
          }
        }
        return html
      },
    },
  }
}

/** 把三端各自的 `virtual:uno.css` 统一收口到同一虚拟模块,确保三端 HTML 均注入共享 UnoCSS 且无重复警告。 */
function createSharedUnoPlugin() {
  const SHARED_ID = '\0llmpod-shared-uno-entry'
  return {
    name: 'llmpod-shared-uno',
    enforce: 'pre',
    resolveId(source, importer) {
      if (source === 'virtual:uno.css' && importer !== SHARED_ID) {
        return SHARED_ID
      }
      return null
    },
    load(id) {
      if (id === SHARED_ID) {
        return "import 'virtual:uno.css'\n"
      }
      return null
    },
  }
}

function LmResolver() {
  return {
    type: 'component',
    resolve: (name) => (name.startsWith('Lm') ? { name, from: '@repo/naive-ui' } : undefined),
  }
}

async function walkFiles(dir) {
  const entries = await readdir(dir, { withFileTypes: true })
  const out = []
  for (const entry of entries) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) out.push(...(await walkFiles(full)))
    else out.push(full)
  }
  return out
}

const COMPRESSIBLE_RE = /\.(js|mjs|css|html|svg|json)$/i
const MIN_COMPRESS_BYTES = 1024

/** 对静态文本产物并行生成 Brotli-11 (.br) 与 Gzip-9 (.gz) 预压缩副本。 */
async function precompressDist(dir) {
  const files = (await walkFiles(dir)).filter((file) => COMPRESSIBLE_RE.test(file))
  let totalRaw = 0
  let totalGz = 0
  let totalBr = 0
  let compressedCount = 0

  const CONCURRENCY = 8
  let cursor = 0
  async function worker() {
    while (cursor < files.length) {
      const file = files[cursor++]
      const info = await stat(file)
      totalRaw += info.size
      if (info.size < MIN_COMPRESS_BYTES) continue
      const buf = await readFile(file)
      const [brBuf, gzBuf] = await Promise.all([
        brotliAsync(buf, {
          params: {
            [zlibConstants.BROTLI_PARAM_MODE]: zlibConstants.BROTLI_MODE_TEXT,
            [zlibConstants.BROTLI_PARAM_QUALITY]: 11,
            [zlibConstants.BROTLI_PARAM_SIZE_HINT]: buf.length,
          },
        }),
        gzipAsync(buf, { level: 9 }),
      ])
      await Promise.all([writeFile(`${file}.br`, brBuf), writeFile(`${file}.gz`, gzBuf)])
      totalBr += brBuf.length
      totalGz += gzBuf.length
      compressedCount++
    }
  }

  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, files.length) }, () => worker()))
  return { totalRaw, totalGz, totalBr, compressedCount }
}

const startMs = performance.now()

await rm(distRoot, { recursive: true, force: true })

await build({
  root,
  base: '/',
  mode,
  publicDir: resolve(root, 'apps/portal-web/public'),
  define: collectMergedViteEnv(mode),
  plugins: [
    createSharedUnoPlugin(),
    createPerAppAliasPlugin(),
    createMultiEntryHtmlPlugin(),
    vue(),
    vueJsx(),
    UnoCSS({ configFile: resolve(root, 'uno.config.ts') }),
    injectThemeBootPlugin(),
    createStaticPinyinPlugin([
      resolve(root, 'apps/admin-web/src'),
      resolve(root, 'apps/tenant-web/src'),
    ]),
    AutoImport({
      imports: ['vue', 'vue-router', 'pinia'],
      vueTemplate: true,
      dts: false,
    }),
    Components({
      resolvers: [NaiveUiResolver(), LmResolver()],
      dts: false,
    }),
  ],
  resolve: {
    alias: {
      '@repo/hooks/theme': resolve(root, 'packages/hooks/src/theme/index.ts'),
      '@repo/hooks/nps-feedback': resolve(
        root,
        'packages/hooks/src/components/nps-feedback/index.ts',
      ),
      '@repo/hooks': resolve(root, 'packages/hooks/src/index.ts'),
      '@repo/http-client/vue': resolve(root, 'packages/http-client/src/vue.ts'),
      '@repo/http-client': resolve(root, 'packages/http-client/src/index.ts'),
      '@repo/naive-ui/styles': resolve(root, 'packages/naive-ui/src/styles/index.css'),
      '@repo/naive-ui/nps-feedback': resolve(
        root,
        'packages/naive-ui/src/components/nps-feedback/index.ts',
      ),
      '@repo/naive-ui': resolve(root, 'packages/naive-ui/src'),
      '@repo/ui-automator': resolve(root, 'packages/ui-automator/src/index.ts'),
    },
  },
  build: {
    outDir: distRoot,
    emptyOutDir: true,
    reportCompressedSize: false,
    rolldownOptions: {
      input: {
        portal: resolve(root, 'apps/portal-web/index.html'),
        tenant: resolve(root, 'apps/tenant-web/index.html'),
        admin: resolve(root, 'apps/admin-web/index.html'),
      },
      output: {
        // 仅固定三端共享的核心框架 chunk(portal/tenant/admin 100% 复用缓存);
        // Naive UI / @repo/* 交由 Rolldown 原生多入口切分,确保 NDataTable/NDatePicker/NTreeSelect
        // 留在各自按需异步 chunk 中,不被强制拉进首屏 modulepreload
        codeSplitting: {
          groups: [
            {
              name: 'vendor-vue',
              test: /[\\/]node_modules[\\/](@vue[\\/]|vue[\\/]|vue-router[\\/])/,
              priority: 30,
            },
            {
              // 仅合并 Naive UI 底层运行时与主题核心(避免 25 个 <3KB 碎片文件),
              // DataTable/DatePicker/TreeSelect/Select 等重型组件仍按路由/表单自然按需拆包
              name: 'vendor-naive-core',
              test: /[\\/]node_modules[\\/](css-render|seemly|vooks|evtd|vueuc|treemate|vdirs|naive-ui[\\/]es[\\/](_internal|_styles|_utils|config-provider|locales|themes))[\\/]/,
              priority: 20,
            },
          ],
        },
      },
    },
  },
})

// 规范化三端 HTML 落点:dist/index.html + dist/tenant/index.html + dist/admin/index.html
await mkdir(resolve(distRoot, 'tenant'), { recursive: true })
await mkdir(resolve(distRoot, 'admin'), { recursive: true })
await rename(resolve(distRoot, 'apps/portal-web/index.html'), resolve(distRoot, 'index.html'))
await rename(resolve(distRoot, 'apps/tenant-web/index.html'), resolve(distRoot, 'tenant/index.html'))
await rename(resolve(distRoot, 'apps/admin-web/index.html'), resolve(distRoot, 'admin/index.html'))
await rm(resolve(distRoot, 'apps'), { recursive: true, force: true })

// 复制 tenant/admin 静态资源(portal public 已由 Vite publicDir 自动复制 → dist/)
for (const app of ['tenant-web', 'admin-web']) {
  const iconsDir = resolve(root, 'apps', app, 'public/icons')
  if (existsSync(iconsDir)) {
    await cp(iconsDir, resolve(distRoot, 'icons'), { recursive: true })
  }
  const animationsDir = resolve(root, 'apps', app, 'public/animations')
  if (existsSync(animationsDir)) {
    await cp(animationsDir, resolve(distRoot, 'animations'), { recursive: true })
  }
  const logoSrc = resolve(root, 'apps', app, 'public/logo.ico')
  const sub = app.replace('-web', '')
  if (existsSync(logoSrc)) {
    await cp(logoSrc, resolve(distRoot, sub, 'logo.ico'))
  }
}

const buildDoneMs = performance.now()
const compressStats = await precompressDist(distRoot)
const totalDoneMs = performance.now()

const kb = (bytes) => `${(bytes / 1024).toFixed(1)} KB`
console.log(
  `\n[unified-build] 打包 ${((buildDoneMs - startMs) / 1000).toFixed(2)}s | 预压缩(${compressStats.compressedCount} files) ${((totalDoneMs - buildDoneMs) / 1000).toFixed(2)}s | 总计 ${((totalDoneMs - startMs) / 1000).toFixed(2)}s`,
)
console.log(
  `[unified-build] 文本产物总量: raw ${kb(compressStats.totalRaw)} | gzip-9 ${kb(compressStats.totalGz)} | brotli-11 ${kb(compressStats.totalBr)}`,
)
console.log(`[unified-build] 输出结构: dist/ (portal) + dist/tenant/ + dist/admin/ + 共享 /assets/`)
