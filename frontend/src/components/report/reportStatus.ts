import type { OutlineEntry } from '../ui/markdownOutline'
import type { AuditReport, ReportContext, ReportQualityIssue } from '../../types'
import { plural } from '../../format'

/**
 * What the quality check found, said as facts about the report rather than as
 * a list of codes.
 *
 * The old panel printed fifty-six issue cards in one column, most of them the
 * same three sentences about eighteen findings, under a heading that said
 * `Deterministic checks`. Fifty-six is not a number anybody acts on. There are
 * only two kinds of problem here — something is wrong with the report, or a
 * finding cannot go into it — and the second kind is eighteen facts wearing
 * fifty-four coats.
 */

/**
 * Quality codes are enum identifiers. Title-casing them ("Stale Evidence",
 * "Finding Draft") made them legible but not meaningful — "Finding Draft" does
 * not name the problem. Anything unmapped still degrades to the humanised code.
 */
export const ISSUE_HEADINGS: Record<string, string> = {
  absorbed_finding_confirmed: 'Confirmed absorbed finding',
  broken_evidence: 'Unresolved evidence reference',
  broken_rcm_ref: 'Missing RCM row reference',
  broken_criteria_ref: 'Missing criterion reference',
  broken_report_citation: 'Missing finding citation',
  broken_test_ref: 'Missing test reference',
  duplicate_finding: 'Possible duplicate finding',
  editorial_unavailable: 'Editorial review unavailable',
  finding_draft: 'Finding still in draft',
  finding_missing_from_report: 'Uncited confirmed finding',
  missing_limitations: 'Undisclosed scope limitations',
  preliminary_label_missing: 'Missing preliminary label',
  report_arithmetic: 'Finding count mismatch',
  report_empty: 'Report not drafted',
  report_rating_unsupported: 'Unsupported rating',
  report_risk_arithmetic: 'Risk count mismatch',
  stale_evidence: 'Stale evidence',
  unreviewed_consolidation: 'Unreviewed consolidation',
  unresolved_exception: 'Unresolved exception',
  unsupported_finding: 'Unsupported finding',
}

export function issueHeading(code: string): string {
  return ISSUE_HEADINGS[code] ?? code.replaceAll('_', ' ')
}

/** The finding an issue is about, where it is about one. */
export function issueFinding(issue: ReportQualityIssue): string | null {
  const ref = issue.refs.find(value => value.startsWith('finding:'))
  return ref ? ref.slice('finding:'.length) : null
}

/** Every finding id referenced by an issue (e.g. both sides of a duplicate pair). */
export function issueFindingRefs(issue: ReportQualityIssue): string[] {
  return issue.refs
    .filter(value => value.startsWith('finding:'))
    .map(value => value.slice('finding:'.length))
}

/**
 * Finding-level blockers that keep a finding out of the report or break its
 * formal support chain. Other issues that mention a finding (duplicate titles,
 * uncited confirmed findings, broken citations, editorial notes) are about the
 * report document itself, not excluded findings.
 */
const EXCLUDED_FINDING_CODES = new Set([
  'absorbed_finding_confirmed',
  'broken_criteria_ref',
  'broken_evidence',
  'broken_rcm_ref',
  'broken_test_ref',
  'finding_draft',
  'unsupported_finding',
])

/**
 * Finding-scoped advisory warnings: the finding is still included in the
 * report, so it must not be grouped under "Excluded findings".
 */
const FINDING_WARNING_CODES = new Set([
  'stale_evidence',
])

export interface ReportIssues {
  /** Problems with the document itself — the ones an editor fixes. */
  aboutReport: ReportQualityIssue[]
  /** Finding id → blocking issues keeping the finding out of the report. */
  byFinding: Map<string, ReportQualityIssue[]>
  /** Finding id → advisory warnings on included findings (not in `byFinding`). */
  findingWarnings: Map<string, ReportQualityIssue[]>
  all: ReportQualityIssue[]
  checkedAt: string
}

export function reportIssues(report: AuditReport | null): ReportIssues {
  const all = [...(report?.quality.issues ?? []), ...(report?.quality.editorial ?? [])]
  const aboutReport: ReportQualityIssue[] = []
  const byFinding = new Map<string, ReportQualityIssue[]>()
  const pendingWarnings: Array<{ id: string; issue: ReportQualityIssue }> = []
  for (const issue of all) {
    const finding = issue.source === 'editorial' ? null : issueFinding(issue)
    if (finding && EXCLUDED_FINDING_CODES.has(issue.code)) {
      const existing = byFinding.get(finding)
      if (existing) existing.push(issue)
      else byFinding.set(finding, [issue])
      continue
    }
    if (finding && FINDING_WARNING_CODES.has(issue.code)) {
      pendingWarnings.push({ id: finding, issue })
      continue
    }
    aboutReport.push(issue)
  }
  const findingWarnings = new Map<string, ReportQualityIssue[]>()
  for (const { id, issue } of pendingWarnings) {
    const blocked = byFinding.get(id)
    if (blocked) {
      blocked.push(issue)
      continue
    }
    const existing = findingWarnings.get(id)
    if (existing) existing.push(issue)
    else findingWarnings.set(id, [issue])
  }
  return { aboutReport, byFinding, findingWarnings, all, checkedAt: report?.quality.checked_at ?? '' }
}

/**
 * Which heading each report-level issue belongs under.
 *
 * The check knows what is wrong; it does not know where in the document to say
 * so, because it reads the report as one string. The map is by intent —
 * a missing preliminary label is a fact about the title page, an unsupported
 * rating a fact about the conclusion — and is matched against the headings the
 * document actually has, so a report written to a different template loses the
 * strip rather than putting it somewhere untrue.
 */
const ISSUE_SECTION: Record<string, RegExp> = {
  preliminary_label_missing: /^$/,
  report_rating_unsupported: /conclusion|opinion|rating/i,
  report_arithmetic: /summary|overview|results/i,
  report_risk_arithmetic: /summary|overview|risk/i,
  missing_limitations: /scope|limitation|approach/i,
  duplicate_finding: /detailed finding|findings/i,
  unreviewed_consolidation: /detailed finding|findings/i,
  finding_missing_from_report: /detailed finding|findings/i,
  broken_report_citation: /detailed finding|findings/i,
}

/**
 * Issues attached to the heading they are about, plus the ones that belong to
 * the title — which is the document itself rather than any section of it.
 */
export function placeIssues(
  entries: OutlineEntry[], issues: ReportQualityIssue[],
): { title: ReportQualityIssue[]; bySection: Map<string, ReportQualityIssue[]> } {
  const title: ReportQualityIssue[] = []
  const bySection = new Map<string, ReportQualityIssue[]>()
  // The title strip carries what is true of the whole document; `h1` is not a
  // section a reader scrolls to, so it is never a target.
  const sections = entries.filter(entry => entry.level > 1)
  for (const issue of issues) {
    const pattern = ISSUE_SECTION[issue.code]
    const match = pattern && pattern.source !== '^$'
      ? sections.find(entry => pattern.test(entry.text))
      : undefined
    if (!match) { title.push(issue); continue }
    const existing = bySection.get(match.id)
    if (existing) existing.push(issue)
    else bySection.set(match.id, [issue])
  }
  return { title, bySection }
}

/** A red dot on every heading an issue points at, for the outline. */
export function outlineMarks(
  bySection: Map<string, ReportQualityIssue[]>,
): Record<string, 'bad' | 'warn'> {
  const marks: Record<string, 'bad' | 'warn'> = {}
  for (const [id, issues] of bySection) {
    marks[id] = issues.some(issue => issue.severity === 'error') ? 'bad' : 'warn'
  }
  return marks
}

export function stamp(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.valueOf())
    ? ''
    : date.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

/**
 * The verdict bar's first line: how much is wrong, split the way the reader
 * has to act on it — the report's own problems are edits, and a finding that
 * cannot be included is fieldwork.
 */
export function verdictLine(issues: ReportIssues): string {
  if (!issues.checkedAt) return 'Not yet checked against the register'
  const report = issues.aboutReport.length
  const findings = issues.byFinding.size
  const warned = issues.findingWarnings.size
  if (!report && !findings && !warned) return `No issues · checked ${stamp(issues.checkedAt)}`
  const parts: string[] = []
  if (report) parts.push(`${plural(report, 'issue')} with the report`)
  if (findings) parts.push(`${plural(findings, 'finding')} it cannot include`)
  if (warned) parts.push(`${plural(warned, 'finding')} with warnings`)
  const summary = parts.length <= 2
    ? parts.join(' and ')
    : `${parts.slice(0, -1).join(', ')}, and ${parts[parts.length - 1]}`
  return `${summary} · checked ${stamp(issues.checkedAt)}`
}

export function verdictTone(issues: ReportIssues): 'ok' | 'warn' | 'bad' | 'neutral' {
  if (!issues.checkedAt) return 'neutral'
  if (issues.all.some(issue => issue.severity === 'error')) return 'bad'
  return issues.all.length ? 'warn' : 'ok'
}

/**
 * The stale strip: the report-level facts that decide what this draft is
 * allowed to claim, in one sentence rather than as three separate checks.
 */
export function staleSentence(
  context: ReportContext | null, issues: ReportIssues,
): string | undefined {
  if (!context?.preliminary) return undefined
  const coverage = (context.completion?.coverage ?? {}) as Record<string, unknown>
  const untested = (coverage.rows_without_tests as unknown[] | undefined)?.length ?? 0
  const stale = issues.all.filter(issue => issue.code === 'stale_evidence').length
  const clauses: string[] = []
  if (untested) clauses.push(`${plural(untested, 'untested risk')}`)
  if (stale) {
    const findings = new Set(
      issues.all.filter(issue => issue.code === 'stale_evidence').map(issueFinding),
    ).size
    clauses.push(`${plural(findings, 'finding')} with stale evidence`)
  }
  const detail = clauses.length ? ` (${clauses.join(', ')})` : ''
  return `Fieldwork open${detail}. Label as preliminary and omit an overall rating.`
}

/**
 * The outline, with the detailed findings folded.
 *
 * A report carrying eighteen findings spends five headings on each of them, so
 * the outline becomes ninety entries of `Condition`, `Criteria`, `Risk` — the
 * same six words repeated, none of which locates anything. Three findings is
 * enough to show the shape; the rest are a count, and the section heading
 * itself still scrolls there.
 */
export function collapseFindings(entries: OutlineEntry[], limit = 3): OutlineEntry[] {
  const start = entries.findIndex(entry => entry.level === 2 && /detailed finding/i.test(entry.text))
  if (start < 0) return entries
  const end = entries.findIndex((entry, index) => index > start && entry.level <= 2)
  const tail = end < 0 ? entries.length : end
  const inner = entries.slice(start + 1, tail)
  const kept = inner.filter(entry => entry.level === 3).slice(0, limit)
  const hidden = inner.filter(entry => entry.level === 3).length - kept.length
  return [
    ...entries.slice(0, start + 1),
    ...kept,
    // The row scrolls to where the hidden ones start, so it is a way in rather
    // than a label that looks clickable and is not.
    ...(hidden > 0
      ? [{ id: inner.filter(entry => entry.level === 3)[limit].id, level: 3, text: `… ${hidden} more` }]
      : []),
    ...entries.slice(tail),
  ]
}

/** The engagement ratings the report template allows, most favourable first. */
export const RATINGS = ['satisfactory', 'fair', 'marginal', 'unsatisfactory'] as const
export type Rating = typeof RATINGS[number]

/**
 * The rating the report asserts, read the way the backend's quality check
 * reads it (`report.py`, `_RATING_CLAIM`): one of the four in bold, or after
 * the word "rating". Two readers of one sentence must not disagree about
 * whether it assigns a rating, so this mirrors that pattern rather than
 * improving on it.
 */
const RATING_CLAIM = /\*\*\s*(satisfactory|fair|marginal|unsatisfactory)\s*[.:;,!]?\s*\*\*|\brating\b[^A-Za-z0-9]{0,12}(satisfactory|fair|marginal|unsatisfactory)\b/i

export function ratingClaim(markdown: string): Rating | null {
  const match = RATING_CLAIM.exec(markdown || '')
  return match ? ((match[1] ?? match[2]).toLowerCase() as Rating) : null
}

/**
 * The Summary of Findings counts, read off the table the report assembles
 * (`_summary_of_findings`): one column per severity, one row for the unit.
 * Read from the document rather than the register, so the bar drawn under the
 * table can never disagree with the table.
 */
export function severityCounts(markdown: string): Array<{ severity: string; count: number }> {
  const rows = (markdown || '').split('\n').map(line => line.trim()).filter(line => line.startsWith('|'))
  if (rows.length < 3) return []
  const cells = (line: string) => line.replace(/^\||\|$/g, '').split('|').map(cell => cell.trim())
  const header = cells(rows[0]).map(cell => cell.toLowerCase())
  const values = cells(rows[2])
  return header
    .map((name, index) => ({ severity: name, count: Number(values[index]) }))
    .filter(item => ['critical', 'high', 'medium', 'low'].includes(item.severity) && Number.isFinite(item.count))
}
