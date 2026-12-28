import assert from 'node:assert/strict'
import test from 'node:test'
import { MemoryRouter } from 'react-router-dom'
import { renderToStaticMarkup } from 'react-dom/server'
import { KpiStrip } from './KpiStrip.tsx'
import { HealthBar } from './HealthBar.tsx'
import { makeT } from '../../lib/i18n.ts'
import type { SkillsOverview } from '../../lib/types.ts'

test('KpiStrip renders pp deltas for ratio cards, % deltas for count cards, and same-source coverage under scope=new', () => {
  const t = makeT('zh')
  const data: SkillsOverview = {
    days: 7,
    today: '2026-07-07',
    daily: [],
    table: [],
    scope: 'new',
    window: { key: '7d', days: 7, start: '2026-07-01', end: '2026-07-07' },
    funnel: {
      available: true,
      catalog: [{ name: 'a' }, { name: 'b' }, { name: 'c' }, { name: 'd' }],
      used_30d: [{ name: 'a' }, { name: 'b' }, { name: 'c' }],
      installed: [{ name: 'a' }, { name: 'b' }],
      idle: [{ name: 'b' }],
    },
    period_comparison: {
      window: '7d',
      current_sessions: 15,
      previous_sessions: 10,
      current_operators: 4,
      previous_operators: 4,
      current_published_skill_count: 2,
      previous_published_skill_count: 0,
      current_company_skill_count: 1,
      previous_company_skill_count: 0,
      current_untracked_share: 0.818,
      previous_untracked_share: 0,
      current_top3_share: 0.455,
      previous_top3_share: 1,
    },
  }

  const markup = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/skills?w=7d&scope=new']}>
      <KpiStrip data={data} view="skill" t={t} />
    </MemoryRouter>,
  )

  // Count cards keep % deltas
  assert.match(markup, /<span class="delta">\+50\.0%<\/span>/)
  assert.match(markup, /<span class="delta">0\.0%<\/span>/)
  assert.match(markup, /<span class="delta">\+∞%<\/span>/)

  // Coverage uses period_comparison.current_company_skill_count (1/4 = 25.0%), not funnel.used_30d.length (3/4)
  assert.match(markup, /<div class="v">1\/4<\/div>/)
  assert.match(markup, /<span class="delta">\+25\.0pp<\/span>/)

  // Ratio cards use pp deltas instead of +∞%
  assert.match(markup, /<span class="delta">\+81\.8pp<\/span>/)
  assert.match(markup, /<span class="delta">-54\.5pp<\/span>/)
  assert.equal(markup.includes('NaN'), false)
})

test('KpiStrip uses 0 from current_company_skill_count when defined and avoids NaN on missing period fields', () => {
  const t = makeT('zh')
  const zeroScopeData: SkillsOverview = {
    days: 7,
    today: '2026-07-07',
    daily: [],
    table: [],
    scope: 'new',
    funnel: {
      available: true,
      catalog: [{ name: 'a' }, { name: 'b' }],
      used_30d: [{ name: 'a' }, { name: 'b' }],
    },
    period_comparison: {
      current_company_skill_count: 0,
      previous_company_skill_count: 1,
    },
  }

  const markup = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/skills?w=7d&scope=new']}>
      <KpiStrip data={zeroScopeData} view="skill" t={t} />
    </MemoryRouter>,
  )

  assert.match(markup, /<div class="v">0\/2<\/div>/)
  assert.match(markup, /<span class="delta">-50\.0pp<\/span>/)
  assert.equal(markup.includes('NaN'), false)
})

test('KpiStrip renders dash instead of +∞% or synthetic pp when previous baseline is missing', () => {
  const t = makeT('zh')
  const partialData: SkillsOverview = {
    days: 7,
    today: '2026-07-07',
    daily: [],
    table: [{ name: 's1', sessions_7d: 5, sessions_30d: 5, sessions_window: 5, sessions_total: 5, users_30d: 1 }],
    funnel: {
      available: true,
      catalog: [{ name: 'a' }, { name: 'b' }],
      used_30d: [{ name: 'a' }],
    },
    governance: {
      untracked_usage: { used_sessions: 3, total_sessions: 5, skill_count: 1, ratio: 0.6, top: [] },
    },
    period_comparison: {
      current_operators: 4,
      current_top3_share: 0.5,
      previous_untracked_share: 0.4,
    },
  }

  const markup = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/skills?w=7d']}>
      <KpiStrip data={partialData} view="skill" t={t} />
    </MemoryRouter>,
  )

  // Missing previous baselines render '—' instead of '+∞%' or fake '+50.0pp'
  assert.equal(markup.includes('+∞%'), false)
  assert.equal(markup.includes('+50.0pp'), false)
  assert.match(markup, /<span class="delta">—<\/span>/)
  // Untracked share falls back to governance ratio (0.6) vs previous (0.4) -> +20.0pp
  assert.match(markup, /<span class="delta">\+20\.0pp<\/span>/)
})

test('HealthBar formats percentages with one decimal place to match KpiStrip', () => {
  const t = makeT('zh')
  const data: SkillsOverview = {
    days: 7,
    today: '2026-07-07',
    daily: [],
    table: [],
    funnel: {
      available: true,
      catalog: [{ name: 'a' }, { name: 'b' }, { name: 'c' }],
      used_30d: [{ name: 'a' }],
      installed: [{ name: 'a' }, { name: 'b' }, { name: 'c' }],
      idle: [{ name: 'b' }],
    },
    period_comparison: {
      current_untracked_share: 0.1234,
      current_top3_share: 0.5,
      current_published_skill_count: 2,
    },
  }

  const markup = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/skills?w=7d']}>
      <HealthBar data={data} view="skill" t={t} />
    </MemoryRouter>,
  )

  assert.match(markup, /<strong>12\.3%<\/strong>/)
  assert.match(markup, /<strong>33\.3%<\/strong>/)
  assert.match(markup, /<strong>50\.0%<\/strong>/)
})

test('HealthBar aligns company coverage with KpiStrip under scope=new including zero count', () => {
  const t = makeT('zh')
  const makeScopeData = (currentCompanySkillCount: number): SkillsOverview => ({
    days: 7,
    today: '2026-07-07',
    daily: [],
    table: [],
    scope: 'new',
    funnel: {
      available: true,
      catalog: [{ name: 'a' }, { name: 'b' }, { name: 'c' }, { name: 'd' }],
      used_30d: [{ name: 'a' }, { name: 'b' }, { name: 'c' }],
      installed: [{ name: 'a' }, { name: 'b' }],
      idle: [{ name: 'b' }],
    },
    period_comparison: {
      current_company_skill_count: currentCompanySkillCount,
      current_untracked_share: 0.2,
      current_top3_share: 0.5,
      current_published_skill_count: 1,
    },
  })

  const oneOfFour = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/skills?w=7d&scope=new']}>
      <HealthBar data={makeScopeData(1)} view="skill" t={t} />
    </MemoryRouter>,
  )
  assert.match(oneOfFour, new RegExp(`${t('kpiCoverage')} <strong>25\\.0%<\\/strong>`))

  const zeroOfFour = renderToStaticMarkup(
    <MemoryRouter initialEntries={['/skills?w=7d&scope=new']}>
      <HealthBar data={makeScopeData(0)} view="skill" t={t} />
    </MemoryRouter>,
  )
  assert.match(zeroOfFour, new RegExp(`${t('kpiCoverage')} <strong>0\\.0%<\\/strong>`))
})
