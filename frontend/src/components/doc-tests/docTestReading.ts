/**
 * A document test, read in words.
 *
 * The page used to put the schema in front of the reader: questions that named
 * `received_by_name`, a worklist of items rather than tests, a coverage label
 * of "Targeted evidence - not a sample", and evidence requests that said a
 * field was missing in the field's own name. These helpers turn each of those
 * into the sentence an auditor would write, from data the API already returns.
 */
import type {
  DocTestSummaryEntry,
  EvidenceRequest,
  PopulationRowOutcome,
  RcmRow,
} from '../../types'
import { humanizeColumn, recordNoun } from '../data-tests/plainCondition'

const SNAKE = /\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/g

function capitalise(text: string): string {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : text
}

/** `treasury_deal_ticket` → `treasury deal ticket`, and `snake_case` inside a sentence. */
export function humanizeWords(text: string): string {
  return text.replace(SNAKE, name => humanizeColumn(name))
}

/**
 * A question as the auditor would ask it. Generated questions name the fields
 * they read in brackets — "signed by the receiving department
 * (received_by_name)" — which is for the model, not the reader.
 */
export function plainQuestion(question: string): string {
  const stripped = question
    .replace(/\s*\((?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?:\s*(?:,|and|or)\s*[a-z][a-z0-9]*(?:_[a-z0-9]+)+)*\)/g, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
  return capitalise(humanizeWords(stripped))
}

/** An answer the AI wrote, with the field names it quoted put into words. */
export function plainAnswer(answer: string): string {
  return plainQuestion(answer)
}

/** What a document type is called in a sentence: `goods_receipt` → `goods receipts`. */
export function documentNoun(documentType: string | null | undefined, count = 2): string {
  if (!documentType) return count === 1 ? 'document' : 'documents'
  const words = humanizeColumn(documentType)
  if (count === 1) return words
  if (words.endsWith('s')) return words
  if (/[^aeiou]y$/.test(words)) return `${words.slice(0, -1)}ies`
  return `${words}s`
}

/** A cited document's name: `procurement_sop_extracts §Goods Receipt Note` → words. */
export function plainCitation(label: string): string {
  const [name, section] = label.split('§')
  const words = capitalise(humanizeColumn(name.trim()))
  return section ? `${words} · ${section.trim()}` : words
}

/* ---- The AI's answer on one record ----------------------------------------- */

export type AnswerTone = 'ok' | 'bad' | 'warn'

/** What the AI said, as one word and a tone. */
export function answerWord(outcome: PopulationRowOutcome | string): { word: string; tone: AnswerTone } {
  if (outcome === 'accepted') return { word: 'Passes', tone: 'ok' }
  if (outcome === 'exception') return { word: 'Fails', tone: 'bad' }
  return { word: 'Unclear', tone: 'warn' }
}

/**
 * The three rulings a record can take, labelled for what the AI said about it.
 * On a record the AI failed, "confirmed" means the auditor found it explained;
 * on one it passed, it means the auditor agrees it passes. The stored states
 * are the same — the old page labelled both "Confirmed", and an auditor
 * confirming an exception cleared it.
 */
export function rulingOptions(outcome: PopulationRowOutcome | string) {
  const flagged = outcome !== 'accepted'
  return flagged
    ? [
      { value: 'exception' as const, label: 'Exception', tone: 'bad' },
      { value: 'confirmed' as const, label: 'Explained', tone: 'ok' },
      { value: 'needs_review' as const, label: 'Needs evidence', tone: 'warn' },
    ]
    : [
      { value: 'confirmed' as const, label: 'Passes', tone: 'ok' },
      { value: 'exception' as const, label: 'Exception', tone: 'bad' },
      { value: 'needs_review' as const, label: 'Needs evidence', tone: 'warn' },
    ]
}

/** The ruling that agrees with the AI. */
export function agreeingRuling(outcome: PopulationRowOutcome | string) {
  if (outcome === 'accepted') return 'confirmed' as const
  if (outcome === 'exception') return 'exception' as const
  return 'needs_review' as const
}

/**
 * The settled ruling that agrees with a decisive AI call.
 * `needs_manual_check` ("Unclear") has no settled verdict — bulk-accepting it
 * as `needs_review` parked the record unresolved and silently forced an
 * override conclusion.
 */
export function settledAgreeingRuling(
  outcome: PopulationRowOutcome | string,
): 'confirmed' | 'exception' | null {
  if (outcome === 'accepted') return 'confirmed'
  if (outcome === 'exception') return 'exception'
  return null
}

/* ---- Cross-document coverage ---------------------------------------------- */

/**
 * How much of the population a cross-document test reached, in one sentence.
 * "Targeted evidence - not a sample" was the whole of it before, beside a
 * grid of one deal out of forty-one.
 */
export function coverageSentence(coverage: Record<string, unknown> | null | undefined, column?: string | null): string {
  const population = Number(coverage?.population_rows ?? 0)
  const selected = Number(coverage?.selected_rows ?? 0)
  if (!population || !selected) return ''
  const many = recordNoun(column, null, 2)
  const basis = String(coverage?.selection_basis ?? '')
  if (selected >= population) return `All ${population.toLocaleString()} ${many} were tested.`
  if (basis === 'evidence_linked') {
    const untested = (population - selected).toLocaleString()
    return `Tested ${selected.toLocaleString()} of ${population.toLocaleString()} ${many} (evidence-linked, not a sample; ${untested} untested).`
  }
  return `Tested ${selected.toLocaleString()} of ${population.toLocaleString()} ${many} (sample).`
}

/* ---- The list: one row per test ------------------------------------------- */

export type TestNeed = 'rule' | 'waiting' | 'unrun' | 'ai' | 'clean' | 'done'
export const NEED_ORDER: TestNeed[] = ['rule', 'waiting', 'unrun', 'ai', 'clean', 'done']

export interface TestRow {
  id: string
  title: string
  rcmId: string | null
  kind: string | null
  kindLabel: string
  stale: boolean
  need: TestNeed
  /** Items or deals that still need a ruling. */
  open: number
  waiting: number
}

const KIND_LABELS: Record<string, string> = {
  cycle_vouch: 'Cycle vouch',
  vouching: 'Vouching',
  attribute: 'Attribute',
  review: 'Review',
  qa: 'Q&A',
}

/** The summary is a worklist of items; the page lists tests. */
export function testRows(entries: DocTestSummaryEntry[]): TestRow[] {
  const byTest = new Map<string, DocTestSummaryEntry[]>()
  for (const entry of entries) {
    const bucket = byTest.get(entry.test_id)
    if (bucket) bucket.push(entry)
    else byTest.set(entry.test_id, [entry])
  }
  return [...byTest.entries()].map(([id, group]) => {
    const first = group[0]
    const title = first.entry_type === 'cycle_test' ? first.title : first.test_title
    const open = group.reduce((total, entry) => {
      if (entry.entry_type === 'cycle_test') {
        return total + (entry.classification === 'exception' || entry.classification === 'needs_review'
          ? Math.max(1, (entry.evaluation_counts.failed ?? 0) + (entry.evaluation_counts.needs_review ?? 0))
          : 0)
      }
      return total + (entry.classification === 'exception' || entry.classification === 'needs_review' ? 1 : 0)
    }, 0)
    const waiting = group.filter(entry => entry.classification === 'awaiting_evidence').length
    const isPopulation = group.some(entry => entry.entry_type === 'item' && Boolean(entry.population))
    const stale = first.conclusion_state === 'stale'
      || group.some(entry => entry.entry_type === 'item' && Boolean(entry.disposition?.stale))
    const kindLabel = first.entry_type === 'cycle_test'
      ? 'Cycle vouch'
      : isPopulation
        ? 'Population'
        : (KIND_LABELS[first.test_kind ?? ''] ?? 'Document')
    const conclusion = first.conclusion_state
    let need: TestNeed
    if (conclusion === 'auditor' && !stale) need = 'done'
    else if (open) need = 'rule'
    else if (waiting && waiting === group.length) need = 'waiting'
    else if (group.every(entry => entry.classification === 'not_run')) need = 'unrun'
    else if (conclusion === 'agent') need = 'ai'
    else if (waiting) need = 'waiting'
    else need = 'clean'
    return { id, title, rcmId: first.rcm_id, kind: first.test_kind, kindLabel, stale, need, open, waiting }
  })
}

export interface StageGroup {
  stage: string
  rows: TestRow[]
  summary: string
}

export const UNLINKED = 'Not linked to a risk'

/** Tests under their risk's cycle step, in the cycle's order, as the RCM groups risks. */
export function groupByStage(rows: TestRow[], rcm: RcmRow[], cycleOrder: string[]): StageGroup[] {
  const processOf = new Map(rcm.map(row => [row.id, String(row.process ?? '').trim() || 'Unassigned']))
  const byStage = new Map<string, TestRow[]>()
  for (const row of rows) {
    const stage = (row.rcmId && processOf.get(row.rcmId)) || UNLINKED
    const bucket = byStage.get(stage)
    if (bucket) bucket.push(row)
    else byStage.set(stage, [row])
  }
  const order = new Map(cycleOrder.map((name, index) => [name, index]))
  const rank = (stage: string) => (stage === UNLINKED ? Number.MAX_SAFE_INTEGER : order.get(stage) ?? Number.MAX_SAFE_INTEGER - 1)
  return [...byStage.entries()]
    .sort((a, b) => rank(a[0]) - rank(b[0]))
    .map(([stage, items]) => {
      const sorted = [...items].sort((a, b) =>
        NEED_ORDER.indexOf(a.need) - NEED_ORDER.indexOf(b.need) || b.open - a.open)
      const toRule = items.filter(row => row.need === 'rule').length
      const waiting = items.filter(row => row.need === 'waiting').length
      const done = items.filter(row => row.need === 'done').length
      return {
        stage,
        rows: sorted,
        summary: [
          `${items.length}`,
          toRule ? `${toRule} to rule` : '',
          waiting ? `${waiting} waiting` : '',
          done ? `${done} done` : '',
        ].filter(Boolean).join(' · '),
      }
    })
}

/* ---- Evidence to request --------------------------------------------------- */

export interface RequestGroup {
  key: string
  /** What to ask for, in words. */
  ask: string
  /** Where it would be found, in words. */
  from: string
  testIds: string[]
  requestIds: string[]
}

/** The fields a request is waiting on, in words. */
export function missingWords(request: EvidenceRequest): string {
  const fields = request.missing_fields?.fields ?? []
  if (fields.length) return fields.map(field => humanizeColumn(field)).join(', ')
  if (request.missing_document_types.length) {
    return request.missing_document_types.map(type => documentNoun(type, 1)).join(', ')
  }
  return humanizeWords(request.reason)
}

/**
 * The open requests, one line per thing to ask the client for. Requests that
 * wait on the same field are one ask however many tests they block.
 */
export function requestGroups(requests: EvidenceRequest[], openTestIds?: Set<string>): RequestGroup[] {
  const groups = new Map<string, RequestGroup>()
  for (const request of requests) {
    if (request.status !== 'open') continue
    if (openTestIds && !openTestIds.has(request.document_test_id)) continue
    const fields = [...(request.missing_fields?.fields ?? [])].sort()
    const key = fields.length ? fields.join('+') : request.missing_document_types.slice().sort().join('+') || request.reason
    const docType = request.missing_fields?.document_type ?? ''
    const group = groups.get(key) ?? {
      key,
      ask: capitalise(missingWords(request)),
      from: docType ? `Not stated on any ${documentNoun(docType, 1)}` : '',
      testIds: [],
      requestIds: [],
    }
    if (!group.testIds.includes(request.document_test_id)) group.testIds.push(request.document_test_id)
    group.requestIds.push(request.id)
    groups.set(key, group)
  }
  return [...groups.values()].sort((a, b) => b.testIds.length - a.testIds.length || a.ask.localeCompare(b.ask))
}

/** The request list as text, for pasting into an email to the client. */
export function requestListText(groups: RequestGroup[], titles: Map<string, string>): string {
  return groups.map((group, index) => {
    const tests = group.testIds.map(id => titles.get(id) ?? id).join('; ')
    return `${index + 1}. ${group.ask}${group.from ? ` (${group.from.toLowerCase()})` : ''}\n   For: ${tests}`
  }).join('\n')
}
