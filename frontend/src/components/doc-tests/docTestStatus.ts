import { plural, pluralWord } from '../../format'
import { portion } from '../ui/statusLanes'
import type {
  ReviewChip, StatusChip, StatusDisclosure, StatusFilterGroup, StatusLane, StatusModel,
} from '../ui/statusLanes'
import type {
  AuditFinding, AuditObservation, DocTestSummaryEntry, DocTestSummaryPayload,
} from '../../types'
import { findingCoverage } from '../findings/findingCoverage'

/**
 * Where the Document Tests stand, above the list.
 *
 * Every lane, chip, and filter counts at one consistent grain: tests (matching
 * the one-row-per-test list below). That way `Run`, `Concluded`, `Findings`,
 * `All tests`, and every narrowing chip reconcile 1-to-1 with the rows visible.
 */

export type DocTestFilter =
  | 'not_run' | 'awaiting_evidence' | 'needs_review' | 'exceptions' | 'confirmed'
  | 'no_call'
  | 'no_conclusion' | 'stale_conclusion' | 'agent_concluded' | 'auditor_concluded'
  | 'missing_finding' | 'has_finding'
  | 'evidence_request'

export type DocTestActionKey = 'run_tests' | 'draft_findings'

function noCall(entry: DocTestSummaryEntry): boolean {
  if (entry.entry_type === 'cycle_test') return (entry.disposition_counts.pending ?? 0) > 0
  return entry.disposition.state === 'pending' || entry.disposition.stale
}

interface Counts {
  tests: number
  executed: number
  notRunTests: string[]
  awaitingEvidence: number
  needsReview: number
  exceptions: number
  confirmed: number
  noCall: number
  evidenceRequests: number
  concluded: number
  noConclusion: number
  staleConclusion: number
  agentConcluded: number
  auditorConcluded: number
  exceptionTests: number
  /** Of those, the ones a finding speaks for — their own, or their lead's. */
  exceptionTestsCovered: number
  /** The rest: exceptions with no write-up and none coming. */
  undrafted: string[]
}

function groupByTest(entries: DocTestSummaryEntry[]): Map<string, DocTestSummaryEntry[]> {
  const byTest = new Map<string, DocTestSummaryEntry[]>()
  for (const entry of entries) {
    const bucket = byTest.get(entry.test_id)
    if (bucket) bucket.push(entry)
    else byTest.set(entry.test_id, [entry])
  }
  return byTest
}

function tally(
  payload: DocTestSummaryPayload | null,
  findings: AuditFinding[],
  observations: AuditObservation[],
): Counts {
  const entries = payload?.entries ?? []
  const coverage = findingCoverage(findings, observations)
  const counts: Counts = {
    tests: 0, executed: 0,
    notRunTests: [], awaitingEvidence: 0, needsReview: 0,
    exceptions: 0, confirmed: 0, noCall: 0, evidenceRequests: 0,
    concluded: 0, noConclusion: 0, staleConclusion: 0,
    agentConcluded: 0, auditorConcluded: 0,
    exceptionTests: 0, exceptionTestsCovered: 0, undrafted: [],
  }

  for (const [testId, group] of groupByTest(entries)) {
    const first = group[0]
    counts.tests += 1

    const allNotRun = group.every(entry => entry.classification === 'not_run')
    if (allNotRun) counts.notRunTests.push(testId)
    else counts.executed += 1

    if (group.some(entry => entry.classification === 'awaiting_evidence')) counts.awaitingEvidence += 1
    if (group.some(entry => entry.classification === 'needs_review')) counts.needsReview += 1
    if (group.some(entry => entry.classification === 'exception')) counts.exceptions += 1
    if (group.every(entry => entry.classification === 'confirmed')) counts.confirmed += 1
    if (group.some(noCall)) counts.noCall += 1
    if (group.some(entry => entry.entry_type === 'item' && entry.evidence_request_count > 0)) {
      counts.evidenceRequests += 1
    }

    if (first.conclusion_state === 'none') counts.noConclusion += 1
    else counts.concluded += 1
    if (first.conclusion_state === 'stale') counts.staleConclusion += 1
    if (first.conclusion_state === 'agent') counts.agentConcluded += 1
    if (first.conclusion_state === 'auditor') counts.auditorConcluded += 1

    if (first.test_status === 'completed_with_exception') {
      counts.exceptionTests += 1
      if (coverage.spokenFor(testId)) counts.exceptionTestsCovered += 1
      else if (first.rcm_id) counts.undrafted.push(testId)
    }
  }
  return counts
}

function executionLane(counts: Counts): StatusLane {
  if (!counts.tests) {
    return {
      key: 'execution', label: 'Execution', state: 'idle',
      value: '0', caption: 'tests defined',
      segments: [], chips: [], actions: [],
      rest: 'Add a test to begin',
    }
  }
  const chips: StatusChip[] = []
  if (counts.notRunTests.length) {
    chips.push({ key: 'not_run', label: `${counts.notRunTests.length} not run`, tone: 'warn' })
  }
  if (counts.awaitingEvidence) {
    chips.push({ key: 'awaiting_evidence', label: `${counts.awaitingEvidence} awaiting evidence`, tone: 'bad' })
  }
  if (counts.needsReview) {
    chips.push({ key: 'needs_review', label: `${counts.needsReview} need review`, tone: 'warn' })
  }
  const settled = !counts.notRunTests.length && !counts.awaitingEvidence
  if (counts.confirmed) chips.push({ key: 'confirmed', label: `${counts.confirmed} confirmed`, tone: 'ok' })
  if (counts.exceptions) chips.push({ key: 'exceptions', label: `${counts.exceptions} exceptions`, tone: 'bad' })
  return {
    key: 'execution', label: 'Execution',
    state: counts.awaitingEvidence ? 'alarm' : counts.notRunTests.length ? 'gap' : 'done',
    value: String(counts.executed),
    total: String(counts.tests),
    caption: `of ${counts.tests} ${pluralWord(counts.tests, 'test')} run`,
    segments: [{ tone: 'ok', portion: portion(counts.executed, counts.tests) }],
    chips,
    actions: counts.notRunTests.length
      ? [{
          key: 'run_tests',
          label: `Run ${plural(counts.notRunTests.length, 'test')}`,
          tone: 'primary', ids: counts.notRunTests, needsAgent: true,
        }]
      : [],
    rest: settled ? 'Every test has been worked' : '',
  }
}

function conclusionLane(counts: Counts): StatusLane {
  if (!counts.tests || !counts.executed) {
    return {
      key: 'conclusion', label: 'Control conclusion', state: 'idle',
      value: '0', total: String(counts.tests), caption: `of ${counts.tests} concluded`,
      segments: [], chips: [], actions: [],
      rest: 'Conclusions follow execution',
    }
  }
  const chips: StatusChip[] = []
  if (counts.noConclusion) {
    chips.push({ key: 'no_conclusion', label: `${counts.noConclusion} no conclusion`, tone: 'neutral' })
  }
  if (counts.staleConclusion) {
    chips.push({ key: 'stale_conclusion', label: `${counts.staleConclusion} stale`, tone: 'bad' })
  }
  if (counts.agentConcluded) {
    chips.push({ key: 'agent_concluded', label: `${counts.agentConcluded} agent-set`, tone: 'warn' })
  }
  return {
    key: 'conclusion', label: 'Control conclusion',
    state: counts.staleConclusion ? 'alarm' : counts.noConclusion ? 'gap' : 'done',
    value: String(counts.concluded),
    total: String(counts.tests),
    caption: `of ${counts.tests} ${pluralWord(counts.tests, 'test')} concluded`,
    segments: [
      { tone: 'ok', portion: portion(counts.auditorConcluded, counts.tests) },
      { tone: 'warn', portion: portion(counts.agentConcluded, counts.tests) },
      { tone: 'bad', portion: portion(counts.staleConclusion, counts.tests) },
    ],
    chips,
    actions: [],
    rest: counts.noConclusion || counts.staleConclusion
      ? 'Recorded on each test once its items are ruled'
      : 'Every test carries a conclusion',
  }
}

function findingsLane(counts: Counts): StatusLane {
  if (!counts.exceptionTests) {
    return {
      key: 'findings', label: 'Findings', state: 'idle',
      value: '0', caption: 'exceptions to write up',
      segments: [], chips: [], actions: [],
      rest: counts.executed ? 'No test found an exception' : 'Findings follow execution',
    }
  }
  const gap = counts.undrafted.length
  return {
    key: 'findings', label: 'Findings',
    state: gap ? 'alarm' : 'done',
    value: String(counts.exceptionTestsCovered),
    total: String(counts.exceptionTests),
    caption: `of ${counts.exceptionTests} exception ${
      pluralWord(counts.exceptionTests, 'test')} written up`,
    segments: [{
      tone: gap ? 'bad' : 'ok',
      portion: portion(counts.exceptionTestsCovered, counts.exceptionTests),
    }],
    chips: [
      ...(gap ? [{ key: 'missing_finding' as const, label: `${gap} with no finding`, tone: 'bad' as const }] : []),
      ...(counts.exceptionTestsCovered
        ? [{ key: 'has_finding' as const, label: `${counts.exceptionTestsCovered} written up`, tone: 'neutral' as const }]
        : []),
    ],
    actions: gap
      ? [{
          key: 'draft_findings', label: `Draft findings (${gap})`,
          tone: 'warn', ids: counts.undrafted, needsAgent: true,
        }]
      : [],
    rest: gap ? '' : 'Every exception is written up',
  }
}

function filtersFor(counts: Counts): StatusFilterGroup[] {
  return [
    {
      key: 'execution',
      label: 'Execution',
      options: [
        { key: 'not_run', label: 'Not run', value: counts.notRunTests.length, tone: 'warn' },
        { key: 'awaiting_evidence', label: 'Waiting for evidence', value: counts.awaitingEvidence, tone: 'bad' },
        { key: 'needs_review', label: 'Needs review', value: counts.needsReview, tone: 'warn' },
        { key: 'exceptions', label: 'Exceptions', value: counts.exceptions, tone: 'bad' },
        { key: 'confirmed', label: 'Confirmed', value: counts.confirmed, tone: 'ok' },
      ],
    },
    {
      key: 'call',
      label: 'Your ruling',
      options: [
        { key: 'no_call', label: 'Not ruled', value: counts.noCall, tone: 'neutral' },
      ],
    },
    {
      key: 'conclusion',
      label: 'Control conclusion',
      options: [
        { key: 'no_conclusion', label: 'Not concluded', value: counts.noConclusion, tone: 'warn' },
        { key: 'stale_conclusion', label: 'Stale conclusion', value: counts.staleConclusion, tone: 'bad' },
      ],
    },
    {
      key: 'source',
      label: 'Concluded by',
      options: [
        { key: 'agent_concluded', label: 'AI', value: counts.agentConcluded, tone: 'warn' },
        { key: 'auditor_concluded', label: 'Auditor', value: counts.auditorConcluded, tone: 'ok' },
      ],
    },
    {
      key: 'findings',
      label: 'Findings',
      options: [
        { key: 'missing_finding', label: 'No finding written', value: counts.undrafted.length, tone: 'bad' },
        { key: 'has_finding', label: 'Written up', value: counts.exceptionTestsCovered, tone: 'neutral' },
      ],
    },
    {
      key: 'evidence',
      label: 'Evidence',
      options: [
        { key: 'evidence_request', label: 'Open request', value: counts.evidenceRequests, tone: 'warn' },
      ],
    },
  ]
}

function disclosuresFor(counts: Counts): StatusDisclosure[] {
  const items: StatusDisclosure[] = []
  if (counts.agentConcluded) {
    items.push({
      key: 'agent', mark: 'Agent', tone: 'agent',
      message: `${counts.agentConcluded} of ${counts.tests} test ${
        pluralWord(counts.tests, 'conclusion')} ${
        counts.agentConcluded === 1 ? 'was' : 'were'
      } set by the agent and never read by a person.`,
      filter: 'agent_concluded',
    })
  }
  if (counts.evidenceRequests) {
    items.push({
      key: 'evidence', mark: 'Evidence', tone: 'muted',
      message: `${plural(counts.evidenceRequests, 'test')} ${
        counts.evidenceRequests === 1 ? 'has' : 'have'
      } an open evidence request against the client.`,
      filter: 'evidence_request',
    })
  }
  return items
}

export function docTestStatus(
  payload: DocTestSummaryPayload | null,
  findings: AuditFinding[] = [],
  observations: AuditObservation[] = [],
): StatusModel {
  const counts = tally(payload, findings, observations)
  return {
    lanes: [executionLane(counts), conclusionLane(counts), findingsLane(counts)],
    disclosures: disclosuresFor(counts),
    filters: filtersFor(counts),
  }
}

export const DOC_TEST_CHIPS: ReviewChip[] = [
  { filter: 'exceptions', tone: 'bad', label: 'Exceptions' },
  { filter: 'missing_finding', tone: 'bad', label: 'Findings to draft' },
  { filter: 'awaiting_evidence', tone: 'warn', label: 'Waiting for evidence' },
  { filter: 'needs_review', tone: 'warn', label: 'Needs review' },
  { filter: 'agent_concluded', tone: 'agent', label: 'AI concluded' },
]

export const DOC_TEST_FILTER_LABELS: Record<DocTestFilter, string> = {
  not_run: 'tests not run',
  awaiting_evidence: 'tests waiting for evidence',
  needs_review: 'tests needing review',
  exceptions: 'tests with exceptions',
  confirmed: 'confirmed tests',
  no_call: 'tests not yet ruled',
  no_conclusion: 'tests with no conclusion',
  stale_conclusion: 'tests with a stale conclusion',
  agent_concluded: 'tests concluded by AI',
  auditor_concluded: 'tests concluded by auditor',
  missing_finding: 'exception tests with no finding',
  has_finding: 'tests written up as a finding',
  evidence_request: 'tests with an open evidence request',
}

/** Narrow by test, keeping all entries of every matching test intact. */
export function filterDocTestEntries(
  entries: DocTestSummaryEntry[],
  filter: DocTestFilter | null,
  findings: AuditFinding[] = [],
  observations: AuditObservation[] = [],
): DocTestSummaryEntry[] {
  if (!filter) return entries
  const coverage = findingCoverage(findings, observations)
  const matchingTests = new Set<string>()
  for (const [testId, group] of groupByTest(entries)) {
    const first = group[0]
    let matches = false
    switch (filter) {
      case 'not_run':
        matches = group.every(entry => entry.classification === 'not_run')
        break
      case 'awaiting_evidence':
        matches = group.some(entry => entry.classification === 'awaiting_evidence')
        break
      case 'needs_review':
        matches = group.some(entry => entry.classification === 'needs_review')
        break
      case 'exceptions':
        matches = group.some(entry => entry.classification === 'exception')
        break
      case 'confirmed':
        matches = group.every(entry => entry.classification === 'confirmed')
        break
      case 'no_call':
        matches = group.some(noCall)
        break
      case 'no_conclusion':
        matches = first.conclusion_state === 'none'
        break
      case 'stale_conclusion':
        matches = first.conclusion_state === 'stale'
        break
      case 'agent_concluded':
        matches = first.conclusion_state === 'agent'
        break
      case 'auditor_concluded':
        matches = first.conclusion_state === 'auditor'
        break
      case 'missing_finding':
        matches = first.test_status === 'completed_with_exception'
          && Boolean(first.rcm_id) && !coverage.spokenFor(testId)
        break
      case 'has_finding':
        matches = coverage.spokenFor(testId)
        break
      case 'evidence_request':
        matches = group.some(entry => entry.entry_type === 'item' && entry.evidence_request_count > 0)
        break
      default:
        matches = true
    }
    if (matches) matchingTests.add(testId)
  }
  return entries.filter(entry => matchingTests.has(entry.test_id))
}
