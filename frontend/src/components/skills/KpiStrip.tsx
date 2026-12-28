import { Link, useLocation } from 'react-router-dom'
import type { SkillsEvidenceKind, SkillsOverview } from '../../lib/types'
import { deltaPoints, deltaRatio, formatDelta, formatDeltaPoints } from '../../lib/skillsDashboard.ts'
import { evidencePath, publishedSkillsPath } from '../../lib/skillsEvidence.ts'
import { compactNameList, kpiShortConclusion, windowChangeLabel, windowPeriodLabel } from '../../lib/skillsPresentation.ts'

type EvidenceCard = {
  label: string
  value: string
  current?: number
  previous?: number
  kind: SkillsEvidenceKind
  to?: string
  names: string[]
  detail?: string
  records?: number
  pct?: boolean
  snapshot?: boolean
}

function n(value?: number) {
  return new Intl.NumberFormat('zh-CN').format(Math.round(Number(value || 0)))
}

function pct(value?: number) {
  return `${((Number(value || 0)) * 100).toFixed(1)}%`
}

function Delta({ current, previous, pct, snapshot, t }: { current?: number; previous?: number; pct?: boolean; snapshot?: boolean; t: (key: string) => string }) {
  if (snapshot) return <span className="delta snapshot">{t('snapshot')}</span>
  if (current == null || previous == null) return <span className="delta">—</span>
  const safeCurrent = Number(current)
  const safePrevious = Number(previous)
  if (!Number.isFinite(safeCurrent) || !Number.isFinite(safePrevious)) return <span className="delta">—</span>
  if (pct) return <span className="delta">{formatDeltaPoints(deltaPoints(safeCurrent, safePrevious))}</span>
  const ratio = deltaRatio(safeCurrent, safePrevious)
  return <span className="delta">{formatDelta(ratio)}</span>
}

function operatorCards(data: SkillsOverview | null, t: (key: string) => string): EvidenceCard[] {
  const rows = data?.operator_table || []
  const activeWindow = rows.filter((row) => Number(row.sessions_window ?? row.sessions_30d ?? 0) > 0).length
  const active7 = rows.filter((row) => Number(row.sessions_7d || 0) > 0).length
  const sessionsWindow = rows.reduce((sum, row) => sum + Number(row.sessions_window ?? row.sessions_30d ?? 0), 0)
  const sessionCount = rows.reduce((sum, row) => sum + Number(row.session_count || 0), 0)
  const skillCount = rows.reduce((sum, row) => sum + Number(row.window_skill_count ?? row.skill_count ?? 0), 0)
  const top3 = rows.slice().sort((a, b) => Number(b.sessions_window ?? b.sessions_30d ?? 0) - Number(a.sessions_window ?? a.sessions_30d ?? 0)).slice(0, 3).reduce((sum, row) => sum + Number(row.sessions_window ?? row.sessions_30d ?? 0), 0)
  const runtimes = new Set<string>()
  const sources = new Set<string>()
  rows.forEach((row) => {
    Object.keys(row.window_runtime_counts || row.runtime_counts || {}).forEach((key) => runtimes.add(key))
    Object.keys(row.window_source_counts || row.source_counts || {}).forEach((key) => sources.add(key))
  })
  const topOps = rows.slice().sort((a, b) => Number(b.sessions_window ?? b.sessions_30d ?? 0) - Number(a.sessions_window ?? a.sessions_30d ?? 0)).slice(0, 2).map((row) => row.operator)
  return [
    { label: t('usedSessions'), value: n(sessionsWindow), current: 0, previous: 0, kind: 'total', names: topOps, detail: `${n(sessionsWindow)} ${t('records')}`, snapshot: true },
    { label: t('kpiActiveOperators'), value: n(activeWindow), current: 0, previous: 0, kind: 'operators', names: topOps, detail: `${n(activeWindow)} ${t('operatorsUnit')}`, snapshot: true },
    { label: t('activeRate7d'), value: pct(rows.length ? active7 / rows.length : 0), current: 0, previous: 0, kind: 'operators', names: topOps, detail: `${n(active7)}/${n(rows.length)} ${t('inUse')}`, snapshot: true },
    { label: t('avgSkillsPerOperator'), value: activeWindow ? (skillCount / activeWindow).toFixed(2) : '0.00', current: 0, previous: 0, kind: 'avg_per_session', names: topOps, detail: t('avgPrefix'), snapshot: true },
    { label: t('avgSessionsPerOperator'), value: activeWindow ? (sessionCount / activeWindow).toFixed(2) : '0.00', current: 0, previous: 0, kind: 'avg_per_session', names: topOps, detail: t('avgPrefix'), snapshot: true },
    { label: t('kpiTop3Share'), value: pct(sessionsWindow ? top3 / sessionsWindow : 0), current: 0, previous: 0, kind: 'top3', names: topOps, detail: t('top3Concentrated'), snapshot: true },
    { label: t('runtimeCoverage'), value: `${n(runtimes.size)} ${t('categoryUnit')}`, current: 0, previous: 0, kind: 'runtime', names: [...runtimes].slice(0, 2), detail: compactNameList([...runtimes], 1), snapshot: true },
    { label: t('sourceCoverage'), value: `${n(sources.size)} ${t('categoryUnit')}`, current: 0, previous: 0, kind: 'source', names: [...sources].slice(0, 2), detail: compactNameList([...sources], 1), snapshot: true },
  ]
}

export function KpiStrip({ data, view = 'skill', t }: { data: SkillsOverview | null; view?: 'skill' | 'operator'; t: (key: string) => string }) {
  const location = useLocation()
  const windowKey = data?.window?.key || `${data?.days || 7}d`
  if (view === 'operator') {
    const cards = operatorCards(data, t)
    return (
      <section className="frame skills-kpi-frame">
        <h2><span><span className="sl">//</span>{windowChangeLabel(windowKey, t)}</span><span className="cnt">operator</span></h2>
        <div className="skills-kpi">
          {cards.map((card) => (
            <div className="stat skills-kpi-card" key={card.label}>
              <div className="skills-kpi-top">
                <div className="v">{card.value}</div>
                <Link className="evidence-icon-link" to={evidencePath(location.search, card.kind)} aria-label={`${t('viewEvidence')}: ${card.label}`} title={`${t('viewEvidence')}: ${card.label}`}>↗</Link>
              </div>
              <div className="l">{card.label}</div>
              <span className="evidence-names">{card.detail || compactNameList(card.names, 1)}</span>
              <Delta snapshot={card.snapshot} t={t} />
            </div>
          ))}
        </div>
      </section>
    )
  }
  const period = data?.period_comparison
  const catalogCount = data?.funnel?.catalog?.length || 0
  const usedCompany = period?.current_company_skill_count ?? data?.funnel?.used_30d?.length ?? 0
  const previousCompany = period?.previous_company_skill_count
  const installed = data?.funnel?.installed?.length || 0
  const idle = data?.governance?.idle_installed?.count ?? data?.funnel?.idle?.length ?? 0
  const currentSessions = period?.current_sessions ?? data?.table?.reduce((sum, row) => sum + Number(row.sessions_window ?? row.sessions_30d ?? 0), 0) ?? 0
  const previousSessions = period?.previous_sessions
  const currentUntrackedShare = period?.current_untracked_share ?? data?.governance?.untracked_usage?.ratio
  const top3Share = period?.current_top3_share
  const idleRatio = installed ? idle / installed : 0
  const coverage = catalogCount ? usedCompany / catalogCount : 0
  const previousCoverage = catalogCount && previousCompany != null ? previousCompany / catalogCount : undefined
  const topRows = (data?.table || []).slice().sort((a, b) => Number(b.sessions_window ?? b.sessions_30d ?? 0) - Number(a.sessions_window ?? a.sessions_30d ?? 0))
  const topNames = topRows.slice(0, 3).map((row) => row.name)
  const untrackedNames = (data?.governance?.untracked_usage?.top || []).slice(0, 2).map((row) => row.name)
  const idleNames = (data?.governance?.idle_installed?.top || []).slice(0, 2).map((row) => row.name)
  const operatorNames = (data?.operator_table || []).slice(0, 2).map((row) => row.operator)
  const companyNames = (data?.funnel?.used_30d || []).slice(0, 2).map((row) => row.name)
  const publishedNames = (data?.published_skills || []).slice(0, 2).map((row) => row.name)
  const untrackedRecords = data?.governance?.untracked_usage?.used_sessions || 0
  const baseCards: EvidenceCard[] = [
    { label: t('kpiTotalTriggers'), value: n(currentSessions), current: currentSessions, previous: previousSessions, kind: 'total', names: topNames },
    { label: t('kpiCoverage'), value: `${usedCompany}/${catalogCount}`, current: coverage, previous: previousCoverage, kind: 'coverage', names: companyNames, pct: true },
    { label: t('kpiActiveOperators'), value: n(period?.current_operators), current: period?.current_operators, previous: period?.previous_operators, kind: 'operators', names: operatorNames },
    { label: t('kpiPublishedSkills'), value: n(period?.current_published_skill_count), current: period?.current_published_skill_count, previous: period?.previous_published_skill_count, kind: 'total', to: publishedSkillsPath(location.search), names: publishedNames, detail: `${n(period?.current_published_skill_count)} ${t('skillsUnit')}` },
    { label: t('kpiUntrackedShare'), value: pct(currentUntrackedShare), current: currentUntrackedShare, previous: period?.previous_untracked_share, kind: 'untracked', names: untrackedNames, pct: true },
    { label: t('kpiIdleSkills'), value: n(idle), current: 0, previous: 0, kind: 'idle', names: idleNames, snapshot: true },
    { label: t('kpiUnusedRatio'), value: pct(idleRatio), current: 0, previous: 0, kind: 'unused_ratio', names: idleNames, snapshot: true },
    { label: t('kpiTop3Share'), value: pct(top3Share), current: top3Share, previous: period?.previous_top3_share, kind: 'top3', names: topNames, pct: true },
  ]
  const cards = baseCards.map((card) => ({ ...card, records: card.kind === 'untracked' ? untrackedRecords : undefined, detail: card.detail || kpiShortConclusion(card.kind, card.value, card.names, card.kind === 'untracked' ? untrackedRecords : undefined, t) }))

  return (
    <section className="frame skills-kpi-frame">
      <h2><span><span className="sl">//</span>{windowChangeLabel(period?.window || windowKey, t)}</span><span className="cnt">{windowPeriodLabel(period?.window || windowKey, t)}</span></h2>
      <div className="skills-kpi">
        {cards.map((card) => (
            <div className="stat skills-kpi-card" key={card.label}>
              <div className="skills-kpi-top">
                <div className="v">{card.value}</div>
                <Link className="evidence-icon-link" to={card.to || evidencePath(location.search, card.kind)} aria-label={`${t('viewEvidence')}: ${card.label}`} title={`${t('viewEvidence')}: ${card.label}`}>↗</Link>
              </div>
              <div className="l">{card.label}</div>
              <span className="evidence-names">{card.detail || compactNameList(card.names, 1)}</span>
              <Delta current={card.current} previous={card.previous} pct={card.pct} snapshot={card.snapshot} t={t} />
            </div>
        ))}
      </div>
    </section>
  )
}
