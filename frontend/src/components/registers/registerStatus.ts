import type {
  AuditDocument,
  CriterionState,
  RegisterCell,
  RegisterColumn,
  RegisterItem,
  RegisterPayload,
} from '../../types'

/**
 * What the register page derives from a register: which filter a requirement
 * falls under, what one cell says about who filled it, and which documents a
 * gap assessment may be run with. Pure, so the counts and the filters they
 * stand for are one definition.
 */

/** A requirement's standing, as the filter chips count it. */
export type RegisterFilter = 'all' | 'not_met' | 'partly_met' | 'met' | 'not_applicable' | 'open' | 'stale'

export const FILTER_LABEL: Record<RegisterFilter, string> = {
  all: 'All',
  not_met: 'Not met',
  partly_met: 'Partly met',
  met: 'Met',
  not_applicable: 'N/A',
  open: 'Unanswered',
  stale: 'Out of date',
}

export const STATE_LABEL: Record<CriterionState, string> = {
  met: 'Met',
  partly_met: 'Partly met',
  not_met: 'Not met',
  not_applicable: 'Not applicable',
  no_conclusion: 'No conclusion',
}

/** The tone a state is drawn in. */
export function stateTone(state: CriterionState | undefined | null): 'ok' | 'warn' | 'danger' | 'muted' {
  if (state === 'met') return 'ok'
  if (state === 'partly_met') return 'warn'
  if (state === 'not_met') return 'danger'
  return 'muted'
}

/** A requirement's result: its answers, else its linked tests. */
export function itemState(item: RegisterItem): CriterionState {
  return item.result?.state ?? 'no_conclusion'
}

/** Answered means a result column decided it, not a test. */
export function isAnswered(item: RegisterItem): boolean {
  return item.result?.source === 'answers'
}

/** Any of its gap-assessment cells was filled by a model against documents
 *  or wording that have since changed. */
export function isStale(item: RegisterItem): boolean {
  return Object.values(item.cell_states ?? {}).some(state => state === 'stale')
}

export function matchesFilter(item: RegisterItem, filter: RegisterFilter): boolean {
  switch (filter) {
    case 'all':
      return true
    case 'open':
      return !isAnswered(item)
    case 'stale':
      return isStale(item)
    default:
      return isAnswered(item) && itemState(item) === filter
  }
}

export function filterCounts(items: RegisterItem[]): Record<RegisterFilter, number> {
  const counts = Object.fromEntries(
    (Object.keys(FILTER_LABEL) as RegisterFilter[]).map(key => [key, 0]),
  ) as Record<RegisterFilter, number>
  for (const item of items) {
    for (const key of Object.keys(counts) as RegisterFilter[]) {
      if (matchesFilter(item, key)) counts[key] += 1
    }
  }
  return counts
}

const SEARCHED: Array<keyof RegisterItem> = [
  'id', 'requirement', 'actor', 'timing', 'threshold', 'evidence_expected', 'section', 'citation',
]

/** Case-insensitive match over the requirement and every cell's words. */
export function matchesQuery(item: RegisterItem, query: string): boolean {
  const needle = query.trim().toLowerCase()
  if (!needle) return true
  const words = [
    ...SEARCHED.map(key => String(item[key] ?? '')),
    ...Object.values(item.cells ?? {}).flatMap(cell => [cell.value, cell.note ?? '', cell.detail?.rationale ?? '']),
  ]
  return words.join(' ').toLowerCase().includes(needle)
}

/** Who stands behind one cell, as the grid marks it. */
export type CellAuthorship = 'empty' | 'auditor' | 'model' | 'model_stale'

export function cellAuthorship(item: RegisterItem, column: RegisterColumn): CellAuthorship {
  const cell = item.cells?.[column.id]
  if (!cell?.value) return 'empty'
  if (cell.by !== 'model') return 'auditor'
  return item.cell_states?.[column.id] === 'stale' ? 'model_stale' : 'model'
}

export function cellTitle(cell: RegisterCell | undefined, authorship: CellAuthorship): string {
  if (!cell) return ''
  if (authorship === 'model_stale') return 'Filled by the gap assessment against documents or wording that have since changed'
  if (authorship === 'model') return 'Filled by the gap assessment'
  return 'Answered by the auditor'
}

export function isAssessmentColumn(column: RegisterColumn): boolean {
  return column.type === 'result' && !!column.assessment
}

/** The label of a scale value, from the register's own scales. */
export function valueLabel(register: Pick<RegisterPayload, 'scales'>, column: RegisterColumn, value: string): string {
  if (column.type !== 'result' || !column.scale) return value
  return register.scales[column.scale]?.find(option => option.value === value)?.label ?? value
}

/** The state a scale value stands for. */
export function valueState(
  register: Pick<RegisterPayload, 'scales'>,
  column: RegisterColumn,
  value: string,
): CriterionState | undefined {
  if (column.type !== 'result' || !column.scale) return undefined
  return register.scales[column.scale]?.find(option => option.value === value)?.state
}

/** One heading per run of requirements sharing a section, in register order. */
export function sectionRuns(items: RegisterItem[]): Array<{ section: string; items: RegisterItem[] }> {
  const runs: Array<{ section: string; items: RegisterItem[] }> = []
  for (const item of items) {
    const section = item.section?.trim() ?? ''
    const last = runs[runs.length - 1]
    if (last && last.section === section) last.items.push(item)
    else runs.push({ section, items: [item] })
  }
  return runs
}

/**
 * Documents a requirement can be assessed against: anything readable that is
 * not transaction evidence, and not the regulation itself.
 */
const EVIDENCE_CATEGORIES = new Set(['evidence', 'voucher', 'transaction_evidence'])

export function assessableTargets(documents: AuditDocument[], exclude: string | undefined): AuditDocument[] {
  return documents.filter(
    document => document.id !== exclude && !EVIDENCE_CATEGORIES.has(String(document.category || '').toLowerCase()),
  )
}

/** The regulation a new assessment most likely starts from. */
export function likelyRegulation(documents: AuditDocument[]): AuditDocument | undefined {
  return documents.find(document => String(document.category || '').toLowerCase() === 'regulation')
}

/**
 * The document a checklist most likely starts from: a policy or procedure,
 * else a regulation, else the first readable document. Any of them can be
 * chosen; the checklist lists what the document requires.
 */
export function likelyChecklistSource(documents: AuditDocument[]): AuditDocument | undefined {
  const readable = assessableTargets(documents, undefined)
  const category = (document: AuditDocument) => String(document.category || '').toLowerCase()
  return readable.find(document => ['policy', 'procedure'].includes(category(document)))
    ?? readable.find(document => category(document) === 'regulation')
    ?? readable[0]
}
