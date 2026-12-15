/**
 * The binder's Overview (docs/ui-redesign.md §5): the backend's status per
 * heading (`GET /engagement/overview`), joined to the rail's rows so each one
 * opens what the rail opens and offers what the rail's `+` offers.
 *
 * The backend owns the states and the figures; the rail owns where a row goes.
 * Joining on the row id (the rail entry's id: `documents`, `rcm.default`,
 * `requirement_register.<id>`) keeps the two from saying different things.
 *
 * Pure, so the composition is tested as data.
 */
import type { UiState } from '../ui/UiStateIcon.vue'
import type { CreatableHeading } from '../shell/binderCreate'
import { isCreatableHeading } from '../shell/binderCreate'
import { railEntries } from '../shell/binderRail'
import type { RailLink, RailSection } from '../shell/binderRail'
import { plural } from '../../format'

export type OverviewState = UiState

/** A criteria file's results, by the shared criteria vocabulary. */
export type CriteriaBar = Partial<Record<
  'met' | 'partly_met' | 'not_met' | 'no_control' | 'not_applicable' | 'no_conclusion',
  number
>>

export interface OverviewTestingMetrics {
  specified: number
  data_tests: number
  doc_tests: number
  run: number
  exceptions: number
  waiting_evidence: number
  concluded_unrun: number
}

export interface OverviewRowPayload {
  id: string
  label: string
  state: OverviewState | null
  figures: string[]
  kind?: 'rcm' | 'register'
  bar?: CriteriaBar
  testing?: OverviewTestingMetrics
  empty?: boolean
  children?: OverviewRowPayload[]
}

export interface OverviewReviewItem {
  kind: string
  act: string
  id: string
  title: string
  count?: number
  state: string
}

export interface OverviewPayload {
  name: string
  entity: string
  period: string
  needs_a_person: {
    count: number
    items: OverviewReviewItem[]
  }
  sections: Array<{ id: 'sources' | 'workpapers'; label: string; rows: OverviewRowPayload[] }>
  next: string | null
  fork: boolean
}

/** Destination page for a consolidated review group on Overview. */
export function reviewGroupLink(item: OverviewReviewItem): RailLink {
  const count = item.count ?? 1
  switch (item.kind) {
    case 'finding':
      return { destination: 'findings', state: {} }
    case 'rcm_matrix':
      return {
        destination: 'rcm',
        state: count === 1 && item.id && item.id !== 'default' ? { matrix: item.id } : {},
      }
    case 'rcm':
      return { destination: 'rcm', state: {} }
    case 'cycle_ruleset':
      return { destination: 'cycle', state: {} }
    case 'document_analysis':
      return { destination: 'documents', state: {} }
    case 'file':
      return { destination: 'files', state: count === 1 && item.id ? { file: item.id } : {} }
    case 'skill':
      return { destination: 'skills', state: count === 1 && item.id ? { skill: item.id } : {} }
    default:
      return { destination: 'review', state: item.kind ? { kind: item.kind } : {} }
  }
}

export interface OverviewRow extends Omit<OverviewRowPayload, 'children'> {
  /** Where the row opens, as the rail opens it; none for a grouping row. */
  link: RailLink | null
  /** The heading whose additions the row's `+` offers, when it holds nothing. */
  create: CreatableHeading | null
  /** A grouping row (Criteria), drawn as a label. */
  group: boolean
  children: OverviewRow[]
}

export interface OverviewSection {
  id: string
  label: string
  rows: OverviewRow[]
}

/** The bar's segments, in the order and words a matrix or register says them. */
export function barSegments(bar: CriteriaBar | undefined, kind: 'rcm' | 'register' | undefined) {
  if (!bar) return []
  const words: Record<keyof CriteriaBar, [string, string]> = kind === 'register'
    ? {
        met: ['covered', 'ok'], partly_met: ['partly covered', 'warn'], not_met: [bar?.not_met === 1 ? 'gap' : 'gaps', 'danger'],
        no_control: ['no control', 'danger'], not_applicable: ['not applicable', 'muted'], no_conclusion: ['open', 'track'],
      }
    : {
        met: ['effective', 'ok'], partly_met: ['partly effective', 'warn'], not_met: ['ineffective', 'danger'],
        no_control: ['no control', 'danger'], not_applicable: ['not applicable', 'muted'], no_conclusion: ['open', 'track'],
      }
  return (Object.keys(words) as Array<keyof CriteriaBar>)
    .filter(key => (bar[key] ?? 0) > 0)
    .map(key => ({ key, count: bar[key] as number, word: words[key][0], tone: words[key][1] }))
}

/**
 * The status's sections, each row carrying the rail's link and `+`, with
 * Other appended from the rail: it is the team's files, never a stage, so the
 * backend does not state it.
 */
export function overviewSections(payload: OverviewPayload, rail: RailSection[]): OverviewSection[] {
  const entries = new Map(railEntries(rail).map(entry => [entry.id, entry]))

  const join = (row: OverviewRowPayload): OverviewRow => {
    const entry = entries.get(row.id)
    const heading = row.id === 'criteria' ? null
      : isCreatableHeading(row.id) ? row.id
      : null
    const empty = Boolean(row.empty || entry?.empty)
    const link = entry?.link ?? (row.id === 'documents' ? { destination: 'documents' as const } : null)
    return {
      ...row,
      link,
      // A `+` where the heading holds nothing and nothing stands in its way.
      create: heading && empty && row.state !== 'waiting' ? heading : null,
      empty,
      group: row.id === 'criteria',
      children: (row.children ?? []).map(join),
    }
  }

  return payload.sections.map(section => ({
    id: section.id,
    label: section.label,
    rows: section.rows.map(join),
  }))
}

/** The row stated `next`, wherever it sits. */
export function nextRow(sections: OverviewSection[]): OverviewRow | null {
  const walk = (rows: OverviewRow[]): OverviewRow | null => {
    for (const row of rows) {
      if (row.state === 'next') return row
      const found = walk(row.children)
      if (found) return found
    }
    return null
  }
  for (const section of sections) {
    const found = walk(section.rows)
    if (found) return found
  }
  return null
}

function figureCount(row: OverviewRow | undefined, word: string): number {
  const figure = row?.figures.find(text => text.endsWith(` ${word}`))
  return figure ? Number.parseInt(figure, 10) || 0 : 0
}

export interface OverviewSuggestion {
  label: string
  /** Sent as the auditor's message, so the agent plans the run and asks. */
  message: string
}

/**
 * Suggestions above the composer (§5.4): the `next` step when the files imply
 * one; at the post-sources fork, each way the engagement could go; with no
 * sources, nothing the agent could act on.
 */
export function suggestions(payload: OverviewPayload, sections: OverviewSection[]): OverviewSuggestion[] {
  const rows = new Map<string, OverviewRow>()
  const walk = (list: OverviewRow[]) => list.forEach(row => { rows.set(row.id, row); walk(row.children) })
  sections.forEach(section => walk(section.rows))
  const documents = rows.get('documents')
  const data = rows.get('data')
  const hasDocuments = Boolean(documents && !documents.empty && documents.figures.length)
  const hasTables = Boolean(data && !data.empty && data.figures.length)

  switch (payload.next) {
    case 'documents': {
      const unread = figureCount(documents, 'unread')
      return [
        { label: unread ? `Read the ${plural(unread, 'unread document')}` : 'Read the documents', message: 'Read the documents that have not been read yet.' },
        { label: 'What did we receive?', message: 'Summarise what the auditee has given us so far.' },
      ]
    }
    case 'testing':
      return [
        { label: 'Run the untested tests', message: 'Write and run the tests the criteria still need.' },
        { label: 'What is still untested?', message: 'Which criteria have no test, or tests that have not run?' },
      ]
    case 'findings': {
      const existing = rows.get('findings')
      const hasFindings = Boolean(existing && existing.figures.length)
      return [
        {
          label: hasFindings ? 'Draft remaining findings' : 'Draft findings',
          message: 'Draft findings from the exceptions the tests raised.',
        },
        { label: 'Explain the exceptions', message: 'Summarise the exceptions the tests raised, by criterion.' },
      ]
    }
    case 'report':
      return [{ label: 'Draft the report', message: 'Draft the report from the confirmed findings.' }]
  }
  if (payload.fork) {
    return [
      { label: 'Draft planning memorandum', message: 'Draft the planning memorandum.' },
      ...(hasDocuments ? [
        { label: 'Start a gap assessment', message: 'Start a gap assessment of a regulation against the auditee\'s policies.' },
        { label: 'Build a checklist', message: 'Build a checklist from one of the documents.' },
      ] : []),
      ...(hasTables ? [{ label: 'Run data analysis', message: 'Analyse the imported tables.' }] : []),
    ]
  }
  if (hasDocuments || hasTables) {
    return [{ label: 'Where does the engagement stand?', message: 'Where does the engagement stand, and what is left to do?' }]
  }
  return []
}

/** The one line the status collapses to while the auditor is chatting. */
export function strip(
  payload: OverviewPayload,
  sections: OverviewSection[],
  run: { status: string } | null,
): string[] {
  const parts: string[] = []
  const next = nextRow(sections)
  if (next) parts.push(`${next.label} next`)
  if (payload.needs_a_person.count) parts.push(`${payload.needs_a_person.count} need a person`)
  if (run) {
    const waiting = run.status === 'awaiting_approval' || run.status === 'awaiting_input'
    parts.push(waiting ? 'Run waiting for you' : 'Running')
  }
  return parts
}
