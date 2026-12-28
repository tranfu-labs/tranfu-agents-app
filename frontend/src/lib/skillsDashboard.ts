import type { SkillTableRow } from './types'

export type RankItem = SkillTableRow & { isOther?: boolean; names?: string[]; value: number }

export function deltaRatio(current: number, previous: number): number | null {
  if (!Number.isFinite(current) || !Number.isFinite(previous)) return null
  if (!previous && !current) return null
  if (!previous) return current > 0 ? Number.POSITIVE_INFINITY : null
  return (current - previous) / previous
}

export function formatDelta(value: number | null | undefined) {
  if (value === null || value === undefined) return '—'
  if (value === Number.POSITIVE_INFINITY) return '+∞%'
  if (!Number.isFinite(value)) return '—'
  const pct = value * 100
  const rounded = Number(pct.toFixed(1))
  if (rounded === 0) return '0.0%'
  return `${rounded > 0 ? '+' : ''}${rounded.toFixed(1)}%`
}

export function deltaPoints(current: number, previous: number): number | null {
  if (!Number.isFinite(current) || !Number.isFinite(previous)) return null
  if (!previous && !current) return null
  return current - previous
}

export function formatDeltaPoints(value: number | null | undefined) {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const points = value * 100
  const rounded = Number(points.toFixed(1))
  if (rounded === 0) return '0.0pp'
  return `${rounded > 0 ? '+' : ''}${rounded.toFixed(1)}pp`
}

export function buildRankItems(rows: SkillTableRow[], topN: number): RankItem[] {
  const sorted = rows
    .map((row) => ({ ...row, value: Number(row.sessions_window ?? row.sessions_30d ?? 0) }))
    .sort((a, b) => b.value - a.value || a.name.localeCompare(b.name))
  if (sorted.length <= topN) return sorted
  const top = sorted.slice(0, topN)
  const rest = sorted.slice(topN)
  const otherValue = rest.reduce((sum, row) => sum + row.value, 0)
  return [
    ...top,
    {
      name: `其他 ${rest.length} 个 skill`,
      source: 'non_catalog',
      sessions_7d: 0,
      sessions_30d: otherValue,
      sessions_window: otherValue,
      previous_sessions: rest.reduce((sum, row) => sum + Number(row.previous_sessions || 0), 0),
      sessions_total: rest.reduce((sum, row) => sum + Number(row.sessions_total || 0), 0),
      users_30d: rest.reduce((sum, row) => sum + Number(row.users_30d || 0), 0),
      runtime_counts: {},
      value: otherValue,
      isOther: true,
      names: rest.map((row) => row.name),
    },
  ]
}
