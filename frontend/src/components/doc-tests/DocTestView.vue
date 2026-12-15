<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import Popover from 'primevue/popover'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import { plural } from '../../format'
import type {
  AuditDocument,
  AuditFinding,
  ControlConclusion,
  CycleVouchGridPayload,
  CycleVouchMetadata,
  DocTest,
  DocTestDispositionState,
  DocTestItem,
  EvidenceRef,
  EvidenceRequest,
  PopulationGrid as PopulationGridPayload,
  PopulationGridRow,
} from '../../types'
import { humanizeColumn, recordNoun } from '../data-tests/plainCondition'
import UiOverflowMenu from '../ui/UiOverflowMenu.vue'
import { CONTROL_CONCLUSIONS } from './conclusionDraft'
import type { ConclusionChanges } from './conclusionDraft'
import CycleVouchGrid from './CycleVouchGrid.vue'
import PopulationGrid from './PopulationGrid.vue'
import {
  answerWord,
  coverageSentence,
  documentNoun,
  humanizeWords,
  missingWords,
  plainAnswer,
  plainCitation,
  plainQuestion,
  rulingOptions,
  settledAgreeingRuling,
} from './docTestReading'

const props = defineProps<{
  test: DocTest
  workspaceId: string
  findings: AuditFinding[]
  /** This test's open evidence requests. */
  requests: EvidenceRequest[]
  /** Workspace documents, for inline attachment without leaving the test. */
  documents?: AuditDocument[]
  cycleMetadata?: CycleVouchMetadata | null
  busy?: boolean
  running?: boolean
}>()
const emit = defineEmits<{
  run: []
  changed: []
  error: [summary: string, error: unknown]
  saveConclusion: [changes: ConclusionChanges]
  generateFinding: [regenerate: boolean]
  openFinding: [findingId: string]
  openRcm: [rcmId: string]
  openDocument: [documentId: string]
  anchor: [ref: EvidenceRef]
  attach: [itemId: string, documentId: string]
  updateEvidenceRequest: [requestId: string, status: 'received' | 'cancelled']
  /** Open the item detail (advanced matching rules / attributes / cycle assertion detail). */
  openItem: [itemId: string, assertionKey?: string | null]
  openRules: []
  redraft: []
  delete: []
}>()

const isCycle = computed(() => props.test.kind === 'cycle_vouch')
const kindLabel = computed(() => {
  if (isCycle.value) return 'Cycle vouch'
  if (props.test.items.some(item => Boolean(item.population))) return 'Population Q&A'
  const map: Record<string, string> = {
    vouching: 'Vouching',
    attribute: 'Attribute test',
    review: 'Document review',
    qa: 'Cited Q&A',
  }
  return map[props.test.kind ?? ''] ?? 'Document test'
})

const detailMenu = computed(() => [
  ...(isCycle.value
    ? [{
        label: 'Cycle rules',
        icon: 'aw-icon aw-icon-network',
        command: () => emit('openRules'),
      }]
    : []),
  {
    label: 'Redraft with AI',
    icon: 'aw-icon aw-icon-sparkles',
    disabled: Boolean(props.busy),
    command: () => emit('redraft'),
  },
  { separator: true },
  {
    label: 'Delete',
    icon: 'aw-icon aw-icon-trash-2',
    command: () => emit('delete'),
  },
])

/* ---- View modes (inline, unified with Data Tests) --------------------------- */

const cycleMode = ref<'comparison' | 'matrix'>('comparison')
const questionView = ref<Record<string, 'cards' | 'table'>>({})
type RecordFilter = 'all' | 'issues' | 'exception' | 'needs_manual_check' | 'accepted' | 'unruled'
const recordFilter = ref<Record<string, RecordFilter>>({})
const recordSearch = ref<Record<string, string>>({})
const showAgreeingFor = ref<Set<string>>(new Set())

/* ---- Loading what the rows need -------------------------------------------- */

const grids = ref<Record<string, PopulationGridPayload>>({})
const cycle = ref<CycleVouchGridPayload | null>(null)
const loading = ref(false)

function itemOpenRequest(item: DocTestItem): EvidenceRequest | null {
  const itemReqIds = new Set(item.evidence_request_ids ?? [])
  return props.requests.find(request => request.item_id === item.id)
    ?? (itemReqIds.size ? props.requests.find(request => itemReqIds.has(request.id)) : undefined)
    ?? props.requests.find(request => !request.item_id)
    ?? null
}

function isWaiting(item: DocTestItem): boolean {
  const ran = (item.evaluation?.state ?? 'not_run') !== 'not_run'
  if (ran) return false
  const ruled = (item.disposition?.state ?? 'pending') !== 'pending'
  if (ruled) return false
  if (itemOpenRequest(item)) return true
  return props.test.status === 'blocked' && props.requests.length === 0
}

async function load() {
  loading.value = true
  try {
    if (isCycle.value) {
      cycle.value = await api.get<CycleVouchGridPayload>(
        `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/grid?limit=200`,
      )
      return
    }
    const next: Record<string, PopulationGridPayload> = {}
    await Promise.all(props.test.items
      .filter(item => item.population && !isWaiting(item))
      .map(async item => {
        next[item.id] = await api.get<PopulationGridPayload>(
          `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${item.id}/grid?limit=200`,
        )
      }))
    grids.value = next
  } catch (error) {
    emit('error', 'Could not load the test’s answers', error)
  } finally {
    loading.value = false
  }
}
watch(() => [props.test.id, props.test.sha1], load, { immediate: true })
watch(() => props.test.id, () => {
  cycleMode.value = 'comparison'
  questionView.value = {}
  recordFilter.value = {}
  recordSearch.value = {}
  showAgreeingFor.value = new Set()
  attachingItemId.value = null
  attachDocId.value = null
})

/* ---- What was tested -------------------------------------------------------- */

const criteria = computed(() => {
  const grid = Object.values(grids.value)[0]
  const label = grid?.criteria?.[0]?.label
  if (label) return { label: plainCitation(label), documentId: (grid.criteria[0] as { document_id?: string }).document_id ?? null }
  return null
})
const coverageLine = computed(() =>
  isCycle.value ? coverageSentence(cycle.value?.coverage ?? props.test.coverage, cycle.value?.population.column) : '')

/* ---- Questions -------------------------------------------------------------- */

interface QuoteView {
  text: string
  where: string
  documentId: string
  ref: EvidenceRef
}

interface RecordView {
  key: string
  name: string
  row: PopulationGridRow
  quotes: QuoteView[]
}

interface QuestionView {
  item: DocTestItem
  number: number
  name: string
  question: string
  raw: string
  waiting: boolean
  request: EvidenceRequest | null
  disposition: DocTestDispositionState
  records: RecordView[]
  single: { answer: string; outcome: string; quotes: QuoteView[]; state: DocTestDispositionState } | null
  noun: string
  nounOne: string
  fail: number
  unclear: number
  pass: number
  total: number
  open: number
  settledOpen: number
  parked: number
}

function quotesOf(refs: EvidenceRef[], title: string): QuoteView[] {
  const seen = new Set<string>()
  return refs
    .filter(ref => ref.excerpt && !seen.has(ref.excerpt_hash ?? ref.excerpt) && seen.add(ref.excerpt_hash ?? ref.excerpt))
    .slice(0, 4)
    .map(ref => {
      const text = String(ref.excerpt).replace(/\s+/g, ' ').trim()
      return {
        text: text.length > 180 ? `${text.slice(0, 177)}…` : text,
        where: `${title}${ref.page ? ` · p.${ref.page}` : ''}`,
        documentId: String(ref.source_id ?? ''),
        ref,
      }
    })
}

function outcomeOf(state: string | undefined): string {
  if (state === 'passed') return 'accepted'
  if (state === 'failed') return 'exception'
  return 'needs_manual_check'
}

const questions = computed<QuestionView[]>(() => props.test.items.map((item, index) => {
  const grid = grids.value[item.id]
  const waiting = isWaiting(item)
  const docType = grid?.document_type ?? item.population?.document_type ?? null
  const identifier = grid?.identifier_columns?.[0]
  const records: RecordView[] = (grid?.rows ?? []).map(row => {
    const title = humanizeColumn(row.document_title || 'document')
    const name = (identifier && row.values[identifier]) || title
    return {
      key: row.key,
      name,
      row,
      quotes: quotesOf(row.evidence_refs ?? [], name),
    }
  })
  const evaluation = item.evaluation as { state?: string } | undefined
  const disposition = item.disposition as { state?: DocTestDispositionState } | undefined
  const single = !item.population && !waiting && (item.response || evaluation?.state !== 'not_run')
    ? {
      answer: item.response ?? '',
      outcome: outcomeOf(evaluation?.state),
      quotes: quotesOf(item.citations ?? item.evidence_refs ?? [], 'Document'),
      state: disposition?.state ?? 'pending',
    }
    : null
  const outcomes = single ? [single.outcome] : records.map(record => record.row.outcome)
  const states = single ? [single.state] : records.map(record => record.row.disposition)
  const settledOpen = records.filter(
    record => record.row.disposition === 'pending' && settledAgreeingRuling(record.row.outcome) !== null,
  ).length
  return {
    item,
    number: index + 1,
    name: humanizeWords(item.label || `Question ${index + 1}`),
    question: plainQuestion(grid?.question || item.question || item.instruction || ''),
    raw: [grid?.question || item.question, item.instruction].filter(Boolean).join('\n\n'),
    waiting,
    request: itemOpenRequest(item),
    disposition: disposition?.state ?? 'pending',
    records,
    single,
    noun: documentNoun(docType, 2),
    nounOne: documentNoun(docType, 1),
    fail: outcomes.filter(outcome => outcome === 'exception').length,
    unclear: outcomes.filter(outcome => outcome === 'needs_manual_check').length,
    pass: outcomes.filter(outcome => outcome === 'accepted').length,
    total: outcomes.length,
    open: states.filter(state => !state || state === 'pending').length,
    settledOpen,
    parked: states.filter(state => state === 'needs_review').length,
  }
}))

function activeRecordFilter(q: QuestionView): RecordFilter {
  const chosen = recordFilter.value[q.item.id]
  if (chosen) return chosen
  if (q.records.length > 5 && (q.fail > 0 || q.unclear > 0)) return 'issues'
  return 'all'
}
function setRecordFilter(itemId: string, next: RecordFilter) {
  recordFilter.value = { ...recordFilter.value, [itemId]: next }
}
function visibleRecords(q: QuestionView): RecordView[] {
  const mode = activeRecordFilter(q)
  const needle = (recordSearch.value[q.item.id] ?? '').trim().toLowerCase()
  return q.records.filter(record => {
    if (mode === 'issues' && record.row.outcome === 'accepted') return false
    if (mode === 'exception' && record.row.outcome !== 'exception') return false
    if (mode === 'needs_manual_check' && record.row.outcome !== 'needs_manual_check') return false
    if (mode === 'accepted' && record.row.outcome !== 'accepted') return false
    if (mode === 'unruled' && record.row.disposition !== 'pending') return false
    if (needle) {
      const hay = `${record.name} ${record.row.answer ?? ''} ${record.row.document_title ?? ''}`.toLowerCase()
      if (!hay.includes(needle)) return false
    }
    return true
  })
}

function questionMode(itemId: string): 'cards' | 'table' {
  return questionView.value[itemId] ?? 'cards'
}
function setQuestionMode(itemId: string, mode: 'cards' | 'table') {
  questionView.value = { ...questionView.value, [itemId]: mode }
}

function questionResult(q: QuestionView): { main: string; sub: string; tone: string } {
  if (q.waiting) return { main: 'Waiting for evidence', sub: '', tone: 'warn' }
  if (!q.total) {
    if (q.disposition === 'confirmed') return { main: 'Confirmed', sub: 'Ruled by auditor', tone: 'ok' }
    if (q.disposition === 'exception') return { main: 'Exception', sub: 'Ruled by auditor', tone: 'bad' }
    if (q.disposition === 'needs_review') return { main: 'Needs evidence', sub: 'Unresolved', tone: 'warn' }
    return { main: 'Not run', sub: '', tone: 'open' }
  }
  const sub = q.open ? `${q.open} to rule` : q.parked ? `${q.parked} unresolved` : 'All ruled'
  if (q.fail) return { main: q.total === 1 ? 'Fails' : `${q.fail} of ${q.total} fail`, sub, tone: 'bad' }
  if (q.unclear) return { main: q.total === 1 ? 'Unclear' : `${q.unclear} of ${q.total} unclear`, sub, tone: 'warn' }
  return { main: q.total === 1 ? 'Passes' : `All ${q.total} pass`, sub, tone: 'ok' }
}

const allWaiting = computed(() => !isCycle.value && questions.value.length > 0 && questions.value.every(q => q.waiting))

/* ---- Inline document attachment -------------------------------------------- */

const attachingItemId = ref<string | null>(null)
const attachDocId = ref<string | null>(null)
function attachableDocs(item: DocTestItem) {
  const attached = new Set(item.document_ids ?? [])
  return (props.documents ?? [])
    .filter(doc => !attached.has(doc.id))
    .map(doc => ({ label: doc.title, value: doc.id }))
}
function startAttach(item: DocTestItem) {
  if (!attachableDocs(item).length) {
    emit('openItem', item.id)
    return
  }
  attachingItemId.value = attachingItemId.value === item.id ? null : item.id
  attachDocId.value = null
}
function confirmAttach(itemId: string) {
  if (!attachDocId.value) return
  emit('attach', itemId, attachDocId.value)
  attachingItemId.value = null
  attachDocId.value = null
}

/* ---- Comparisons (cross-document) ------------------------------------------- */

const roleDocs = computed(() => new Map((cycle.value?.roles ?? []).map(role => [role.name, role.document_type])))
const chain = computed(() => {
  const seen = new Set<string>()
  return (cycle.value?.roles ?? [])
    .map(role => role.document_type)
    .filter(type => !seen.has(type) && seen.add(type))
    .map(type => {
      const words = humanizeColumn(type)
      return words.charAt(0).toUpperCase() + words.slice(1)
    })
})
const deals = computed(() => cycle.value?.rows ?? [])
const dealNoun = computed(() => recordNoun(cycle.value?.population.column, null, 2))
const dealNounOne = computed(() => recordNoun(cycle.value?.population.column, null, 1))

function docWords(role: string | undefined) {
  return humanizeColumn((role && roleDocs.value.get(role)) || role || 'document')
}
function sideName(role: string | undefined) {
  const type = role ? roleDocs.value.get(role) ?? role : ''
  const words = humanizeColumn(type || 'document')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

interface ComparisonView {
  key: string
  number: number
  name: string
  description: string
  left: string
  right: string
  differs: string[]
  agree: number
  unread: number
  missing: number
  total: number
}

const comparisons = computed<ComparisonView[]>(() => (cycle.value?.columns ?? [])
  .filter(column => column.in_scope !== false)
  .map((column, index) => {
    const verdicts = deals.value.map(row => row.cells[column.key]?.verdict ?? 'not_run')
    const left = sideName(column.applicable_roles[0])
    const right = sideName(column.applicable_roles[1])
    return {
      key: column.key,
      number: index + 1,
      name: column.label.replace(/^Confirmed\s+/i, '').replace(/^\w/, c => c.toUpperCase()),
      description: column.applicable_roles.length > 1
        ? `The ${docWords(column.applicable_roles[0])} against the ${docWords(column.applicable_roles[1])}.`
        : `As recorded on the ${docWords(column.applicable_roles[0])}.`,
      left,
      right,
      differs: deals.value.filter((_, i) => verdicts[i] === 'mismatch').map(row => row.item_id),
      agree: verdicts.filter(verdict => verdict === 'match').length,
      unread: verdicts.filter(verdict => ['invalid_extraction', 'cannot_determine', 'ambiguous'].includes(verdict)).length,
      missing: verdicts.filter(verdict => verdict === 'missing_evidence').length,
      total: verdicts.length,
    }
  }))

function cellSides(itemId: string, key: string) {
  const row = deals.value.find(candidate => candidate.item_id === itemId)
  const cell = row?.cells[key]
  const sides = cell?.comparisons ?? []
  const value = (index: number) => (sides[index]?.display_values ?? []).map(v => (typeof v === 'number' ? v.toLocaleString(undefined, { maximumFractionDigits: 6 }) : String(v))).join(', ')
  const left = value(0)
  const right = value(1)
  const a = Number(sides[0]?.display_values?.[0])
  const b = Number(sides[1]?.display_values?.[0])
  const gap = Number.isFinite(a) && Number.isFinite(b) && b !== 0 && a !== b
    ? `by ${Math.abs(a - b).toLocaleString(undefined, { maximumFractionDigits: 4 })} · ${(Math.abs(a - b) / Math.abs(b) * 100).toFixed(2)}%`
    : ''
  return { left: left || '—', right: right || '—', verdict: cell?.verdict ?? 'not_run', gap }
}

function comparisonResult(c: ComparisonView): { main: string; sub: string; tone: string } {
  if (!c.total) return { main: 'Not run', sub: '', tone: 'open' }
  if (c.total === 1) {
    const sides = cellSides(deals.value[0].item_id, c.key)
    if (c.differs.length) return { main: 'Differs', sub: sides.gap || '', tone: 'bad' }
    if (c.unread) return { main: 'Couldn’t read', sub: '', tone: 'warn' }
    if (c.missing) return { main: 'No document', sub: '', tone: 'warn' }
    return { main: 'Agrees', sub: sides.left, tone: 'ok' }
  }
  if (c.differs.length) return { main: `${c.differs.length} of ${c.total} differ`, sub: '', tone: 'bad' }
  if (c.unread || c.missing) return { main: `${c.unread + c.missing} of ${c.total} unread`, sub: '', tone: 'warn' }
  return { main: `All ${c.total} agree`, sub: '', tone: 'ok' }
}

const otherComparisons = computed(() => {
  const others = (cycle.value?.columns ?? []).filter(column => column.in_scope === false)
  if (!others.length) return ''
  const total = (verdict: string) => others.reduce((sum, column) => sum + (column.counts[verdict as keyof typeof column.counts] ?? 0), 0)
  const parts = [
    total('match') ? `${total('match')} agree` : '',
    total('mismatch') ? `${total('mismatch')} differ` : '',
    total('invalid_extraction') + total('cannot_determine') + total('ambiguous')
      ? `${total('invalid_extraction') + total('cannot_determine') + total('ambiguous')} could not be read` : '',
    total('missing_evidence') ? `${total('missing_evidence')} had no document` : '',
  ].filter(Boolean)
  return `${others.length} other comparisons ran across the cycle${parts.length ? `: ${parts.join(', ')}` : ''}.`
})

/** Per-deal summary so agreeing AND disagreeing deals can always be ruled. */
const dealSummaries = computed(() => deals.value.map(deal => {
  const totalTerms = comparisons.value.length
  const differing = comparisons.value.filter(c => c.differs.includes(deal.item_id)).length
  const ran = !['not_run', 'stale'].includes(deal.evaluation_state)
  const hasException = differing > 0 || deal.evaluation_state === 'failed'
  let summary = 'Not run'
  let tone: 'ok' | 'bad' | 'warn' | 'open' = 'open'
  if (ran) {
    if (differing > 0) {
      summary = `Disagrees on ${differing} of ${totalTerms} ${totalTerms === 1 ? 'term' : 'terms'}`
      tone = 'bad'
    } else if (deal.evaluation_state === 'failed') {
      summary = 'Exception flagged'
      tone = 'bad'
    } else if (deal.evaluation_state === 'passed') {
      summary = totalTerms ? `Agrees on all ${totalTerms} ${totalTerms === 1 ? 'term' : 'terms'}` : 'Agrees'
      tone = 'ok'
    } else {
      summary = humanizeWords(deal.evaluation_state)
      tone = 'warn'
    }
  }
  return { deal, ran, hasException, summary, tone }
}))
const unruledAgreeingDeals = computed(() =>
  dealSummaries.value.filter(item => item.ran && !item.hasException && item.deal.disposition_state === 'pending'),
)

function dealRuling(itemId: string) {
  return deals.value.find(row => row.item_id === itemId)?.disposition_state ?? 'pending'
}
function dealRulingLabel(state: string) {
  if (state === 'confirmed') return 'Confirmed'
  if (state === 'exception') return 'Exception'
  return 'Not ruled'
}
function dealRulingOptions(hasException: boolean) {
  return hasException
    ? [
        { value: 'exception' as const, label: 'Exception', tone: 'bad' },
        { value: 'confirmed' as const, label: 'Explained', tone: 'ok' },
      ]
    : [
        { value: 'confirmed' as const, label: 'Passes', tone: 'ok' },
        { value: 'exception' as const, label: 'Exception', tone: 'bad' },
      ]
}

/* ---- Headline and expansion -------------------------------------------------- */

const headline = computed<{ text: string; tone: string }>(() => {
  if (isCycle.value) {
    const failing = new Set(comparisons.value.flatMap(c => c.differs))
    const terms = comparisons.value.length
    if (!deals.value.length) return { text: 'Not run yet', tone: 'open' }
    if (deals.value.length === 1) {
      const differing = comparisons.value.filter(c => c.differs.length).length
      const label = deals.value[0].label
      return differing
        ? { text: `${label} disagrees on ${differing} of ${terms} terms`, tone: 'bad' }
        : { text: `${label} agrees on all ${terms} terms`, tone: 'ok' }
    }
    return failing.size
      ? { text: `${failing.size} of ${deals.value.length} ${dealNoun.value} disagree`, tone: 'bad' }
      : { text: `All ${deals.value.length} ${dealNoun.value} agree`, tone: 'ok' }
  }
  if (allWaiting.value) return { text: 'Waiting for evidence', tone: 'warn' }
  const answered = questions.value.filter(q => q.total)
  if (!answered.length) {
    const manual = questions.value.filter(q => !q.waiting && q.disposition !== 'pending')
    if (manual.length) {
      const manualExceptions = manual.filter(q => q.disposition === 'exception').length
      if (manualExceptions) return { text: `${manualExceptions} of ${questions.value.length} ruled exception`, tone: 'bad' }
      if (manual.some(q => q.disposition === 'needs_review')) return { text: 'Needs evidence', tone: 'warn' }
      return {
        text: manual.length === questions.value.length ? 'Confirmed by auditor' : `${manual.length} of ${questions.value.length} confirmed by auditor`,
        tone: 'ok',
      }
    }
    return { text: 'Not run yet', tone: 'open' }
  }
  const failing = new Set<string>()
  const unclear = new Set<string>()
  const all = new Set<string>()
  for (const q of answered) {
    if (q.single) {
      all.add(q.item.id)
      if (q.single.outcome === 'exception') failing.add(q.item.id)
      else if (q.single.outcome === 'needs_manual_check' && q.single.state === 'pending') unclear.add(q.item.id)
      continue
    }
    for (const record of q.records) {
      all.add(record.key)
      if (record.row.outcome === 'exception') failing.add(record.key)
      else if (record.row.outcome === 'needs_manual_check' && record.row.disposition === 'pending') unclear.add(record.key)
    }
  }
  const noun = answered[0].records.length
    ? (all.size === 1 ? answered[0].nounOne : answered[0].noun)
    : (all.size === 1 ? 'question' : 'questions')
  if (failing.size) return { text: `${failing.size} of ${all.size} ${noun} fail`, tone: 'bad' }
  if (unclear.size) return { text: `${unclear.size} of ${all.size} ${noun} unclear`, tone: 'warn' }
  return { text: `None of the ${all.size} ${noun} fail`, tone: 'ok' }
})

const sourceLine = computed(() => {
  if (isCycle.value) {
    return 'Field-by-field comparison of extracted documents'
  }
  const answered = questions.value.filter(q => q.total)
  const count = questions.value.length
  if (!answered.length) {
    return `${count === 1 ? '1 question' : `${count} questions`} against engagement documents`
  }
  const noun = answered[0].records.length ? `${answered[0].total} ${answered[0].total === 1 ? answered[0].nounOne : answered[0].noun}` : 'documents'
  return `AI Q&A · ${noun}`
})

const opened = ref<Set<string>>(new Set())
const rawShown = ref<Set<string>>(new Set())
watch(() => [props.test.id, questions.value.length, comparisons.value.length], () => {
  if (opened.value.size) return
  const first = isCycle.value
    ? (comparisons.value.find(c => c.differs.length)?.key ?? (comparisons.value.length === 1 ? comparisons.value[0].key : undefined))
    : (questions.value.find(q => q.open && (q.fail || q.unclear))?.item.id
      ?? questions.value.find(q => q.waiting)?.item.id
      ?? (questions.value.length === 1 ? questions.value[0].item.id : undefined))
  if (first) opened.value = new Set([first])
}, { immediate: true })
watch(() => props.test.id, () => { opened.value = new Set(); rawShown.value = new Set() })
function flipped(set: Set<string>, key: string) {
  const next = new Set(set)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  return next
}
function toggleOpen(key: string) { opened.value = flipped(opened.value, key) }
function toggleRaw(key: string) { rawShown.value = flipped(rawShown.value, key) }
function toggleAgreeing(key: string) { showAgreeingFor.value = flipped(showAgreeingFor.value, key) }

/* ---- Rulings -------------------------------------------------------------- */

const saving = ref<string | null>(null)
const noting = ref<string | null>(null)
const note = ref('')

async function ruleRecords(itemId: string, entries: Array<{ key: string; state: DocTestDispositionState; note?: string }>) {
  saving.value = itemId
  try {
    await api.post(
      `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${itemId}/record-dispositions`,
      { dispositions: entries },
    )
    emit('changed')
  } catch (error) {
    emit('error', 'Could not record your ruling', error)
  } finally {
    saving.value = null
  }
}
function ruleRecord(itemId: string, record: RecordView, state: DocTestDispositionState) {
  const next = record.row.disposition === state ? 'pending' : state
  if (next === 'confirmed' && record.row.outcome !== 'accepted') {
    noting.value = record.key
    note.value = record.row.disposition_note ?? ''
    return
  }
  noting.value = null
  void ruleRecords(itemId, [{ key: record.key, state: next }])
}
function commitNote(itemId: string, key: string) {
  void ruleRecords(itemId, [{ key, state: 'confirmed', note: note.value.trim() }])
  noting.value = null
  note.value = ''
}
function agreeWithAll(q: QuestionView) {
  const entries = q.records
    .filter(record => record.row.disposition === 'pending')
    .flatMap(record => {
      const state = settledAgreeingRuling(record.row.outcome)
      return state ? [{ key: record.key, state }] : []
    })
  if (entries.length) void ruleRecords(q.item.id, entries)
}

const MANUAL_RULING_OPTIONS = [
  { value: 'confirmed' as const, label: 'Confirmed', tone: 'ok' as const },
  { value: 'exception' as const, label: 'Exception', tone: 'bad' as const },
  { value: 'needs_review' as const, label: 'Needs evidence', tone: 'warn' as const },
]
function ruleManual(q: QuestionView, state: DocTestDispositionState) {
  void ruleItem(q.item.id, q.disposition === state ? 'pending' : state)
}

async function ruleItem(itemId: string, state: DocTestDispositionState | 'pending') {
  saving.value = itemId
  try {
    await api.patch(`/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${itemId}`, { state })
    emit('changed')
  } catch (error) {
    emit('error', 'Could not record your ruling', error)
  } finally {
    saving.value = null
  }
}
async function confirmAllAgreeingDeals() {
  const targets = unruledAgreeingDeals.value
  if (!targets.length) return
  saving.value = 'bulk-deals'
  try {
    for (const item of targets) {
      await api.patch(
        `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${item.deal.item_id}`,
        { state: 'confirmed' },
      )
    }
    emit('changed')
  } catch (error) {
    emit('error', 'Could not confirm the agreeing deals', error)
  } finally {
    saving.value = null
  }
}
function ruleSingle(q: QuestionView, state: DocTestDispositionState) {
  void ruleItem(q.item.id, q.single?.state === state ? 'pending' : state)
}
function ruleDeal(itemId: string, state: 'confirmed' | 'exception') {
  void ruleItem(itemId, dealRuling(itemId) === state ? 'pending' : state)
}

/* ---- Conclusion ------------------------------------------------------------- */

const ruling = computed(() => {
  if (isCycle.value) {
    const tested = deals.value.filter(row => !['not_run', 'stale'].includes(row.evaluation_state))
    const pendingDeals = tested.filter(row => row.disposition_state === 'pending')
    const settled = tested.filter(row => row.disposition_state === 'confirmed' || row.disposition_state === 'exception').length
    const allPendingDecisive = pendingDeals.length > 0
      && pendingDeals.every(row => row.evaluation_state === 'passed' || row.evaluation_state === 'failed')
      && tested.length === deals.value.length
    return {
      total: tested.length,
      ruled: settled,
      parked: 0,
      unruled: pendingDeals.length,
      canAutoAccept: allPendingDecisive,
      exceptions: tested.filter(row => row.disposition_state === 'exception' || (row.disposition_state === 'pending' && row.evaluation_state === 'failed')).length,
      noun: dealNounOne.value,
    }
  }
  let total = 0
  let settled = 0
  let parked = 0
  let unruled = 0
  let exceptions = 0
  let allPendingDecisive = true
  let hasWaitingOrUnrunPending = false
  for (const q of questions.value) {
    if (q.single) {
      total += 1
      if (q.single.state === 'confirmed' || q.single.state === 'exception') settled += 1
      else if (q.single.state === 'needs_review') parked += 1
      else {
        unruled += 1
        if (settledAgreeingRuling(q.single.outcome) === null) allPendingDecisive = false
      }
      if (q.single.state === 'exception' || (q.single.state === 'pending' && q.single.outcome === 'exception')) exceptions += 1
      continue
    }
    if (q.records.length) {
      for (const record of q.records) {
        total += 1
        if (record.row.disposition === 'confirmed' || record.row.disposition === 'exception') settled += 1
        else if (record.row.disposition === 'needs_review') parked += 1
        else {
          unruled += 1
          if (settledAgreeingRuling(record.row.outcome) === null) allPendingDecisive = false
        }
        if (record.row.disposition === 'exception' || (record.row.disposition === 'pending' && record.row.outcome === 'exception')) exceptions += 1
      }
      continue
    }
    if (!q.waiting && !q.item.population && q.disposition !== 'pending') {
      total += 1
      if (q.disposition === 'confirmed' || q.disposition === 'exception') settled += 1
      else if (q.disposition === 'needs_review') parked += 1
      if (q.disposition === 'exception') exceptions += 1
    } else if (q.waiting || !q.item.population) {
      hasWaitingOrUnrunPending = true
    }
  }
  return {
    total,
    ruled: settled,
    parked,
    unruled,
    canAutoAccept: unruled > 0 && parked === 0 && allPendingDecisive && !hasWaitingOrUnrunPending,
    exceptions,
    noun: 'answer',
  }
})
const suggested = computed<ControlConclusion>(() => (ruling.value.exceptions ? 'ineffective' : 'effective'))
function conclusionLabel(value: string) {
  return CONTROL_CONCLUSIONS.find(item => item.value === value)?.label ?? value
}
const filed = computed(() => {
  const value = props.test.control_conclusion
  if (!value || value === 'no_conclusion') return null
  return { value, label: conclusionLabel(value), by: props.test.control_conclusion_source === 'agent' ? 'ai' : 'you' }
})
const scopeSummary = computed(() =>
  (props.test.scope_limitation_note || props.test.scope_limitation_disclosure || '').trim(),
)

const changePanel = ref<InstanceType<typeof Popover> | null>(null)
const draftConclusion = ref<ControlConclusion>('no_conclusion')
const draftScope = ref('')
function openChange(event: Event) {
  const current = props.test.control_conclusion
  draftConclusion.value = current && current !== 'no_conclusion'
    ? current
    : (ruling.value.total > 0 && !allWaiting.value ? suggested.value : 'no_conclusion')
  draftScope.value = props.test.scope_limitation_note ?? ''
  changePanel.value?.toggle(event)
}
function saveChange() {
  const changes: ConclusionChanges = {}
  if (draftConclusion.value !== props.test.control_conclusion) changes.control_conclusion = draftConclusion.value
  if (draftScope.value.trim() !== (props.test.scope_limitation_note ?? '').trim()) changes.scope_limitations = draftScope.value.trim()
  if (Object.keys(changes).length) emit('saveConclusion', changes)
  changePanel.value?.hide()
}
async function conclude() {
  if (ruling.value.unruled > 0 && ruling.value.canAutoAccept) {
    saving.value = 'conclude'
    try {
      if (isCycle.value) {
        const pendingDeals = deals.value.filter(
          row => !['not_run', 'stale'].includes(row.evaluation_state) && row.disposition_state === 'pending',
        )
        for (const deal of pendingDeals) {
          const state = deal.evaluation_state === 'failed' ? 'exception' : 'confirmed'
          await api.patch(
            `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${deal.item_id}`,
            { state },
          )
        }
      } else {
        for (const q of questions.value) {
          if (q.single && q.single.state === 'pending') {
            const state = settledAgreeingRuling(q.single.outcome)
            if (state) {
              await api.patch(
                `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${q.item.id}`,
                { state },
              )
            }
          } else if (q.records.length) {
            const entries = q.records
              .filter(record => record.row.disposition === 'pending')
              .flatMap(record => {
                const state = settledAgreeingRuling(record.row.outcome)
                return state ? [{ key: record.key, state }] : []
              })
            if (entries.length) {
              await api.post(
                `/api/workspaces/${props.workspaceId}/doc-tests/${props.test.id}/items/${q.item.id}/record-dispositions`,
                { dispositions: entries },
              )
            }
          }
        }
      }
      emit('saveConclusion', { control_conclusion: suggested.value })
    } catch (error) {
      emit('error', 'Could not record rulings before concluding', error)
      emit('changed')
    } finally {
      saving.value = null
    }
    return
  }
  emit('saveConclusion', { control_conclusion: suggested.value })
}
const showConclude = computed(() =>
  !allWaiting.value && ruling.value.total > 0
  && !(filed.value?.by === 'you' && filed.value.value === suggested.value))
const concludeBlocked = computed(() =>
  ruling.value.parked > 0 || (ruling.value.unruled > 0 && !ruling.value.canAutoAccept))
const concludeButtonLabel = computed(() => {
  if (ruling.value.unruled > 0 && ruling.value.canAutoAccept) {
    return suggested.value === 'effective'
      ? 'Confirm all & Conclude Effective'
      : 'Accept verdicts & Conclude Ineffective'
  }
  return `Conclude ${conclusionLabel(suggested.value)}`
})
</script>

<template>
  <section class="view" :aria-label="test.title">
    <header class="view-head">
      <div class="view-copy">
        <h2>{{ test.title }}</h2>
        <p class="view-meta">
          <button v-if="test.rcm_id" type="button" class="quiet-link" @click="emit('openRcm', test.rcm_id)">
            For risk {{ test.rcm_id }} <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
          </button>
          <span v-else class="meta-tag">Unlinked</span>
          <span class="meta-tag">{{ kindLabel }}</span>
        </p>
      </div>
      <Button
        v-if="!allWaiting"
        label="Run"
        icon="aw-icon aw-icon-play"
        size="small"
        outlined
        severity="secondary"
        :loading="running"
        :disabled="busy"
        @click="emit('run')"
      />
      <UiOverflowMenu :items="detailMenu" tooltip="Test actions" />
    </header>

    <div class="view-body">
      <!-- Compact outcome summary + objective (matches DataTestResultPanel) -->
      <section class="summary-band" :data-tone="headline.tone" aria-label="Test result summary">
        <p v-if="test.objective" class="objective">{{ test.objective }}</p>

        <div class="summary-top">
          <div class="summary-copy">
            <p class="headline" :data-tone="headline.tone">{{ headline.text }}</p>
            <p v-if="!allWaiting" class="source-line">
              <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
              <span>{{ sourceLine }}</span>
              <template v-if="criteria">
                · Against
                <button v-if="criteria.documentId" type="button" class="link inline-link" @click="emit('openDocument', criteria.documentId!)">{{ criteria.label }}</button>
                <template v-else>{{ criteria.label }}</template>
              </template>
            </p>
          </div>
          <span v-if="isCycle && deals.length" class="switch" role="group" aria-label="Show cycle results">
            <button type="button" :aria-pressed="cycleMode === 'comparison'" @click="cycleMode = 'comparison'">By comparison</button>
            <button type="button" :aria-pressed="cycleMode === 'matrix'" @click="cycleMode = 'matrix'">Matrix</button>
          </span>
        </div>

        <p v-if="isCycle && chain.length" class="chain">
          <template v-for="(doc, index) in chain" :key="doc">
            <span v-if="index" aria-hidden="true">→</span>
            <span class="doc">{{ doc }}</span>
          </template>
        </p>

        <p v-if="coverageLine" class="coverage">
          <i class="aw-icon aw-icon-info" aria-hidden="true" />
          <span>{{ coverageLine }}</span>
        </p>
      </section>

      <!-- Embedded Cycle Vouch Matrix -->
      <CycleVouchGrid
        v-if="isCycle && cycleMode === 'matrix'"
        embedded
        :key="`matrix:${test.id}`"
        :workspaceId="workspaceId"
        :testId="test.id"
        :running="Boolean(running)"
        :busy="Boolean(busy)"
        :metadata="cycleMetadata ?? null"
        :findings="findings"
        @error="(summary, error) => emit('error', summary, error)"
        @openDetail="(itemId, assertionKey) => emit('openItem', itemId, assertionKey)"
        @run="emit('run')"
        @changed="emit('changed')"
        @openRules="emit('openRules')"
      />

      <!-- Standard view: Questions or Cycle Deals + Comparisons -->
      <template v-else>
        <p v-if="loading && !questions.some(q => q.total) && !deals.length" class="muted">Loading the answers…</p>

        <!-- Cycle vouch: Deals ruling strip (fixes agreeing-deal deadlock!) -->
        <section v-if="isCycle && dealSummaries.length" class="part" aria-label="Transactions to rule">
          <div class="section-bar">
            <p class="aw-label">{{ dealNoun.charAt(0).toUpperCase() + dealNoun.slice(1) }} ({{ dealSummaries.length }})</p>
            <button
              v-if="unruledAgreeingDeals.length"
              type="button"
              class="bulk-btn"
              :disabled="busy || saving === 'bulk-deals'"
              @click="confirmAllAgreeingDeals"
            >
              <i class="aw-icon aw-icon-check" aria-hidden="true" />
              Confirm {{ unruledAgreeingDeals.length === 1 ? 'agreeing' : `all ${unruledAgreeingDeals.length} agreeing` }}
            </button>
          </div>
          <div class="deal-list">
            <article
              v-for="entry in dealSummaries"
              :key="entry.deal.item_id"
              class="deal-row"
              :data-state="entry.deal.disposition_state"
            >
              <div class="deal-info">
                <b class="record-name aw-figure">{{ entry.deal.label }}</b>
                <span class="deal-status" :data-tone="entry.tone">{{ entry.summary }}</span>
              </div>
              <span v-if="entry.ran" class="rulings" role="group" :aria-label="`Your ruling on ${entry.deal.label}`">
                <button
                  v-for="option in dealRulingOptions(entry.hasException)"
                  :key="option.value"
                  type="button"
                  :data-tone="option.tone"
                  :aria-pressed="entry.deal.disposition_state === option.value"
                  :disabled="busy || saving === entry.deal.item_id"
                  @click="ruleDeal(entry.deal.item_id, option.value)"
                >{{ option.label }}</button>
              </span>
              <button
                type="button"
                class="link quiet"
                @click="emit('openItem', entry.deal.item_id, null)"
              >Evidence</button>
            </article>
          </div>
        </section>

        <!-- Questions -->
        <section v-if="!isCycle" class="part" aria-label="Questions">
          <p class="aw-label">{{ test.items.length === 1 ? 'Question' : `Questions (${test.items.length})` }}</p>
          <ol class="rows">
            <li v-for="q in questions" :key="q.item.id" class="entry" :data-tone="questionResult(q).tone">
              <button type="button" class="entry-head" :aria-expanded="opened.has(q.item.id)" @click="toggleOpen(q.item.id)">
                <span class="no aw-figure">{{ q.number }}</span>
                <span class="entry-text" :data-asks="q.question ? 'true' : undefined">
                  <span class="entry-name">{{ q.name }}</span>
                  <span v-if="q.question" class="entry-desc">{{ q.question }}</span>
                </span>
                <span class="entry-result">
                  <b :data-tone="questionResult(q).tone">
                    <i v-if="q.waiting" class="aw-icon aw-icon-hourglass" aria-hidden="true" />
                    {{ questionResult(q).main }}
                  </b>
                  <small v-if="questionResult(q).sub" :data-unruled="q.open > 0 || undefined">{{ questionResult(q).sub }}</small>
                </span>
                <i class="aw-icon chevron" :class="opened.has(q.item.id) ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
              </button>

              <div v-if="opened.has(q.item.id)" class="entry-body">
                <!-- Waiting: what the AI needs, and inline attach -->
                <div v-if="q.waiting" class="waiting">
                  <p class="waiting-lead">
                    <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
                    <span v-if="q.request">
                      To answer this, the AI needs <b>{{ missingWords(q.request) }}</b>.
                      <template v-if="q.request.missing_fields?.document_type">
                        No {{ documentNoun(q.request.missing_fields.document_type, 1) }} on file states it.
                      </template>
                    </span>
                    <span v-else>This question has no evidence to read yet.</span>
                  </p>
                  <div v-if="q.item.instruction" class="obtain">
                    <span class="obtain-label">What to obtain</span>
                    <p>{{ humanizeWords(q.item.instruction) }}</p>
                  </div>
                  <span class="waiting-actions">
                    <Button label="Attach a document" icon="aw-icon aw-icon-paperclip" size="small" :disabled="busy" @click="startAttach(q.item)" />
                    <Button
                      v-if="q.request"
                      label="Clear request"
                      icon="aw-icon aw-icon-x"
                      size="small"
                      outlined
                      severity="secondary"
                      :disabled="busy"
                      @click="emit('updateEvidenceRequest', q.request.id, 'cancelled')"
                    />
                    <Button
                      v-if="q.request"
                      label="Mark received"
                      icon="aw-icon aw-icon-check"
                      size="small"
                      outlined
                      severity="secondary"
                      :disabled="busy"
                      @click="emit('updateEvidenceRequest', q.request.id, 'received')"
                    />
                    <span class="muted">Or <button type="button" class="link" @click="emit('redraft')">let the AI rewrite the test</button> to answer from what the engagement holds.</span>
                  </span>
                  <div v-if="attachingItemId === q.item.id" class="inline-attach">
                    <Select
                      v-model="attachDocId"
                      :options="attachableDocs(q.item)"
                      optionLabel="label"
                      optionValue="value"
                      filter
                      size="small"
                      placeholder="Select a document to attach"
                    />
                    <Button label="Attach" icon="aw-icon aw-icon-check" size="small" :disabled="!attachDocId || busy" @click="confirmAttach(q.item.id)" />
                    <Button label="Cancel" size="small" text severity="secondary" @click="attachingItemId = null" />
                  </div>
                </div>

                <!-- One answer, against attached documents -->
                <article v-else-if="q.single" class="record" :data-state="q.single.state">
                  <div class="record-head">
                    <span class="answer" :data-tone="answerWord(q.single.outcome).tone">{{ answerWord(q.single.outcome).word }}</span>
                    <span class="grow" />
                    <span class="rulings" role="group" :aria-label="`Your ruling on ${q.name}`">
                      <button
                        v-for="option in rulingOptions(q.single.outcome)"
                        :key="option.value"
                        type="button"
                        :data-tone="option.tone"
                        :aria-pressed="q.single.state === option.value"
                        :disabled="busy || saving === q.item.id"
                        @click="ruleSingle(q, option.value)"
                      >{{ option.label }}</button>
                    </span>
                  </div>
                  <p v-if="q.single.answer" class="answer-text">{{ plainAnswer(q.single.answer) }}</p>
                  <button
                    v-for="quote in q.single.quotes"
                    :key="quote.text"
                    type="button"
                    class="quote"
                    title="Preview source excerpt"
                    @click="emit('anchor', quote.ref)"
                  >
                    <q>{{ quote.text }}</q>
                    <span class="where">{{ quote.where }} <i class="aw-icon aw-icon-eye" aria-hidden="true" /></span>
                  </button>
                </article>

                <!-- Population answers: inline outcome filters + Cards / Table toggle -->
                <template v-else-if="q.records.length">
                  <div class="pop-toolbar">
                    <div class="pop-pills" role="group" aria-label="Filter answers by outcome">
                      <button
                        v-if="q.fail + q.unclear > 0 && q.pass > 0"
                        type="button"
                        class="pop-pill"
                        :aria-pressed="activeRecordFilter(q) === 'issues'"
                        @click="setRecordFilter(q.item.id, 'issues')"
                      >Needs attention <b class="aw-figure">{{ q.fail + q.unclear }}</b></button>
                      <button
                        type="button"
                        class="pop-pill"
                        :aria-pressed="activeRecordFilter(q) === 'all'"
                        @click="setRecordFilter(q.item.id, 'all')"
                      >All <b class="aw-figure">{{ q.total }}</b></button>
                      <button
                        v-if="q.fail > 0"
                        type="button"
                        class="pop-pill"
                        data-tone="bad"
                        :aria-pressed="activeRecordFilter(q) === 'exception'"
                        @click="setRecordFilter(q.item.id, 'exception')"
                      >Failing <b class="aw-figure">{{ q.fail }}</b></button>
                      <button
                        v-if="q.unclear > 0"
                        type="button"
                        class="pop-pill"
                        data-tone="warn"
                        :aria-pressed="activeRecordFilter(q) === 'needs_manual_check'"
                        @click="setRecordFilter(q.item.id, 'needs_manual_check')"
                      >Unclear <b class="aw-figure">{{ q.unclear }}</b></button>
                      <button
                        v-if="q.pass > 0"
                        type="button"
                        class="pop-pill"
                        data-tone="ok"
                        :aria-pressed="activeRecordFilter(q) === 'accepted'"
                        @click="setRecordFilter(q.item.id, 'accepted')"
                      >Passing <b class="aw-figure">{{ q.pass }}</b></button>
                      <button
                        v-if="q.open > 0 && q.open < q.total"
                        type="button"
                        class="pop-pill"
                        :aria-pressed="activeRecordFilter(q) === 'unruled'"
                        @click="setRecordFilter(q.item.id, 'unruled')"
                      >Unruled <b class="aw-figure">{{ q.open }}</b></button>
                    </div>

                    <div class="pop-controls">
                      <InputText
                        v-if="q.records.length > 5 && questionMode(q.item.id) === 'cards'"
                        :modelValue="recordSearch[q.item.id] ?? ''"
                        size="small"
                        placeholder="Filter records…"
                        class="pop-search"
                        @update:modelValue="recordSearch = { ...recordSearch, [q.item.id]: String($event ?? '') }"
                      />
                      <span v-if="q.item.population" class="switch" role="group" aria-label="Record layout">
                        <button type="button" :aria-pressed="questionMode(q.item.id) === 'cards'" @click="setQuestionMode(q.item.id, 'cards')">Cards</button>
                        <button type="button" :aria-pressed="questionMode(q.item.id) === 'table'" @click="setQuestionMode(q.item.id, 'table')">Table</button>
                      </span>
                    </div>
                  </div>

                  <div v-if="(q.open || q.parked) && questionMode(q.item.id) === 'cards'" class="bulk">
                    <span v-if="q.open" class="muted">{{ q.open }} of {{ q.total }} not yet ruled.</span>
                    <button v-if="q.settledOpen > 0" type="button" class="bulk-btn" :disabled="busy || saving === q.item.id" @click="agreeWithAll(q)">
                      <i class="aw-icon aw-icon-check" aria-hidden="true" />
                      {{ q.settledOpen === q.open ? `Agree with the AI on all ${q.settledOpen}` : `Agree with the AI on ${q.settledOpen} settled` }}
                    </button>
                    <span v-if="q.open > q.settledOpen" class="muted">
                      {{ q.open - q.settledOpen }} unclear — rule Explained or Exception.
                    </span>
                    <span v-else-if="q.parked" class="muted">
                      {{ q.parked }} marked Needs evidence — rule Explained or Exception to settle.
                    </span>
                  </div>

                  <PopulationGrid
                    v-if="q.item.population && questionMode(q.item.id) === 'table'"
                    embedded
                    :key="`pop:${q.item.id}`"
                    :workspaceId="workspaceId"
                    :testId="test.id"
                    :itemId="q.item.id"
                    :test="test"
                    :findings="findings"
                    :running="Boolean(running)"
                    :busy="Boolean(busy)"
                    @error="(summary, error) => emit('error', summary, error)"
                    @changed="emit('changed')"
                    @run="emit('run')"
                    @openDocument="emit('openDocument', $event)"
                  />

                  <template v-else>
                    <article
                      v-for="record in visibleRecords(q)"
                      :key="record.key"
                      class="record"
                      :data-state="record.row.disposition"
                      :data-outcome="record.row.outcome"
                    >
                      <div class="record-head">
                        <b class="record-name aw-figure">{{ record.name }}</b>
                        <span class="answer" :data-tone="answerWord(record.row.outcome).tone">{{ answerWord(record.row.outcome).word }}</span>
                        <span class="grow" />
                        <span class="rulings" role="group" :aria-label="`Your ruling on ${record.name}`">
                          <button
                            v-for="option in rulingOptions(record.row.outcome)"
                            :key="option.value"
                            type="button"
                            :data-tone="option.tone"
                            :aria-pressed="record.row.disposition === option.value"
                            :disabled="busy || saving === q.item.id"
                            @click="ruleRecord(q.item.id, record, option.value)"
                          >{{ option.label }}</button>
                        </span>
                      </div>
                      <p v-if="record.row.answer" class="answer-text">{{ plainAnswer(record.row.answer) }}</p>
                      <button
                        v-for="quote in record.quotes"
                        :key="quote.text"
                        type="button"
                        class="quote"
                        title="Preview source excerpt"
                        @click="emit('anchor', quote.ref)"
                      >
                        <q>{{ quote.text }}</q>
                        <span class="where">{{ quote.where }} <i class="aw-icon aw-icon-eye" aria-hidden="true" /></span>
                      </button>
                      <p v-if="record.row.disposition_note && noting !== record.key" class="ruling-note">“{{ record.row.disposition_note }}”</p>
                      <form v-if="noting === record.key" class="note-form" @submit.prevent="commitNote(q.item.id, record.key)">
                        <label>
                          Explanation <span class="optional">(optional)</span>
                          <textarea v-model="note" rows="2" />
                        </label>
                        <span class="note-actions">
                          <button type="submit" class="link">Rule explained</button>
                          <button type="button" class="link" @click="noting = null">Cancel</button>
                        </span>
                      </form>
                    </article>
                    <p v-if="!visibleRecords(q).length" class="muted small">
                      No records match this filter.
                      <button type="button" class="link inline-link" @click="setRecordFilter(q.item.id, 'all')">Show all {{ q.total }}</button>
                    </p>
                  </template>
                </template>

                <!-- Unrun / manually ruled without attached document -->
                <div v-else class="unrun-item">
                  <div v-if="!q.item.population" class="record-head">
                    <span class="ruling-pill" :data-state="q.disposition">
                      {{ q.disposition === 'confirmed' ? 'Confirmed' : q.disposition === 'exception' ? 'Exception' : q.disposition === 'needs_review' ? 'Needs evidence' : 'Not run' }}
                    </span>
                    <span class="grow" />
                    <span class="rulings" role="group" :aria-label="`Your ruling on ${q.name}`">
                      <button
                        v-for="option in MANUAL_RULING_OPTIONS"
                        :key="option.value"
                        type="button"
                        :data-tone="option.tone"
                        :aria-pressed="q.disposition === option.value"
                        :disabled="busy || saving === q.item.id"
                        @click="ruleManual(q, option.value)"
                      >{{ option.label }}</button>
                    </span>
                  </div>
                  <p v-if="q.item.instruction" class="answer-text">{{ humanizeWords(q.item.instruction) }}</p>
                  <p v-else-if="q.item.population" class="muted small">No {{ q.noun }} found to test yet.</p>
                  <span v-if="!q.item.population" class="unrun-actions">
                    <Button label="Attach a document" icon="aw-icon aw-icon-paperclip" size="small" outlined severity="secondary" :disabled="busy" @click="startAttach(q.item)" />
                  </span>
                  <div v-if="attachingItemId === q.item.id" class="inline-attach">
                    <Select
                      v-model="attachDocId"
                      :options="attachableDocs(q.item)"
                      optionLabel="label"
                      optionValue="value"
                      filter
                      size="small"
                      placeholder="Select a document to attach"
                    />
                    <Button label="Attach" icon="aw-icon aw-icon-check" size="small" :disabled="!attachDocId || busy" @click="confirmAttach(q.item.id)" />
                    <Button label="Cancel" size="small" text severity="secondary" @click="attachingItemId = null" />
                  </div>
                </div>

                <span class="entry-links">
                  <button v-if="q.raw" type="button" class="link quiet" :aria-expanded="rawShown.has(q.item.id)" @click="toggleRaw(q.item.id)">
                    {{ rawShown.has(q.item.id) ? 'Hide prompt' : 'Show prompt' }}
                  </button>
                  <button type="button" class="link quiet" @click="emit('openItem', q.item.id)">Item details &amp; attachments</button>
                </span>
                <pre v-if="rawShown.has(q.item.id)" class="raw">{{ q.raw }}</pre>
              </div>
            </li>
          </ol>
        </section>

        <!-- Cycle vouch: Comparisons -->
        <section v-else class="part" aria-label="Comparisons">
          <p class="aw-label">Comparisons ({{ comparisons.length }})</p>
          <ol class="rows">
            <li v-for="c in comparisons" :key="c.key" class="entry" :data-tone="comparisonResult(c).tone">
              <button type="button" class="entry-head" :aria-expanded="opened.has(c.key)" @click="toggleOpen(c.key)">
                <span class="no aw-figure">{{ c.number }}</span>
                <span class="entry-text">
                  <span class="entry-name">{{ c.name }}</span>
                  <span class="entry-desc">{{ c.description }}</span>
                </span>
                <span class="entry-result">
                  <b :data-tone="comparisonResult(c).tone">{{ comparisonResult(c).main }}</b>
                  <small v-if="comparisonResult(c).sub">{{ comparisonResult(c).sub }}</small>
                </span>
                <i class="aw-icon chevron" :class="opened.has(c.key) ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
              </button>
              <div v-if="opened.has(c.key)" class="entry-body">
                <article
                  v-for="deal in (c.differs.length && !showAgreeingFor.has(c.key) ? deals.filter(row => c.differs.includes(row.item_id)) : deals)"
                  :key="deal.item_id"
                  class="record"
                  :data-state="deal.disposition_state"
                >
                  <div class="record-head">
                    <b class="record-name aw-figure">{{ deal.label }}</b>
                    <span class="ruling-pill" :data-state="deal.disposition_state">{{ dealRulingLabel(deal.disposition_state) }}</span>
                    <span v-if="cellSides(deal.item_id, c.key).gap" class="gap-note">{{ cellSides(deal.item_id, c.key).gap }}</span>
                    <span class="grow" />
                    <button type="button" class="link quiet" @click="emit('openItem', deal.item_id, c.key)">Inspect evidence</button>
                  </div>
                  <div class="compare" :data-verdict="cellSides(deal.item_id, c.key).verdict">
                    <span class="side"><small>{{ c.left }}</small><b>{{ cellSides(deal.item_id, c.key).left }}</b></span>
                    <span class="sign" :aria-label="cellSides(deal.item_id, c.key).verdict === 'match' ? 'equals' : 'does not equal'">
                      {{ cellSides(deal.item_id, c.key).verdict === 'match' ? '=' : '≠' }}
                    </span>
                    <span class="side"><small>{{ c.right }}</small><b>{{ cellSides(deal.item_id, c.key).right }}</b></span>
                  </div>
                </article>
                <button
                  v-if="c.differs.length && c.agree > 0"
                  type="button"
                  class="link quiet"
                  @click="toggleAgreeing(c.key)"
                >
                  {{ showAgreeingFor.has(c.key) ? `Hide ${c.agree} agreeing` : `Also show ${c.agree} agreeing` }}
                </button>
              </div>
            </li>
          </ol>
          <p v-if="otherComparisons" class="others">
            {{ otherComparisons }}
            <button type="button" class="link inline-link" @click="cycleMode = 'matrix'">Open full matrix</button>
          </p>
        </section>
      </template>
    </div>

    <!-- 3. The conclusion -->
    <footer class="decision">
      <div class="decision-copy">
        <p class="decision-label">
          Conclusion<span v-if="ruling.total" class="decision-count aw-figure">{{ ruling.ruled }} of {{ ruling.total }} {{ ruling.noun }}{{ ruling.total === 1 ? '' : 's' }} ruled</span>
        </p>
        <p class="decision-state">
          <template v-if="filed?.by === 'you'">
            <i class="aw-icon aw-icon-circle-check ok" aria-hidden="true" /><b>{{ filed.label }}</b> · concluded
          </template>
          <template v-else-if="filed?.by === 'ai'">
            <i class="aw-icon aw-icon-sparkles ai" aria-hidden="true" /><b>{{ filed.label }}</b> · AI concluded (unreviewed)
          </template>
          <template v-else-if="allWaiting">Not run yet.</template>
          <template v-else-if="ruling.total && concludeBlocked && !ruling.parked">
            <b>Needs your ruling</b> · AI could not decide
          </template>
          <template v-else-if="ruling.total">
            <i v-if="!isCycle" class="aw-icon aw-icon-sparkles ai" aria-hidden="true" /><b :data-tone="suggested">{{ conclusionLabel(suggested) }}</b> · {{ isCycle ? 'suggested' : 'AI suggestion' }}
          </template>
          <template v-else>Not run yet.</template>
        </p>
        <p v-if="scopeSummary" class="decision-note">
          Scope limitation: {{ scopeSummary }}
        </p>
        <p v-if="filed && filed.value === 'effective' && ruling.exceptions" class="decision-warn">
          <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
          Concluded Effective with {{ plural(ruling.exceptions, 'exception') }}.
        </p>
      </div>
      <span class="decision-actions">
        <span v-if="showConclude && concludeBlocked" class="decision-hint">
          <template v-if="ruling.parked">
            {{ plural(ruling.parked, ruling.noun) }} marked Needs evidence — rule Explained or Exception, or use Change
          </template>
          <template v-else>
            Rule unclear {{ ruling.noun }}s first
          </template>
        </span>
        <template v-if="findings.length">
          <button v-for="finding in findings" :key="finding.id" type="button" class="finding-flag" :title="finding.title" @click="emit('openFinding', finding.id)">
            <i class="aw-icon aw-icon-flag" aria-hidden="true" />Finding<template v-if="finding.severity"> · {{ finding.severity }}</template>
          </button>
        </template>
        <Button
          v-if="test.rcm_id && ruling.exceptions && !allWaiting"
          :label="findings.length ? 'Regenerate finding' : 'Draft finding'"
          :icon="findings.length ? 'aw-icon aw-icon-refresh-cw' : 'aw-icon aw-icon-sparkles'"
          size="small"
          outlined
          severity="secondary"
          :disabled="busy"
          @click="emit('generateFinding', findings.length > 0)"
        />
        <Button
          :label="filed || showConclude ? 'Change' : 'Conclude…'"
          :icon="filed || showConclude ? 'aw-icon aw-icon-chevron-down' : undefined"
          iconPos="right"
          size="small"
          outlined
          severity="secondary"
          aria-haspopup="true"
          @click="openChange"
        />
        <Button
          v-if="showConclude"
          :label="concludeButtonLabel"
          icon="aw-icon aw-icon-check"
          size="small"
          :loading="saving === 'conclude'"
          :disabled="busy || saving !== null || concludeBlocked"
          @click="conclude"
        />
      </span>
    </footer>

    <Popover ref="changePanel">
      <div class="change-form">
        <label>
          Control conclusion
          <Select v-model="draftConclusion" :options="CONTROL_CONCLUSIONS" optionLabel="label" optionValue="value" />
        </label>
        <label>
          Scope limitation
          <Textarea v-model="draftScope" rows="3" autoResize placeholder="What the evidence could not establish" />
        </label>
        <Button label="Save" icon="aw-icon aw-icon-check" size="small" @click="saveChange" />
      </div>
    </Popover>
  </section>
</template>

<style scoped>
.view {
  display: flex; flex-direction: column; min-width: 0; min-height: 0;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel);
  container: master-detail-content / inline-size; overflow: hidden;
}
.view-head { display: flex; align-items: flex-start; gap: .625rem; padding: 1.125rem 1.375rem .5rem; }
.view-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1; min-width: 0; }
.view-head h2 { margin: 0; color: var(--aw-ink-strong); font-size: var(--aw-text-lg); font-weight: 600; letter-spacing: -0.01em; }
.view-meta { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; margin: 0; }
.meta-tag { padding: .05rem .45rem; border-radius: var(--aw-radius-pill); background: var(--aw-raised); color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 600; }
.quiet-link { display: inline-flex; align-items: center; gap: .25rem; align-self: flex-start; padding: 0; border: 0; background: none; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); cursor: pointer; }
.quiet-link:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.quiet-link .aw-icon { font-size: var(--aw-text-2xs); }
.view-body { flex: 1; min-height: 0; overflow-y: auto; padding: .75rem 1.375rem 1.25rem; display: flex; flex-direction: column; gap: 1rem; }

.summary-band { display: flex; flex-direction: column; gap: .625rem; min-width: 0; padding-bottom: 1rem; border-bottom: 1px solid var(--aw-border); }
.summary-top { display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: .5rem .875rem; }
.summary-copy { display: flex; flex-direction: column; gap: .25rem; min-width: 0; flex: 1 1 16rem; }

.switch { display: inline-flex; flex: none; padding: 2px; gap: 2px; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.switch button {
  padding: .25rem .65rem; border: 0; border-radius: 6px; background: none;
  color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.switch button[aria-pressed='true'] { background: var(--aw-panel); color: var(--aw-ink-strong); box-shadow: 0 0 0 1px var(--aw-border); }
.switch button:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }

.part { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
.section-bar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .5rem; }
.objective { margin: 0; color: var(--aw-ink-strong); font-size: var(--aw-text-md); line-height: 1.55; }
.coverage { display: flex; gap: .5rem; margin: 0; padding: .5rem .75rem; border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-xs); line-height: 1.5; }
.coverage .aw-icon { flex: none; margin-top: .15rem; font-size: var(--aw-text-xs); }

.headline { margin: 0; font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.4; color: var(--aw-ink-strong); }
.headline[data-tone='bad'] { color: var(--aw-danger); }
.headline[data-tone='ok'] { color: var(--aw-ok); }
.headline[data-tone='warn'] { color: var(--aw-warn-ink); }
.source-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: .3rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.5; }
.source-line .aw-icon { flex: none; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.chain { display: flex; flex-wrap: wrap; align-items: center; gap: .375rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.doc { padding: .15rem .5rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); color: var(--aw-ink); font-weight: 500; }
.muted { color: var(--aw-muted); font-size: var(--aw-text-sm); }
.small { font-size: var(--aw-text-xs); }

/* Cycle deals strip */
.deal-list { display: flex; flex-direction: column; }
.deal-row {
  display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .75rem;
  padding: .6rem 0;
}
.deal-row + .deal-row { border-top: 1px solid var(--aw-border); }
.deal-info { display: flex; align-items: baseline; flex-wrap: wrap; gap: .5rem; flex: 1 1 12rem; min-width: 0; }
.deal-status { font-size: var(--aw-text-xs); font-weight: 600; color: var(--aw-muted); }
.deal-status[data-tone='ok'] { color: var(--aw-ok); }
.deal-status[data-tone='bad'] { color: var(--aw-danger); }
.deal-status[data-tone='warn'] { color: var(--aw-warn-ink); }

.rows { display: flex; flex-direction: column; margin: 0; padding: 0; list-style: none; }
.entry + .entry { border-top: 1px solid var(--aw-border); }
.entry-head {
  display: grid; grid-template-columns: 1.5rem minmax(0, 1fr) minmax(7rem, auto) 1rem; align-items: center; gap: .75rem;
  width: 100%; padding: .75rem 0; border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.entry-head:hover .entry-text > :last-child { color: var(--aw-teal-strong); }
.entry-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.no { align-self: start; padding-top: .1rem; color: var(--aw-muted); font-size: var(--aw-text-sm); font-weight: 500; }
.entry-text { display: flex; flex-direction: column; gap: .15rem; min-width: 0; }
.entry-name { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.35; }
.entry-desc { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
/* When a question is asked, the question is what is being tested: it leads, its short name labels it. */
.entry-text[data-asks] .entry-name { color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 500; }
.entry-text[data-asks] .entry-desc { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 500; line-height: 1.5; }
.entry-result { display: flex; flex-direction: column; align-items: flex-end; gap: .1rem; text-align: right; }
.entry-result b { display: inline-flex; align-items: center; gap: .3rem; font-size: var(--aw-text-sm); font-weight: 600; white-space: nowrap; color: var(--aw-ink); }
.entry-result b[data-tone='bad'] { color: var(--aw-danger); }
.entry-result b[data-tone='ok'] { color: var(--aw-ok); }
.entry-result b[data-tone='warn'] { color: var(--aw-warn-ink); }
.entry-result b[data-tone='open'] { color: var(--aw-muted); }
.entry-result small { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.entry-result small[data-unruled] { color: var(--aw-danger); font-weight: 600; }

.entry-body {
  display: flex; flex-direction: column; gap: .625rem; min-width: 0;
  padding: 0 0 1rem 2.25rem;
}

/* Population filter toolbar */
.pop-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .5rem; }
.pop-pills { display: flex; align-items: center; flex-wrap: wrap; gap: .35rem; }
.pop-pill {
  display: inline-flex; align-items: center; gap: .3rem;
  padding: .2rem .55rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.pop-pill:hover { border-color: var(--aw-border-strong); color: var(--aw-ink-strong); }
.pop-pill[aria-pressed='true'] { border-color: var(--aw-teal); background: var(--aw-teal-soft); color: var(--aw-teal-strong); }
.pop-controls { display: flex; align-items: center; gap: .5rem; }
.pop-search { width: 12rem; }

.record {
  display: flex; flex-direction: column; gap: .45rem; min-width: 0;
  padding: .875rem 0;
}
.record + .record { border-top: 1px solid var(--aw-border); }
.record-head { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
.record-name { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); }
.grow { flex: 1; }
.answer { padding: .05rem .5rem; border-radius: 999px; font-size: var(--aw-text-xs); font-weight: 600; }
.answer[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.answer[data-tone='ok'] { background: var(--aw-ok-soft); color: var(--aw-ok); }
.answer[data-tone='warn'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.ruling-pill { padding: .05rem .45rem; border-radius: 999px; background: var(--aw-raised); color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 600; }
.ruling-pill[data-state='confirmed'] { background: var(--aw-ok-soft); color: var(--aw-ok); }
.ruling-pill[data-state='exception'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.gap-note { color: var(--aw-danger); font-size: var(--aw-text-xs); font-weight: 600; }

.answer-text { margin: 0; color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.55; }
.quote {
  display: flex; align-items: baseline; gap: .75rem; width: 100%;
  padding: .15rem 0; border: 0; background: none;
  color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); text-align: left; cursor: pointer;
}
.quote:hover q { color: var(--aw-ink-strong); }
.quote:hover .where { color: var(--aw-teal-strong); }
.quote q { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.where { display: inline-flex; align-items: center; gap: .3rem; flex: none; color: var(--aw-muted); white-space: nowrap; }
.where .aw-icon { font-size: var(--aw-text-2xs); }
.ruling-note { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.bulk { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
.bulk-btn {
  display: inline-flex; align-items: center; gap: .3rem;
  padding: .22rem .6rem; border: 1px solid var(--aw-teal-line); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-teal-strong);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.bulk-btn:hover:not(:disabled) { background: var(--aw-teal-soft); }
.bulk-btn:disabled { opacity: .5; cursor: not-allowed; }
.bulk-btn .aw-icon { font-size: var(--aw-text-2xs); }

.rulings { display: inline-flex; flex: none; overflow: hidden; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); }
.rulings button { padding: .28rem .65rem; border: 0; background: none; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); font-weight: 500; white-space: nowrap; cursor: pointer; }
.rulings button + button { border-left: 1px solid var(--aw-border); }
.rulings button:hover:not(:disabled) { background: var(--aw-raised); }
.rulings button:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.rulings button:disabled { opacity: .5; cursor: not-allowed; }
.rulings button[aria-pressed='true'] { font-weight: 600; }
.rulings button[aria-pressed='true'][data-tone='ok'] { background: var(--aw-ok-soft); color: var(--aw-ok); }
.rulings button[aria-pressed='true'][data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.rulings button[aria-pressed='true'][data-tone='warn'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }

.note-form { display: flex; flex-direction: column; gap: .4rem; }
.note-form label { display: flex; flex-direction: column; gap: .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 700; }
.note-form textarea { width: 100%; padding: .4rem .5rem; border: 1px solid var(--aw-border-strong); border-radius: var(--aw-radius-control); background: var(--aw-panel); color: inherit; font: inherit; font-size: var(--aw-text-sm); resize: vertical; }
.optional { font-weight: 400; }
.note-actions { display: flex; gap: .7rem; }

.waiting { display: flex; flex-direction: column; gap: .75rem; padding: .875rem 1rem; border: 1px solid var(--aw-warn-line, var(--aw-border)); border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); }
.waiting-lead { display: flex; gap: .5rem; margin: 0; color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.55; }
.waiting-lead .aw-icon { flex: none; margin-top: .2rem; color: var(--aw-accent); }
.obtain { display: flex; flex-direction: column; gap: .2rem; margin-left: 1.5rem; }
.obtain-label { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); font-weight: 600; }
.obtain p { margin: 0; color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.55; }
.waiting-actions { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem .75rem; margin-left: 1.5rem; }
.inline-attach { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; margin-left: 1.5rem; }
.inline-attach :deep(.p-select) { min-width: 16rem; flex: 1 1 16rem; }
.unrun-item { display: flex; flex-direction: column; gap: .625rem; padding: .75rem 0; }
.unrun-actions { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
.unrun-item .inline-attach { margin-left: 0; }
.ruling-pill[data-state='needs_review'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }

.compare { display: grid; grid-template-columns: minmax(0, 1fr) 2.25rem minmax(0, 1fr); border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); overflow: hidden; }
.side { display: flex; flex-direction: column; gap: .15rem; padding: .5rem .75rem; min-width: 0; }
.side small { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.side b { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; overflow-wrap: anywhere; }
.sign { display: grid; place-items: center; font-weight: 700; color: var(--aw-ok); background: var(--aw-ok-soft); }
.compare:not([data-verdict='match']) .sign { color: var(--aw-danger-ink); background: var(--aw-danger-soft); }
.others { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }

.entry-links { display: flex; flex-wrap: wrap; gap: 1rem; }
.raw { margin: 0; padding: .625rem .75rem; max-height: 16rem; overflow: auto; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); color: var(--aw-ink); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); line-height: 1.6; white-space: pre-wrap; }
.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); text-decoration: underline; cursor: pointer; text-align: left; }
.link.inline-link { font-size: inherit; }
.link.quiet { font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }
.link.quiet:hover { text-decoration: underline; }
.link[disabled] { color: var(--aw-muted); cursor: default; text-decoration: none; }

.decision { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .625rem; padding: .75rem 1.375rem; border-top: 1px solid var(--aw-border); background: var(--aw-canvas); }
.decision-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1 1 20rem; min-width: 0; }
.decision-label { display: flex; align-items: baseline; gap: .625rem; margin: 0 0 .125rem; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
.decision-count { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 500; }
.decision-state { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.45; }
.decision-state b { color: var(--aw-ink-strong); font-weight: 600; }
.decision-state b[data-tone='ineffective'] { color: var(--aw-danger); }
.decision-state .aw-icon { margin-right: .35rem; vertical-align: -.1em; font-size: var(--aw-text-sm); }
.decision-state .ai { color: var(--aw-accent); }
.decision-state .ok { color: var(--aw-ok); }
.decision-note { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
.decision-warn { display: flex; align-items: center; gap: .35rem; margin: 0; color: var(--aw-danger); font-size: var(--aw-text-xs); font-weight: 600; }
.decision-actions { display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: .5rem; margin-left: auto; }
.decision-hint { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.finding-flag { display: inline-flex; align-items: center; gap: .3rem; padding: .2rem .55rem; border: 1px solid var(--aw-border-strong); border-radius: 999px; background: var(--aw-panel); color: var(--aw-ink); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer; }
.finding-flag .aw-icon { color: var(--aw-danger); }
.change-form { display: flex; flex-direction: column; gap: .6rem; min-width: 18rem; max-width: 24rem; }
.change-form label { display: flex; flex-direction: column; gap: .3rem; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 600; }

@container master-detail-content (max-width: 34rem) {
  .entry-head { grid-template-columns: 1.5rem minmax(0, 1fr) 1rem; }
  .entry-result { grid-column: 2; grid-row: 2; align-items: flex-start; text-align: left; }
  .entry-body { padding: 0 0 .75rem; }
}
</style>
