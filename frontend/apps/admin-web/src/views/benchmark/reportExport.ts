import { escapeHtml } from '@repo/hooks'
import {
  agentLoad,
  BENCHMARK_PERCENTILES,
  EFFORT_LABELS,
  formatDuration,
  formatNumber,
  MODE_NAMES,
  MODEL_PROFILES,
  rowsForProgress,
  stagesFor,
  summarizeRows,
  validateBenchmarkConfig,
  type BenchmarkHistoryRecord,
  type BenchmarkStageRow,
} from './useStore'

interface ReportSeriesItem {
  key: 'ttft50' | 'ttft90' | 'ttft95' | 'ttft99' | 'speed' | 'tps' | 'concurrency'
  label: string
  color: string
  dash?: string
}

const REPORT_NOTES: readonly string[] = [
  '报告仅包含已完成时段。',
  '总请求次数包含成功和失败的模型请求，不含工具执行次数。Token 总量按成功请求累计：输入包含重复发送的上下文和工具返回，输出包含思考内容。',
  '全程单请求平均输入、输出和响应耗时按成功请求数加权计算。时段明细中的均值仅代表该时段。',
  '首 Token 延迟包含思考内容；P50、P90、P95、P99 按各时段有效请求统计。',
  '平均生成速度为每个成功请求的生成速度的算术平均；输出吞吐量为时段内成功请求的输出 Token 总数除以时长。',
  '非流式输出不采集首 Token 延迟和生成速度；单次输出不足两个 Token 时不计算生成速度。',
  '对话并发数为各时段峰值。Agent 每轮 N 次工具往返对应 N + 1 次模型请求；实际缓存命中未采集。',
]

function axisLabel(value: number): string {
  if (value >= 10000) return `${formatNumber(value / 1000, value % 1000 ? 1 : 0)}K`
  return formatNumber(value, value > 0 && value < 10 && value % 1 ? 1 : 0)
}

function buildReportChartSvg(
  title: string,
  rows: readonly BenchmarkStageRow[],
  series: readonly ReportSeriesItem[],
  unit: string,
  stream: boolean,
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
    const emptyText = stream ? '输出不足两个 Token，未采集' : '非流式输出，未采集'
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
        `<div class="field-item"><div class="field-label">${escapeHtml(label)}</div><div class="field-value">${escapeHtml(value ?? '未提供')}</div></div>`,
    )
    .join('')}</div>`
}

/** 生成可离线浏览并支持一键打印另存为 PDF 的自包含基准测试 HTML 报告 */
export function buildReportHtml(record: BenchmarkHistoryRecord, primaryHex = '#1261a8'): string {
  const config = record.config
  const validationError = validateBenchmarkConfig(config)
  if (validationError) throw new Error(validationError)

  const rows = rowsForProgress(config, record.progress)
  const profile = MODEL_PROFILES[config.model]
  const summary = summarizeRows(rows)
  const modeLabel = MODE_NAMES[config.mode]
  const safePrimary = /^#[0-9a-fA-F]{3,8}$/.test(primaryHex) ? primaryHex : '#1261a8'

  const summaryItems: Array<[string, string]> = [
    ['总请求次数', rows.length ? `${formatNumber(summary.requests)} 次` : '—'],
    ['输入 Token 总量', rows.length ? formatNumber(summary.inputTokens) : '—'],
    ['输出 Token 总量', rows.length ? formatNumber(summary.outputTokens) : '—'],
    ['测试时长', rows.length ? formatDuration(rows[rows.length - 1]!.to) : '—'],
    [
      '请求成功率',
      summary.requests
        ? `${formatNumber((summary.succeeded / summary.requests) * 100, 1)}%`
        : '—',
    ],
    ['平均输入 / 请求', summary.meanInput == null ? '—' : `${formatNumber(summary.meanInput)} Token`],
    [
      '平均输出 / 请求',
      summary.meanOutput == null ? '—' : `${formatNumber(summary.meanOutput)} Token`,
    ],
    [
      '平均响应耗时',
      summary.meanResponseMs == null ? '—' : `${formatNumber(summary.meanResponseMs)} ms`,
    ],
  ]

  const configFields: Array<[string, string]> = [
    ['初始上下文', `${formatNumber(config.context)} Token`],
    ['单次最大输出', `${formatNumber(config.output)} Token`],
    ['请求方式', config.stream ? '流式输出' : '非流式输出'],
  ]
  if (config.mode === 'agent') {
    const load = agentLoad(config)
    configFields.push(
      ['总会话数', `${config.sessions} 个`],
      ['并发会话数', `${config.sessionConcurrency} 个`],
      ['每会话轮数', `${config.turns} 轮`],
      ['工具往返', config.tools ? `${config.toolCalls} 次 / 轮` : '关闭'],
      ['工具返回长度', config.tools ? `${formatNumber(config.toolOutput)} Token` : '—'],
      ['Think', config.thinking ? `${EFFORT_LABELS[config.effort]}等级` : '关闭'],
      [
        '前缀缓存模式',
        config.turns > 1
          ? config.prefixMode === 'reuse'
            ? '复用前缀（预期命中）'
            : '更换前缀（预期不命中）'
          : '未指定',
      ],
      ['计划模型请求', `${formatNumber(load.plannedRequests)} 次`],
      [
        '实际工具调用',
        `${formatNumber(rows.reduce((sum, row) => sum + row.toolExecutions, 0))} 次`,
      ],
    )
  } else if (config.mode === 'ramp') {
    configFields.push(
      ['并发范围', `${config.start} → ${config.max}`],
      ['每级增加', `${config.step} 个`],
      ['每级时长', formatDuration(config.stageTime)],
    )
  } else {
    configFields.push(
      ['固定并发', `${config.concurrency} 个`],
      ['计划时长', formatDuration(config.duration)],
    )
  }
  configFields.push(
    ['已完成时段', `${rows.length} / ${stagesFor(config).length}`],
    ['成功请求', `${formatNumber(summary.succeeded)} 次`],
    ['失败请求', `${formatNumber(summary.requests - summary.succeeded)} 次`],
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
        config.stream,
      )}${buildReportChartSvg(
        '平均生成速度',
        rows,
        [{ key: 'speed', label: '平均生成速度', color: '#447ffe' }],
        'tok/s',
        config.stream,
      )}${buildReportChartSvg(
        '输出吞吐量',
        rows,
        [{ key: 'tps', label: '输出吞吐量', color: safePrimary }],
        'tok/s',
        config.stream,
      )}${buildReportChartSvg(
        '对话并发数',
        rows,
        [{ key: 'concurrency', label: '对话并发峰值', color: '#27bab0' }],
        '个',
        config.stream,
        true,
      )}</div>`
    : '<div class="empty-block"><h3>尚无已完成时段</h3><p>测试在首个时段完成前停止，未生成性能结果。</p></div>'

  const stageLabel = (row: BenchmarkStageRow) =>
    `${config.mode === 'agent' ? `第 ${row.round} 轮 · ` : ''}${formatNumber(row.from, row.from % 1 ? 1 : 0)}–${formatNumber(row.to, row.to % 1 ? 1 : 0)} 秒`

  const perfRowsHtml = rows
    .map(
      (row) =>
        `<tr><td>${escapeHtml(stageLabel(row))}</td><td>${escapeHtml(formatNumber(row.concurrency))}</td>${BENCHMARK_PERCENTILES.map((pct) => `<td>${escapeHtml(formatNumber(row[`ttft${pct}`]))}</td>`).join('')}<td>${escapeHtml(formatNumber(row.speed, 1))}</td><td>${escapeHtml(formatNumber(row.tps, 1))}</td><td>${escapeHtml(formatNumber(row.success, 1))}%</td></tr>`,
    )
    .join('')

  const usageRowsHtml = rows
    .map(
      (row) =>
        `<tr><td>${escapeHtml(stageLabel(row))}</td><td>${escapeHtml(formatNumber(row.requests))}</td><td>${escapeHtml(formatNumber(row.succeeded))}</td><td>${escapeHtml(formatNumber(row.failed))}</td><td>${escapeHtml(formatNumber(row.actualInput))}</td><td>${escapeHtml(formatNumber(row.actualOutput))}</td><td>${escapeHtml(formatNumber(row.total))}</td></tr>`,
    )
    .join('')

  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>LLMPod 基准测试报告 - ${escapeHtml(config.model)}</title>
<style>
  @page { size: A4; margin: 14mm; }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 28px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #1f2937; background: #f5f5f6; line-height: 1.5; }
  .sheet { max-width: 960px; margin: 0 auto; background: #ffffff; border: 1px solid #e9e9e9; border-radius: 10px; padding: 28px 32px; }
  .topbar { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; border-bottom: 1px solid #e9e9e9; padding-bottom: 16px; margin-bottom: 20px; }
  .brand { font-weight: 700; color: ${safePrimary}; font-size: 16px; }
  h1 { margin: 0 0 6px; font-size: 22px; color: #111827; }
  h2 { margin: 24px 0 12px; font-size: 15px; color: #111827; border-left: 3px solid ${safePrimary}; padding-left: 10px; }
  .meta { color: #6b7280; font-size: 13px; }
  .print-btn { border: 1px solid ${safePrimary}; color: ${safePrimary}; background: #ffffff; border-radius: 6px; padding: 6px 14px; font-size: 13px; cursor: pointer; }
  .field-grid { display: grid; gap: 12px 16px; }
  .field-item { background: #fbfbfd; border: 1px solid #f0f0f5; border-radius: 6px; padding: 10px 12px; }
  .field-label { font-size: 12px; color: #6b7280; margin-bottom: 4px; }
  .field-value { font-size: 14px; font-weight: 600; color: #111827; font-variant-numeric: tabular-nums; }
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
  ul.notes { margin: 8px 0 0; padding-left: 18px; color: #4b5563; font-size: 12px; }
  ul.notes li { margin-bottom: 6px; }
  .footer { margin-top: 24px; padding-top: 12px; border-top: 1px solid #e9e9e9; display: flex; justify-content: space-between; font-size: 12px; color: #6b7280; }
  @media print { body { padding: 0; background: #ffffff; } .sheet { border: none; padding: 0; } .print-btn { display: none; } }
</style>
</head>
<body>
  <article class="sheet">
    <header class="topbar">
      <div>
        <h1>基准测试报告</h1>
        <div class="meta">${escapeHtml(config.model)} · ${escapeHtml(modeLabel)} · ${escapeHtml(record.status)} · ${escapeHtml(record.time)}</div>
      </div>
      <div style="text-align:right">
        <div class="brand">LLMPod</div>
        <button class="print-btn" type="button" onclick="window.print()" style="margin-top:8px">打印 / 另存为 PDF</button>
      </div>
    </header>
    <h2>全程汇总</h2>
    ${renderFieldGrid(summaryItems, 4)}
    <h2>模型信息（${escapeHtml(profile.source)}）</h2>
    ${renderFieldGrid(profile.fields, 3)}
    <h2>性能趋势</h2>
    ${chartsHtml}
    <h2>测试配置</h2>
    ${renderFieldGrid(configFields, 3)}
    <h2>模型详情</h2>
    ${renderFieldGrid(profile.details, 3)}
    ${
      rows.length
        ? `<h2>时段明细 / 性能指标</h2>
    <table><thead><tr><th rowspan="2">${config.mode === 'agent' ? '轮次 / 时间段' : '时间段'}</th><th rowspan="2">对话并发(峰值/个)</th><th colspan="4" style="text-align:center">首 Token 延迟 / ms</th><th rowspan="2">平均生成速度(tok/s)</th><th rowspan="2">输出吞吐量(tok/s)</th><th rowspan="2">成功率</th></tr><tr><th>P50</th><th>P90</th><th>P95</th><th>P99</th></tr></thead><tbody>${perfRowsHtml}</tbody></table>
    <h2>时段明细 / 请求用量</h2>
    <table><thead><tr><th>${config.mode === 'agent' ? '轮次 / 时间段' : '时间段'}</th><th>请求次数</th><th>成功</th><th>失败</th><th>平均输入(Token/请求)</th><th>平均输出(Token/请求)</th><th>平均响应耗时(ms)</th></tr></thead><tbody>${usageRowsHtml}</tbody></table>`
        : ''
    }
    <h2>统计口径</h2>
    <ul class="notes">${REPORT_NOTES.map((note) => `<li>${escapeHtml(note)}</li>`).join('')}</ul>
    <footer class="footer"><span>LLMPod / 基准测试报告</span><span>${escapeHtml(record.time)}</span></footer>
  </article>
</body>
</html>`
}

export function triggerReportDownload(
  record: BenchmarkHistoryRecord,
  primaryHex?: string,
): string {
  const html = buildReportHtml(record, primaryHex)
  const safeModel = record.config.model.replace(/[^a-zA-Z0-9_-]/g, '_')
  const fileName = `${safeModel}-${record.config.mode}-benchmark-${Date.now()}.html`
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
