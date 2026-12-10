// Which way a top-down driver moves a unit's inherent risk. Stored on each
// impacted unit beside the prose impact, so a conclusion can be drawn at a
// glance: on the assessment grid, a unit's drivers are summed into one mark.
import type { PlanDriver, PlanDriverDirection } from '../../planTypes'

export interface DirectionMeta {
  label: string
  icon: string
  /** CSS class suffix: ``dir--up``, ``dir--down``, ``dir--flat``, ``dir--unknown``. */
  tone: 'up' | 'down' | 'flat' | 'unknown'
}

export const DIRECTION_META: Record<PlanDriverDirection | '', DirectionMeta> = {
  increased: { label: 'Risk increased', icon: 'aw-icon aw-icon-trending-up', tone: 'up' },
  decreased: { label: 'Risk decreased', icon: 'aw-icon aw-icon-trending-down', tone: 'down' },
  unchanged: { label: 'Risk unchanged', icon: 'aw-icon aw-icon-minus', tone: 'flat' },
  '': { label: 'Direction not stated', icon: 'aw-icon aw-icon-circle-help', tone: 'unknown' },
}

export const DIRECTION_OPTIONS: Array<{ label: string; value: PlanDriverDirection }> = [
  { label: 'Increased', value: 'increased' },
  { label: 'Decreased', value: 'decreased' },
  { label: 'Unchanged', value: 'unchanged' },
]

export function directionMeta(direction: string | null | undefined): DirectionMeta {
  return DIRECTION_META[(direction || '') as PlanDriverDirection | ''] ?? DIRECTION_META['']
}

/** One driver's bearing on one unit, as the grid shows it. */
export interface UnitDriverImpact {
  driverId: string
  area: string
  riskFactors: string
  impact: string
  direction: PlanDriverDirection | ''
}

/** Every driver bearing on each unit, keyed by unit id, in driver order. */
export function impactsByUnit(drivers: PlanDriver[] | undefined): Map<string, UnitDriverImpact[]> {
  const map = new Map<string, UnitDriverImpact[]>()
  for (const drv of drivers || []) {
    for (const imp of drv.impacted_units || []) {
      const list = map.get(imp.unit_id) ?? []
      list.push({
        driverId: drv.id,
        area: drv.area,
        riskFactors: drv.risk_factors,
        impact: imp.impact,
        direction: (imp.direction || '') as PlanDriverDirection | '',
      })
      map.set(imp.unit_id, list)
    }
  }
  return map
}

/**
 * The net mark for a unit: increased if drivers only raise it, decreased if
 * they only lower it, mixed if they pull both ways, unchanged if every stated
 * direction is unchanged, and unknown when none is stated.
 */
export function netDirection(impacts: UnitDriverImpact[]): DirectionMeta & { mixed: boolean } {
  const stated = new Set(impacts.map(i => i.direction).filter(Boolean))
  const up = stated.has('increased')
  const down = stated.has('decreased')
  if (up && down) {
    return { label: 'Drivers pull both ways', icon: 'aw-icon aw-icon-arrow-up-down', tone: 'unknown', mixed: true }
  }
  if (up) return { ...DIRECTION_META.increased, mixed: false }
  if (down) return { ...DIRECTION_META.decreased, mixed: false }
  if (stated.has('unchanged')) return { ...DIRECTION_META.unchanged, mixed: false }
  return { ...DIRECTION_META[''], mixed: false }
}
