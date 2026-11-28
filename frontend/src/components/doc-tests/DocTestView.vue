<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Popover from 'primevue/popover'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type {
  AuditFinding,
  ControlConclusion,
  CycleVouchGridPayload,
  DocTest,
  DocTestDispositionState,
  DocTestItem,
  EvidenceRef,
  EvidenceRequest,
  PopulationGrid,
  PopulationGridRow,
} from '../../types'
import { humanizeColumn, recordNoun } from '../data-tests/plainCondition'
import { CONTROL_CONCLUSIONS } from './conclusionDraft'
import type { ConclusionChanges } from './conclusionDraft'
import {
  agreeingRuling,
  answerWord,
  coverageSentence,
  documentNoun,
  humanizeWords,
  missingWords,
  plainAnswer,
  plainCitation,
  plainQuestion,
  rulingOptions,
} from './docTestReading'

const props = defineProps<{
  test: DocTest
  workspaceId: string
  findings: AuditFinding[]
  /** This test's open evidence requests. */
  requests: EvidenceRequest[]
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
  /** The item's full detail: attaching documents, managing its requests. */
  openItem: [itemId: string]
  /** The full cycle grid, for every comparison on every deal. */
  openCycleGrid: []
  redraft: []
}>()

/**
 * A document test, read as three parts: what was tested, the questions (or
 * comparisons) with their answers, and the conclusion.
 *
 * The page this replaces opened on one item of a test, put the question in
 * field names, restated the result in three cards, and left the AI's answer —
 * the actual evidence — in a column cut off at the right edge. Here each
 * question is a row with its result on the right; opening it shows every
 * record's answer in a sentence with the lines it quotes, and the ruling on it.
 */

const isCycle = computed(() => props.test.kind === 'cycle_vouch')

/* ---- Loading what the rows need -------------------------------------------- */

const grids = ref<Record<string, PopulationGrid>>({})
const cycle = ref<CycleVouchGridPayload | null>(null)
const loading = ref(false)

function isWaiting(item: DocTestItem): boolean {
  const ran = (item.evaluation?.state ?? 'not_run') !== 'not_run'
  if (ran) return false
  return props.test.status === 'blocked' || Boolean(item.evidence_request_ids?.length)
    || props.requests.some(request => request.item_id === item.id)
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
    const next: Record<string, PopulationGrid> = {}
    await Promise.all(props.test.items
      .filter(item => item.population && !isWaiting(item))
      .map(async item => {
        next[item.id] = await api.get<PopulationGrid>(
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
// A save reloads the test, and the test's hash moves with every ruling: one
// watch keeps the answers in step with what is on file.
watch(() => [props.test.id, props.test.sha1], load, { immediate: true })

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

interface RecordView {
  key: string
  name: string
  row: PopulationGridRow
  quotes: Array<{ text: string; where: string; documentId: string }>
}

interface QuestionView {
  item: DocTestItem
  number: number
  name: string
  question: string
  raw: string
  waiting: boolean
  request: EvidenceRequest | null
  records: RecordView[]
  /** An item answered against attached documents, not a typed population. */
  single: { answer: string; outcome: string; quotes: RecordView['quotes']; state: DocTestDispositionState } | null
  noun: string
  nounOne: string
  fail: number
  unclear: number
  total: number
  open: number
}

function quotesOf(refs: EvidenceRef[], title: string) {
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
    return {
      key: row.key,
      name: (identifier && row.values[identifier]) || title,
      row,
      quotes: quotesOf(row.evidence_refs ?? [], (identifier && row.values[identifier]) || title),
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
  return {
    item,
    number: index + 1,
    name: humanizeWords(item.label || `Question ${index + 1}`),
    question: plainQuestion(grid?.question || item.question || item.instruction || ''),
    raw: [grid?.question || item.question, item.instruction].filter(Boolean).join('\n\n'),
    waiting,
    request: props.requests.find(request => request.item_id === item.id)
      ?? props.requests.find(request => !request.item_id) ?? null,
    records,
    single,
    noun: documentNoun(docType, 2),
    nounOne: documentNoun(docType, 1),
    fail: outcomes.filter(outcome => outcome === 'exception').length,
    unclear: outcomes.filter(outcome => outcome === 'needs_manual_check').length,
    total: outcomes.length,
    open: states.filter(state => !state || state === 'pending').length,
  }
}))

function questionResult(q: QuestionView): { main: string; sub: string; tone: string } {
  if (q.waiting) return { main: 'Waiting for evidence', sub: '', tone: 'warn' }
  if (!q.total) return { main: 'Not run', sub: '', tone: 'open' }
  const sub = q.open ? `${q.open} to rule` : 'all ruled'
  if (q.fail) return { main: q.total === 1 ? 'Fails' : `${q.fail} of ${q.total} fail`, sub, tone: 'bad' }
  if (q.unclear) return { main: q.total === 1 ? 'Unclear' : `${q.unclear} of ${q.total} unclear`, sub, tone: 'warn' }
  return { main: q.total === 1 ? 'Passes' : `All ${q.total} pass`, sub, tone: 'ok' }
}

const allWaiting = computed(() => !isCycle.value && questions.value.length > 0 && questions.value.every(q => q.waiting))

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

/** A role's document type in a sentence, acronyms kept: `the FX contract`. */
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

/** The two values a comparison set side by side, and how far apart numbers are. */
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
    if (c.differs.length) return { main: 'Differs', sub: sides.gap || 'a different value', tone: 'bad' }
    if (c.unread) return { main: 'Couldn’t read', sub: 'a value could not be read', tone: 'warn' }
    if (c.missing) return { main: 'No document', sub: 'one side is missing', tone: 'warn' }
    return { main: 'Agrees', sub: sides.left, tone: 'ok' }
  }
  if (c.differs.length) return { main: `${c.differs.length} of ${c.total} differ`, sub: '', tone: 'bad' }
  if (c.unread || c.missing) return { main: `${c.unread + c.missing} of ${c.total} unread`, sub: '', tone: 'warn' }
  return { main: `All ${c.total} agree`, sub: '', tone: 'ok' }
}

/** The comparisons outside the test's own requirement, in one line. */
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

function dealRuling(itemId: string) {
  return deals.value.find(row => row.item_id === itemId)?.disposition_state ?? 'pending'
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
  if (!answered.length) return { text: 'Not run yet', tone: 'open' }
  const failing = new Set<string>()
  const all = new Set<string>()
  for (const q of answered) {
    if (q.single) {
      all.add(q.item.id)
      if (q.single.outcome === 'exception') failing.add(q.item.id)
      continue
    }
    for (const record of q.records) {
      all.add(record.key)
      if (record.row.outcome === 'exception') failing.add(record.key)
    }
  }
  const noun = answered[0].records.length ? answered[0].noun : 'questions'
  return failing.size
    ? { text: `${failing.size} of ${all.size} ${noun} fail`, tone: 'bad' }
    : { text: `None of the ${all.size} ${noun} fail`, tone: 'ok' }
})

const sourceLine = computed(() => {
  if (isCycle.value) {
    return 'The AI read each document into its fields, citing the page. The comparisons ran on this machine, field against field: the AI does not decide a match.'
  }
  const answered = questions.value.filter(q => q.total)
  const count = questions.value.length
  if (!answered.length) {
    return `The AI will answer ${count === 1 ? 'this question' : `these ${count} questions`} from the documents, quoting the line each answer rests on.`
  }
  const noun = answered[0].records.length ? `${answered[0].total} ${answered[0].total === 1 ? answered[0].nounOne : answered[0].noun}` : 'the documents'
  return `The AI read ${noun} and answered for each, quoting the line it relied on. You rule on every answer.`
})

const opened = ref<Set<string>>(new Set())
const rawShown = ref<Set<string>>(new Set())
// Open what needs a person first: the first question or comparison with an
// answer to rule, so the page lands on the evidence rather than on a list.
watch(() => [props.test.id, questions.value.length, comparisons.value.length], () => {
  if (opened.value.size) return
  const first = isCycle.value
    ? comparisons.value.find(c => c.differs.length)?.key
    : questions.value.find(q => q.open && (q.fail || q.unclear))?.item.id ?? questions.value.find(q => q.waiting)?.item.id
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
  // Explaining away an exception is the ruling that clears it, so it asks why.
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
    .map(record => ({ key: record.key, state: agreeingRuling(record.row.outcome) }))
  if (entries.length) void ruleRecords(q.item.id, entries)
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
function ruleSingle(q: QuestionView, state: DocTestDispositionState) {
  void ruleItem(q.item.id, q.single?.state === state ? 'pending' : state)
}
function ruleDeal(itemId: string, state: 'confirmed' | 'exception') {
  void ruleItem(itemId, dealRuling(itemId) === state ? 'pending' : state)
}
const DEAL_RULINGS = [
  { value: 'exception' as const, label: 'Exception', tone: 'bad' },
  { value: 'confirmed' as const, label: 'Explained', tone: 'ok' },
]

/* ---- Conclusion ------------------------------------------------------------- */

const ruling = computed(() => {
  if (isCycle.value) {
    const tested = deals.value.filter(row => !['not_run', 'stale'].includes(row.evaluation_state))
    return {
      total: tested.length,
      ruled: tested.filter(row => row.disposition_state !== 'pending').length,
      exceptions: tested.filter(row => row.disposition_state === 'exception' || (row.disposition_state === 'pending' && row.evaluation_state === 'failed')).length,
      noun: 'deal',
    }
  }
  let total = 0
  let ruled = 0
  let exceptions = 0
  for (const q of questions.value) {
    if (q.single) {
      total += 1
      if (q.single.state !== 'pending') ruled += 1
      if (q.single.state === 'exception' || (q.single.state === 'pending' && q.single.outcome === 'exception')) exceptions += 1
      continue
    }
    for (const record of q.records) {
      total += 1
      if (record.row.disposition !== 'pending') ruled += 1
      if (record.row.disposition === 'exception' || (record.row.disposition === 'pending' && record.row.outcome === 'exception')) exceptions += 1
    }
  }
  return { total, ruled, exceptions, noun: 'answer' }
})
const unruled = computed(() => ruling.value.total - ruling.value.ruled)
const suggested = computed<ControlConclusion>(() => (ruling.value.exceptions ? 'ineffective' : 'effective'))
function conclusionLabel(value: string) {
  return CONTROL_CONCLUSIONS.find(item => item.value === value)?.label ?? value
}
const filed = computed(() => {
  const value = props.test.control_conclusion
  if (!value || value === 'no_conclusion') return null
  return { value, label: conclusionLabel(value), by: props.test.control_conclusion_source === 'agent' ? 'ai' : 'you' }
})

const changePanel = ref<InstanceType<typeof Popover> | null>(null)
const draftConclusion = ref<ControlConclusion>('no_conclusion')
const draftScope = ref('')
function openChange(event: Event) {
  draftConclusion.value = props.test.control_conclusion ?? 'no_conclusion'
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
function conclude() {
  emit('saveConclusion', { control_conclusion: suggested.value })
}
const showConclude = computed(() =>
  !allWaiting.value && ruling.value.total > 0
  && !(filed.value?.by === 'you' && filed.value.value === suggested.value))
</script>

<template>
  <section class="view" :aria-label="test.title">
    <header class="view-head">
      <div class="view-copy">
        <h2>{{ test.title }}</h2>
        <button v-if="test.rcm_id" type="button" class="quiet-link" @click="emit('openRcm', test.rcm_id)">
          For risk {{ test.rcm_id }} <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
        </button>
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
    </header>

    <div class="view-body">
      <!-- 1. What was tested, against what, and how much of it -->
      <section class="part" aria-label="What was tested">
        <p class="part-label">What was tested</p>
        <p v-if="test.objective" class="objective">{{ test.objective }}</p>
        <p v-if="criteria" class="against">
          Against
          <button v-if="criteria.documentId" type="button" class="link" @click="emit('openDocument', criteria.documentId!)">{{ criteria.label }}</button>
          <template v-else>{{ criteria.label }}</template>
        </p>
        <p v-if="coverageLine" class="coverage">
          <i class="aw-icon aw-icon-info" aria-hidden="true" />
          <span>{{ coverageLine }}</span>
        </p>
      </section>

      <!-- 2. The questions or comparisons, each with its result -->
      <section class="part" :aria-label="isCycle ? 'Comparisons' : 'Questions'">
        <p class="part-label">{{ isCycle ? 'Comparisons' : test.items.length === 1 ? 'Question' : 'Questions' }}</p>
        <p class="headline" :data-tone="headline.tone">{{ headline.text }}</p>
        <p v-if="!allWaiting" class="source-line">
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
          <span>{{ sourceLine }}</span>
        </p>
        <p v-if="isCycle && chain.length" class="chain">
          <template v-for="(doc, index) in chain" :key="doc">
            <span v-if="index" aria-hidden="true">→</span>
            <span class="doc">{{ doc }}</span>
          </template>
        </p>

        <p v-if="loading && !questions.some(q => q.total) && !deals.length" class="muted">Loading the answers…</p>

        <!-- Questions -->
        <ol v-if="!isCycle" class="rows">
          <li v-for="q in questions" :key="q.item.id" class="entry" :data-tone="questionResult(q).tone">
            <button type="button" class="entry-head" :aria-expanded="opened.has(q.item.id)" @click="toggleOpen(q.item.id)">
              <span class="no aw-figure">{{ q.number }}</span>
              <span class="entry-text">
                <span class="entry-name">{{ q.name }}</span>
                <span v-if="q.question" class="entry-desc">{{ q.question }}</span>
              </span>
              <span class="entry-result">
                <b :data-tone="questionResult(q).tone">
                  <i v-if="q.waiting" class="aw-icon aw-icon-hourglass" aria-hidden="true" />
                  {{ questionResult(q).main }}
                </b>
                <small v-if="questionResult(q).sub">{{ questionResult(q).sub }}</small>
              </span>
              <i class="aw-icon chevron" :class="opened.has(q.item.id) ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
            </button>

            <div v-if="opened.has(q.item.id)" class="entry-body">
              <!-- Waiting: what the AI needs, and the two ways forward -->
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
                  <Button label="Attach a document" icon="aw-icon aw-icon-paperclip" size="small" :disabled="busy" @click="emit('openItem', q.item.id)" />
                  <span class="muted">Or <button type="button" class="link" @click="emit('redraft')">let the AI rewrite the test</button> to answer from what the engagement holds.</span>
                </span>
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
                <button v-for="quote in q.single.quotes" :key="quote.text" type="button" class="quote" @click="emit('openDocument', quote.documentId)">
                  <q>{{ quote.text }}</q><span class="where">{{ quote.where }}</span>
                </button>
              </article>

              <!-- One answer per record of a population -->
              <template v-else>
                <div v-if="q.open && q.records.length > 1" class="bulk">
                  <span class="muted">{{ q.open }} of {{ q.total }} not yet ruled.</span>
                  <button type="button" class="link" :disabled="busy || saving === q.item.id" @click="agreeWithAll(q)">
                    Agree with the AI on all {{ q.open }}
                  </button>
                </div>
                <article v-for="record in q.records" :key="record.key" class="record" :data-state="record.row.disposition" :data-outcome="record.row.outcome">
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
                  <button v-for="quote in record.quotes" :key="quote.text" type="button" class="quote" @click="emit('openDocument', quote.documentId)">
                    <q>{{ quote.text }}</q><span class="where">{{ quote.where }}</span>
                  </button>
                  <p v-if="record.row.disposition_note && noting !== record.key" class="ruling-note">“{{ record.row.disposition_note }}”</p>
                  <form v-if="noting === record.key" class="note-form" @submit.prevent="commitNote(q.item.id, record.key)">
                    <label>
                      Why this is explained, not a control failure <span class="optional">(optional)</span>
                      <textarea v-model="note" rows="2" />
                    </label>
                    <span class="note-actions">
                      <button type="submit" class="link">Rule explained</button>
                      <button type="button" class="link" @click="noting = null">Cancel</button>
                    </span>
                  </form>
                </article>
              </template>

              <span v-if="!q.waiting" class="entry-links">
                <button v-if="q.raw" type="button" class="link quiet" :aria-expanded="rawShown.has(q.item.id)" @click="toggleRaw(q.item.id)">
                  {{ rawShown.has(q.item.id) ? 'Hide the question as the AI was given it' : 'Show the question as the AI was given it' }}
                </button>
                <button type="button" class="link quiet" @click="emit('openItem', q.item.id)">Open the full record</button>
              </span>
              <pre v-if="rawShown.has(q.item.id)" class="raw">{{ q.raw }}</pre>
            </div>
          </li>
        </ol>

        <!-- Comparisons -->
        <ol v-else class="rows">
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
                v-for="deal in (c.differs.length ? deals.filter(row => c.differs.includes(row.item_id)) : deals)"
                :key="deal.item_id"
                class="record"
                :data-state="deal.disposition_state"
              >
                <div class="record-head">
                  <b v-if="deals.length > 1 || c.differs.length" class="record-name aw-figure">{{ deal.label }}</b>
                  <span class="grow" />
                  <template v-if="c.differs.includes(deal.item_id)">
                    <span class="muted small">Ruling on {{ dealNounOne }} {{ deal.label }}</span>
                    <span class="rulings" role="group" :aria-label="`Your ruling on ${deal.label}`">
                      <button
                        v-for="option in DEAL_RULINGS"
                        :key="option.value"
                        type="button"
                        :data-tone="option.tone"
                        :aria-pressed="deal.disposition_state === option.value"
                        :disabled="busy || saving === deal.item_id"
                        @click="ruleDeal(deal.item_id, option.value)"
                      >{{ option.label }}</button>
                    </span>
                  </template>
                </div>
                <div class="compare" :data-verdict="cellSides(deal.item_id, c.key).verdict">
                  <span class="side"><small>{{ c.left }}</small><b>{{ cellSides(deal.item_id, c.key).left }}</b></span>
                  <span class="sign" :aria-label="cellSides(deal.item_id, c.key).verdict === 'match' ? 'equals' : 'does not equal'">
                    {{ cellSides(deal.item_id, c.key).verdict === 'match' ? '=' : '≠' }}
                  </span>
                  <span class="side"><small>{{ c.right }}</small><b>{{ cellSides(deal.item_id, c.key).right }}</b></span>
                </div>
              </article>
            </div>
          </li>
        </ol>
        <p v-if="isCycle && otherComparisons" class="others">
          {{ otherComparisons }}
          <button type="button" class="link" @click="emit('openCycleGrid')">See them all</button>
        </p>
      </section>
    </div>

    <!-- 3. The conclusion -->
    <footer class="decision">
      <div class="decision-copy">
        <p class="decision-label">
          Conclusion<span v-if="ruling.total" class="decision-count aw-figure">{{ ruling.ruled }} of {{ ruling.total }} {{ ruling.noun }}{{ ruling.total === 1 ? '' : 's' }} ruled</span>
        </p>
        <p class="decision-state">
          <template v-if="filed?.by === 'you'">
            <i class="aw-icon aw-icon-circle-check ok" aria-hidden="true" />Concluded <b>{{ filed.label }}</b> by you
          </template>
          <template v-else-if="filed?.by === 'ai'">
            <i class="aw-icon aw-icon-sparkles ai" aria-hidden="true" />The AI concluded <b>{{ filed.label }}</b> · not yet reviewed by you
          </template>
          <template v-else-if="allWaiting">Nothing to rule yet: the test has not run.</template>
          <template v-else-if="ruling.total">
            <i v-if="!isCycle" class="aw-icon aw-icon-sparkles ai" aria-hidden="true" />{{ isCycle ? 'The comparisons read as' : 'AI suggests' }}
            <b :data-tone="suggested">{{ conclusionLabel(suggested) }}</b> · not yet concluded by you
          </template>
          <template v-else>Not run yet.</template>
        </p>
        <p v-if="filed && filed.value === 'effective' && ruling.exceptions" class="decision-warn">
          <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
          Concluded Effective, but {{ ruling.exceptions }} {{ ruling.exceptions === 1 ? 'answer stands' : 'answers stand' }} as an exception.
        </p>
      </div>
      <span class="decision-actions">
        <span v-if="showConclude && unruled" class="decision-hint">Rule each {{ ruling.noun }} to conclude</span>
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
          :label="allWaiting ? 'Conclude with a scope limitation…' : 'Change'"
          :icon="allWaiting ? undefined : 'aw-icon aw-icon-chevron-down'"
          iconPos="right"
          size="small"
          outlined
          severity="secondary"
          aria-haspopup="true"
          @click="openChange"
        />
        <Button
          v-if="showConclude"
          :label="`Conclude ${conclusionLabel(suggested)}`"
          icon="aw-icon aw-icon-check"
          size="small"
          :disabled="busy || unruled > 0"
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
.quiet-link { display: inline-flex; align-items: center; gap: .25rem; align-self: flex-start; padding: 0; border: 0; background: none; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); cursor: pointer; }
.quiet-link:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.quiet-link .aw-icon { font-size: var(--aw-text-2xs); }
.view-body { flex: 1; min-height: 0; overflow-y: auto; padding: .75rem 1.375rem 1.25rem; display: flex; flex-direction: column; gap: 1.375rem; }

.part { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
.part-label { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.objective { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-base); line-height: 1.55; }
.against { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.coverage { display: flex; gap: .5rem; margin: 0; max-width: var(--aw-measure); padding: .5rem .75rem; border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); line-height: 1.5; }
.coverage .aw-icon { flex: none; margin-top: .2rem; font-size: var(--aw-text-xs); }

.headline { margin: -.25rem 0 0; font-size: var(--aw-text-xl); font-weight: 600; line-height: 1.25; color: var(--aw-ink-strong); }
.headline[data-tone='bad'] { color: var(--aw-danger); }
.headline[data-tone='ok'] { color: var(--aw-ok); }
.headline[data-tone='warn'] { color: var(--aw-warn-ink); }
.source-line { display: flex; gap: .4rem; margin: -.25rem 0 0; max-width: var(--aw-measure); color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.5; }
.source-line .aw-icon { flex: none; margin-top: .2rem; color: var(--aw-accent); font-size: var(--aw-text-sm); }
.chain { display: flex; flex-wrap: wrap; align-items: center; gap: .375rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.doc { padding: .15rem .55rem; border-radius: var(--aw-radius-control); background: var(--aw-raised); color: var(--aw-ink); }
.muted { color: var(--aw-muted); font-size: var(--aw-text-sm); }
.small { font-size: var(--aw-text-xs); }

.rows { display: flex; flex-direction: column; margin: .25rem 0 0; padding: 0; list-style: none; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); overflow: hidden; }
.entry + .entry { border-top: 1px solid var(--aw-border); }
.entry-head {
  display: grid; grid-template-columns: 1.375rem minmax(0, 1fr) minmax(7rem, auto) 1rem; align-items: center; gap: .875rem;
  width: 100%; padding: .75rem .875rem; border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.entry-head:hover { background: var(--aw-raised); }
.entry-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.no { display: grid; place-items: center; width: 1.375rem; height: 1.375rem; border-radius: 6px; background: var(--aw-raised); color: var(--aw-ink-soft); font-size: var(--aw-text-2xs); }
.entry-text { display: flex; flex-direction: column; gap: .15rem; min-width: 0; }
.entry-name { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.35; }
.entry-desc { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
.entry-result { display: flex; flex-direction: column; align-items: flex-end; gap: .1rem; text-align: right; }
.entry-result b { display: inline-flex; align-items: center; gap: .3rem; font-size: var(--aw-text-sm); font-weight: 600; white-space: nowrap; color: var(--aw-ink); }
.entry-result b[data-tone='bad'] { color: var(--aw-danger); }
.entry-result b[data-tone='ok'] { color: var(--aw-ok); }
.entry-result b[data-tone='warn'] { color: var(--aw-warn-ink); }
.entry-result b[data-tone='open'] { color: var(--aw-muted); }
.entry-result small { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.entry-body { display: flex; flex-direction: column; gap: .625rem; padding: 0 .875rem .875rem 3.125rem; min-width: 0; }

.record { display: flex; flex-direction: column; gap: .45rem; min-width: 0; padding: .625rem .75rem; border: 1px solid var(--aw-border); border-left: 3px solid var(--aw-border-strong); border-radius: var(--aw-radius-control); }
.record[data-state='exception'] { border-left-color: var(--aw-danger); }
.record[data-state='confirmed'] { border-left-color: var(--aw-ok); }
.record[data-state='needs_review'] { border-left-color: var(--aw-warn); }
.record-head { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
.record-name { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); }
.grow { flex: 1; }
.answer { padding: .05rem .5rem; border-radius: 999px; font-size: var(--aw-text-xs); font-weight: 600; }
.answer[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.answer[data-tone='ok'] { background: var(--aw-ok-soft); color: var(--aw-ok); }
.answer[data-tone='warn'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.answer-text { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.5; }
.quote {
  display: flex; align-items: baseline; gap: .75rem; width: 100%;
  padding: .35rem .6rem; border: 0; border-radius: var(--aw-radius-control); background: var(--aw-raised);
  color: var(--aw-ink); font: inherit; font-size: var(--aw-text-xs); text-align: left; cursor: pointer;
}
.quote:hover .where { text-decoration: underline; }
.quote q { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.where { flex: none; color: var(--aw-teal); font-weight: 600; white-space: nowrap; }
.ruling-note { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.bulk { display: flex; flex-wrap: wrap; align-items: baseline; gap: .5rem; }

.rulings { display: inline-flex; flex: none; overflow: hidden; border: 1px solid var(--aw-border-strong); border-radius: var(--aw-radius-control); background: var(--aw-panel); }
.rulings button { padding: .25rem .6rem; border: 0; background: none; font: inherit; font-size: var(--aw-text-xs); font-weight: 600; white-space: nowrap; cursor: pointer; }
.rulings button + button { border-left: 1px solid var(--aw-border-strong); }
.rulings button[data-tone='ok'] { color: var(--aw-ok); }
.rulings button[data-tone='bad'] { color: var(--aw-danger); }
.rulings button[data-tone='warn'] { color: var(--aw-warn-ink); }
.rulings button:hover:not(:disabled) { background: var(--aw-raised); }
.rulings button:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.rulings button:disabled { opacity: .5; cursor: not-allowed; }
.rulings button[aria-pressed='true'][data-tone='ok'] { background: var(--aw-ok-soft); }
.rulings button[aria-pressed='true'][data-tone='bad'] { background: var(--aw-danger-soft); }
.rulings button[aria-pressed='true'][data-tone='warn'] { background: var(--aw-warn-soft); }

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
.obtain p { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.55; }
.waiting-actions { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem; margin-left: 1.5rem; }

.compare { display: grid; grid-template-columns: minmax(0, 1fr) 2.25rem minmax(0, 1fr); border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); overflow: hidden; }
.side { display: flex; flex-direction: column; gap: .15rem; padding: .5rem .75rem; min-width: 0; }
.side small { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.side b { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; overflow-wrap: anywhere; }
.sign { display: grid; place-items: center; font-weight: 700; color: var(--aw-ok); background: var(--aw-ok-soft); }
.compare:not([data-verdict='match']) .sign { color: var(--aw-danger-ink); background: var(--aw-danger-soft); }
.others { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }

.entry-links { display: flex; flex-wrap: wrap; gap: 1rem; }
.raw { margin: 0; padding: .625rem .75rem; max-height: 16rem; overflow: auto; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas); color: var(--aw-ink); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); line-height: 1.6; white-space: pre-wrap; }
.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); text-decoration: underline; cursor: pointer; text-align: left; }
.link.quiet { font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }
.link[disabled] { color: var(--aw-muted); cursor: default; text-decoration: none; }

.decision { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .625rem; padding: .75rem 1.375rem; border-top: 1px solid var(--aw-border); background: var(--aw-canvas); }
.decision-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1 1 20rem; min-width: 0; }
.decision-label { display: flex; align-items: baseline; gap: .625rem; margin: 0 0 .125rem; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.decision-count { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 500; letter-spacing: 0; text-transform: none; }
.decision-state { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.45; }
.decision-state b { color: var(--aw-ink-strong); font-weight: 600; }
.decision-state b[data-tone='ineffective'] { color: var(--aw-danger); }
.decision-state .aw-icon { margin-right: .35rem; vertical-align: -.1em; font-size: var(--aw-text-sm); }
.decision-state .ai { color: var(--aw-accent); }
.decision-state .ok { color: var(--aw-ok); }
.decision-warn { display: flex; align-items: center; gap: .35rem; margin: 0; color: var(--aw-danger); font-size: var(--aw-text-xs); font-weight: 600; }
.decision-actions { display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: .5rem; margin-left: auto; }
.decision-hint { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.finding-flag { display: inline-flex; align-items: center; gap: .3rem; padding: .2rem .55rem; border: 1px solid var(--aw-border-strong); border-radius: 999px; background: var(--aw-panel); color: var(--aw-ink); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer; }
.finding-flag .aw-icon { color: var(--aw-danger); }
.change-form { display: flex; flex-direction: column; gap: .6rem; min-width: 18rem; max-width: 24rem; }
.change-form label { display: flex; flex-direction: column; gap: .3rem; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 600; }

@container master-detail-content (max-width: 34rem) {
  .entry-head { grid-template-columns: 1.375rem minmax(0, 1fr) 1rem; }
  .entry-result { grid-column: 2; grid-row: 2; align-items: flex-start; text-align: left; }
  .entry-body { padding-left: .875rem; }
}
</style>
