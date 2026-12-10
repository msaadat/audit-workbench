// The assessment's overview: the questions a reviewer asks of a risk-based
// plan, answered from the computed assessment. Are the highest risks covered?
// What is left out, and is there a reason? What moved since last year, and
// why? Pure, so the view only draws it.
import type { PlanAssessment, PlanComputedUnit } from '../../planTypes'
import { impactsByUnit, netDirection, type DirectionMeta } from './planDirections'

export type CoverageKey = PlanComputedUnit['coverage']

export const COVERAGE_KEYS: CoverageKey[] = ['planned', 'covered_last_year', 'subsequent', 'out_of_scope']

/** The grid's row for units with no rating. */
export const UNRATED = '__unrated__'

export type Movement = 'up' | 'down' | 'changed'
/** Headline figures that narrow the grid when clicked. */
export type Focus = 'top' | 'due' | 'moved'

export interface OverviewUnit {
  unit: PlanComputedUnit
  /** The rating last year, when it differs from this year's. */
  priorRating: string | null
  movement: Movement | null
  /** The drivers' net mark, when any driver bears on the unit. */
  drivers: (DirectionMeta & { mixed: boolean; count: number }) | null
  deferralReason: string | null
}

export interface OverviewRow {
  rating: string
  label: string
  top: boolean
  cells: Record<CoverageKey, OverviewUnit[]>
}

export interface AttentionItem {
  kind: 'top_not_planned' | 'deferred' | 'never_audited' | 'override_unjustified'
  unit: PlanComputedUnit
  detail: string
}

export interface Overview {
  columns: Array<{ key: CoverageKey; label: string; count: number }>
  rows: OverviewRow[]
  topRating: string | null
  topLabel: string
  topTotal: number
  topCovered: number
  /** Units due this year by their cycle that are not planned. */
  dueNotPlanned: number
  neverAudited: number
  priorYear: number | null
  moved: OverviewUnit[]
  movedUp: number
  movedDown: number
  plannedLines: number
  deferrals: number
  attention: AttentionItem[]
  /** Unit ids each headline figure stands for. */
  focusIds: Record<Focus, Set<string>>
}

function coverageLabel(key: CoverageKey, year: number): string {
  if (key === 'planned') return `Planned ${year}`
  if (key === 'covered_last_year') return `Covered ${year - 1}`
  if (key === 'subsequent') return 'Later years'
  return 'Out of scope'
}

function emptyCells(): Record<CoverageKey, OverviewUnit[]> {
  return { planned: [], covered_last_year: [], subsequent: [], out_of_scope: [] }
}

export interface OverviewFilter {
  businessGroup?: string | null
  search?: string
}

export function matchesFilter(unit: PlanComputedUnit, filter: OverviewFilter): boolean {
  if (filter.businessGroup && (unit.business_group || 'Unassigned') !== filter.businessGroup) return false
  const q = (filter.search || '').trim().toLowerCase()
  if (!q) return true
  return `${unit.name} ${unit.business_group} ${unit.engagement}`.toLowerCase().includes(q)
}

export function buildOverview(assessment: PlanAssessment, filter: OverviewFilter = {}): Overview {
  const ratings = assessment.methodology.ratings || []
  const order = new Map(ratings.map((r, idx) => [r.id, idx]))
  const topRating = ratings[0]?.id ?? null
  const priorRatings = assessment.prior_year?.ratings ?? {}
  const impacts = impactsByUnit(assessment.drivers)

  const deferralReason = new Map<string, string>()
  for (const d of assessment.deferrals || []) {
    const reason = (d.reason || '').trim()
    for (const id of d.unit_ids?.length ? d.unit_ids : d.unit_id ? [d.unit_id] : []) {
      if (reason && !deferralReason.has(id)) deferralReason.set(id, reason)
    }
  }

  const units = assessment.units.filter(u => matchesFilter(u, filter))
  const nameOrder = (a: OverviewUnit, b: OverviewUnit) => a.unit.name.localeCompare(b.unit.name)

  const described: OverviewUnit[] = units.map(unit => {
    const prior = assessment.prior_year && unit.id in priorRatings ? priorRatings[unit.id] : undefined
    let movement: Movement | null = null
    if (prior !== undefined && prior !== null && unit.final_rating && prior !== unit.final_rating) {
      const was = order.get(prior)
      const now = order.get(unit.final_rating)
      // Ratings run highest risk first, so a smaller index is more risk.
      movement = was === undefined || now === undefined ? 'changed' : now < was ? 'up' : 'down'
    }
    const unitImpacts = impacts.get(unit.id) || []
    return {
      unit,
      priorRating: movement ? (prior ?? null) : null,
      movement,
      drivers: unitImpacts.length ? { ...netDirection(unitImpacts), count: unitImpacts.length } : null,
      deferralReason: deferralReason.get(unit.id) ?? null,
    }
  })

  const rowFor = new Map<string, OverviewRow>()
  const rows: OverviewRow[] = ratings.map((r, idx) => {
    const row: OverviewRow = { rating: r.id, label: r.label || r.id, top: idx === 0, cells: emptyCells() }
    rowFor.set(r.id, row)
    return row
  })
  let unrated: OverviewRow | null = null
  for (const item of described) {
    let row = item.unit.final_rating ? rowFor.get(item.unit.final_rating) : undefined
    if (!row) {
      unrated ??= { rating: UNRATED, label: 'Unrated', top: false, cells: emptyCells() }
      row = unrated
    }
    row.cells[item.unit.coverage]?.push(item)
  }
  if (unrated) rows.push(unrated)
  for (const row of rows) for (const key of COVERAGE_KEYS) row.cells[key].sort(nameOrder)

  const inScope = described.filter(d => d.unit.in_scope)
  const top = inScope.filter(d => topRating && d.unit.final_rating === topRating)
  const topCovered = top.filter(d => d.unit.coverage === 'planned' || d.unit.coverage === 'covered_last_year')
  const due = inScope.filter(d => d.unit.due && d.unit.coverage !== 'planned')
  const moved = described
    .filter(d => d.movement)
    .sort((a, b) => {
      const rank = (m: Movement | null) => (m === 'up' ? 0 : m === 'changed' ? 1 : 2)
      return rank(a.movement) - rank(b.movement) || nameOrder(a, b)
    })

  const attention: AttentionItem[] = []
  for (const d of top) {
    if (d.unit.coverage !== 'subsequent') continue
    attention.push({
      kind: 'top_not_planned',
      unit: d.unit,
      detail: d.deferralReason ? `Deferred: ${d.deferralReason}` : 'Not planned, no reason recorded',
    })
  }
  for (const d of due) {
    if (topRating && d.unit.final_rating === topRating) continue
    const years =
      d.unit.years_since != null && d.unit.cycle_years != null
        ? `${d.unit.years_since} years since, cycle ${d.unit.cycle_years}`
        : 'Due by its cycle'
    attention.push({
      kind: 'deferred',
      unit: d.unit,
      detail: d.deferralReason ? `${years}; deferred: ${d.deferralReason}` : `${years}; not planned`,
    })
  }
  const neverAudited = inScope.filter(d => d.unit.last_audit_year == null)
  for (const d of neverAudited) {
    if (attention.some(a => a.unit.id === d.unit.id)) continue
    attention.push({
      kind: 'never_audited',
      unit: d.unit,
      detail: d.unit.coverage === 'planned' ? 'Never audited; planned this year' : 'Never audited',
    })
  }
  for (const d of inScope) {
    if (d.unit.override && !(d.unit.override_justification || '').trim()) {
      attention.push({
        kind: 'override_unjustified',
        unit: d.unit,
        detail: `Rated ${d.unit.override} by override, no justification`,
      })
    }
  }

  const counts = Object.fromEntries(COVERAGE_KEYS.map(k => [k, 0])) as Record<CoverageKey, number>
  for (const d of described) counts[d.unit.coverage] = (counts[d.unit.coverage] ?? 0) + 1

  return {
    columns: COVERAGE_KEYS.filter(k => k !== 'out_of_scope' || counts.out_of_scope > 0).map(key => ({
      key,
      label: coverageLabel(key, assessment.year),
      count: counts[key],
    })),
    rows,
    topRating,
    topLabel: ratings[0]?.label || topRating || 'Highest',
    topTotal: top.length,
    topCovered: topCovered.length,
    dueNotPlanned: due.length,
    neverAudited: neverAudited.length,
    priorYear: assessment.prior_year?.year ?? null,
    moved,
    movedUp: moved.filter(d => d.movement === 'up').length,
    movedDown: moved.filter(d => d.movement === 'down').length,
    plannedLines: assessment.summary.planned_lines,
    deferrals: assessment.summary.deferred_count,
    attention,
    focusIds: {
      top: new Set(top.map(d => d.unit.id)),
      due: new Set(due.map(d => d.unit.id)),
      moved: new Set(moved.map(d => d.unit.id)),
    },
  }
}

/** Units in the top rating that are left to later years without a recorded reason. */
export function unexplainedTopLater(row: OverviewRow): number {
  if (!row.top) return 0
  return row.cells.subsequent.filter(d => !d.deferralReason).length
}
