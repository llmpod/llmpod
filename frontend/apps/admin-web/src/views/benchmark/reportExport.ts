import { escapeHtml } from '@repo/hooks'
import {
  BENCHMARK_PERCENTILES,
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
  type BenchmarkReportData,
  type BenchmarkStageRow,
} from './useStore'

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

/** 基于 GET /runs/{id}/report 的同一份数据源，生成可离线浏览并支持打印另存 PDF 的 HTML 报告 */
export function buildReportHtml(report: BenchmarkReportData, primaryHex = '#1261a8'): string {
  const { run, intervals, definitions, incomplete, incomplete_reason } = report
  const rows = (intervals ?? []).map(intervalToStageRow)
  const profile = buildModelProfile(run.model_snapshot)
  const summary = run.summary
  const cfg = run.config
  const modeLabel = MODE_NAMES[run.mode] ?? run.mode
  const statusLabel = RUN_STATUS_MAP[run.status]?.label ?? run.status
  const reportTime = formatDateTime(run.finished_at ?? run.created_at)
  const safePrimary = /^#[0-9a-fA-F]{3,8}$/.test(primaryHex) ? primaryHex : '#1261a8'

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
<title>LLMPod 基准测试报告 - ${escapeHtml(run.model_snapshot.name)}</title>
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
        <div class="meta">${escapeHtml(run.model_snapshot.name)} · ${escapeHtml(modeLabel)} · ${escapeHtml(statusLabel)} · ${escapeHtml(reportTime)}</div>
      </div>
      <div style="text-align:right">
        <div class="brand">LLMPod</div>
        <button class="print-btn" type="button" onclick="window.print()" style="margin-top:8px">打印 / 另存为 PDF</button>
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
    ${renderFieldGrid(profile.details, 3)}
    ${
      rows.length
        ? `<h2>时段明细 / 性能指标</h2>
    <table><thead><tr><th rowspan="2">时间段</th><th rowspan="2">对话并发(峰值/个)</th><th colspan="4" style="text-align:center">首 Token 延迟 / ms</th><th rowspan="2">平均生成速度(tok/s)</th><th rowspan="2">输出吞吐量(tok/s)</th><th rowspan="2">成功率</th></tr><tr><th>P50</th><th>P90</th><th>P95</th><th>P99</th></tr></thead><tbody>${perfRowsHtml}</tbody></table>
    <h2>时段明细 / 请求用量</h2>
    <table><thead><tr><th>时间段</th><th>请求次数</th><th>成功</th><th>失败</th><th>取消</th><th>平均输入(Token/请求)</th><th>平均输出(Token/请求)</th><th>平均响应耗时(ms)</th></tr></thead><tbody>${usageRowsHtml}</tbody></table>`
        : ''
    }
    ${definitionsHtml}
    <footer class="footer"><span>LLMPod / 基准测试报告 #${escapeHtml(String(run.id))}</span><span>${escapeHtml(reportTime)}</span></footer>
  </article>
</body>
</html>`
}

export function triggerReportDownload(report: BenchmarkReportData, primaryHex?: string): string {
  const html = buildReportHtml(report, primaryHex)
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
