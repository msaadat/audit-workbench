/** Types for the Annual Audit Plan & Risk Assessment workspace (`/api/plan/...`). */

export interface PlanFactorGroup {
  id: string
  name: string
  aggregation: 'sum' | 'mean' | 'max' | 'weighted_sum' | 'weighted_mean'
}

export interface PlanFactor {
  id: string
  group: string
  name: string
  scale_min: number
  scale_max: number
  weight?: number | null
  guidance?: string
}

export interface PlanRatingLevel {
  id: string
  label: string
  min_score?: number | null
  cycle_years: number
  colour?: string
}

export interface PlanMatrixBand {
  band: string
  min_score: number
}

export interface PlanMatrixCell {
  row_band: string
  column_band: string
  rating: string
}

export interface PlanCoverageScenario {
  id: string
  name: string
  cycle_years: Record<string, number>
  active: boolean
}

export interface PlanMethodology {
  version?: number
  updated_at?: string | null
  updated_by?: string | null
  name: string
  groups: PlanFactorGroup[]
  factors: PlanFactor[]
  score_formula: string
  rating_rule: 'bands' | 'matrix'
  ratings: PlanRatingLevel[]
  matrix_row_group?: string
  matrix_column_group?: string
  matrix_bands?: {
    row: PlanMatrixBand[]
    column: PlanMatrixBand[]
  }
  rating_matrix?: PlanMatrixCell[]
  override: {
    allowed: boolean
    justification_required: boolean
    direction: 'any' | 'up_only'
  }
  coverage: {
    never_audited: 'due' | 'not_due'
    engagement_rating: 'highest'
    engagement_due: 'any_unit_due' | 'all_units_due'
  }
  opinions: string[]
  plan_line_types: string[]
  coverage_scenarios: PlanCoverageScenario[]
}

export interface PlanEffectiveWeight {
  group_id: string
  name: string
  aggregation: string
  factor_count: number
  min_group_value: number
  max_group_value: number
  max_contribution: number | null
  span_contribution: number | null
  effective_share: number | null
}

export interface PlanMethodologyVersionItem {
  version: number
  name: string
  rating_rule: string
  factor_count: number
  group_count: number
  updated_at?: string | null
  updated_by?: string | null
}

export interface PlanMethodologyPayload {
  methodology: PlanMethodology | null
  effective_weights: PlanEffectiveWeight[]
  versions: PlanMethodologyVersionItem[]
}

export interface PlanComputedUnit {
  id: string
  business_group: string
  name: string
  engagement: string
  description: string
  materiality_basis: string
  in_scope: boolean
  factors: Record<string, number>
  factor_notes: Record<string, string>
  rationale: string
  group_totals: Record<string, number | null>
  score: number | null
  computed_rating: string | null
  override: string | null
  override_justification: string
  final_rating: string | null
  last_audit_year: number | null
  last_audit_opinion: string | null
  years_since: number | null
  cycle_years: number | null
  due: boolean
  deferred: boolean
  scoped_in: boolean
  coverage: 'planned' | 'covered_last_year' | 'subsequent' | 'out_of_scope'
}

export interface PlanHistoryEntry {
  id: string
  unit_id: string
  year: number
  opinion: string
  engagement: string
}

export interface PlanOccurrence {
  id: string
  label: string
  period_end: string | null
  due_date: string | null
  status: string
  cancel_reason: string | null
  cancelled_by?: string | null
  cancelled_at?: string | null
  linked_workspace_id?: string | null
}

export interface PlanLine {
  id: string
  origin: 'due' | 'scoped_in' | 'other'
  title: string
  type: string
  unit_ids: string[]
  unit_names: string[]
  unit_count: number
  rating: string | null
  last_audit_year: number | null
  reason: string
  frequency: 'one_off' | 'monthly' | 'quarterly' | 'semi_annual' | 'custom'
  occurrence_count: number | null
  due_days_after_period: number | null
  occurrences: PlanOccurrence[]
  entities: number
  recurring: boolean
  notes: string
  status: string
  cancel_reason?: string | null
}

export interface PlanDeferral {
  id: string
  unit_id: string | null
  engagement: string | null
  reason: string
  unit_ids: string[]
  unit_names: string[]
  rating: string | null
  created_at?: string
  created_by?: string
}

export interface PlanAmendment {
  id: string
  at: string
  actor: string
  action: string
  target_id: string
  target_title: string
  reason: string
  detail?: Record<string, unknown>
}

export interface PlanAssessmentSummary {
  year: number
  total_units: number
  in_scope_units: number
  due_units: number
  deferred_units: number
  rating_counts: Record<string, number>
  override_counts: Record<string, number>
  coverage_counts: Record<string, number>
  planned_lines: number
  due_lines: number
  scoped_in_lines: number
  other_lines: number
  cancelled_lines: number
  deferred_count: number
}

export interface PlanAssessment {
  year: number
  as_of: string
  methodology_version: number
  latest_methodology_version: number
  methodology_outdated: boolean
  carried_from_year: number | null
  locked: boolean
  locked_at: string | null
  locked_by: string | null
  methodology: PlanMethodology
  units: PlanComputedUnit[]
  history: PlanHistoryEntry[]
  drivers: unknown[]
  plan_lines: PlanLine[]
  deferrals: PlanDeferral[]
  approved_plan_snapshot: {
    locked_at: string
    locked_by: string
    plan_lines: PlanLine[]
    deferrals: PlanDeferral[]
    summary: PlanAssessmentSummary
  } | null
  amendments: PlanAmendment[]
  summary: PlanAssessmentSummary
  active_scenario_id: string | null
  cycle_years: Record<string, number>
  changed_cells: Record<string, string[]>
}

export interface PlanAssessmentListItem {
  year: number
  as_of: string
  methodology_version: number
  carried_from_year: number | null
  locked: boolean
  locked_at: string | null
  summary: PlanAssessmentSummary
}

export interface PlanScenarioComparison {
  id: string
  name: string
  cycle_years: Record<string, number>
  active: boolean
  due_units: number
  planned_units: number
  due_lines: number
  planned_lines: number
  coverage_counts: Record<string, number>
}

export interface PlanChangeEntry {
  id: string
  at: string
  actor: string
  source: 'import' | 'carried_forward' | 'person' | 'model'
  entity_type: string
  entity_id: string
  field: string
  from_value: unknown
  to_value: unknown
  reason: string
}

export interface PlanImportError {
  sheet: string
  row: number | null
  column: string
  message: string
}

export interface PlanImportPreview {
  ok: boolean
  errors: PlanImportError[]
  recognized_sheets: string[]
  methodology_change: {
    action: string
    version: number
    name: string
    rating_rule: string
    group_count: number
    factor_count: number
  } | null
  assessment_preview: {
    year: number
    action: string
    /** The version the year is scored under now; null for a new year. */
    methodology_version_from: number | null
    methodology_version_to: number
    units_added: number
    units_updated: number
    units_unchanged: number
    history_rows: number
    drivers_count: number
    plan_lines_count: number
    deferrals_count: number
    moved_units: Array<{
      unit_id: string
      name: string
      action: string
      before: { score: number | null; final_rating: string | null; coverage: string } | null
      after: { score: number | null; final_rating: string | null; coverage: string }
    }>
    summary: PlanAssessmentSummary
  } | null
}
