import type { TokenUsageSummary } from './types.ts'

export function pct(value: number) {
  if (!Number.isFinite(value)) return '—'
  const rounded = Math.round(value * 1000) / 10
  return `${Object.is(rounded, -0) || rounded === 0 ? 0 : rounded}%`
}

export function signedPct(value: number) {
  if (value === Number.POSITIVE_INFINITY) return '+∞%'
  if (!Number.isFinite(value)) return '—'
  const rounded = Math.round(value * 1000) / 10
  if (Object.is(rounded, -0) || rounded === 0) return '0%'
  return `${rounded > 0 ? '+' : ''}${rounded}%`
}

export function changeRate(current: number | undefined, previous: number | undefined) {
  if (current == null || previous == null) return Number.NaN
  if (!Number.isFinite(current) || !Number.isFinite(previous)) return Number.NaN
  if (!previous && !current) return Number.NaN
  if (!previous) return current > 0 ? Number.POSITIVE_INFINITY : Number.NaN
  return (current - previous) / previous
}

export function shareRatio(part: number, total: number | undefined | null) {
  if (total == null || !Number.isFinite(total) || total <= 0) return Number.NaN
  return part / total
}

export function errorRateFromCounts(requests: number | undefined | null, errors: number | undefined | null) {
  if (requests == null || errors == null) return Number.NaN
  const total = Number(requests) + Number(errors)
  return total > 0 ? Number(errors) / total : Number.NaN
}

export function errorRateOf(row: Pick<TokenUsageSummary, 'request_count' | 'error_count'>) {
  return errorRateFromCounts(row.request_count, row.error_count)
}

export function computeTokenMetrics(
  rows: Array<Pick<TokenUsageSummary, 'quota' | 'token_used' | 'request_count' | 'error_count'> & { riskReasons: unknown[] }>,
) {
  const sumKnown = (field: 'quota' | 'token_used' | 'request_count' | 'error_count') =>
    rows.every((row) => row[field] != null) ? rows.reduce((sum, row) => sum + Number(row[field]), 0) : undefined
  const quota = sumKnown('quota')
  const tokenUsed = sumKnown('token_used')
  const requests = sumKnown('request_count')
  const errors = sumKnown('error_count')
  const riskCount = rows.filter((row) => row.riskReasons.length).length
  return {
    quota,
    tokenUsed,
    requests,
    errors,
    active: requests == null ? undefined : rows.filter((row) => Number(row.request_count || 0) > 0).length,
    errorRate: errorRateFromCounts(requests, errors),
    riskCount,
  }
}

export function weightedPercentile(values: Array<{ value: number; weight: number }>, percentile: number) {
  const sorted = values.filter((item) => item.value > 0 && item.weight > 0).sort((a, b) => a.value - b.value)
  const total = sorted.reduce((sum, item) => sum + item.weight, 0)
  if (total <= 0) return Number.NaN
  let seen = 0
  for (const item of sorted) {
    seen += item.weight
    if (seen / total >= percentile) return item.value
  }
  return sorted.at(-1)?.value ?? Number.NaN
}

export function computeHealthMetrics(
  rows: Array<Pick<TokenUsageSummary, 'request_count' | 'avg_use_time'>>,
  metrics: { requests?: number; errors?: number; tokenUsed?: number },
) {
  const healthKnown = metrics.requests != null && metrics.errors != null
  const latencyKnown = healthKnown && rows.every((row) => !row.request_count || row.avg_use_time != null)
  const total = healthKnown ? metrics.requests! + metrics.errors! : 0
  const successRate = healthKnown && total > 0 ? metrics.requests! / total : Number.NaN
  const latencyWeight = rows.reduce((sum, row) => sum + Number(row.avg_use_time || 0) * Number(row.request_count || 0), 0)
  const avgLatency = latencyKnown && metrics.requests! > 0 ? latencyWeight / metrics.requests! : Number.NaN
  const p95Latency = latencyKnown
    ? weightedPercentile(rows.map((row) => ({ value: Number(row.avg_use_time || 0), weight: Number(row.request_count || 0) })), 0.95)
    : Number.NaN
  const throughput = latencyKnown && metrics.tokenUsed != null && latencyWeight > 0
    ? metrics.tokenUsed / latencyWeight
    : Number.NaN
  return {
    healthKnown,
    latencyKnown,
    total,
    successRate,
    latencyWeight,
    avgLatency,
    p95Latency,
    throughput,
  }
}
