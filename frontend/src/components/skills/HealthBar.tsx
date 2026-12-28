import { Link, useLocation } from 'react-router-dom'
import type { SkillsEvidenceKind, SkillsOverview } from '../../lib/types'
import { evidencePath, publishedSkillsPath } from '../../lib/skillsEvidence.ts'

function pct(value?: number) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`
}

function OperatorHealth({ data, t }: { data: SkillsOverview | null; t: (key: string) => string }) {
  const location = useLocation()
  const rows = data?.operator_table || []
  const totalWindow = rows.reduce((sum, row) => sum + Number(row.sessions_window ?? row.sessions_30d ?? 0), 0)
  const active7 = rows.filter((row) => Number(row.sessions_7d || 0) > 0).length
  const activeWindow = rows.filter((row) => Number(row.sessions_window ?? row.sessions_30d ?? 0) > 0).length
  const avgSkills = activeWindow ? rows.reduce((sum, row) => sum + Number(row.window_skill_count ?? row.skill_count ?? 0), 0) / activeWindow : 0
  const top3 = rows.slice().sort((a, b) => Number(b.sessions_window ?? b.sessions_30d ?? 0) - Number(a.sessions_window ?? a.sessions_30d ?? 0)).slice(0, 3).reduce((sum, row) => sum + Number(row.sessions_window ?? row.sessions_30d ?? 0), 0)
  const runtimes = new Set<string>()
  rows.forEach((row) => Object.keys(row.window_runtime_counts || row.runtime_counts || {}).forEach((key) => runtimes.add(key)))
  const values: Array<[string, string, SkillsEvidenceKind]> = [
    [t('activeRate7d'), pct(rows.length ? active7 / rows.length : 0), 'operators'],
    [t('avgSkillsPerOperator'), avgSkills.toFixed(2), 'avg_per_session'],
    [t('kpiTop3Share'), pct(totalWindow ? top3 / totalWindow : 0), 'top3'],
    [t('runtimeCoverage'), `${runtimes.size} ${t('categoryUnit')}`, 'runtime'],
    [t('kpiActiveOperators'), `${activeWindow} ${t('operatorsUnit')}`, 'operators'],
  ]
  return (
    <section className="frame skills-health-frame">
      <div className="skills-health">
        <b>{t('usageSignals')}</b>
        {values.map(([title, value, kind]) => (
          <span className="signal" key={title}>
            <i />
            {title} <strong>{value}</strong>
            <Link className="evidence-icon-link" to={evidencePath(location.search, kind)} aria-label={`${t('viewEvidence')}: ${title}`} title={`${t('viewEvidence')}: ${title}`}>↗</Link>
          </span>
        ))}
      </div>
    </section>
  )
}

export function HealthBar({ data, view = 'skill', t }: { data: SkillsOverview | null; view?: 'skill' | 'operator'; t: (key: string) => string }) {
  const location = useLocation()
  if (view === 'operator') return <OperatorHealth data={data} t={t} />
  const installed = data?.funnel?.installed?.length || 0
  const idle = data?.governance?.idle_installed?.count ?? data?.funnel?.idle?.length ?? 0
  const catalogCount = data?.funnel?.catalog?.length || 0
  const usedCompany = data?.period_comparison?.current_company_skill_count ?? data?.funnel?.used_30d?.length ?? 0
  const values: Array<{ title: string; value: string; kind: SkillsEvidenceKind; to?: string }> = [
    { title: t('kpiUntrackedShare'), value: pct(data?.period_comparison?.current_untracked_share ?? data?.governance?.untracked_usage?.ratio), kind: 'untracked' },
    { title: t('kpiUnusedRatio'), value: pct(installed ? idle / installed : 0), kind: 'unused_ratio' },
    { title: t('kpiCoverage'), value: pct(catalogCount ? usedCompany / catalogCount : 0), kind: 'coverage' },
    { title: t('kpiTop3Share'), value: pct(data?.period_comparison?.current_top3_share), kind: 'top3' },
    { title: t('kpiPublishedSkills'), value: String(data?.period_comparison?.current_published_skill_count ?? 0), kind: 'total', to: publishedSkillsPath(location.search) },
  ]
  return (
    <section className="frame skills-health-frame">
      <div className="skills-health">
        <b>{t('healthIssues')}</b>
        {values.map(({ title, value, kind, to }) => {
          return (
            <span className="signal" key={kind}>
              <i />
              {title} <strong>{value}</strong>
              <Link className="evidence-icon-link" to={to || evidencePath(location.search, kind)} aria-label={`${t('viewEvidence')}: ${title}`} title={`${t('viewEvidence')}: ${title}`}>↗</Link>
            </span>
          )
        })}
      </div>
    </section>
  )
}
