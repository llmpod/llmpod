import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { NaiveUiResolver } from 'unplugin-vue-components/resolvers'
import type { ComponentResolver } from 'unplugin-vue-components/types'
import type { PluginOption } from 'vite'
import { readdirSync, readFileSync, existsSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join, resolve } from 'node:path'
import { fileURLToPath, URL } from 'node:url'

interface AppPluginOptions {
  /** 是否自动引入 vue-router 的 API(useRouter、useRoute 等) */
  router?: boolean
  /** 是否自动引入 pinia 的 API(defineStore、storeToRefs 等) */
  pinia?: boolean
}

/**
 * 解析 Lm 前缀组件到 @repo/naive-ui 具名导出。
 * 模板中 <LmForm>、<LmInput> 等无需显式 import,与 NaiveUiResolver 同构。
 */
function LmResolver(): ComponentResolver {
  return {
    type: 'component',
    resolve: (name: string) => {
      if (name.startsWith('Lm')) {
        return { name, from: '@repo/naive-ui' }
      }
    },
  }
}

/**
 * 为业务应用创建统一的「按需自动引入」插件集合:
 * - AutoImport:自动引入 vue / vue-router / pinia 的 Composition API 与工具函数,模板表达式同样生效。
 * - Components:配合 NaiveUiResolver 自动引入 naive-ui 官方组件(模板中的 <n-button> 等);
 *   配合 LmResolver 自动引入 @repo/naive-ui 的 Lm 前缀封装组件(模板中的 <LmForm> 等)。
 *
 * 两个插件的声明文件生成到各应用 cwd 下的 src/auto-imports.d.ts 与 src/components.d.ts,
 * 已被各应用 tsconfig 的 src 目录匹配规则覆盖,无需额外调整 include。
 *
 * 注意:@repo/naive-ui 的非组件导出(NaiveProvider、createDiscreteApi、useTheme 等)
 * 仍不在自动引入范围,需在源码中显式 import。
 */
export function createAutoImportPlugins(options: AppPluginOptions = {}): PluginOption[] {
  const { router = false, pinia = false } = options

  const imports: Array<string> = ['vue']
  if (router) imports.push('vue-router')
  if (pinia) imports.push('pinia')

  return [
    AutoImport({
      imports,
      vueTemplate: true,
      dts: 'src/auto-imports.d.ts',
    }),
    Components({
      resolvers: [NaiveUiResolver(), LmResolver()],
      dts: 'src/components.d.ts',
    }),
  ]
}

/**
 * 轻量安全压缩 theme.boot.js(不破坏字符串/正则内的 `//` 与 `/*`):
 * 仅做状态机级词法去注释与行首尾空白折叠,把 ~9.1KB 原文压至 ~4.0KB(gz ~1.6KB)。
 */
export function minifyBootScript(source: string): string {
  let out = ''
  let i = 0
  const len = source.length
  while (i < len) {
    const ch = source[i]!
    const next = source[i + 1]
    // 单/双引号字符串原样保留
    if (ch === "'" || ch === '"') {
      const quote = ch
      out += ch
      i += 1
      while (i < len) {
        const c = source[i]!
        out += c
        i += 1
        if (c === '\\' && i < len) {
          out += source[i]!
          i += 1
        } else if (c === quote) {
          break
        }
      }
      continue
    }
    // 块注释跳过
    if (ch === '/' && next === '*') {
      i += 2
      while (i < len && !(source[i] === '*' && source[i + 1] === '/')) i += 1
      i += 2
      continue
    }
    // 行注释跳过(仅在非正则上下文:theme.boot.js 的正则均紧跟在 `(` / `=` / `,` 后,而行注释前为空白或换行)
    if (ch === '/' && next === '/') {
      const prevNonSpace = out.trimEnd().slice(-1)
      const isLineComment = i === 0 || source[i - 1] === '\n' || source[i - 1] === ' ' || source[i - 1] === '\t' || prevNonSpace === ';' || prevNonSpace === '{' || prevNonSpace === '}'
      if (isLineComment && prevNonSpace !== ':' && prevNonSpace !== '(' && prevNonSpace !== '=') {
        while (i < len && source[i] !== '\n') i += 1
        continue
      }
    }
    // 正则字面量原样保留(遇到紧跟在 `(`/`,`/`=`/`!` 后的 `/`)
    if (ch === '/') {
      const prev = out.trimEnd().slice(-1)
      if ('(,=!?:[&|;{}'.includes(prev)) {
        out += ch
        i += 1
        let inClass = false
        while (i < len) {
          const c = source[i]!
          out += c
          i += 1
          if (c === '\\' && i < len) {
            out += source[i]!
            i += 1
          } else if (c === '[') {
            inClass = true
          } else if (c === ']') {
            inClass = false
          } else if (c === '/' && !inClass) {
            break
          }
        }
        continue
      }
    }
    out += ch
    i += 1
  }
  return out
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .join('\n')
}

/**
 * 将根目录 theme.boot.js 压缩后内联注入 index.html <head> 最前面,
 * 使主题(明暗 + 主色)在业务 bundle 加载前同步就位,避免首屏闪屏。
 * 三个应用共用同一份脚本,存储键约定见脚本头部注释。
 */
export function injectThemeBootPlugin(): PluginOption {
  const bootScript = minifyBootScript(
    readFileSync(fileURLToPath(new URL('./theme.boot.js', import.meta.url)), 'utf-8'),
  )
  return {
    name: 'inject-theme-boot',
    transformIndexHtml: () => [
      { tag: 'script', children: bootScript, injectTo: 'head-prepend' },
    ],
  }
}

const VIRTUAL_PINYIN_ID = 'virtual:llmpod-pinyin-map'
const RESOLVED_VIRTUAL_PINYIN_ID = `\0${VIRTUAL_PINYIN_ID}`
const CJK_RE = /[\u4e00-\u9fff]/
const STRING_LITERAL_RE = /(['"])((?:\\.|(?!\1)[^\\\r\n])+)\1/g

type PinyinFn = (
  text: string,
  options?: { toneType?: 'none'; type?: 'array'; pattern?: 'first' },
) => string[]

function loadBuildTimePinyin(): PinyinFn {
  const roots = [
    new URL('./package.json', import.meta.url),
    new URL('./packages/naive-ui/package.json', import.meta.url),
  ]
  for (const pkgUrl of roots) {
    try {
      const req = createRequire(pkgUrl)
      const mod = req('pinyin-pro') as { pinyin: PinyinFn }
      if (typeof mod.pinyin === 'function') return mod.pinyin
    } catch {
      // 尝试下一个解析根
    }
  }
  throw new Error('[createStaticPinyinPlugin] 无法加载构建期依赖 pinyin-pro')
}

function collectPinyinSourceFiles(srcRoots: string[]): string[] {
  const files: string[] = []
  const walk = (dir: string) => {
    if (!existsSync(dir)) return
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        walk(full)
      } else if (entry.name === 'search.ts' || entry.name === 'tabs.ts') {
        files.push(full)
      }
    }
  }
  for (const root of srcRoots) {
    const menusFile = join(root, 'layouts', 'menus.ts')
    if (existsSync(menusFile)) files.push(menusFile)
    walk(join(root, 'views'))
  }
  return files
}

function buildStaticPinyinModule(srcRoots: string[]): string {
  const pinyin = loadBuildTimePinyin()
  const labels = new Set<string>()
  for (const file of collectPinyinSourceFiles(srcRoots)) {
    const content = readFileSync(file, 'utf-8')
    STRING_LITERAL_RE.lastIndex = 0
    let match: RegExpExecArray | null
    while ((match = STRING_LITERAL_RE.exec(content)) !== null) {
      const text = match[2]!
      if (CJK_RE.test(text) && text.length <= 40) labels.add(text)
    }
  }

  const pinyinMap: Record<string, [string, string]> = {}
  const pinyinChars: Record<string, string> = {}
  const sortedLabels = [...labels].sort()
  for (const label of sortedLabels) {
    const full = pinyin(label, { toneType: 'none', type: 'array' }).join('').toLowerCase()
    const first = pinyin(label, { pattern: 'first', toneType: 'none', type: 'array' })
      .join('')
      .toLowerCase()
    pinyinMap[label] = [full, first]
    for (const ch of label) {
      if (CJK_RE.test(ch) && !(ch in pinyinChars)) {
        pinyinChars[ch] = pinyin(ch, { toneType: 'none', type: 'array' }).join('').toLowerCase()
      }
    }
  }

  return `export const pinyinMap = ${JSON.stringify(pinyinMap)};\nexport const pinyinChars = ${JSON.stringify(pinyinChars)};\n`
}

/**
 * 构建期静态拼音表插件:
 * 在构建/开发启动时扫描 menus.ts、search.ts、tabs.ts 中的中文标签并用 pinyin-pro 预计算全拼与首字母,
 * 输出 ~3KB 静态映射 virtual:llmpod-pinyin-map,彻底消除浏览器端 280KB×2 的 pinyin-pro 运行时依赖。
 */
export function createStaticPinyinPlugin(srcRoots?: string[]): PluginOption {
  const defaultRoots = [
    fileURLToPath(new URL('./apps/admin-web/src', import.meta.url)),
    fileURLToPath(new URL('./apps/tenant-web/src', import.meta.url)),
  ]
  const resolvedRoots = (srcRoots?.length ? srcRoots : defaultRoots).map((dir) => resolve(dir))

  return {
    name: 'llmpod-static-pinyin',
    resolveId(id) {
      if (id === VIRTUAL_PINYIN_ID) return RESOLVED_VIRTUAL_PINYIN_ID
    },
    load(id) {
      if (id === RESOLVED_VIRTUAL_PINYIN_ID) {
        return buildStaticPinyinModule(resolvedRoots)
      }
    },
    handleHotUpdate(ctx) {
      const normalized = ctx.file.replace(/\\/g, '/')
      if (
        normalized.endsWith('/layouts/menus.ts') ||
        normalized.endsWith('/search.ts') ||
        normalized.endsWith('/tabs.ts')
      ) {
        const mod = ctx.server.moduleGraph.getModuleById(RESOLVED_VIRTUAL_PINYIN_ID)
        if (mod) {
          ctx.server.moduleGraph.invalidateModule(mod)
          return [mod]
        }
      }
    },
  }
}
