import type { ExecutionStepUnit, WorkflowUnitStatus } from '../../types'

const KNOWN_ERROR_LABELS: Record<string, string> = {
  document_test_awaits_evidence: 'Waiting on supporting evidence',
  document_test_definition_needs_auditor_attention: 'Needs auditor review before running',
  analysis_coverage_is_partial: 'Only part of the document reached the summary',
  ambiguous_relationship_requires_confirmation: 'Needs join confirmation',
  auditor_owned_apm_preserved: 'Kept your edited planning memorandum',
  auditor_owned_analysis_preserved: 'Kept your edited document analysis',
}

const SNAKE_CASE_CODE = /^[a-z0-9]+(?:_[a-z0-9]+)+$/

/** Turn raw internal snake_case reason codes into plain auditor-facing copy. */
export function humanizeError(raw: string | null | undefined): string {
  const text = (raw ?? '').trim()
  if (!text) return ''
  const known = KNOWN_ERROR_LABELS[text]
  if (known) return known
  if (SNAKE_CASE_CODE.test(text)) {
    const spaced = text.replaceAll('_', ' ')
    return spaced.charAt(0).toUpperCase() + spaced.slice(1)
  }
  return text
}

const SETTLED_QUIET_STATUSES = new Set<WorkflowUnitStatus>(['succeeded', 'skipped', 'cancelled'])

export interface UnitGroup {
  key: string
  status: WorkflowUnitStatus
  error: string
  units: ExecutionStepUnit[]
}

export interface GroupedStageUnits {
  /** Active, failed, blocked, or conflict units, grouped when identical. */
  groups: UnitGroup[]
  /** Settled quiet units collapsed into a summary line when noisy. */
  collapsedSettled: ExecutionStepUnit[]
  /** Settled quiet units shown directly (only for small, clean stages). */
  visibleSettled: ExecutionStepUnit[]
}

const DIRECT_SETTLED_LIMIT = 4

/**
 * Group repeated identical stage units so 23 identical conflicts or 9 tests
 * awaiting evidence render as one compact expandable row instead of a wall.
 */
export function groupStageUnits(units: ExecutionStepUnit[]): GroupedStageUnits {
  const byKey = new Map<string, UnitGroup>()
  const groups: UnitGroup[] = []
  const settled: ExecutionStepUnit[] = []

  for (const unit of units) {
    if (SETTLED_QUIET_STATUSES.has(unit.status) && !unit.error) {
      settled.push(unit)
      continue
    }
    const error = humanizeError(unit.error)
    const key = `${unit.status}::${error}`
    let group = byKey.get(key)
    if (!group) {
      group = { key, status: unit.status, error, units: [] }
      byKey.set(key, group)
      groups.push(group)
    }
    group.units.push(unit)
  }

  const collapseSettled = settled.length > 0 && (groups.length > 0 || settled.length > DIRECT_SETTLED_LIMIT)
  return {
    groups,
    collapsedSettled: collapseSettled ? settled : [],
    visibleSettled: collapseSettled ? [] : settled,
  }
}

export function statusLabel(status: WorkflowUnitStatus): string {
  return status.replaceAll('_', ' ')
}
