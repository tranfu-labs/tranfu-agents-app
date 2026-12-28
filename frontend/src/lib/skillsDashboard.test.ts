/// <reference types="node" />
import assert from 'node:assert/strict'
import test from 'node:test'
import { angleSpan, buildDonutSegments, buildSourceDonutSegments, donutArcPath } from './skillsAttribution.ts'
import { buildRankItems, deltaPoints, deltaRatio, formatDelta, formatDeltaPoints } from './skillsDashboard.ts'
import { SKILLS_CHART_MAX_BAR_WIDTH, resolveSkillsChartLayout } from './skillsChartLayout.ts'
import { classifySkillHealth } from './skillsThresholds.ts'
import { resolveSkillsWindow } from './skillsWindow.ts'
import { skillsWindowQuery } from './skillsWindow.ts'
import type { SkillTableRow } from './types.ts'

test('skills window resolves presets and custom fallback', () => {
  const now = new Date('2026-07-01T12:00:00+08:00')
  assert.equal(resolveSkillsWindow({ w: 'today' }, now).days, 1)
  assert.equal(resolveSkillsWindow({ w: 'this_week' }, now).days, 3)
  assert.equal(resolveSkillsWindow({ w: 'last_week' }, now).days, 7)
  assert.equal(resolveSkillsWindow({ w: '14d' }, now).days, 14)
  assert.equal(resolveSkillsWindow({ w: 'custom' }, now).key, '7d')
  assert.equal(resolveSkillsWindow({}, now).key, '7d')
  assert.equal(resolveSkillsWindow({ w: 'custom', wstart: '1782864000', wend: '1783123200' }, now).days, 4)
  assert.equal(resolveSkillsWindow({ win: 7 }, now).key, '7d')
  assert.equal(resolveSkillsWindow({ win: 30 }, now).key, '30d')
})

test('skills overview query sends only window and evidence-scope filters', () => {
  const query = skillsWindowQuery({
    w: '7d',
    rt: 'codex',
    src: 'own',
    q: 'openspec',
    topn: 20,
    hz: '1',
    cmp: '0',
    sel: 'alpha',
    scope: 'new',
  })
  const params = new URLSearchParams(query)
  assert.equal(params.get('w'), '7d')
  assert.equal(params.get('rt'), 'codex')
  assert.equal(params.get('src'), 'own')
  assert.equal(params.get('scope'), 'new')
  assert.equal(params.has('q'), false)
  assert.equal(params.has('topn'), false)
  assert.equal(params.has('hz'), false)
  assert.equal(params.has('cmp'), false)
  assert.equal(params.has('sel'), false)
})

test('skills chart layout fits short windows and scrolls longer windows to the end', () => {
  const oneDay = resolveSkillsChartLayout(1, 800)
  const sevenDays = resolveSkillsChartLayout(7, 800)
  const fourteenDays = resolveSkillsChartLayout(14, 800)
  const thirtyDays = resolveSkillsChartLayout(30, 800)
  const ninetyDays = resolveSkillsChartLayout(90, 800)
  assert.equal(oneDay.mode, 'fit')
  assert.equal(sevenDays.mode, 'fit')
  assert.equal(fourteenDays.mode, 'fit')
  assert.equal(sevenDays.trackWidth, 800)
  assert.equal(fourteenDays.trackWidth, 800)
  assert.equal(sevenDays.rightAlign, false)
  assert.equal(sevenDays.scrollToEnd, false)
  assert.equal(fourteenDays.scrollToEnd, false)
  assert.equal(thirtyDays.mode, 'scroll')
  assert.equal(ninetyDays.mode, 'scroll')
  assert.equal(thirtyDays.scrollToEnd, true)
  assert.equal(ninetyDays.scrollToEnd, true)
  assert.equal(thirtyDays.rightAlign, true)
  assert.equal(oneDay.barWidth, SKILLS_CHART_MAX_BAR_WIDTH)
  assert.ok(sevenDays.barWidth <= SKILLS_CHART_MAX_BAR_WIDTH)
  assert.ok(thirtyDays.trackWidth > sevenDays.trackWidth)
})

test('skill health thresholds keep boundary values in expected buckets', () => {
  assert.equal(classifySkillHealth('untracked', 0.099), 'good')
  assert.equal(classifySkillHealth('untracked', 0.1), 'warn')
  assert.equal(classifySkillHealth('untracked', 0.25), 'warn')
  assert.equal(classifySkillHealth('untracked', 0.251), 'bad')
  assert.equal(classifySkillHealth('coverage', 0.51), 'good')
  assert.equal(classifySkillHealth('coverage', 0.5), 'warn')
  assert.equal(classifySkillHealth('coverage', 0.29), 'bad')
  assert.equal(classifySkillHealth('top3', 0.3), 'good')
  assert.equal(classifySkillHealth('top3', 0.61), 'warn')
  assert.equal(classifySkillHealth('top3', 0.81), 'bad')
  assert.equal(classifySkillHealth('avgSkills', 1.51), 'good')
  assert.equal(classifySkillHealth('avgSkills', 0.8), 'warn')
  assert.equal(classifySkillHealth('avgSkills', 0.79), 'bad')
})

test('rank bars aggregate long tail after top N', () => {
  const rows: SkillTableRow[] = Array.from({ length: 10 }, (_, index) => ({
    name: `skill-${index}`,
    sessions_7d: 0,
    sessions_30d: 10 - index,
    sessions_window: 10 - index,
    previous_sessions: index,
    sessions_total: 10 - index,
    users_30d: 1,
  }))
  const ranked = buildRankItems(rows, 8)
  assert.equal(ranked.length, 9)
  assert.equal(ranked[8].isOther, true)
  assert.equal(ranked[8].name, '其他 2 个 skill')
  assert.deepEqual(ranked[8].names, ['skill-8', 'skill-9'])
  assert.equal(buildRankItems(rows.slice(0, 8), 8).some((item) => item.isOther), false)
})

test('delta formatting handles zero previous values and fractional ratios', () => {
  assert.equal(formatDelta(deltaRatio(1, 0)), '+∞%')
  assert.equal(formatDelta(deltaRatio(0, 0)), '—')
  assert.equal(formatDelta(deltaRatio(15, 10)), '+50.0%')
  assert.equal(formatDelta(deltaRatio(5, 10)), '-50.0%')
  assert.equal(formatDelta(deltaRatio(10, 10)), '0.0%')
  assert.equal(formatDelta(deltaRatio(0.5, 0.25)), '+100.0%')
  assert.equal(formatDelta(deltaRatio(0.25, 0.5)), '-50.0%')
  assert.equal(formatDelta(-0.0001), '0.0%')
  assert.equal(deltaRatio(5, Number.NaN), null)
  assert.equal(deltaRatio(Number.NaN, 5), null)
  assert.equal(deltaRatio(Number.POSITIVE_INFINITY, 5), null)
  assert.equal(deltaRatio(5, Number.NEGATIVE_INFINITY), null)
  assert.equal(formatDelta(Number.POSITIVE_INFINITY), '+∞%')
  assert.equal(formatDelta(Number.NEGATIVE_INFINITY), '—')
  assert.equal(formatDelta(Number.NaN), '—')
})

test('delta points format percentage-point changes without infinity on zero baseline', () => {
  assert.equal(deltaPoints(0, 0), null)
  assert.equal(deltaPoints(Number.NaN, 0.5), null)
  assert.equal(deltaPoints(0.5, Number.NaN), null)
  assert.equal(deltaPoints(Number.POSITIVE_INFINITY, 0.5), null)
  assert.equal(deltaPoints(0.5, Number.NEGATIVE_INFINITY), null)
  assert.equal(formatDeltaPoints(deltaPoints(0, 0)), '—')
  assert.equal(formatDeltaPoints(deltaPoints(0.818, 0)), '+81.8pp')
  assert.equal(formatDeltaPoints(deltaPoints(0, 0.545)), '-54.5pp')
  assert.equal(formatDeltaPoints(deltaPoints(0.523, 0.5)), '+2.3pp')
  assert.equal(formatDeltaPoints(deltaPoints(0.5, 0.5)), '0.0pp')
  assert.equal(formatDeltaPoints(-0.0001), '0.0pp')
  assert.equal(formatDeltaPoints(null), '—')
  assert.equal(formatDeltaPoints(undefined), '—')
  assert.equal(formatDeltaPoints(Number.NaN), '—')
  assert.equal(formatDeltaPoints(Number.POSITIVE_INFINITY), '—')
  assert.equal(formatDeltaPoints(Number.NEGATIVE_INFINITY), '—')
})

test('source donut parent and child angles remain consistent and omit zero sectors', () => {
  const model = buildSourceDonutSegments({ own: 30, meta: 20, external: 10, non_catalog: 40 })
  const innerCataloged = model.inner.find((item) => item.key === 'cataloged')
  const innerUntracked = model.inner.find((item) => item.key === 'non_catalog')
  assert.ok(innerCataloged)
  assert.ok(innerUntracked)
  const outerCataloged = model.outer.filter((item) => item.parent === 'cataloged').reduce((sum, item) => sum + angleSpan(item), 0)
  const outerUntracked = model.outer.find((item) => item.key === 'non_catalog')
  assert.ok(outerUntracked)
  assert.ok(Math.abs(angleSpan(innerCataloged) - outerCataloged) < 0.5 * Math.PI / 180)
  assert.ok(Math.abs(angleSpan(innerUntracked) - angleSpan(outerUntracked)) < 0.5 * Math.PI / 180)
  assert.equal(buildDonutSegments([{ key: 'zero', value: 0 }, { key: 'one', value: 1 }]).length, 1)
})

test('a single positive donut segment renders a complete annulus with two arcs per edge', () => {
  const [segment] = buildDonutSegments([{ key: 'only', value: 9 }])
  assert.ok(segment)
  const path = donutArcPath(segment, 30, 46)
  assert.equal((path.match(/A 46 46/g) || []).length, 2)
  assert.equal((path.match(/A 30 30/g) || []).length, 2)
  assert.match(path, /^M .+ Z$/)
})
