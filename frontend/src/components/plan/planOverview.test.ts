import { describe, expect, it } from 'vitest'

import type { PlanAssessment, PlanComputedUnit } from '../../planTypes'
import { buildOverview, unexplainedTopLater } from './planOverview'

function unit(id: string, rating: string | null, coverage: PlanComputedUnit['coverage'], extra: Partial<PlanComputedUnit> = {}): PlanComputedUnit {
  return {
    id,
    business_group: id.startsWith('f') ? 'Finance' : 'Operations',
    name: id.toUpperCase(),
    engagement: id,
    description: '',
    materiality_basis: '',
    in_scope: coverage !== 'out_of_scope',
    factors: {},
    factor_notes: {},
    rationale: '',
    group_totals: {},
    score: null,
    computed_rating: rating,
    override: null,
    override_justification: '',
    final_rating: rating,
    last_audit_year: 2024,
    last_audit_opinion: null,
    years_since: 2,
    cycle_years: 3,
    due: false,
    deferred: false,
    scoped_in: false,
    coverage,
    ...extra,
  }
}

function assessment(units: PlanComputedUnit[], extra: Partial<PlanAssessment> = {}): PlanAssessment {
  return {
    year: 2027,
    methodology: {
      ratings: [
        { id: 'H', label: 'High', cycle_years: 1 },
        { id: 'M', label: 'Medium', cycle_years: 2 },
        { id: 'L', label: 'Low', cycle_years: 3 },
      ],
    },
    units,
    drivers: [],
    deferrals: [],
    summary: { planned_lines: 4, deferred_count: 1 },
    prior_year: null,
    ...extra,
  } as unknown as PlanAssessment
}

describe('buildOverview', () => {
  const units = [
    unit('f1', 'H', 'planned'),
    unit('f2', 'H', 'covered_last_year'),
    unit('o1', 'H', 'subsequent', { due: true, deferred: true, years_since: 2, cycle_years: 1 }),
    unit('o2', 'H', 'subsequent', { due: true, deferred: true }),
    unit('o3', 'M', 'subsequent', { due: true, years_since: 3, cycle_years: 2 }),
    unit('f3', 'L', 'planned', { last_audit_year: null, years_since: null }),
    unit('o4', 'M', 'covered_last_year', { override: 'M', override_justification: '' }),
    unit('x1', null, 'out_of_scope'),
  ]

  it('places each unit by rating and coverage', () => {
    const view = buildOverview(assessment(units))
    const high = view.rows.find(r => r.rating === 'H')!
    expect(high.cells.planned.map(d => d.unit.id)).toEqual(['f1'])
    expect(high.cells.subsequent.map(d => d.unit.id)).toEqual(['o1', 'o2'])
    expect(view.rows.at(-1)!.label).toBe('Unrated')
    expect(view.columns.map(c => c.key)).toEqual(['planned', 'covered_last_year', 'subsequent', 'out_of_scope'])
  })

  it('counts top risks covered and what is due but not planned', () => {
    const view = buildOverview(assessment(units))
    expect([view.topCovered, view.topTotal]).toEqual([2, 4])
    expect(view.dueNotPlanned).toBe(3)
    expect(view.neverAudited).toBe(1)
  })

  it('flags top risks left to later years unless a deferral gives a reason', () => {
    const data = assessment(units, {
      deferrals: [{ id: 'd1', unit_id: 'o1', engagement: null, reason: 'System migration', unit_ids: ['o1'], unit_names: ['O1'], rating: 'H' }],
    })
    const view = buildOverview(data)
    const high = view.rows.find(r => r.rating === 'H')!
    expect(unexplainedTopLater(high)).toBe(1)
    const kinds = view.attention.map(a => `${a.kind}:${a.unit.id}`)
    expect(kinds).toEqual([
      'top_not_planned:o1',
      'top_not_planned:o2',
      'deferred:o3',
      'never_audited:f3',
      'override_unjustified:o4',
    ])
    expect(view.attention[0].detail).toBe('Deferred: System migration')
  })

  it('reads movement against last year in the methodology order', () => {
    const view = buildOverview(assessment(units, {
      prior_year: { year: 2026, ratings: { f1: 'M', o3: 'H', f2: 'H', o4: 'X' } },
    }))
    expect(view.moved.map(d => `${d.unit.id}:${d.movement}`)).toEqual(['f1:up', 'o4:changed', 'o3:down'])
    expect([view.movedUp, view.movedDown]).toEqual([1, 1])
    expect(view.focusIds.moved.has('f2')).toBe(false)
  })

  it('sums the drivers on a unit', () => {
    const view = buildOverview(assessment(units, {
      drivers: [
        { id: 'd1', area: 'Forex', risk_factors: '', impacted_units: [{ unit_id: 'f1', impact: 'x', direction: 'increased' }] },
        { id: 'd2', area: 'Rates', risk_factors: '', impacted_units: [{ unit_id: 'f1', impact: 'y', direction: 'increased' }] },
      ],
    } as unknown as Partial<PlanAssessment>))
    const f1 = view.rows[0].cells.planned[0]
    expect(f1.drivers?.count).toBe(2)
    expect(f1.drivers?.tone).toBe('up')
  })

  it('narrows by business group', () => {
    const view = buildOverview(assessment(units), { businessGroup: 'Finance' })
    expect(view.rows.flatMap(r => Object.values(r.cells).flat()).map(d => d.unit.id).sort()).toEqual(['f1', 'f2', 'f3'])
  })
})
