import type { AgentOverview, AgentOverviewGroup, AgentSession, StatePayload } from './types.ts'
import { daySeries, dur, isoDay, keyOf, LIVE, shimState } from './utils.ts'

export const AGENT_LOW_SUCCESS_RATE = 0.8
export const AGENT_MIN_QUALITY_RUNS = 3
export const AGENT_QUIET_DAYS = 14
export const AGENT_UNASSIGNED = '__unassigned'

export type AgentSignal = 'error' | 'shim' | 'quiet' | 'quality'
export type AgentStatusFilter = 'all' | 'live' | 'attention' | 'idle' | 'done'
export type AgentSort = 'recent' | 'window_time' | 'window_days' | 'success' | 'errors' | 'name'
export type AgentWindowKey = 'today' | 'this_week' | 'last_week' | '7d' | '14d' | '30d' | '90d' | 'custom'

export type AgentFilters = {
  q: string
  status: AgentStatusFilter
  signal: AgentSignal | ''
  w: AgentWindowKey
  wstart: string
  wend: string
  sort: AgentSort
}

export type AgentWindow = {
  key: AgentWindowKey
  days: string[]
  previousDays: string[]
}

export type AgentWindowStats = {
  activeAgents: number
  activeSeconds: number
}

export type AgentWindowComparison = {
  current: AgentWindowStats
  previous: AgentWindowStats
  currentAvailable: boolean
  previousAvailable: boolean
}

export type AgentKpiAction = 'trend' | 'directory' | 'live' | 'week' | 'quality' | 'attention'
export type AgentKpiKey = 'active-time' | 'average-time' | 'active-agents' | 'total' | 'live' | 'week' | 'quality' | 'attention'
export type AgentSectionKey = 'kpis' | 'signals' | 'analysis' | 'directory'
export type AgentChartMode = 'empty' | 'today' | 'series'

export type AgentDailyBreakdownRow = {
  day: string
  segment: string
  active_agents: number
  active_seconds: number
}

export type AgentTrendSegment = {
  name: string
  active_agents: number
  active_seconds: number
}

export type AgentTrendDay = {
  day: string
  active_agents: number
  active_seconds: number
  segments: AgentTrendSegment[]
}

export type AgentTrendModel = {
  days: AgentTrendDay[]
  legend: string[]
}

export type AgentDonutSegment = {
  name: string
  value: number
  share: number
  offset: number
}

export type AgentDirectoryRow = {
  agent: AgentSession
  active_seconds: number
  active_days: number
}

export type AgentKpiCardModel = {
  key: AgentKpiKey
  label: string
  value: string
  detail: string
  delta: string
  snapshot: boolean
  action: AgentKpiAction
}

const STATUSES = new Set<AgentStatusFilter>(['all', 'live', 'attention', 'idle', 'done'])
const SORTS = new Set<AgentSort>(['recent', 'window_time', 'window_days', 'success', 'errors', 'name'])
const SIGNALS = new Set<AgentSignal>(['error', 'shim', 'quiet', 'quality'])
const WINDOWS = new Set<AgentWindowKey>(['today', 'this_week', 'last_week', '7d', '14d', '30d', '90d', 'custom'])

function agentGroupName(agent: AgentSession, field: 'runtime' | 'operator') {
  return String(agent[field] || '').trim() || AGENT_UNASSIGNED
}

export function parseAgentFilters(search: string): AgentFilters {
  const params = new URLSearchParams(search)
  const status = params.get('status') || 'all'
  const signal = params.get('signal') || ''
  const window = params.get('w') || 'today'
  const rawSort = params.get('sort') || 'window_time'
  const sort = rawSort === 'today' ? 'window_time' : rawSort === 'week' ? 'window_days' : rawSort
  return {
    q: params.get('q') || '',
    status: STATUSES.has(status as AgentStatusFilter) ? status as AgentStatusFilter : 'all',
    signal: SIGNALS.has(signal as AgentSignal) ? signal as AgentSignal : '',
    w: WINDOWS.has(window as AgentWindowKey) ? window as AgentWindowKey : 'today',
    wstart: params.get('wstart') || '',
    wend: params.get('wend') || '',
    sort: SORTS.has(sort as AgentSort) ? sort as AgentSort : 'window_time',
  }
}

export function agentFiltersQuery(filters: AgentFilters) {
  const params = new URLSearchParams()
  if (filters.q.trim()) params.set('q', filters.q.trim())
  if (filters.status !== 'all') params.set('status', filters.status)
  if (filters.signal) params.set('signal', filters.signal)
  if (filters.w !== 'today') params.set('w', filters.w)
  if (filters.w === 'custom') {
    if (filters.wstart) params.set('wstart', filters.wstart)
    if (filters.wend) params.set('wend', filters.wend)
  }
  if (filters.sort !== 'window_time') params.set('sort', filters.sort)
  const query = params.toString()
  return query ? `?${query}` : ''
}

export function agentsApiQuery(filters: AgentFilters) {
  if (filters.w === 'custom' && (!filters.wstart || !filters.wend)) return null
  return agentFiltersQuery(filters).replace(/^\?/, '') || 'w=today'
}

export type AgentsRoutePhase = 'pending-window' | 'skeleton' | 'error' | 'data'

export function resolveAgentsRoutePhase(query: string | null, hasData: boolean, loading: boolean, error: string): AgentsRoutePhase {
  if (query === null) return 'pending-window'
  if (error && !loading) return 'error'
  if (!hasData) return 'skeleton'
  return 'data'
}

function shiftDay(day: string, offset: number) {
  const date = new Date(`${day}T00:00:00Z`)
  if (Number.isNaN(date.getTime())) return day
  date.setUTCDate(date.getUTCDate() + offset)
  return date.toISOString().slice(0, 10)
}

function daysBetween(start: string, end: string) {
  const first = new Date(`${start}T00:00:00Z`)
  const last = new Date(`${end}T00:00:00Z`)
  if (Number.isNaN(first.getTime()) || Number.isNaN(last.getTime()) || last < first) return []
  const count = Math.min(90, Math.floor((last.getTime() - first.getTime()) / 86400000) + 1)
  return Array.from({ length: count }, (_, index) => shiftDay(start, index))
}

function parseUnixDay(value: string) {
  const timestamp = Number(value)
  if (!Number.isFinite(timestamp) || timestamp <= 0) return ''
  const date = new Date(timestamp * 1000 + 8 * 60 * 60 * 1000)
  return Number.isNaN(date.getTime()) ? '' : date.toISOString().slice(0, 10)
}

export function resolveAgentWindow(filters: Pick<AgentFilters, 'w' | 'wstart' | 'wend'>, today: string): AgentWindow {
  const key = WINDOWS.has(filters.w) ? filters.w : 'today'
  if (key === 'custom') {
    const start = parseUnixDay(filters.wstart)
    const end = parseUnixDay(filters.wend)
    const days = start && end ? daysBetween(start, end) : []
    if (days.length) {
      return { key, days, previousDays: daysBetween(shiftDay(days[0], -days.length), shiftDay(days[0], -1)) }
    }
    return { key: 'today', days: [today], previousDays: [shiftDay(today, -1)] }
  }
  if (key === 'today') return { key, days: [today], previousDays: [shiftDay(today, -1)] }
  if (key === 'this_week' || key === 'last_week') {
    const current = new Date(`${today}T00:00:00Z`)
    const day = current.getUTCDay() || 7
    const thisWeekStart = shiftDay(today, -day + 1)
    const end = key === 'this_week' ? today : shiftDay(thisWeekStart, -1)
    const count = key === 'this_week' ? day : 7
    const days = daysBetween(shiftDay(end, -count + 1), end)
    const previousEnd = shiftDay(end, -days.length)
    return { key, days, previousDays: daysBetween(shiftDay(previousEnd, -days.length + 1), previousEnd) }
  }
  const count = Math.min(90, Math.max(1, Number(key.slice(0, -1)) || 1))
  const days = daysBetween(shiftDay(today, -count + 1), today)
  const previousEnd = shiftDay(days[0], -1)
  return { key, days, previousDays: daysBetween(shiftDay(previousEnd, -count + 1), previousEnd) }
}

function agentSeriesByDay(agent: AgentSession, overviewDays: string[]) {
  const series = agent.active_days?.length ? agent.active_days : agent.active_series || []
  const offset = overviewDays.length - series.length
  const values = new Map<string, number>()
  series.forEach((value, index) => {
    const day = overviewDays[index + offset]
    if (day) values.set(day, Number(value || 0))
  })
  return values
}

function statsForDays(agents: AgentSession[], overviewDays: string[], days: string[]): AgentWindowStats {
  const selected = new Set(days)
  let activeSeconds = 0
  let activeAgents = 0
  agents.forEach((agent) => {
    const series = agentSeriesByDay(agent, overviewDays)
    let agentSeconds = 0
    selected.forEach((day) => { agentSeconds += Number(series.get(day) || 0) })
    activeSeconds += agentSeconds
    if (agentSeconds > 0) activeAgents += 1
  })
  return { activeAgents, activeSeconds }
}

export function agentWindowComparison(agents: AgentSession[], overviewDays: string[], window: AgentWindow): AgentWindowComparison {
  const currentAvailable = hasCompleteAgentWindow(overviewDays, window.days)
  const previousAvailable = hasCompleteAgentWindow(overviewDays, window.previousDays)
  return {
    current: currentAvailable ? statsForDays(agents, overviewDays, window.days) : { activeAgents: 0, activeSeconds: 0 },
    previous: previousAvailable ? statsForDays(agents, overviewDays, window.previousDays) : { activeAgents: 0, activeSeconds: 0 },
    currentAvailable,
    previousAvailable,
  }
}

export function hasCompleteAgentWindow(overviewDays: string[], selectedDays: string[]) {
  if (!selectedDays.length) return false
  const available = new Set(overviewDays)
  return selectedDays.every((day) => available.has(day))
}

export function formatAgentDelta(current: number, previous: number, previousAvailable = true) {
  if (!previousAvailable) return '—'
  if (!Number.isFinite(current) || !Number.isFinite(previous)) return '—'
  if (!current && !previous) return '—'
  if (!previous) return current > 0 ? '+∞%' : '—'
  const delta = ((current - previous) / previous) * 100
  const rounded = Math.round(delta)
  if (Object.is(rounded, -0) || rounded === 0) return '0%'
  return `${rounded > 0 ? '+' : ''}${rounded}%`
}

function percent(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${Math.round(value * 100)}%`
}

export function buildAgentKpiCards({ comparison, summary, totalAgents, attention, t }: {
  comparison: AgentWindowComparison
  summary: AgentOverview['summary']
  totalAgents: number
  attention: number
  t: (key: string) => string
}): AgentKpiCardModel[] {
  const comparable = comparison.currentAvailable && comparison.previousAvailable
  const activeAgents = comparison.currentAvailable ? String(comparison.current.activeAgents) : '—'
  const activeTime = comparison.currentAvailable ? dur(comparison.current.activeSeconds) : '—'
  const previousAgents = comparison.previousAvailable ? comparison.previous.activeAgents : '—'
  const previousTime = comparison.previousAvailable ? dur(comparison.previous.activeSeconds) : '—'
  const currentAverage = comparison.current.activeAgents ? comparison.current.activeSeconds / comparison.current.activeAgents : 0
  const previousAverage = comparison.previous.activeAgents ? comparison.previous.activeSeconds / comparison.previous.activeAgents : 0
  const averageTime = comparison.currentAvailable && comparison.current.activeAgents ? dur(currentAverage) : '—'
  const previousAverageTime = comparison.previousAvailable && comparison.previous.activeAgents ? dur(previousAverage) : '—'
  const snapshot = t('snapshot')
  return [
    {
      key: 'active-time', label: t('agentWindowActiveTime'), value: activeTime,
      detail: `${t('agentWindowPrevious')} ${previousTime}`,
      delta: formatAgentDelta(comparison.current.activeSeconds, comparison.previous.activeSeconds, comparable),
      snapshot: false, action: 'trend',
    },
    {
      key: 'average-time', label: t('agentWindowAverageTime'), value: averageTime,
      detail: `${t('agentWindowPrevious')} ${previousAverageTime}`,
      delta: formatAgentDelta(currentAverage, previousAverage, comparable),
      snapshot: false, action: 'trend',
    },
    {
      key: 'active-agents', label: t('agentWindowActiveAgents'), value: activeAgents,
      detail: `${t('agentWindowPrevious')} ${previousAgents}`,
      delta: formatAgentDelta(comparison.current.activeAgents, comparison.previous.activeAgents, comparable),
      snapshot: false, action: 'directory',
    },
    {
      key: 'total', label: t('agentTotal'), value: String(summary.agents),
      detail: `${summary.agents}/${totalAgents} ${t('agentVisibleTotal')}`,
      delta: snapshot, snapshot: true, action: 'directory',
    },
    {
      key: 'live', label: t('agentWindowLiveSnapshot'), value: String(summary.live),
      detail: `${summary.live}/${summary.agents} ${t('agentLiveVisibleDetail')}`,
      delta: snapshot, snapshot: true, action: 'live',
    },
    {
      key: 'week', label: t('agentWeekActive'), value: dur(summary.week_active),
      detail: `${t('agentTodayActive')} ${dur(summary.today_active)}`,
      delta: snapshot, snapshot: true, action: 'week',
    },
    {
      key: 'quality', label: t('agentWindowQualitySnapshot'), value: percent(summary.success_rate),
      detail: summary.runs ? `${summary.success}/${summary.runs} ${t('agentSuccessRuns')}` : t('agentNoRuns'),
      delta: snapshot, snapshot: true, action: 'quality',
    },
    {
      key: 'attention', label: t('agentAttention'), value: String(attention),
      detail: `${summary.errors} ${t('agentErrors')} · ${summary.blocked} ${t('agentBlocked')}`,
      delta: snapshot, snapshot: true, action: 'attention',
    },
  ]
}

export function agentKpiActionPatch(action: AgentKpiAction): Partial<AgentFilters> | null {
  if (action === 'live') return { status: 'live', signal: '' }
  if (action === 'week') return { sort: 'window_time' }
  if (action === 'quality') return { sort: 'success' }
  if (action === 'attention') return { status: 'attention', signal: '' }
  return null
}

export function agentSectionOrder(mobile: boolean): AgentSectionKey[] {
  return mobile
    ? ['signals', 'directory', 'kpis', 'analysis']
    : ['kpis', 'signals', 'analysis', 'directory']
}

export function resolveAgentChartMode(daily: AgentOverview['daily']): AgentChartMode {
  const hasValue = daily.some((row) => Number(row.active_seconds) > 0)
  if (!hasValue) return 'empty'
  return daily.length === 1 ? 'today' : 'series'
}

export function resolveAgentChartAnchorIndex(daily: AgentOverview['daily']) {
  for (let index = daily.length - 1; index >= 0; index -= 1) {
    const value = Number(daily[index].active_seconds)
    if (value > 0) return index
  }
  return Math.max(0, daily.length - 1)
}

export function resolveAgentChartScrollLeft(dayCount: number, targetIndex: number, trackWidth: number, clientWidth: number, scrollWidth = trackWidth) {
  const safeCount = Math.max(1, dayCount)
  const safeIndex = Math.min(Math.max(0, targetIndex), safeCount - 1)
  const maxScroll = Math.max(0, scrollWidth - clientWidth)
  if (!maxScroll) return 0
  if (safeIndex === safeCount - 1) return maxScroll
  const step = (trackWidth - 54) / safeCount
  const contentGutter = Math.max(0, scrollWidth - trackWidth) / 2
  const targetCenter = contentGutter + 38 + (safeIndex + 0.5) * step
  return Math.min(maxScroll, Math.max(0, Math.round(targetCenter - clientWidth / 2)))
}

export function moveAgentChartIndex(current: number, key: string, count: number) {
  if (count <= 0) return -1
  if (key === 'ArrowLeft') return Math.max(0, current - 1)
  if (key === 'ArrowRight') return Math.min(count - 1, current + 1)
  return current
}

export function agentSuccessRate(agent: AgentSession) {
  const runs = Number(agent.quality?.runs || 0)
  return runs ? Number(agent.quality?.success || 0) / runs : null
}

export function agentSignals(agent: AgentSession, latestShim?: string): AgentSignal[] {
  const signals: AgentSignal[] = []
  const quality = agent.quality || {}
  if (['error', 'blocked'].includes(agent.status) || Number(quality.error || 0) > 0 || Number(quality.blocked || 0) > 0) {
    signals.push('error')
  }
  if (shimState(agent, latestShim) !== 'current') signals.push('shim')
  const activeDays = (agent.active_days || []).slice(-AGENT_QUIET_DAYS)
  if (!LIVE.includes(agent.status) && activeDays.length >= AGENT_QUIET_DAYS && activeDays.every((value) => !Number(value))) {
    signals.push('quiet')
  }
  const runs = Number(quality.runs || 0)
  const rate = agentSuccessRate(agent)
  if (runs >= AGENT_MIN_QUALITY_RUNS && rate !== null && rate < AGENT_LOW_SUCCESS_RATE) signals.push('quality')
  return signals
}

export function hasAgentSignal(agent: AgentSession, signal: AgentSignal, latestShim?: string) {
  return agentSignals(agent, latestShim).includes(signal)
}

function compareRecent(a: AgentSession, b: AgentSession) {
  return String(b.last_seen || b.ts || '').localeCompare(String(a.last_seen || a.ts || ''))
}

function compareRate(a: AgentSession, b: AgentSession) {
  const av = agentSuccessRate(a)
  const bv = agentSuccessRate(b)
  if (av === null && bv === null) return 0
  if (av === null) return 1
  if (bv === null) return -1
  return bv - av
}

export function sortAgents(agents: AgentSession[], sort: AgentSort) {
  return agents.slice().sort((a, b) => {
    let result = 0
    if (sort === 'success') result = compareRate(a, b)
    if (sort === 'errors') result = (Number(b.quality?.error || 0) + Number(b.quality?.blocked || 0)) - (Number(a.quality?.error || 0) + Number(a.quality?.blocked || 0))
    if (sort === 'name') result = `${a.agent || a.runtime} ${a.operator}`.localeCompare(`${b.agent || b.runtime} ${b.operator}`)
    if (!result) result = compareRecent(a, b)
    return result
  })
}

export function filterAgents(agents: AgentSession[], filters: AgentFilters, latestShim?: string) {
  const query = filters.q.trim().toLowerCase()
  const filtered = agents.filter((agent) => {
    const searchable = [agent.agent, agent.task, agent.current_step, ...(agent.models || [])].filter(Boolean).join(' ').toLowerCase()
    if (query && !searchable.includes(query)) return false
    if (filters.status === 'live' && !LIVE.includes(agent.status)) return false
    if (filters.status === 'attention' && !agentSignals(agent, latestShim).length) return false
    if (filters.signal && !agentSignals(agent, latestShim).includes(filters.signal)) return false
    if (filters.status === 'idle' && agent.status !== 'idle') return false
    if (filters.status === 'done' && agent.status !== 'done') return false
    return true
  })
  return sortAgents(filtered, filters.sort)
}

export function buildAgentDirectoryRows(agents: AgentSession[], overviewDays: string[], days: string[], sort: AgentSort): AgentDirectoryRow[] {
  const selected = new Set(days)
  const rows = agents.map((item) => {
    const series = agentSeriesByDay(item, overviewDays)
    let activeSeconds = 0
    let activeDays = 0
    selected.forEach((day) => {
      const seconds = Number(series.get(day) || 0)
      activeSeconds += seconds
      if (seconds > 0) activeDays += 1
    })
    return { agent: item, active_seconds: activeSeconds, active_days: activeDays }
  })
  return rows.sort((a, b) => {
    let result = 0
    if (sort === 'window_time') result = b.active_seconds - a.active_seconds
    if (sort === 'window_days') result = b.active_days - a.active_days || b.active_seconds - a.active_seconds
    if (sort === 'success') result = compareRate(a.agent, b.agent)
    if (sort === 'errors') result = (Number(b.agent.quality?.error || 0) + Number(b.agent.quality?.blocked || 0)) - (Number(a.agent.quality?.error || 0) + Number(a.agent.quality?.blocked || 0))
    if (sort === 'name') result = `${a.agent.agent || a.agent.runtime} ${a.agent.operator}`.localeCompare(`${b.agent.agent || b.agent.runtime} ${b.agent.operator}`)
    if (!result) result = compareRecent(a.agent, b.agent)
    return result
  })
}

export function buildAgentDisplayLabels(agents: AgentSession[]) {
  const groups = new Map<string, AgentSession[]>()
  agents.forEach((agent) => {
    const name = String(agent.agent || '').trim() || 'Agent'
    const group = groups.get(name) || []
    group.push(agent)
    groups.set(name, group)
  })
  const labels: Record<string, string> = {}
  groups.forEach((group, name) => {
    const sorted = group.slice().sort((a, b) => keyOf(a).localeCompare(keyOf(b)))
    sorted.forEach((agent, index) => {
      labels[keyOf(agent)] = sorted.length > 1 ? `${name} · ${index + 1}` : name
    })
  })
  return labels
}

export function buildAgentDailyBreakdown(
  agents: AgentSession[],
  overviewDays: string[],
  days: string[],
  labels = buildAgentDisplayLabels(agents),
): AgentDailyBreakdownRow[] {
  const byDay = new Map(days.map((day) => [day, new Map<string, { active_agents: number; active_seconds: number }>()]))
  agents.forEach((item) => {
    const segment = labels[keyOf(item)] || 'Agent'
    const series = agentSeriesByDay(item, overviewDays)
    days.forEach((day) => {
      const seconds = Number(series.get(day) || 0)
      if (seconds <= 0) return
      const groups = byDay.get(day)
      if (!groups) return
      const value = groups.get(segment) || { active_agents: 0, active_seconds: 0 }
      value.active_agents += 1
      value.active_seconds += seconds
      groups.set(segment, value)
    })
  })
  return days.flatMap((day) => [...(byDay.get(day) || new Map()).entries()].map(([segment, value]) => ({ day, segment, ...value })))
}

export function buildAgentTrendModel(
  rows: AgentDailyBreakdownRow[],
  days: string[],
  topN = 8,
): AgentTrendModel {
  const totals = new Map<string, number>()
  rows.forEach((row) => totals.set(row.segment, (totals.get(row.segment) || 0) + Number(row.active_seconds || 0)))
  const top = [...totals.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, topN)
    .map(([name]) => name)
  const topSet = new Set(top)
  const hasOther = [...totals.keys()].some((name) => !topSet.has(name))
  const dayRows = new Map<string, AgentTrendSegment[]>()
  rows.forEach((row) => {
    const name = topSet.has(row.segment) ? row.segment : '__other'
    const target = dayRows.get(row.day) || []
    const item = target.find((entry) => entry.name === name)
    if (item) {
      item.active_agents += row.active_agents
      item.active_seconds += row.active_seconds
    } else {
      target.push({ name, active_agents: row.active_agents, active_seconds: row.active_seconds })
    }
    dayRows.set(row.day, target)
  })
  const legend = hasOther ? [...top, '__other'] : top
  return {
    legend,
    days: days.map((day) => {
      const segments = (dayRows.get(day) || []).sort((a, b) => {
        const order = legend.indexOf(a.name) - legend.indexOf(b.name)
        return order || a.name.localeCompare(b.name)
      })
      return {
        day,
        active_agents: segments.reduce((sum, item) => sum + item.active_agents, 0),
        active_seconds: segments.reduce((sum, item) => sum + item.active_seconds, 0),
        segments,
      }
    }),
  }
}

export function buildAgentDonutSegments(day: AgentTrendDay): AgentDonutSegment[] {
  const values = day.segments
    .map((segment) => ({ name: segment.name, value: Number(segment.active_seconds || 0) }))
    .filter((segment) => segment.value > 0)
  const total = values.reduce((sum, segment) => sum + segment.value, 0)
  let offset = 0
  return values.map((segment) => {
    const share = total ? segment.value / total : 0
    const slice = { ...segment, share, offset }
    offset += share
    return slice
  })
}

export function attentionCount(agents: AgentSession[], latestShim?: string) {
  return agents.filter((agent) => agentSignals(agent, latestShim).length > 0).length
}

function groupStats(agents: AgentSession[], field: 'runtime' | 'operator'): AgentOverviewGroup[] {
  const groups = new Map<string, AgentOverviewGroup>()
  agents.forEach((agent) => {
    const name = agentGroupName(agent, field)
    const group = groups.get(name) || {
      [field]: name,
      agents: 0,
      live: 0,
      today_active: 0,
      week_active: 0,
      runs: 0,
      success: 0,
      errors: 0,
      blocked: 0,
      success_rate: null,
    }
    group.agents += 1
    if (LIVE.includes(agent.status)) group.live += 1
    group.today_active += Number(agent.today_active || 0)
    group.week_active += Number(agent.week_active || 0)
    group.runs += Number(agent.quality?.runs || 0)
    group.success += Number(agent.quality?.success || 0)
    group.errors += Number(agent.quality?.error || 0)
    group.blocked += Number(agent.quality?.blocked || 0)
    group.success_rate = group.runs ? group.success / group.runs : null
    groups.set(name, group)
  })
  return [...groups.values()].sort((a, b) => Number(b.agents) - Number(a.agents) || Number(b.live) - Number(a.live) || Number(b.today_active) - Number(a.today_active) || String(a[field] || '').localeCompare(String(b[field] || '')))
}

function groupWindowStats(agents: AgentSession[], field: 'runtime' | 'operator', overviewDays: string[], window: AgentWindow): AgentOverviewGroup[] {
  const groups = new Map<string, AgentOverviewGroup>()
  agents.forEach((agent) => {
    const stats = statsForDays([agent], overviewDays, window.days)
    if (!stats.activeSeconds) return
    const name = agentGroupName(agent, field)
    const group = groups.get(name) || {
      [field]: name,
      agents: 0,
      live: 0,
      today_active: 0,
      week_active: 0,
      runs: 0,
      success: 0,
      errors: 0,
      blocked: 0,
      success_rate: null,
    }
    group.agents += 1
    if (LIVE.includes(agent.status)) group.live += 1
    group.today_active += stats.activeSeconds
    group.week_active += statsForDays([agent], overviewDays, window.previousDays).activeSeconds
    const quality = agent.quality || {}
    group.runs += Number(quality.runs || 0)
    group.success += Number(quality.success || 0)
    group.errors += Number(quality.error || 0)
    group.blocked += Number(quality.blocked || 0)
    group.success_rate = group.runs ? group.success / group.runs : null
    groups.set(name, group)
  })
  return [...groups.values()].sort((a, b) => Number(b.agents) - Number(a.agents) || Number(b.today_active) - Number(a.today_active) || String(a[field] || '').localeCompare(String(b[field] || '')))
}

function windowDaily(agents: AgentSession[], overviewDays: string[], days: string[]) {
  return days.map((day) => {
    let activeSeconds = 0
    let activeAgents = 0
    agents.forEach((agent) => {
      const value = Number(agentSeriesByDay(agent, overviewDays).get(day) || 0)
      activeSeconds += value
      if (value > 0) activeAgents += 1
    })
    return { day, active_seconds: activeSeconds, active_agents: activeAgents }
  })
}

export function buildAgentWindowOverview(agents: AgentSession[], baseOverview: AgentOverview, window: AgentWindow): AgentOverview {
  const available = hasCompleteAgentWindow(baseOverview.days, window.days)
  return {
    ...baseOverview,
    days: window.days,
    daily: available ? windowDaily(agents, baseOverview.days, window.days) : window.days.map((day) => ({ day, active_seconds: 0, active_agents: 0 })),
    runtime: available ? groupWindowStats(agents, 'runtime', baseOverview.days, window) : [],
    operator: available ? groupWindowStats(agents, 'operator', baseOverview.days, window) : [],
  }
}

export function buildAgentOverview(agents: AgentSession[], latestShim?: string, today = isoDay(new Date())): AgentOverview {
  const days = daySeries(today, 90)
  const activeSeconds = days.map(() => 0)
  const activeAgents = days.map(() => 0)
  let runs = 0
  let success = 0
  let errors = 0
  let blocked = 0
  let todayActive = 0
  let weekActive = 0
  let outdatedShim = 0
  let unknownShim = 0
  agents.forEach((agent) => {
    const quality = agent.quality || {}
    runs += Number(quality.runs || 0)
    success += Number(quality.success || 0)
    errors += Number(quality.error || 0)
    blocked += Number(quality.blocked || 0)
    todayActive += Number(agent.today_active || 0)
    weekActive += Number(agent.week_active || 0)
    const state = shimState(agent, latestShim)
    if (state === 'outdated') outdatedShim += 1
    if (state === 'unknown') unknownShim += 1
    const series = (agent.active_days?.length ? agent.active_days : agent.active_series || []).slice(-days.length)
    const offset = days.length - series.length
    series.forEach((value, index) => {
      const target = index + offset
      if (target < 0 || target >= days.length) return
      const seconds = Number(value || 0)
      activeSeconds[target] += seconds
      if (seconds > 0) activeAgents[target] += 1
    })
  })
  return {
    today,
    days,
    summary: {
      agents: agents.length,
      live: agents.filter((agent) => LIVE.includes(agent.status)).length,
      operators: new Set(agents.map((agent) => agent.operator).filter(Boolean)).size,
      today_active: todayActive,
      week_active: weekActive,
      runs,
      success,
      errors,
      blocked,
      success_rate: runs ? success / runs : null,
      outdated_shim: outdatedShim,
      unknown_shim: unknownShim,
    },
    daily: days.map((day, index) => ({ day, active_seconds: activeSeconds[index], active_agents: activeAgents[index] })),
    runtime: groupStats(agents, 'runtime'),
    operator: groupStats(agents, 'operator'),
  }
}

export function agentOverviewOf(data: StatePayload, latestShim?: string) {
  return data.agent_overview || buildAgentOverview(data.sessions, latestShim)
}
