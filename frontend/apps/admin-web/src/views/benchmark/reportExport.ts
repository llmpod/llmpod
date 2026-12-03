import { DEFAULT_BRAND_CONFIG, escapeHtml, IMAGE_LOGO_RE } from '@repo/hooks'
import {
  BENCHMARK_PERCENTILES,
  BOUND_ENDPOINTS_DETAIL_LABEL,
  buildBoundEndpointGroups,
  buildModelProfile,
  EFFORT_LABELS,
  failureKindLabel,
  formatDateTime,
  formatDuration,
  formatNumber,
  formatPercent,
  formatStageRangeLabel,
  intervalToStageRow,
  MODE_NAMES,
  RUN_STATUS_MAP,
  runErrorKindLabel,
  type BenchmarkBindingSnapshot,
  type BenchmarkDeploymentSnapshot,
  type BenchmarkReportData,
  type BenchmarkStageRow,
  type BoundEndpointGroup,
  type BoundEndpointProtocolItem,
} from './useStore'

/** 导出报告消费的品牌信息（均可选，留空回落产品默认名称与默认 SVG 标） */
export interface ReportBrandOptions {
  /** 平台名称（品牌信息中的 platformName） */
  platformName?: string
  /** 品牌 logo：图片 URL / data:image / 相对路径 / Emoji 文本 */
  logo?: string
}

/** 默认产品 logo 矢量路径（与 LmLogo.vue / index.html 同源的 newlogo.svg 几何，固定品牌蓝 #0473F6） */
const DEFAULT_LOGO_SVG_BODY =
  '<g fill-rule="evenodd">' +
  '<path d="M 159 0.4 L 171.4 0.4 L 181.8 3.2 L 211.2 18.8 L 211.8 19.6 L 242.4 36.4 L 243 37.2 L 290 63.2 Q 289.5 64.4 291 64 L 298 67.6 L 298.6 68.4 L 304.8 71.6 L 305.8 73.2 L 310 77 L 310.6 78 L 311.6 78.6 L 318 90.6 Q 319.9 96.5 319.6 104.6 L 318 114.6 L 313.2 125.6 L 312.4 126.2 L 311.2 128.4 L 310 129 L 306.6 133.2 L 305.6 133.8 L 304.6 135.2 L 301.2 137.2 L 301.2 138 L 299.4 138.8 L 293.2 142 L 293 142.8 L 291.8 143.2 L 254 162.4 L 253.4 163.2 L 250.4 164.4 L 249.8 165.2 L 215.6 182.4 L 215 183.2 L 211.6 184.4 Q 212.1 185.6 210.6 185.2 L 206.8 186.8 L 206.2 187.6 L 194.6 193.2 L 187.2 199.8 L 186.6 200.8 Q 182.3 205.5 180.8 213 L 181 213.6 L 180.4 213.8 L 180.4 219 L 180 222.6 L 180 223.4 L 180.4 224.2 L 180 225.4 L 180.4 226.6 L 180 227.4 L 180 228.2 L 180.4 233 L 180 238.6 L 180.4 246.6 L 180 247.8 L 180.4 248.6 L 180 249.8 L 180 250.6 L 180.4 254.2 L 180 257.8 L 180.4 285.4 L 180 288.6 L 180.4 331 L 180 332.2 Q 178.8 339.7 174.8 344 Q 170.2 348.3 163 350.4 L 162.2 350 L 152.2 350.4 L 147.6 349.6 Q 148.1 348.3 146.2 348.8 L 114 332 L 113.4 331.2 L 107 327.6 Q 106.2 328.8 105.4 326.8 L 101.6 325 L 101 324.4 L 97.2 322.8 Q 97.7 321.6 96.2 322 L 88.6 317.6 L 88 317.8 L 87.4 316.8 Q 82.4 315.6 79.4 312.4 L 77.2 312 L 76.6 311.2 L 73.2 309.6 Q 73.7 308.4 72.2 308.8 L 69.6 307.6 Q 70.1 306.4 68.6 306.8 L 41.2 291.8 L 40.2 291.2 L 17.2 278.2 L 16.6 277.6 L 12.4 274.2 L 11.4 272.8 L 10.8 272.2 L 7.6 267.6 L 6.8 267 L 2 258.2 L 0 248.2 L 0 247.4 L 0.4 246.6 L 0 105 L 0.4 103.8 L 2 93 L 6 85.8 Q 4.8 85 6.8 84.2 L 8.8 80.8 L 10.8 79.4 L 13.4 76.4 L 14.6 75.6 L 15.2 74.4 L 27.4 67.2 L 43.2 59.6 L 43.8 58.8 L 51.2 55.2 Q 50.7 54 52.2 54.4 L 61 49.2 L 62.2 48.8 L 67.6 46.2 L 67.8 45.6 L 68.4 45.8 Q 68 44.6 69.8 45.2 L 72.4 44 L 73 43.2 L 80 39.4 L 80.2 38.8 L 81 38.8 L 85.2 36.8 Q 84.7 35.6 86.2 36 L 116.8 20 L 117 19.2 L 118.2 18.8 L 144.6 4.4 L 152.4 2 L 152.6 1.2 L 153.4 1.2 L 159 0.4 Z M 163 39 L 157 40 L 152 42 L 138 49 Q 136 49 137 50 L 136 50 Q 134 50 135 51 L 133 51 L 129 54 L 128 55 L 126 55 L 105 67 L 104 67 L 88 76 L 88 76 L 79 80 L 79 81 L 75 82 L 74 84 L 68 86 L 68 87 L 67 87 L 67 88 L 55 94 L 54 94 Q 48 96 44 100 L 40 106 Q 40 107 39 107 L 37 117 L 37 235 L 38 241 L 42 247 L 42 248 L 44 250 L 45 251 L 46 252 L 49 254 L 50 255 L 56 258 Q 57 258 57 259 L 60 260 Q 62 260 61 261 L 117 292 Q 119 291 118 292 L 132 300 L 135 300 L 139 299 L 142 297 L 142 296 Q 144 295 144 290 L 144 289 L 144 287 L 144 286 L 144 285 L 144 279 L 144 258 L 144 257 L 144 242 L 144 235 L 144 234 Q 142 217 145 205 L 145 203 L 146 203 L 147 197 Q 146 195 148 195 L 148 193 L 148 192 L 150 187 Q 150 186 151 186 L 156 179 L 156 178 L 160 173 L 161 172 L 163 169 L 175 160 L 186 155 L 187 154 L 191 153 Q 192 153 192 152 L 216 140 Q 217 140 217 139 L 233 131 Q 233 129 234 130 L 234 129 L 237 128 Q 238 129 238 128 L 243 125 Q 244 126 244 124 L 245 124 L 246 123 L 274 109 L 277 104 L 277 101 L 275 98 L 269 94 Q 268 95 268 94 L 266 92 L 265 92 L 249 83 L 249 82 L 245 81 Q 244 81 244 80 L 241 79 L 240 78 L 240 78 L 231 72 L 229 72 L 229 72 L 226 70 L 226 70 L 226 70 L 217 65 L 217 64 L 214 63 Q 212 64 213 62 L 211 62 L 209 61 L 208 60 L 186 48 Q 185 48 185 47 L 173 41 Q 171 41 172 40 L 171 40 L 169 40 L 163 39 Z" />' +
  '<path d="M 93 104.8 L 97 105.2 L 97.8 104.8 Q 104.2 106.2 108 110.2 L 108.6 110.8 Q 113.5 115.1 114 123.8 L 114 255 L 112.4 258.4 L 108.6 258.8 L 85.4 246 L 82 243 L 80.8 240.8 L 79.6 240.2 L 78.4 236.8 Q 77.2 237.3 77.6 235.8 L 77.2 234.6 L 76.4 230.8 L 75.6 230.6 L 76 229.4 L 75.2 206.2 L 75.6 198.2 L 75.6 197.4 L 75.2 193 L 75.6 191 L 75.2 190.2 L 75.6 182.6 L 75.6 181.8 L 75.2 144.6 L 75.6 143.8 L 75.6 143 L 75.2 138.2 L 75.6 132.6 L 75.2 131.8 L 75.6 121.8 L 77.2 116.2 L 80 111.6 L 82.8 109.4 L 83 108.8 L 84.2 108.4 L 89.4 105.6 L 93 104.8 Z" />' +
  '<path d="M 296.2 175.6 L 304.2 176 L 310.8 178.8 L 311.4 180 L 312.8 181 L 313.4 181.6 L 317.6 187 L 320 193.8 L 320 201.8 Q 318.8 208.5 315.6 212.8 L 314.4 213.4 L 311 217.2 L 304.6 221.2 L 288 228.8 Q 288.5 230 287 229.6 L 265.6 240 L 265 240.8 L 260.8 242.4 Q 261.3 243.6 259.8 243.2 L 256.8 244.4 L 256.2 245.2 L 252.4 247.6 L 251.2 250 L 250 250.6 L 249.2 253.2 L 248.4 253.4 L 248.6 254 L 248 255 Q 246.3 257.5 246.4 261.8 L 246.4 303 L 242.4 313.8 L 239.8 317.2 L 238.8 317.8 L 237.4 319.6 L 236.4 320.2 L 235.8 320.8 L 211 334.4 L 208.2 334.4 L 206 332.8 L 206 254.6 L 206.8 248.6 L 209.6 240.6 L 209.4 240 Q 210.6 240.3 210 238.6 L 213.2 231.6 L 214 231 L 219.6 222.4 L 221.6 221.6 L 223 219.6 L 223.6 219 L 235 211.2 L 235.8 211.2 L 236.4 210.6 L 237.4 210.4 L 259.6 199.6 Q 259.1 198.3 261 198.8 L 264.4 197.2 Q 263.9 196 265.4 196.4 L 277.2 190.2 L 277.8 189.6 L 279.2 187.6 L 280 187 L 284.6 180.8 Q 289 176.8 296.2 175.6 Z" />' +
  '</g>'

const DEFAULT_LOGO_SVG_DATA_URI = `data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 350.8" fill="#0473F6">${DEFAULT_LOGO_SVG_BODY}</svg>`,
)}`

const LOGO_FETCH_TIMEOUT_MS = 3000
const LOGO_MAX_BYTES = 2 * 1024 * 1024

/** 将协议相对/根相对图片地址归一化为绝对 URL，避免离线 HTML（file://）相对路径解析失效 */
function normalizeLogoUrl(rawUrl: string): string {
  if (/^data:image/i.test(rawUrl) || /^https?:\/\//i.test(rawUrl)) return rawUrl
  if (rawUrl.startsWith('//')) {
    const protocol =
      typeof window !== 'undefined' &&
      (window.location?.protocol === 'http:' || window.location?.protocol === 'https:')
        ? window.location.protocol
        : 'https:'
    return `${protocol}${rawUrl}`
  }
  if (rawUrl.startsWith('/') && typeof window !== 'undefined' && window.location?.href) {
    try {
      const origin = window.location.origin
      if (origin && origin !== 'null') {
        return new URL(rawUrl, window.location.href).href
      }
    } catch {
      return rawUrl
    }
  }
  return rawUrl
}

function blobToDataUri(blob: Blob): Promise<string | null> {
  return new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : ''
      resolve(/^data:image\//i.test(result) ? result : null)
    }
    reader.onerror = () => resolve(null)
    reader.readAsDataURL(blob)
  })
}

async function fetchSameOriginImageAsDataUri(url: string): Promise<string | null> {
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), LOGO_FETCH_TIMEOUT_MS) : null
  try {
    const response = await fetch(url, controller ? { signal: controller.signal } : undefined)
    if (!response.ok) return null
    const blob = await response.blob()
    if (!blob.type.startsWith('image/') || blob.size === 0 || blob.size > LOGO_MAX_BYTES) {
      return null
    }
    return await blobToDataUri(blob)
  } catch {
    return null
  } finally {
    if (timer !== null) clearTimeout(timer)
  }
}

/**
 * 解析离线报告可用的品牌 logo：
 * - 空串 / Emoji / data:image 原样返回；
 * - 同源图片 URL（含根相对路径）优先拉取转为内嵌 data:image，确保离线打开与打印不丢图；
 * - 跨域图片与拉取异常时回落绝对 URL，不触发跨域报错也不阻断报告下载。
 */
export async function resolveReportBrandLogo(logo?: string): Promise<string> {
  const value = (logo ?? '').trim()
  if (!value || !IMAGE_LOGO_RE.test(value) || /^data:image/i.test(value)) return value
  const resolvedUrl = normalizeLogoUrl(value)
  if (
    typeof window !== 'undefined' &&
    typeof fetch === 'function' &&
    typeof FileReader !== 'undefined' &&
    (window.location?.protocol === 'http:' || window.location?.protocol === 'https:')
  ) {
    try {
      const target = new URL(resolvedUrl, window.location.href)
      if (target.origin === window.location.origin) {
        const inlineDataUri = await fetchSameOriginImageAsDataUri(target.href)
        if (inlineDataUri) return inlineDataUri
      }
    } catch {
      // 解析或拉取失败静默回落绝对地址
    }
  }
  return resolvedUrl
}

function buildReportFaviconLink(logo: string): string {
  if (!logo) {
    return `<link rel="icon" type="image/svg+xml" href="${DEFAULT_LOGO_SVG_DATA_URI}" />`
  }
  if (IMAGE_LOGO_RE.test(logo)) {
    const normalized = normalizeLogoUrl(logo)
    const mime = /^data:(image\/[a-z+.-]+)(?:[;,]|$)/i.exec(normalized)?.[1]
    const typeAttr = mime ? ` type="${escapeHtml(mime)}"` : ''
    return `<link rel="icon"${typeAttr} href="${escapeHtml(normalized)}" />`
  }
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">' +
    `<text y=".9em" font-size="90">${escapeHtml(logo)}</text></svg>`
  return `<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,${encodeURIComponent(svg)}" />`
}

function buildBrandLogoHtml(logo: string, brandName: string): string {
  if (!logo) {
    return `<svg class="brand-logo-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 350.8" width="22" height="24" fill="#0473F6" aria-hidden="true">${DEFAULT_LOGO_SVG_BODY}</svg>`
  }
  if (IMAGE_LOGO_RE.test(logo)) {
    const src = normalizeLogoUrl(logo)
    return `<img class="brand-logo-img" src="${escapeHtml(src)}" alt="${escapeHtml(brandName)}" />`
  }
  return `<span class="brand-logo-text" aria-hidden="true">${escapeHtml(logo)}</span>`
}

interface ReportSeriesItem {
  key: 'ttft50' | 'ttft90' | 'ttft95' | 'ttft99' | 'speed' | 'tps' | 'concurrency'
  label: string
  color: string
  dash?: string
}

function axisLabel(value: number): string {
  if (value >= 10000) return `${formatNumber(value / 1000, value % 1000 ? 1 : 0)}K`
  return formatNumber(value, value > 0 && value < 10 && value % 1 ? 1 : 0)
}

function buildReportChartSvg(
  title: string,
  rows: readonly BenchmarkStageRow[],
  series: readonly ReportSeriesItem[],
  unit: string,
  emptyText: string,
  bars = false,
): string {
  const width = 460
  const height = 190
  const left = 46
  const right = 16
  const top = 28
  const bottom = 38
  const values = rows
    .flatMap((row) => series.map((item) => row[item.key]))
    .filter((value): value is number => value != null)

  const legend =
    series.length > 1
      ? `<div class="chart-legend">${series
          .map(
            (item) =>
              `<span class="legend-item"><i style="border-top:2px ${item.dash ? 'dashed' : 'solid'} ${item.color}"></i>${escapeHtml(item.label)}</span>`,
          )
          .join('')}</div>`
      : ''

  if (!values.length) {
    return `<section class="chart-box"><div class="chart-head"><strong>${escapeHtml(title)}</strong><span>${escapeHtml(unit)}</span></div>${legend}<div class="chart-empty">${escapeHtml(emptyText)}</div></section>`
  }

  const rawMax = Math.max(1, ...values) * 1.12
  const magnitude = Math.pow(10, Math.floor(Math.log10(rawMax / 4)))
  const stepUnit = [1, 1.5, 2, 2.5, 4, 5, 7.5, 10].find((step) => step >= rawMax / 4 / magnitude) ?? 10
  const tickStep = stepUnit * magnitude
  const maxValue = tickStep * 4
  const endTime = rows[rows.length - 1]?.to || 1
  const mapX = (seconds: number) => left + ((width - left - right) * seconds) / endTime
  const mapY = (value: number) => height - bottom - (value / maxValue) * (height - top - bottom)

  const gridLines = Array.from({ length: 5 }, (_, index) => {
    const value = tickStep * index
    const posY = mapY(value)
    return `<line x1="${left}" x2="${width - right}" y1="${posY}" y2="${posY}" stroke="#e9e9ef" stroke-width="1"/><text x="${left - 8}" y="${posY + 4}" text-anchor="end" font-size="10" fill="#6b7280">${escapeHtml(axisLabel(value))}</text>`
  }).join('')

  const xTicks = Array.from({ length: 5 }, (_, index) => {
    const value = (endTime * index) / 4
    const anchor = index === 0 ? 'start' : index === 4 ? 'end' : 'middle'
    return `<text x="${mapX(value)}" y="${height - bottom + 16}" text-anchor="${anchor}" font-size="10" fill="#6b7280">${escapeHtml(axisLabel(value))}</text>`
  }).join('')

  const shapes = series
    .map((item) => {
      if (bars) {
        return rows
          .map((row) => {
            const val = row[item.key]
            if (val == null) return ''
            const xStart = mapX(row.from) + 1
            const barWidth = Math.max(1, mapX(row.to) - mapX(row.from) - 2)
            const yTop = mapY(val)
            return `<rect x="${xStart}" y="${yTop}" width="${barWidth}" height="${mapY(0) - yTop}" fill="${item.color}" opacity="0.7" rx="1"/>`
          })
          .join('')
      }
      let path = ''
      let hasPrev = false
      const dots: string[] = []
      for (const row of rows) {
        const val = row[item.key]
        if (val == null) {
          hasPrev = false
          continue
        }
        const posX = mapX((row.from + row.to) / 2)
        const posY = mapY(val)
        path += `${hasPrev ? ' L ' : ' M '}${posX},${posY}`
        hasPrev = true
        if (rows.length <= 24) {
          dots.push(`<circle cx="${posX}" cy="${posY}" r="2.6" fill="${item.color}"/>`)
        }
      }
      const dashAttr = item.dash ? ` stroke-dasharray="${item.dash}"` : ''
      return `<path d="${path}" fill="none" stroke="${item.color}" stroke-width="2"${dashAttr}/>${dots.join('')}`
    })
    .join('')

  return `<section class="chart-box"><div class="chart-head"><strong>${escapeHtml(title)}</strong><span>${escapeHtml(unit)}</span></div>${legend}<svg viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${escapeHtml(title)}">${gridLines}${shapes}${xTicks}<text x="${width - right}" y="${height - 4}" text-anchor="end" font-size="10" fill="#6b7280">时间 / 秒</text></svg></section>`
}

function renderFieldGrid(items: ReadonlyArray<readonly [string, string | null]>, columns = 3): string {
  return `<div class="field-grid" style="grid-template-columns:repeat(${columns},minmax(0,1fr))">${items
    .map(
      ([label, value]) =>
        `<div class="field-item"><div class="field-label">${escapeHtml(label)}</div><div class="field-value">${escapeHtml(value ?? '—')}</div></div>`,
    )
    .join('')}</div>`
}

function formatExportPrimaryStatus(proto: BoundEndpointProtocolItem): string {
  if (!proto.enabled) {
    return proto.healthStatus === 'healthy' ? '已停用' : `${proto.healthLabel} · 已停用`
  }
  return proto.healthLabel
}

function resolveExportStatusClass(proto: BoundEndpointProtocolItem): string {
  if (proto.pillTone === 'down') return 'ep-status--down'
  if (proto.pillTone === 'warn') return 'ep-status--warn'
  if (proto.pillTone === 'muted' || !proto.enabled) return 'ep-status--muted'
  return proto.benchmarkable ? 'ep-status--ok' : 'ep-status--muted'
}

function buildExportCardCorner(group: BoundEndpointGroup, hasMixedSources: boolean): string {
  const parts: string[] = []
  if (hasMixedSources) parts.push(group.sourceLabel)
  if (group.providerName) parts.push(group.providerName)
  return parts.join(' · ')
}

function buildExportCardMeta(group: BoundEndpointGroup): string {
  const parts: string[] = []
  if (group.deploymentName && !group.name.startsWith(group.deploymentName)) {
    parts.push(`部署 ${group.deploymentName}`)
  }
  if (group.upstreamType === 'external' && group.servedModel && group.servedModel !== group.name) {
    parts.push(group.servedModel)
  }
  if (group.uniformRouting && group.weight != null && group.priority != null) {
    parts.push(`权重 ${group.weight} · 优先级 ${group.priority}`)
  }
  return parts.join(' · ')
}

function renderBoundEndpointsHtml(
  bindings: readonly BenchmarkBindingSnapshot[] | null | undefined,
  deployments: readonly BenchmarkDeploymentSnapshot[] | null | undefined,
): string {
  const summary = buildBoundEndpointGroups(bindings, deployments)
  if (!summary.totalBindings) {
    return '<h2>绑定端点</h2><div class="empty-block"><p>暂无绑定端点快照</p></div>'
  }

  const metaParts = [
    `${formatNumber(summary.groupCount)} 个端点`,
    `可压测 ${formatNumber(summary.benchmarkableCount)} / ${formatNumber(summary.totalBindings)}`,
    ...(summary.abnormalCount > 0 ? [`异常 ${formatNumber(summary.abnormalCount)}`] : []),
  ]

  const cardsHtml = summary.groups
    .map((group) => {
      const corner = buildExportCardCorner(group, summary.hasMixedSources)
      const cornerHtml = corner ? `<span class="ep-corner">${escapeHtml(corner)}</span>` : ''
      const meta = buildExportCardMeta(group)
      const metaHtml = meta ? `<div class="ep-sub">${escapeHtml(meta)}</div>` : ''
      const rowsHtml = group.protocols
        .map((proto) => {
          const routingTag = !group.uniformRouting
            ? `<span class="ep-proto-routing">权重 ${escapeHtml(String(proto.weight))} / 优先级 ${escapeHtml(String(proto.priority))}</span>`
            : ''
          const benchmarkHtml = proto.benchmarkable
            ? '<span class="ep-sep">·</span><span class="ep-bench">可压测</span>'
            : ''
          return `<div class="ep-row"><div class="ep-proto"><span>${escapeHtml(proto.protocolLabel)}</span>${routingTag}</div><div class="ep-state"><i class="ep-dot ep-dot--${proto.pillTone}"></i><span class="${resolveExportStatusClass(proto)}">${escapeHtml(formatExportPrimaryStatus(proto))}</span>${benchmarkHtml}</div></div>`
        })
        .join('')

      return `<div class="ep-card"><div class="ep-card-head"><div class="ep-name">${escapeHtml(group.name)}</div>${cornerHtml}</div>${metaHtml}<div class="ep-card-body">${rowsHtml}</div></div>`
    })
    .join('')

  return `<h2>绑定端点</h2>
    <div class="section-meta">${escapeHtml(metaParts.join(' · '))}</div>
    <div class="ep-grid">${cardsHtml}</div>`
}

/** 基于 GET /runs/{id}/report 的同一份数据源，生成可离线浏览并支持打印另存 PDF 的 HTML 报告 */
export function buildReportHtml(
  report: BenchmarkReportData,
  primaryHex = '#1261a8',
  brand?: ReportBrandOptions,
): string {
  const { run, intervals, definitions, incomplete, incomplete_reason } = report
  const rows = (intervals ?? []).map(intervalToStageRow)
  const profile = buildModelProfile(run.model_snapshot)
  const summary = run.summary
  const cfg = run.config
  const modeLabel = MODE_NAMES[run.mode] ?? run.mode
  const statusLabel = RUN_STATUS_MAP[run.status]?.label ?? run.status
  const reportTime = formatDateTime(run.finished_at ?? run.created_at)
  const safePrimary = /^#[0-9a-fA-F]{3,8}$/.test(primaryHex) ? primaryHex : '#1261a8'
  const brandName = brand?.platformName?.trim() || DEFAULT_BRAND_CONFIG.platformName
  const brandLogo = brand?.logo?.trim() || ''
  const brandLogoHtml = buildBrandLogoHtml(brandLogo, brandName)
  const faviconLinkHtml = buildReportFaviconLink(brandLogo)

  const alertsHtml: string[] = []
  if (incomplete || run.status === 'failed') {
    const reason = incomplete_reason || run.error_message || runErrorKindLabel(run.error_kind)
    alertsHtml.push(
      `<div class="alert alert-error"><strong>数据不完整（${escapeHtml(runErrorKindLabel(run.error_kind))}）</strong><div>${escapeHtml(reason)}</div></div>`,
    )
  }
  if (summary?.client_limited) {
    alertsHtml.push(
      '<div class="alert alert-warn"><strong>客户端发压受限提示</strong><div>发压端事件循环出现过饱和（client_limited），测得性能数据可能受发压客户端影响，不能直接归因于模型本身。</div></div>',
    )
  }

  const inputKnownHint =
    summary && summary.input_tokens_known < summary.succeeded
      ? `（不完整：${summary.input_tokens_known}/${summary.succeeded}）`
      : ''
  const outputKnownHint =
    summary && summary.output_tokens_known < summary.succeeded
      ? `（不完整：${summary.output_tokens_known}/${summary.succeeded}）`
      : ''

  const summaryItems: Array<[string, string]> = [
    [
      '全程输出吞吐',
      summary?.output_throughput == null ? '—' : `${formatNumber(summary.output_throughput, 1)} tok/s`,
    ],
    [
      '首 Token 延迟 P95',
      summary?.ttft_ms?.p95 == null ? '—' : `${formatNumber(summary.ttft_ms.p95)} ms`,
    ],
    ['总请求次数', summary ? `${formatNumber(summary.requests)} 次` : '—'],
    ['测试时长', formatDuration(summary?.elapsed_seconds)],
    ['请求成功率', formatPercent(summary?.success_rate)],
    [
      '输入 Token 总量',
      summary?.input_tokens == null ? '—' : `${formatNumber(summary.input_tokens)}${inputKnownHint}`,
    ],
    [
      '输出 Token 总量',
      summary?.output_tokens == null ? '—' : `${formatNumber(summary.output_tokens)}${outputKnownHint}`,
    ],
    [
      '平均响应耗时',
      summary?.mean_total_ms == null ? '—' : `${formatNumber(summary.mean_total_ms)} ms`,
    ],
    [
      '平均输入 / 请求',
      summary?.avg_input_tokens == null ? '—' : `${formatNumber(summary.avg_input_tokens)} Token`,
    ],
    [
      '平均输出 / 请求',
      summary?.avg_output_tokens == null ? '—' : `${formatNumber(summary.avg_output_tokens)} Token`,
    ],
    [
      '平均生成速度',
      summary?.avg_generation_speed == null
        ? '—'
        : `${formatNumber(summary.avg_generation_speed, 1)} tok/s`,
    ],
    ['缓存命中率', formatPercent(summary?.cached_token_rate)],
  ]

  const configFields: Array<[string, string]> = [
    ['目标输入长度', `${formatNumber(cfg.input_tokens)} Token`],
    ['单次最大输出', `${formatNumber(cfg.max_output_tokens)} Token`],
    ['请求方式', cfg.stream ? '流式输出' : '非流式输出'],
    ['统计口径版本', run.statistics_version || '—'],
    ['创建人', run.created_by_username ?? '—'],
    ['开始时间', formatDateTime(run.started_at)],
  ]
  if (run.mode === 'agent' && cfg.agent) {
    configFields.push(
      ['总会话数', `${cfg.agent.sessions} 个`],
      ['并发会话数', `${cfg.agent.concurrency} 个`],
      ['每会话轮数', `${cfg.agent.turns} 轮`],
      ['工具往返', cfg.agent.tools?.enabled ? `${cfg.agent.tools.round_trips} 次 / 轮` : '关闭'],
      [
        '工具返回长度',
        cfg.agent.tools?.enabled ? `${formatNumber(cfg.agent.tools.result_tokens)} Token` : '—',
      ],
      [
        'Think',
        cfg.agent.thinking?.enabled
          ? `${EFFORT_LABELS[cfg.agent.thinking.effort] ?? cfg.agent.thinking.effort}等级`
          : '关闭',
      ],
      [
        '前缀缓存模式',
        cfg.agent.turns > 1
          ? cfg.agent.prefix_cache === 'reuse'
            ? '复用前缀（reuse）'
            : '更换前缀（vary）'
          : '单轮不适用',
      ],
      [
        '计划模型请求',
        run.planned_requests != null ? `${formatNumber(run.planned_requests)} 次` : '—',
      ],
    )
  } else if (run.mode === 'ramp' && cfg.ramp) {
    configFields.push(
      ['并发范围', `${cfg.ramp.start} → ${cfg.ramp.max}`],
      ['每级增加', `${cfg.ramp.step} 个`],
      ['每级时长', formatDuration(cfg.ramp.stage_seconds)],
      ['计划总时长', formatDuration(run.planned_duration_seconds)],
    )
  } else if (run.mode === 'fixed' && cfg.fixed) {
    configFields.push(
      ['固定并发', `${cfg.fixed.concurrency} 个`],
      ['计划时长', formatDuration(run.planned_duration_seconds ?? cfg.fixed.duration_seconds)],
    )
  }
  configFields.push(
    ['成功请求', summary ? `${formatNumber(summary.succeeded)} 次` : '—'],
    ['失败请求', summary ? `${formatNumber(summary.failed)} 次` : '—'],
    ['已取消请求', summary ? `${formatNumber(summary.cancelled)} 次` : '—'],
  )

  const chartsHtml = rows.length
    ? `<div class="charts-grid">${buildReportChartSvg(
        '首 Token 延迟',
        rows,
        [
          { key: 'ttft50', label: 'P50', color: '#447ffe' },
          { key: 'ttft90', label: 'P90', color: '#27bab0', dash: '5 3' },
          { key: 'ttft95', label: 'P95', color: safePrimary },
          { key: 'ttft99', label: 'P99', color: '#e88915', dash: '3 3' },
        ],
        'ms',
        cfg.stream ? '暂无首 Token 延迟样本' : '非流式输出，未采集',
      )}${buildReportChartSvg(
        '平均生成速度',
        rows,
        [{ key: 'speed', label: '平均生成速度', color: '#447ffe' }],
        'tok/s',
        cfg.stream ? '输出不足两个 Token 或暂无有效样本' : '非流式输出，未采集',
      )}${buildReportChartSvg(
        '输出吞吐量',
        rows,
        [{ key: 'tps', label: '输出吞吐量', color: safePrimary }],
        'tok/s',
        '暂无输出吞吐样本',
      )}${buildReportChartSvg(
        '对话并发数',
        rows,
        [{ key: 'concurrency', label: '对话并发峰值', color: '#27bab0' }],
        '个',
        '暂无并发统计样本',
        true,
      )}</div>`
    : '<div class="empty-block"><h3>尚无时间窗口数据</h3><p>本次测试未产生时间窗口统计结果。</p></div>'

  const failures = summary?.failures ?? []
  const failuresHtml = failures.length
    ? `<h2>失败归因</h2>
    <table><thead><tr><th>错误类别</th><th>HTTP 状态</th><th>次数</th><th>最近错误摘要</th></tr></thead><tbody>${failures
      .map(
        (item) =>
          `<tr><td>${escapeHtml(failureKindLabel(item.error_kind))}</td><td>${escapeHtml(item.http_status != null ? String(item.http_status) : '—')}</td><td>${escapeHtml(formatNumber(item.count))}</td><td style="text-align:left">${escapeHtml(item.last_detail ?? '—')}</td></tr>`,
      )
      .join('')}</tbody></table>`
    : ''

  const landing = summary?.landing
  const landingHtml =
    landing && (landing.by_endpoint.length > 0 || landing.failover_requests > 0 || landing.unmatched_requests > 0)
      ? `<h2>端点落点分布</h2>
    ${renderFieldGrid(
      [
        ...landing.by_endpoint.map(
          (ep) => [ep.endpoint_name, `${formatNumber(ep.requests)} 次`] as const,
        ),
        ['故障切换请求', `${formatNumber(landing.failover_requests)} 次`],
        ...(landing.unmatched_requests > 0
          ? ([['未匹配调用日志', `${formatNumber(landing.unmatched_requests)} 次`]] as const)
          : []),
      ],
      3,
    )}`
      : ''

  const perfRowsHtml = rows
    .map(
      (row) =>
        `<tr><td>${escapeHtml(formatStageRangeLabel(run.mode, row))}</td><td>${escapeHtml(formatNumber(row.concurrency))}</td>${BENCHMARK_PERCENTILES.map((pct) => `<td>${escapeHtml(formatNumber(row[`ttft${pct}`]))}</td>`).join('')}<td>${escapeHtml(formatNumber(row.speed, 1))}</td><td>${escapeHtml(formatNumber(row.tps, 1))}</td><td>${escapeHtml(row.success == null ? '—' : `${formatNumber(row.success, 1)}%`)}</td></tr>`,
    )
    .join('')

  const usageRowsHtml = rows
    .map(
      (row) =>
        `<tr><td>${escapeHtml(formatStageRangeLabel(run.mode, row))}</td><td>${escapeHtml(formatNumber(row.requests))}</td><td>${escapeHtml(formatNumber(row.succeeded))}</td><td>${escapeHtml(formatNumber(row.failed))}</td><td>${escapeHtml(formatNumber(row.cancelled))}</td><td>${escapeHtml(formatNumber(row.actualInput))}</td><td>${escapeHtml(formatNumber(row.actualOutput))}</td><td>${escapeHtml(formatNumber(row.total))}</td></tr>`,
    )
    .join('')

  const detailFields = profile.details.filter(([label]) => label !== BOUND_ENDPOINTS_DETAIL_LABEL)
  const boundEndpointsHtml = renderBoundEndpointsHtml(
    run.model_snapshot.bindings,
    run.model_snapshot.deployments,
  )

  const definitionsHtml = (definitions ?? []).length
    ? `<h2>统计口径</h2>
    <ul class="notes">${definitions
      .map(
        (item) =>
          `<li><strong>${escapeHtml(item.name)}</strong>：${escapeHtml(item.definition)}</li>`,
      )
      .join('')}</ul>`
    : ''

  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
${faviconLinkHtml}
<title>${escapeHtml(brandName)} 基准测试报告 - ${escapeHtml(run.model_snapshot.name)}</title>
<style>
  @page { size: A4; margin: 14mm; }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 28px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #1f2937; background: #f5f5f6; line-height: 1.5; }
  .sheet { max-width: 960px; margin: 0 auto; background: #ffffff; border: 1px solid #e9e9e9; border-radius: 10px; padding: 28px 32px; }
  .topbar { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; border-bottom: 1px solid #e9e9e9; padding-bottom: 16px; margin-bottom: 20px; }
  .topbar-right { display: flex; flex-direction: column; align-items: flex-end; gap: 8px; flex-shrink: 0; }
  .brand { display: inline-flex; align-items: center; justify-content: flex-end; gap: 8px; font-weight: 700; color: ${safePrimary}; font-size: 16px; line-height: 1.2; }
  .brand-logo-svg { width: 22px; height: 24px; display: block; flex-shrink: 0; }
  .brand-logo-img { height: 24px; width: auto; max-width: 120px; object-fit: contain; display: block; flex-shrink: 0; }
  .brand-logo-text { font-size: 22px; line-height: 1; flex-shrink: 0; }
  h1 { margin: 0 0 6px; font-size: 22px; color: #111827; }
  h2 { margin: 24px 0 12px; font-size: 15px; color: #111827; border-left: 3px solid ${safePrimary}; padding-left: 10px; }
  .meta { color: #6b7280; font-size: 13px; }
  .print-btn { border: 1px solid ${safePrimary}; color: ${safePrimary}; background: #ffffff; border-radius: 6px; padding: 6px 14px; font-size: 13px; cursor: pointer; }
  .alert { border-radius: 8px; padding: 12px 14px; margin-bottom: 14px; font-size: 13px; }
  .alert-error { background: #fef2f2; border: 1px solid #fecaca; color: #991b1b; }
  .alert-warn { background: #fffbeb; border: 1px solid #fde68a; color: #92400e; }
  .field-grid { display: grid; gap: 12px 16px; }
  .field-item { background: #fbfbfd; border: 1px solid #f0f0f5; border-radius: 6px; padding: 10px 12px; }
  .field-label { font-size: 12px; color: #6b7280; margin-bottom: 4px; }
  .field-value { font-size: 14px; font-weight: 600; color: #111827; font-variant-numeric: tabular-nums; word-break: break-word; }
  .charts-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-top: 12px; }
  .chart-box { border: 1px solid #e9e9e9; border-radius: 8px; padding: 12px 14px; background: #ffffff; break-inside: avoid; }
  .chart-head { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px; font-size: 13px; }
  .chart-head span { color: #6b7280; font-size: 12px; }
  .chart-legend { display: flex; gap: 12px; flex-wrap: wrap; font-size: 11px; color: #6b7280; margin-bottom: 6px; }
  .legend-item { display: inline-flex; align-items: center; gap: 5px; }
  .legend-item i { display: inline-block; width: 12px; height: 0; }
  .chart-empty { padding: 40px 12px; text-align: center; color: #6b7280; font-size: 13px; }
  .empty-block { padding: 24px; text-align: center; background: #fbfbfd; border-radius: 8px; color: #6b7280; }
  table { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 12px; font-variant-numeric: tabular-nums; }
  th, td { border-bottom: 1px solid #eceef2; padding: 8px 10px; text-align: right; }
  th:first-child, td:first-child { text-align: left; }
  th { background: #fbfbfd; color: #4b5563; font-weight: 600; }
  .section-meta { margin: -4px 0 10px; font-size: 12px; color: #6b7280; font-variant-numeric: tabular-nums; }
  .ep-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .ep-card { background: #fbfbfd; border: 1px solid #eceef2; border-radius: 8px; padding: 11px 14px; break-inside: avoid; }
  .ep-card-head { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
  .ep-name { font-size: 13px; font-weight: 600; color: #111827; word-break: break-word; }
  .ep-corner { font-size: 11px; color: #6b7280; flex-shrink: 0; }
  .ep-sub { margin-top: 2px; font-size: 11px; color: #6b7280; font-variant-numeric: tabular-nums; }
  .ep-card-body { margin-top: 8px; padding-top: 7px; border-top: 1px solid #eceef2; display: flex; flex-direction: column; gap: 4px; }
  .ep-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; font-size: 12px; font-variant-numeric: tabular-nums; }
  .ep-proto { display: inline-flex; align-items: center; gap: 6px; color: #374151; font-weight: 500; min-width: 0; }
  .ep-proto-routing { font-size: 11px; font-weight: 400; color: #6b7280; }
  .ep-state { display: inline-flex; align-items: center; gap: 5px; flex-shrink: 0; }
  .ep-dot { display: inline-block; width: 6px; height: 6px; border-radius: 999px; flex-shrink: 0; }
  .ep-dot--ok { background: #16a34a; }
  .ep-dot--warn { background: #d97706; }
  .ep-dot--down { background: #dc2626; }
  .ep-dot--muted { background: #9ca3af; }
  .ep-status--ok { color: #374151; }
  .ep-status--muted { color: #6b7280; }
  .ep-status--warn { color: #b45309; font-weight: 500; }
  .ep-status--down { color: #b91c1c; font-weight: 500; }
  .ep-sep { color: #d1d5db; }
  .ep-bench { color: ${safePrimary}; font-weight: 500; }
  ul.notes { margin: 8px 0 0; padding-left: 18px; color: #4b5563; font-size: 12px; }
  ul.notes li { margin-bottom: 6px; }
  .footer { margin-top: 24px; padding-top: 12px; border-top: 1px solid #e9e9e9; display: flex; justify-content: space-between; font-size: 12px; color: #6b7280; }
  @media print { body { padding: 0; background: #ffffff; -webkit-print-color-adjust: exact; print-color-adjust: exact; } .sheet { border: none; padding: 0; } .print-btn { display: none; } }
</style>
</head>
<body>
  <article class="sheet">
    <header class="topbar">
      <div>
        <h1>基准测试报告</h1>
        <div class="meta">${escapeHtml(run.model_snapshot.name)} · ${escapeHtml(modeLabel)} · ${escapeHtml(statusLabel)} · ${escapeHtml(reportTime)}</div>
      </div>
      <div class="topbar-right">
        <div class="brand">${brandLogoHtml}<span class="brand-name">${escapeHtml(brandName)}</span></div>
        <button class="print-btn" type="button" onclick="window.print()">打印 / 另存为 PDF</button>
      </div>
    </header>
    ${alertsHtml.join('')}
    <h2>全程汇总</h2>
    ${renderFieldGrid(summaryItems, 4)}
    <h2>模型信息（${escapeHtml(profile.source)}）</h2>
    ${renderFieldGrid(profile.fields, 3)}
    <h2>性能趋势</h2>
    ${chartsHtml}
    ${failuresHtml}
    ${landingHtml}
    <h2>测试配置</h2>
    ${renderFieldGrid(configFields, 3)}
    <h2>模型与网关详情</h2>
    ${renderFieldGrid(detailFields, 3)}
    ${boundEndpointsHtml}
    ${
      rows.length
        ? `<h2>时段明细 / 性能指标</h2>
    <table><thead><tr><th rowspan="2">时间段</th><th rowspan="2">对话并发(峰值/个)</th><th colspan="4" style="text-align:center">首 Token 延迟 / ms</th><th rowspan="2">平均生成速度(tok/s)</th><th rowspan="2">输出吞吐量(tok/s)</th><th rowspan="2">成功率</th></tr><tr><th>P50</th><th>P90</th><th>P95</th><th>P99</th></tr></thead><tbody>${perfRowsHtml}</tbody></table>
    <h2>时段明细 / 请求用量</h2>
    <table><thead><tr><th>时间段</th><th>请求次数</th><th>成功</th><th>失败</th><th>取消</th><th>平均输入(Token/请求)</th><th>平均输出(Token/请求)</th><th>平均响应耗时(ms)</th></tr></thead><tbody>${usageRowsHtml}</tbody></table>`
        : ''
    }
    ${definitionsHtml}
    <footer class="footer"><span>${escapeHtml(brandName)} / 基准测试报告 #${escapeHtml(String(run.id))}</span><span>${escapeHtml(reportTime)}</span></footer>
  </article>
</body>
</html>`
}

export function triggerReportDownload(
  report: BenchmarkReportData,
  primaryHex?: string,
  brand?: ReportBrandOptions,
): string {
  const html = buildReportHtml(report, primaryHex, brand)
  const safeModel = report.run.model_snapshot.name.replace(/[^a-zA-Z0-9_-]/g, '_')
  const fileName = `${safeModel}-${report.run.mode}-benchmark-${report.run.id}.html`
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return fileName
}
