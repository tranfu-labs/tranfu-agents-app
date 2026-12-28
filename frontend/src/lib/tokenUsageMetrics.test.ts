import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import {
  changeRate,
  computeHealthMetrics,
  computeTokenMetrics,
  errorRateFromCounts,
  errorRateOf,
  pct,
  shareRatio,
  signedPct,
  weightedPercentile,
} from './tokenUsageMetrics.ts'

function readSource(relativePath: string) {
  for (const candidate of [path.join(process.cwd(), relativePath), path.join(process.cwd(), 'frontend', relativePath)]) {
    try {
      return readFileSync(candidate, 'utf8')
    } catch {
      // npm --prefix and direct node runs use different cwd shapes.
    }
  }
  throw new Error(`missing source file ${relativePath}`)
}

test('token usage changeRate and signedPct align with skills and agents semantics', () => {
  assert.equal(Number.isNaN(changeRate(undefined, 10)), true)
  assert.equal(Number.isNaN(changeRate(10, undefined)), true)
  assert.equal(Number.isNaN(changeRate(5, Number.NaN)), true)
  assert.equal(Number.isNaN(changeRate(Number.NaN, 5)), true)
  assert.equal(Number.isNaN(changeRate(Number.POSITIVE_INFINITY, 5)), true)
  assert.equal(Number.isNaN(changeRate(5, Number.NEGATIVE_INFINITY)), true)
  assert.equal(Number.isNaN(changeRate(0, 0)), true)
  assert.equal(changeRate(5, 0), Number.POSITIVE_INFINITY)
  assert.equal(changeRate(0, 5), -1)
  assert.equal(changeRate(10, 10), 0)
  assert.equal(changeRate(0.5, 0.25), 1)

  assert.equal(signedPct(changeRate(0, 0)), '—')
  assert.equal(signedPct(changeRate(5, Number.NaN)), '—')
  assert.equal(signedPct(changeRate(5, 0)), '+∞%')
  assert.equal(signedPct(changeRate(0, 5)), '-100%')
  assert.equal(signedPct(changeRate(10, 10)), '0%')
  assert.equal(signedPct(changeRate(0.5, 0.25)), '+100%')
  assert.equal(signedPct(-0), '0%')
  assert.equal(signedPct(-0.0001), '0%')
  assert.equal(signedPct(Number.NaN), '—')
  assert.equal(signedPct(Number.NEGATIVE_INFINITY), '—')
})

test('TokenUsage guards growthRate when comparisonPayload is missing', () => {
  const emptyComparison = computeTokenMetrics([])
  assert.equal(emptyComparison.quota, 0)
  assert.equal(Number.isNaN(changeRate(12, undefined)), true)
  assert.equal(signedPct(changeRate(12, undefined)), '—')

  const tokenUsageSource = readSource('src/views/TokenUsage.tsx')
  assert.ok(tokenUsageSource.includes('changeRate(metrics.quota, comparisonPayload ? comparisonMetrics.quota : undefined)'))
})

test('token usage shareRatio preserves accuracy for sub-dollar totals and handles zero total', () => {
  assert.equal(pct(shareRatio(0.25, 0.5)), '50%')
  assert.equal(pct(shareRatio(0.15, 0.6)), '25%')
  assert.equal(pct(shareRatio(0.25, 0)), '—')
  assert.equal(pct(shareRatio(0.25, null)), '—')
  assert.equal(pct(shareRatio(0.25, undefined)), '—')
})

test('token usage error rates return NaN when requests and errors are both zero', () => {
  assert.equal(Number.isNaN(errorRateFromCounts(0, 0)), true)
  assert.equal(pct(errorRateFromCounts(0, 0)), '—')
  assert.equal(Number.isNaN(errorRateOf({ request_count: 0, error_count: 0 })), true)
  assert.equal(errorRateOf({ request_count: 9, error_count: 1 }), 0.1)

  const emptyMetrics = computeTokenMetrics([])
  assert.equal(Number.isNaN(emptyMetrics.errorRate), true)
  assert.equal(pct(emptyMetrics.errorRate), '—')
})

test('weightedPercentile handles sub-unit total weights and empty inputs', () => {
  assert.equal(
    weightedPercentile([
      { value: 1.2, weight: 0.4 },
      { value: 5.0, weight: 0.1 },
    ], 0.5),
    1.2,
  )
  assert.equal(Number.isNaN(weightedPercentile([], 0.95)), true)
  assert.equal(Number.isNaN(weightedPercentile([{ value: 0, weight: 1 }], 0.95)), true)
})

test('computeHealthMetrics avoids false-zero success rate on empty requests and sub-second throughput truncation', () => {
  const empty = computeHealthMetrics([], { requests: 0, errors: 0, tokenUsed: 0 })
  assert.equal(Number.isNaN(empty.successRate), true)
  assert.equal(Number.isNaN(empty.avgLatency), true)
  assert.equal(Number.isNaN(empty.p95Latency), true)
  assert.equal(Number.isNaN(empty.throughput), true)
  assert.equal(pct(empty.successRate), '—')

  const subSecond = computeHealthMetrics(
    [{ request_count: 1, avg_use_time: 0.2 }],
    { requests: 1, errors: 0, tokenUsed: 100 },
  )
  assert.equal(subSecond.successRate, 1)
  assert.equal(subSecond.avgLatency, 0.2)
  assert.equal(subSecond.p95Latency, 0.2)
  assert.equal(subSecond.throughput, 500)

  const tokenUsageSource = readSource('src/views/TokenUsage.tsx')
  assert.ok(tokenUsageSource.includes("className={!Number.isFinite(successRate) ? '' : successRate < 0.9 ? 'bad' : 'good'}"))
})
