<script setup lang="ts">
import { snapshot } from '../workspaceReads'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { DOCX_RENDER_OPTIONS, sanitizeRenderedDocx } from './ui/docxSanitize'
import { useRoute, useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import type { MenuItem } from 'primevue/menuitem'
import { api } from '../api'
import { TERMINAL_STATUSES, useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import { useSession } from '../composables/useSession'
import { useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import type { AIActivityEvent, AgentRun, AuditDocument, DocumentAnalysisCitation, DocumentAnalysisDetail, DocumentCategory, DocumentHighlightItem, DocumentHighlightsPayload, DocumentIndexingStatus, DocumentNoteMarker, DocumentPage, DocumentSearchResult, DocumentVocabulary, WorkspaceSummary } from '../types'
import MarkdownEditor from './MarkdownEditor.vue'
import MarkdownView from './MarkdownView.vue'
import UiEmptyState from './ui/UiEmptyState.vue'
import UiFileRow from './ui/UiFileRow.vue'
import UiFileGrid from './ui/UiFileGrid.vue'
import UiFileTile from './ui/UiFileTile.vue'
import UiOverflowMenu from './ui/UiOverflowMenu.vue'
import UiViewModeToggle from './ui/UiViewModeToggle.vue'
import DocumentTypeReview from './documents/DocumentTypeReview.vue'
import { findPassages } from './documents/documentFind'
import DocumentControls from './documents/DocumentControls.vue'
import { useDocumentViewport } from './documents/useDocumentViewport'
import PdfHighlightViewer from './documents/PdfHighlightViewer.vue'
import StructuredEvidenceSheet from './documents/StructuredEvidenceSheet.vue'
import VisionSettingsDrawer from './shell/VisionSettingsDrawer.vue'
import { annotateDocxContainer, type DocxAnnotationResult, type DocxNoteInput } from './documents/docxAnnotations'
import FileBadge from './documents/FileBadge.vue'
import { chipCitationsInMarkdown, citeIdsFromHref, citedIds, splitCitations } from './documents/citationMarkers'
import { documentStatus } from '../composables/documentStatus'
import {
  DOCUMENT_QUEUES, documentLabel, documentMeta, documentTone, documentsStatus, filterDocuments, isAnalysed, isModelTyped,
  isReviewed, needsReview,
} from './documents/documentsStatus'
import type { DocumentsFilter } from './documents/documentsStatus'
import { plural, sentenceCase } from '../format'

const props = defineProps<{
  workspace: WorkspaceSummary
  browser?: { search: string; view: 'grid' | 'list'; scope: string }
}>()
const emit = defineEmits<{ changed: []; 'import-requested': [] }>()
const toast = useToast()
const confirm = useConfirm()
const route = useRoute()
const router = useRouter()
const nav = useWorkspaceNav()
/**
 * An annual audit plan shows this same page. It has no workbench route to
 * navigate to, so the open document lives in the plan page's own query.
 * Plans share narrative readings. Evidence schemas belong to engagements.
 */
const isPlan = computed(() => props.workspace.kind === 'audit_plan')
function goToDocuments(state: { doc?: string; page?: number }, mode: 'push' | 'replace' = 'replace') {
  if (props.browser) return nav[mode]('files', { scope: props.browser.scope, ...state })
  if (!isPlan.value) return nav[mode]('documents', state)
  const query = { ...route.query, doc: state.doc || undefined, page: state.doc && state.page ? String(state.page) : undefined }
  return router[mode]({ query })
}
const assistantChat = useAssistantChat(props.workspace.id)
const agent = useAgentRun(props.workspace.id)

const inventory = snapshot<{ items: AuditDocument[] }>(`/api/workspaces/${props.workspace.id}/documents`)
const documents = ref<AuditDocument[]>(inventory?.items ?? [])
const selectedId = ref('')
const previewPages = ref<DocumentPage[]>([])
const currentPage = ref(1)
/**
 * The page is three panes — the list, the original, and what was read from it
 * — because reviewing a reading means looking at the source while you do. The
 * reading used to be a tab *instead of* the original, so checking one claim
 * against its page was a round trip between two tabs.
 *
 * `readingTab` is which face of the reading is showing. `pane` only matters
 * when the page is too narrow for three columns (the assistant open beside it,
 * a laptop): the original and the reading then share one column, and this is
 * which of them it holds.
 */
const readingTab = ref<'reading' | 'notes' | 'activity'>('reading')
const pane = ref<'original' | 'reading'>('original')
const editingReading = ref(false)
const search = ref('')
const statusFilter = ref<DocumentsFilter[]>([])
const groupBy = ref<'type' | 'folder' | 'status'>('type')
const indexView = ref<'grid' | 'list'>('grid')
const collapsedGroups = ref<Set<string>>(new Set())
const sourceView = ref<'annotated' | 'original' | 'text' | 'fields'>('original')
const highlights = ref<DocumentHighlightsPayload | null>(null)
const hoveredHighlightKey = ref<string | null>(null)
const selectedHighlightKey = ref<string | null>(null)
const activeHighlightKey = computed(() => hoveredHighlightKey.value || selectedHighlightKey.value)
const activeNoteKey = ref<string | null>(null)
const activeDocxCitationId = ref<string | null>(null)
const pdfShowFields = ref(true)
const pdfShowNotes = ref(true)
const docxShowCitations = ref(false)
const docxShowNotes = ref(true)
const docxAnnotations = ref<DocxAnnotationResult | null>(null)
const readingBodyRef = ref<HTMLElement | null>(null)
const docxContainer = ref<HTMLElement | null>(null)
const docxLoading = ref(false)
const busy = ref(false)
const classificationBusy = ref(false)
const activity = ref<AIActivityEvent[]>([])
const analysis = ref<DocumentAnalysisDetail | null>(null)
const summaryEditor = ref<InstanceType<typeof MarkdownEditor> | null>(null)
const notesEditor = ref<InstanceType<typeof MarkdownEditor> | null>(null)
function flushEditors() {
  summaryDraft.value = summaryEditor.value?.snapshot?.() ?? summaryDraft.value
  notesDraft.value = notesEditor.value?.snapshot?.() ?? notesDraft.value
}
const summaryDraft = ref('')
const notesDraft = ref('')
const dirtyReading = computed(() => Boolean(analysis.value) && (
  summaryDraft.value !== (analysis.value?.effective?.summary_markdown || '')
  || notesDraft.value !== (analysis.value?.effective?.audit_notes_markdown || '')
))
const readingChanged = ref(false)
// While the viewer stays mounted, switching between files keeps each draft
// with the revision it was written against.
const drafts = new Map<string, {
  summary: string
  notes: string
  reviewRevision: number
  readingId?: string
  editing: boolean
  tab: typeof readingTab.value
}>()
function discardDraft() {
  // Retire both editors before the reload. Their pending change notifications
  // and snapshots belong to the discarded draft.
  readingTab.value = 'reading'
  summaryDraft.value = analysis.value?.effective?.summary_markdown || ''
  notesDraft.value = analysis.value?.effective?.audit_notes_markdown || ''
  editingReading.value = false
  void nextTick(loadDetail)
}
const analysisBusy = ref(false)
const compareCandidate = ref(false)
/** The vocabulary's field table, behind the count that names it. */
const fieldsOpen = ref(false)
// The classification's rationale stays folded until asked for.
const whyOpen = ref(false)
const fullVisualCoverage = ref(false)
const session = useSession()
// Single-user installations run as an administrator, so this is transparent
// locally and only bites once real accounts exist.
const canConfigureVision = computed(
  () => session.state.singleUser || session.state.user?.is_admin === true,
)
const visionSettingsOpen = ref(false)
const sourceSearch = ref('')
const searchResults = ref<DocumentSearchResult[]>([])
const sourceResults = ref<DocumentSearchResult[]>([])
const searchedIndex = ref(false)
const matchIndex = ref(-1)
const matches = computed(() => findPassages(previewPages.value, sourceSearch.value))
const activeMatch = computed(() => {
  const match = matches.value[matchIndex.value]
  return match?.page === currentPage.value && showTextView.value ? match : null
})
let searchSeq = 0
watch(sourceSearch, () => {
  searchSeq++
  searchBusy.value = false
  searchedIndex.value = false
  sourceResults.value = []
  matchIndex.value = -1
}, { flush: 'sync' })
async function stepMatch(direction: number) {
  const hits = matches.value
  if (!hits.length) return
  let index = matchIndex.value
  if (index < 0 || hits[index]?.page !== currentPage.value) {
    const first = hits.findIndex(hit => hit.page >= currentPage.value)
    index = first < 0 ? 0 : first
    if (direction < 0) index = (index + hits.length - 1) % hits.length
  } else index = (index + direction + hits.length) % hits.length
  matchIndex.value = index
  currentPage.value = hits[index].page
  sourceView.value = 'text'
  sourceResults.value = []
  searchedIndex.value = false
  await nextTick()
  viewport.value?.querySelector('mark')?.scrollIntoView({ block: 'center' })
}
function findNext(event: KeyboardEvent) {
  if (!sourceSearch.value.trim() || event.isComposing) return
  if (matches.value.length && !isImage.value) void stepMatch(event.shiftKey ? -1 : 1)
  else if (selected.value) void runContentSearch([selected.value.id])
}
const searchBusy = ref(false)
const indexingStatus = ref<DocumentIndexingStatus | null>(null)
let indexingTimer: number | undefined
let indexingPollRunning = false
let unsubscribeWorkspaceChanged: (() => void) | undefined

// What the engagement holds a document as. Ordered planning-first so the
// picker reads as the partition it is, with evidence — the one value that puts
// a document under a field schema — last.
const categories: DocumentCategory[] = ['regulation', 'policy', 'minutes', 'background', 'evidence']
const documentCategoryOptions = categories.map(value => ({ value, label: sentenceCase(value) }))
/** `fx_contract` -> `fx contract`; `local.broker_note` -> `broker note`. */
function documentTypeLabel(value: string): string {
  return value.replace(/^local\./, '').replace(/_/g, ' ')
}
const visionAvailable = computed(() => agent.state.status?.vision_configured === true)
const hasStructuredSummary = computed(() =>
  analysis.value?.effective?.summary_origin === 'structured_evidence',
)
const selected = computed(() => documents.value.find(doc => doc.id === selectedId.value) || null)
// Only transaction evidence has a type-level vocabulary to revise. Planning
// material is read as prose and carries no fields for a rule to name.
const isEvidence = computed(() => selected.value?.category === 'evidence')
const planEvidence = computed(() => isPlan.value && isEvidence.value)
const readableDocuments = computed(() => isPlan.value
  ? documents.value.filter(doc => doc.category !== 'evidence')
  : documents.value)

// What each evidence type is read under. Loaded beside the documents because it
// is a property of the *type*, not of the selected document — the comparison
// that matters is between types, and a one-field dealing ticket is only obvious
// next to a thirteen-field payment instruction.
const vocabulary = ref<DocumentVocabulary[]>([])
const vocabularyByType = computed(
  () => new Map(vocabulary.value.map(item => [item.document_type, item])),
)
const selectedVocabulary = computed(() =>
  vocabularyByType.value.get(String(selected.value?.classification?.document_type || '')) || null,
)
const heldFieldBusy = ref<string | null>(null)
const selectedHeldFields = computed(() => selectedVocabulary.value?.schema?.held_fields || [])

function documentTitleById(id: string): string {
  const doc = documents.value.find(item => item.id === id)
  return doc ? (doc.title || doc.source || id) : id
}

async function decideHeldField(fieldName: string, decision: 'accept' | 'reject') {
  const vocab = selectedVocabulary.value
  if (!vocab) return
  heldFieldBusy.value = fieldName
  try {
    await api.post(
      `/api/workspaces/${props.workspace.id}/documents/schemas/${encodeURIComponent(vocab.document_type)}/held-fields/${encodeURIComponent(fieldName)}`,
      { decision },
    )
    await loadVocabulary()
    toast.add({
      severity: 'success',
      summary: decision === 'accept' ? 'Field accepted' : 'Field rejected',
      detail: `'${fieldName}' was ${decision === 'accept' ? 'added to' : 'dismissed from'} the ${vocab.document_type} schema.`,
      life: 3500,
    })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Schema update failed', detail: String(error), life: 5000 })
  } finally {
    heldFieldBusy.value = null
  }
}

async function loadVocabulary() {
  try {
    const payload = await api.get<{ items: DocumentVocabulary[] }>(
      `/api/workspaces/${props.workspace.id}/documents/vocabulary`,
    )
    vocabulary.value = payload.items || []
  } catch {
    // A missing vocabulary is not worth a toast: the rail still lists the
    // documents, and the panel simply does not render.
    vocabulary.value = []
  }
}

/** Why this type cannot carry a rule, in the terms it would be discovered in. */
function thinReason(item: DocumentVocabulary): string {
  if (item.unread_documents.length) {
    return `${plural(item.unread_documents.length, 'document')} unread — schema withheld.`
  }
  if (item.documents_read.length < 2) {
    return 'Only one document read — schema uncorroborated.'
  }
  if (!item.corroborated_fields) {
    return 'No shared fields across documents of this type.'
  }
  if (!item.joinable) {
    return 'No identifier field to join on.'
  }
  return 'Only identifier fields — nothing to test.'
}
/** What the review bar reads its counts from, and what the rows read theirs. */
const documentFacts = computed(() => ({
  vocabulary: vocabulary.value,
  visionAvailable: visionAvailable.value,
}))
const status = computed(() => documentsStatus(documents.value, documentFacts.value))
const typeFilter = ref<string>('')
const scoped = computed(() => statusFilter.value.reduce<AuditDocument[]>(
  (rows, key) => filterDocuments(rows, key, documentFacts.value), documents.value,
))
function matchesTypeFilter(doc: AuditDocument, filter: string): boolean {
  if (!filter) return true
  if (filter === 'unidentified') {
    return doc.category === 'evidence' && (!doc.classification?.document_type || doc.classification.document_type === 'other')
  }
  if (filter.startsWith('category:')) {
    return doc.category === filter.slice('category:'.length)
  }
  if (filter.startsWith('type:')) {
    return doc.classification?.document_type === filter.slice('type:'.length)
  }
  return true
}
const filtered = computed(() => scoped.value.filter(doc => {
  if (!matchesTypeFilter(doc, typeFilter.value)) return false
  const term = (props.browser?.search ?? search.value).trim().toLowerCase()
  return !term || `${doc.title} ${doc.source}`.toLowerCase().includes(term)
}))

interface TypeBucket {
  key: string
  label: string
  count: number
  tone: 'ai' | 'neutral' | 'warn'
}

/** What the AI sorted this folder into: clickable type & category pills. */
const typeBuckets = computed<TypeBucket[]>(() => {
  const evidenceTypes = new Map<string, number>()
  const nonEvidence = new Map<string, number>()
  let needsType = 0
  for (const doc of documents.value) {
    if (!isPlan.value && doc.category === 'evidence') {
      const t = doc.classification?.document_type
      if (!t || t === 'other') needsType += 1
      else evidenceTypes.set(t, (evidenceTypes.get(t) ?? 0) + 1)
    } else if (doc.category) {
      nonEvidence.set(doc.category, (nonEvidence.get(doc.category) ?? 0) + 1)
    }
  }
  const out: TypeBucket[] = [...evidenceTypes.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([type, count]) => ({
      key: `type:${type}`,
      label: sentenceCase(documentTypeLabel(type)),
      count,
      tone: 'ai' as const,
    }))
  for (const cat of categories) {
    if (!isPlan.value && cat === 'evidence') continue
    const count = nonEvidence.get(cat) ?? 0
    if (count > 0) {
      out.push({ key: `category:${cat}`, label: sentenceCase(cat), count, tone: 'neutral' })
    }
  }
  if (needsType > 0) {
    out.push({ key: 'unidentified', label: 'Needs type', count: needsType, tone: 'warn' })
  }
  return out
})

const aiCorpusSummary = computed(() => {
  const total = documents.value.length
  if (!total) return null
  const classified = documents.value.filter(doc =>
    doc.classification?.assigned_by === 'model'
    || doc.classification?.category_assigned_by === 'model',
  ).length
  const reviewed = documents.value.filter(isReviewed).length
  return {
    total,
    classified,
    schemas: vocabulary.value.length,
    reviewed,
  }
})

/**
 * The header is the pipeline: what the AI did to the corpus, step by step, and
 * then what a person did with it. It replaces a count sentence and a separate
 * "AI-classified" pill that said the same corpus twice, and it puts each chore
 * — identify, analyse — beside the step it finishes rather than in a row of
 * buttons with no step to belong to.
 */
const pipeline = computed(() => {
  const analysed = readableDocuments.value.filter(isAnalysed).length
  return {
    total: readableDocuments.value.length,
    classified: aiCorpusSummary.value?.classified ?? 0,
    types: typeBuckets.value.filter(bucket => bucket.key !== 'unidentified').length,
    schemas: vocabulary.value.length,
    analysed,
    reviewed: documents.value.filter(isReviewed).length,
  }
})

/**
 * What each category is *for*, drawn as the rail's section heads. A policy and
 * a voucher used to sit in one list told apart only by a grey group label;
 * they are different kinds of material — the rules, and the transactions
 * tested against them — and the rail now says which is which.
 */
const CATEGORY_META: Record<string, { icon: string; role: string }> = {
  regulation: { icon: 'aw-icon-landmark', role: 'Imposed rules · read for planning' },
  policy: { icon: 'aw-icon-shield', role: 'Own rules · read for planning' },
  minutes: { icon: 'aw-icon-messages-square', role: 'Decisions · read for planning' },
  background: { icon: 'aw-icon-book-open', role: 'Context · read for planning' },
  evidence: { icon: 'aw-icon-receipt', role: 'Transactions · tested in fieldwork' },
}
function categoryMeta(value: string): { icon: string; role: string } {
  if (isPlan.value && value === 'evidence') {
    return { icon: 'aw-icon-receipt', role: 'Excluded from planning readings' }
  }
  return CATEGORY_META[value] ?? { icon: 'aw-icon-file', role: value ? '' : 'Not classified yet' }
}

/**
 * A row's second line. Under a type heading the type is already said, so the
 * row says nothing unless the AI typed it outside the catalogue — then it says
 * what the AI called it, which is the thing an auditor has to decide about.
 */
function rowMeta(doc: AuditDocument, underTypeHeading: boolean): Array<{ text: string; tone?: string }> {
  const cls = doc.classification
  if (cls?.document_type === 'other' && cls.document_type_other) {
    return [{ text: `AI called it “${cls.document_type_other}”`, tone: 'agent' }]
  }
  return underTypeHeading ? [] : documentMeta(doc, documentFacts.value)
}

/**
 * The readiness dot, drawn only where it says something is wrong or under way.
 * Search indexing is a background job the header's chip already reports, so a
 * row indexing for search draws nothing: on a fresh import that dot was on
 * every row and said nothing about any one of them.
 */
function rowTone(doc: AuditDocument): string {
  const tone = documentTone(doc, documentFacts.value)
  // A stale search index is the index's state, not the document's: it was
  // the only reason for nine of fourteen orange dots on the expenses rail.
  if (tone === 'warn' && rowStatus(doc).startsWith('Search index')) return ''
  if (tone === 'warn' || tone === 'bad') return tone
  const working = doc.text_state === 'pending'
    || doc.analysis_run_state === 'queued' || doc.analysis_run_state === 'analyzing'
  return tone === 'info' && working ? 'info' : ''
}
function rowStatus(doc: AuditDocument): string {
  return documentStatus(doc, { visionAvailable: documentFacts.value.visionAvailable }).label
}

/** Unified classification, confidence and AI rationale for the open document. */
const selectedClassification = computed(() => {
  const doc = selected.value
  if (!doc) return null
  const cls = doc.classification
  const docType = cls?.document_type
  const isOther = docType === 'other'
  const assigner = cls?.assigned_by || cls?.category_assigned_by || null
  const confidence = cls?.confidence || cls?.category_confidence || null
  const rationale = (cls?.rationale || cls?.category_rationale || '').trim()
  const category = doc.category ? sentenceCase(doc.category) : ''
  const typeLabel = docType
    ? (isOther && cls?.document_type_other ? sentenceCase(cls.document_type_other) : sentenceCase(documentTypeLabel(docType)))
    : ''
  return {
    assigner,
    isModel: assigner === 'model',
    // The decision itself, large; what it sits under, small.
    primary: typeLabel || category || 'Unclassified',
    secondary: typeLabel ? [category, isOther ? 'not a type in the catalogue' : ''].filter(Boolean).join(' · ') : '',
    confidence,
    confidenceBars: confidence === 'high' ? 3 : confidence === 'medium' ? 2 : confidence === 'low' ? 1 : 0,
    rationale,
    isOther,
  }
})

const planCandidate = computed(() => isPlan.value && selected.value?.planning_candidate_current
  ? analysis.value?.candidate : null)
const planReading = computed(() => isPlan.value && analysis.value?.effective?.reading_profile === 'annual_planning')
const notesTitle = computed(() => planReading.value ? 'Planning implications' : isPlan.value ? 'Notes' : 'Audit notes')
const candidatePassages = ref<DocumentAnalysisCitation[]>([])

// The two readings can use the same marker for different excerpts. Keep the
// preview local to the candidate until its own highlights become active.
function previewCandidateCitation(event: MouseEvent) {
  const link = (event.target as HTMLElement | null)?.closest?.('a')
  const ids = citeIdsFromHref(link?.getAttribute('href'))
  if (!ids) return
  event.preventDefault()
  candidatePassages.value = analysis.value?.candidate?.citations.filter(item => ids.includes(item.id)) ?? []
}
watch(() => analysis.value?.candidate?.id, () => { candidatePassages.value = [] })

/** Parse the AI's audit notes into individual scannable observations for the Reading pane. */
const showAllObservations = ref(false)
const auditObservations = computed<string[]>(() => {
  const raw = (notesDraft.value || '').trim()
  if (!raw) return []
  const lines = raw.split(/\r?\n/)
  const items: string[] = []
  let current = ''
  const flush = () => {
    const cleaned = current.trim().replace(/\*\*/g, '').replace(/\s+/g, ' ')
    if (cleaned) items.push(cleaned)
    current = ''
  }
  for (const rawLine of lines) {
    const line = rawLine.trim()
    if (!line) { flush(); continue }
    if (/^#{1,6}\s+/.test(line)) { flush(); continue }
    if (/^[-*•]\s+/.test(line) || /^\d+\.\s+/.test(line)) {
      flush()
      current = line.replace(/^([-*•]|\d+\.)\s+/, '')
    } else if (current) {
      current += ` ${line}`
    } else {
      current = line
    }
  }
  flush()
  return items
})

/**
 * A reading that found nothing says so in one quiet line. "Nothing on the face
 * of this document was reported as irregular" was drawn as an amber card
 * headed "AI spotted 1 audit observation", counted in a badge and pinned on the
 * page — a clean result dressed as a finding. Only a lone note of that shape
 * is treated so; anything with substance keeps the card.
 */
const QUIET_NOTE = /^(nothing|no)\b[^.]*\b(irregular|exception|issue|concern|anomal)/i
const quietObservation = computed(() => (
  auditObservations.value.length === 1 && (planReading.value
    ? auditObservations.value[0] === 'No specific planning implications identified.'
    : QUIET_NOTE.test(auditObservations.value[0])) ? auditObservations.value[0] : ''
))
const findings = computed(() => (quietObservation.value ? [] : auditObservations.value))
const visibleObservations = computed(() => (
  showAllObservations.value ? findings.value : findings.value.slice(0, 3)
))
const pageNotes = computed(() => (quietObservation.value ? [] : highlights.value?.notes ?? []))

// --- Citations -------------------------------------------------------------
// The prose cites `[ac01-c1]`; the reader gets a `p.N` chip that opens the page,
// and the full list of passages sits folded, by page, below.
const analysisCitations = computed(() => analysis.value?.effective?.citations ?? [])
/** The summary with its citation markers turned into page chips. */
const summaryChipped = computed(() => chipCitationsInMarkdown(
  summaryDraft.value || '_No summary was written._',
  analysisCitations.value,
))
/** Each observation without its markers, and the chips they stood for. */
const observationParts = computed(() => visibleObservations.value.map(text => splitCitations(text, analysisCitations.value)))
const citedInReading = computed(() => citedIds(summaryDraft.value, notesDraft.value))

const sourceScope = ref<'cited' | 'all'>('cited')
/** A reading that cites nothing has no "cited" subset to narrow to. */
const effectiveSourceScope = computed(() => (citedInReading.value.size && sourceScope.value === 'cited' ? 'cited' : 'all'))
const citedCount = computed(() => analysisCitations.value.filter(citation => citedInReading.value.has(citation.id)).length)
const sourceGroups = computed(() => {
  const pool = effectiveSourceScope.value === 'cited'
    ? analysisCitations.value.filter(citation => citedInReading.value.has(citation.id))
    : analysisCitations.value
  const byPage = new Map<number, DocumentAnalysisCitation[]>()
  for (const citation of pool) {
    const held = byPage.get(citation.page)
    if (held) held.push(citation)
    else byPage.set(citation.page, [citation])
  }
  return [...byPage].sort(([a], [b]) => a - b).map(([page, items]) => ({ page, items }))
})

/** One click handler for every chip drawn inside rendered Markdown. */
function onChipClick(event: MouseEvent) {
  const link = (event.target as HTMLElement | null)?.closest?.('a')
  const ids = citeIdsFromHref(link?.getAttribute('href'))
  if (!ids) return
  event.preventDefault()
  void openCitationById(ids[0])
}
function openCitationById(id: string) {
  const citation = analysisCitations.value.find(item => item.id === id)
  return citation ? openCitation(citation) : undefined
}
/** The citation excerpt on one line, full text in the tooltip. */
function citationLine(citation: DocumentAnalysisCitation): string {
  return citation.evidence_kind === 'visual' ? citation.description || 'Visual region' : citation.excerpt || ''
}

const docxNotes = computed<DocxNoteInput[]>(() =>
  findings.value.map((text, index) => ({
    key: `note:${index + 1}`,
    number: index + 1,
    text,
  })),
)

const openDocxNote = computed(() =>
  docxNotes.value.find(note => note.key === activeNoteKey.value) ?? null,
)
const openDocxNoteIndex = computed(() =>
  openDocxNote.value ? docxNotes.value.findIndex(note => note.key === openDocxNote.value!.key) : -1,
)

const structuredFieldCount = computed(() => {
  const records = analysis.value?.effective?.records ?? []
  let total = 0
  for (const record of records) {
    if (Array.isArray(record.fields)) total += record.fields.length
    else total += Object.keys(record).length
  }
  return total
})
/**
 * The filters, as two controls in the rail. The page drew a segmented control,
 * a row of seven type chips and an "AI-assigned only" checkbox above the list —
 * and the list then grouped by the same types the chips counted. Now the rail
 * asks one question, To review or All, and everything narrower (a status that
 * has something in it, or one type) is one menu beside it.
 */
const filterCounts = computed(() => new Map(
  (status.value.filters ?? []).flatMap(group => group.options.map(option => [option.key, option.value] as const)),
))
const reviewOnly = computed(() => statusFilter.value.includes('needs_review'))
function setReviewOnly(on: boolean) {
  statusFilter.value = [
    ...(on ? ['needs_review' as const] : []),
    ...statusFilter.value.filter(key => key !== 'needs_review'),
  ]
}
const refineValue = computed(() => {
  const status = statusFilter.value.find(key => key !== 'needs_review')
  return status ? `status:${status}` : typeFilter.value
})
const refineOptions = computed(() => [
  { label: 'Everything', value: '' },
  ...DOCUMENT_QUEUES
    .filter(option => option.key && option.key !== 'needs_review' && option.key !== 'unidentified'
      && (filterCounts.value.get(option.key) ?? 0) > 0)
    .map(option => ({ label: `${option.label} · ${filterCounts.value.get(option.key)}`, value: `status:${option.key}` })),
  ...typeBuckets.value.map(bucket => ({ label: `${bucket.label} · ${bucket.count}`, value: bucket.key })),
])
function setRefine(value: string | null) {
  const choice = value || ''
  const isStatus = choice.startsWith('status:')
  statusFilter.value = [
    ...(reviewOnly.value ? ['needs_review' as const] : []),
    ...(isStatus ? [choice.slice('status:'.length) as DocumentsFilter] : []),
  ]
  typeFilter.value = isStatus ? '' : choice
}

/**
 * Review walks the list in the order it is drawn. `Mark reviewed and next`
 * lands on the next document after this one that still needs review, wrapping
 * once, so working down a group is one button per document.
 */
const ordered = computed(() => groups.value.flatMap(group => group.sections.flatMap(section => section.items)))
const reviewQueue = computed(() => ordered.value.filter(needsReview))
const nextToReview = computed(() => {
  const list = ordered.value
  const at = list.findIndex(doc => doc.id === selectedId.value)
  const after = [...list.slice(at + 1), ...list.slice(0, Math.max(at, 0))]
  return after.find(doc => needsReview(doc) && doc.id !== selectedId.value) ?? null
})
/**
 * Where the open document sits in the list as drawn, for the reading's own
 * previous / next. It is a position, so it is said as one (`4 of 13`) and no
 * longer as `4 of 13 to review`, which read as a count of what was left.
 */
const orderedAt = computed(() => ordered.value.findIndex(doc => doc.id === selectedId.value))
const listPosition = computed(() => (
  orderedAt.value >= 0 ? `${orderedAt.value + 1} of ${ordered.value.length}` : ''
))
const previousDoc = computed(() => (orderedAt.value > 0 ? ordered.value[orderedAt.value - 1] : null))
const followingDoc = computed(() => (
  orderedAt.value >= 0 && orderedAt.value < ordered.value.length - 1 ? ordered.value[orderedAt.value + 1] : null
))
const leftToReview = computed(() => reviewQueue.value.length)

async function markReviewedAndNext() {
  const next = nextToReview.value
  if (!(await saveAnalysis(true))) return
  if (next) await selectDocument(next.id, 1)
}

/** Who wrote the reading the pane shows, and when — a model reading is marked as one. */
const readingSource = computed(() => {
  const effective = analysis.value?.effective
  if (!effective) return null
  const edited = analysis.value?.review.summary_override != null || analysis.value?.review.audit_notes_override != null
  const at = effective.generated_at ? new Date(effective.generated_at) : null
  const when = at && !Number.isNaN(at.getTime())
    ? at.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
    : ''
  const pages = effective.coverage?.analyzed_pages?.length ?? 0
  return {
    edited,
    meta: [when, pages ? `${plural(pages, 'page')} read` : ''].filter(Boolean).join(' · '),
  }
})

const readingActions = computed<MenuItem[]>(() => {
  const doc = selected.value
  const items: MenuItem[] = []
  if (!doc) return items
  if (!planEvidence.value) items.push(analysis.value?.generated
    ? { label: 'Refresh reading', icon: 'aw-icon aw-icon-refresh-cw', disabled: analysisBusy.value, command: () => void startAnalysis('refresh') }
    : { label: 'Analyse document', icon: 'aw-icon aw-icon-sparkles', disabled: analysisBusy.value, command: () => void startAnalysis('analyze') })
  if (!planEvidence.value && (doc.text_state === 'extracted' || doc.text_state === 'partial')) {
    items.push({
      label: fullVisualCoverage.value ? 'Visual reading: on' : 'Include visual reading',
      icon: fullVisualCoverage.value ? 'aw-icon aw-icon-images' : 'aw-icon aw-icon-file',
      command: () => { fullVisualCoverage.value = !fullVisualCoverage.value },
    })
  }
  if (isEvidence.value && !isPlan.value) {
    items.push({ label: 'Revise schema', icon: 'aw-icon aw-icon-list-checks', disabled: analysisBusy.value, command: () => void startAnalysis('revise_vocabulary') })
  }
  if (isPlan.value ? planCandidate.value : analysis.value?.candidate) {
    items.push({ label: 'Compare reading', icon: 'aw-icon aw-icon-git-compare', command: () => { compareCandidate.value = !compareCandidate.value } })
  }
  if (analysis.value?.review.summary_override != null) {
    items.push({ label: 'Revert summary', icon: 'aw-icon aw-icon-undo-2', command: () => void revertAnalysisField('summary') })
  }
  // The notes editor and the model log used to be tabs beside the reading,
  // which split one document's account three ways. They are places you go to
  // from it, so they are here.
  items.push({ separator: true })
  if (analysis.value?.effective) {
    items.push({ label: notesTitle.value, icon: 'aw-icon aw-icon-pencil', command: () => { readingTab.value = 'notes' } })
  }
  items.push({
    label: activity.value.length ? `Activity (${activity.value.length})` : 'Activity',
    icon: 'aw-icon aw-icon-history',
    command: () => { readingTab.value = 'activity' },
  })
  return items
})

/** The fields heading's second line: where they are, and what they were read against. */
const fieldsContext = computed(() => {
  const effective = analysis.value?.effective
  if (!effective) return ''
  const pages = new Set(effective.citations.map(citation => citation.page))
  if (pages.size === 1) return `Page ${[...pages][0]}`
  if (pages.size > 1) return plural(pages.size, 'page')
  return ''
})

function cancelReadingEdit() {
  summaryDraft.value = analysis.value?.effective?.summary_markdown || ''
  editingReading.value = false
}

async function saveReadingEdit() {
  if (await saveAnalysis(false)) editingReading.value = false
}

const eligibleDocuments = computed(() => readableDocuments.value.filter(document =>
  ['extracted', 'partial', 'image_only'].includes(document.text_state)
  && document.analysis_validity_state !== 'current'
  && !(isPlan.value && document.planning_candidate_current)))

function groupValue(doc: AuditDocument): string {
  if (groupBy.value === 'folder') {
    const path = doc.relative_path || ''
    const cut = path.lastIndexOf('/')
    return cut > 0 ? path.slice(0, cut) : 'Direct uploads'
  }
  return groupBy.value === 'status' ? doc.text_state : doc.category
}

/** Split one group's documents by what they *are*, where that is asked at all.
 *
 * Only evidence carries a document type — it is the only material read under a
 * field schema, so it is the only material a type would mean anything for. A
 * category holding a mix of types is therefore always evidence, and everything
 * else returns a single unlabelled section that the rail renders flat.
 */
function subgroups(value: string, items: AuditDocument[]) {
  if (isPlan.value || groupBy.value !== 'type' || value !== 'evidence') {
    return [{ key: '', label: '', byModel: false, warn: false, items }]
  }
  const map = new Map<string, AuditDocument[]>()
  for (const doc of items) {
    const type = String(doc.classification?.document_type || '')
    const bucket = map.get(type)
    if (bucket) bucket.push(doc)
    else map.set(type, [doc])
  }
  return [...map.entries()]
    .map(([type, docs]) => ({
      key: type || 'unclassified',
      // Unread rather than unclassifiable: a document with no type yet has not
      // reached the classification stage, which is a different thing from the
      // `other` bucket an auditor is asked to retype.
      label: type === 'other' ? 'needs a type' : type ? documentTypeLabel(type) : 'not yet identified',
      // The heading carries the AI mark when the AI made every call under it.
      byModel: Boolean(type) && type !== 'other' && docs.every(isModelTyped),
      warn: type === 'other',
      items: docs,
    }))
    // An AI call that needs a person goes first; documents not yet typed last.
    .sort((a, b) => (b.warn ? 1 : 0) - (a.warn ? 1 : 0)
      || (a.key === 'unclassified' ? 1 : 0) - (b.key === 'unclassified' ? 1 : 0)
      || a.label.localeCompare(b.label))
}

const groups = computed(() => {
  const map = new Map<string, AuditDocument[]>()
  for (const doc of filtered.value) {
    const value = groupValue(doc)
    const bucket = map.get(value)
    if (bucket) bucket.push(doc)
    else map.set(value, [doc])
  }
  const entries = [...map.entries()].map(([value, items]) => ({
    value,
    key: `${groupBy.value}:${value}`,
    label: groupBy.value === 'folder'
      ? value
      : (value ? value.replace(/_/g, ' ') : 'not yet read'),
    items,
    sections: subgroups(value, items),
  }))
  entries.sort((a, b) => groupBy.value === 'type'
    ? categories.indexOf(a.value as DocumentCategory) - categories.indexOf(b.value as DocumentCategory)
    : a.value.localeCompare(b.value))
  return entries
})
/** Three groupings, cycled from a link rather than chosen from a select. */
function cycleGrouping() {
  const order: Array<typeof groupBy.value> = ['type', 'folder', 'status']
  groupBy.value = order[(order.indexOf(groupBy.value) + 1) % order.length]
}

const current = computed(() => previewPages.value.find(page => page.page === currentPage.value))
/** The page's structured Markdown, or '' when the extraction has none (older or scanned pages). */
/** A Markdown file (an uploaded note, a research brief) is its own Markdown: its text is drawn formatted. */
const isMarkdownFile = computed(() => !!selected.value && /\.(md|markdown|html?)$/i.test(selected.value.file || selected.value.source || ''))
const currentMarkdown = computed(() => (current.value?.markdown || (isMarkdownFile.value ? current.value?.text : '') || '').trim())
const isPdf = computed(() => !!selected.value && /\.pdf$/i.test(selected.value.file))
const isDocx = computed(() => !!selected.value && /\.docx$/i.test(selected.value.file))
const isImage = computed(() => !!selected.value && /\.(png|jpe?g|webp|bmp)$/i.test(selected.value.file))
const hasOriginalView = computed(() => isPdf.value || isDocx.value)
/**
 * The structured evidence is a third way of looking at the document, beside
 * the original and its extracted text, rather than a block in the reading
 * pane. It is the page restated as fields, and it needs the page's width: in
 * the 24rem pane its values wrapped a character at a time.
 */
const hasRecords = computed(() => Boolean(analysis.value?.effective?.records?.length))
const hasHighlights = computed(() => Boolean(
  isPdf.value && ((highlights.value?.items.length ?? 0) > 0 || (highlights.value?.notes?.length ?? 0) > 0),
))
const showAnnotated = computed(() => sourceView.value === 'annotated' && hasHighlights.value)
const showFields = computed(() => sourceView.value === 'fields' && hasRecords.value)
/**
 * Every PDF page is drawn the same way — the server's page image on the
 * sheet — whether or not anything has been read from it. Analysis adds the
 * highlight layer and nothing else. An unanalysed PDF used to fall through to
 * the browser's own viewer, a dark toolbar and a thumbnail at 44%, so the same
 * file looked like a different product before and after it was read. The
 * browser's viewer is still one click away through "Open the original file".
 */
const showPdfSheet = computed(() => isPdf.value && !showFields.value
  && (sourceView.value === 'original' || sourceView.value === 'annotated'))
/** The page itself, with whatever the AI read drawn on it where there is any. */
const pageView = computed(() => !showFields.value && (sourceView.value === 'original' || sourceView.value === 'annotated'))
function showPage() {
  sourceView.value = hasHighlights.value ? 'annotated' : 'original'
}
const showTextView = computed(() => !isImage.value && !showFields.value && !showAnnotated.value
  && (!hasOriginalView.value || sourceView.value === 'text'))
const fileUrl = computed(() => selected.value ? `/api/workspaces/${props.workspace.id}/documents/${selected.value.id}/file` : '')
const indexingActive = computed(() =>
  indexingStatus.value?.state === 'indexing' || documents.value.some(document => document.search_index_state === 'indexing'),
)
const indexingDetail = computed(() => {
  const status = indexingStatus.value
  if (!status || status.state !== 'indexing') return 'New documents will become searchable automatically.'
  const completed = Math.min(status.completed_documents, status.total_documents)
  return `Preparing local search ${completed} of ${status.total_documents} complete. Ready documents can already be searched.`
})
/**
 * The count alone. Indexing is a transient background job, so it belongs in
 * the header row as a chip rather than in a two-line card sized like a problem
 * that needs solving; the sentence above stays on its tooltip.
 */
const indexingProgress = computed(() => {
  const status = indexingStatus.value
  if (!status || status.state !== 'indexing') return ''
  return `${Math.min(status.completed_documents, status.total_documents)} of ${status.total_documents}`
})

const pdfHighlightItems = computed(() => (showAnnotated.value ? highlights.value?.items ?? [] : []))
const pdfNoteItems = computed(() => (showAnnotated.value ? pageNotes.value : []))
const pdfPageFieldCount = computed(() => pdfHighlightItems.value.filter(item => item.page === currentPage.value).length)
const pdfPageNoteCount = computed(() => pdfNoteItems.value.filter(note => note.page === currentPage.value).length)
const totalViewerPages = computed(() => (
  showPdfSheet.value
    ? Math.max(1, highlights.value?.page_count || selected.value?.pages || 1)
    : Math.max(1, selected.value?.pages || previewPages.value.length || 1)
))
const focused = ref(false)
const controls = ref<InstanceType<typeof DocumentControls> | null>(null)
const sheet = computed(() => !showFields.value && !showTextView.value)
const { viewport, zoom, measure, style: viewerStyle, scale } = useDocumentViewport(sheet, currentPage, selectedId)
function onImageLoad(event: Event) {
  const image = event.currentTarget as HTMLImageElement
  measure(image.naturalWidth, image.naturalHeight)
}
function editNotes() {
  focused.value = false
  readingTab.value = 'notes'
  pane.value = 'reading'
}
function onViewerKey(event: KeyboardEvent) {
  if (event.defaultPrevented || event.altKey || event.isComposing) return
  if (event.ctrlKey || event.metaKey) {
    if (event.key.toLowerCase() === 'f') {
      event.preventDefault()
      if (!showDocumentSearch.value) toggleFind()
      else (findInput.value?.$el as HTMLInputElement | undefined)?.select()
    }
    return
  }
  if ((event.target as HTMLElement)?.closest('input, textarea, select, [contenteditable], [role="dialog"]')) return
  if (event.key === 'Escape' && activeNoteKey.value) {
    activeNoteKey.value = null
    event.preventDefault()
    return
  }
  if (event.key === 'Escape' && showDocumentSearch.value) toggleFind()
  else if (event.key === 'Escape' && focused.value) focused.value = false
  else if (event.key === '+' || event.key === '=') controls.value?.step(1)
  else if (event.key === '-') controls.value?.step(-1)
  else if (event.key === '0') zoom.value = sheet.value ? 'width' : '100'
  else if (showPageNav.value && event.key === 'PageDown') currentPage.value = Math.min(totalViewerPages.value, currentPage.value + 1)
  else if (showPageNav.value && event.key === 'PageUp') currentPage.value = Math.max(1, currentPage.value - 1)
  else return
  event.preventDefault()
}
const showPageNav = computed(() => (showPdfSheet.value || showTextView.value) && totalViewerPages.value > 1)
/** What the head still has to say once the viewer says the rest. */
// Searching inside one document reads the content index, not the page on
// screen — it spans the extracted text and any vision transcript, and returns
// excerpts the viewer's own find cannot. Worth keeping, not worth a permanent
// row: it opens on demand and stays open while it has something to show.
const findOpen = ref(false)
const findInput = ref<{ $el?: HTMLElement } | null>(null)
const showDocumentSearch = computed(() => findOpen.value || Boolean(sourceSearch.value.trim()))
function toggleFind() {
  // Closing clears, so the bar cannot reappear on its own from a stale query.
  if (showDocumentSearch.value) {
    findOpen.value = false
    viewport.value?.focus({ preventScroll: true })
    sourceSearch.value = ''
    sourceResults.value = []
    return
  }
  findOpen.value = true
  void nextTick(() => (findInput.value?.$el as HTMLInputElement | undefined)?.focus?.())
}
const secondaryActions = computed<MenuItem[]>(() => [
  ...(documents.value.length >= 2 && !isPlan.value
    ? [{ label: 'Gap assessment', icon: 'aw-icon aw-icon-list-checks', command: () => void nav.push('registers') }]
    : []),
  { label: 'Reindex search', icon: 'aw-icon aw-icon-refresh-ccw', command: () => void reindexAll() },
  // Server-wide assistant configuration, so an administrator's to set. A
  // non-admin still needs to know whether it is available, which the label says.
  {
    label: canConfigureVision.value
      ? (visionAvailable.value ? 'Vision profile' : 'Configure vision')
      : (visionAvailable.value ? 'Vision configured' : 'Vision not configured'),
    icon: visionAvailable.value ? 'aw-icon aw-icon-eye' : 'aw-icon aw-icon-settings',
    disabled: !canConfigureVision.value,
    command: () => void openVisionSettings(),
  },
])
const documentActions = computed<MenuItem[]>(() => [
  {
    label: 'Open original file',
    icon: 'aw-icon aw-icon-external-link',
    command: () => { if (fileUrl.value) window.open(fileUrl.value, '_blank', 'noopener,noreferrer') },
  },
  {
    label: 'Add to assistant',
    icon: 'aw-icon aw-icon-paperclip',
    command: () => void attachToAssistant(),
  },
  { separator: true },
  { label: 'Re-extract text', icon: 'aw-icon aw-icon-refresh-cw', command: () => void reextract() },
  { label: 'Delete document', icon: 'aw-icon aw-icon-trash-2', command: () => remove() },
])

function openVisionSettings() {
  visionSettingsOpen.value = true
}

const prefsKey = `aw-doc-rail:${props.workspace.id}`

function loadRailPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(prefsKey) || '{}') as { groupBy?: string; view?: string; collapsed?: unknown }
    if (raw.groupBy === 'type' || raw.groupBy === 'folder' || raw.groupBy === 'status') groupBy.value = raw.groupBy
    if (raw.view === 'grid' || raw.view === 'list') indexView.value = raw.view
    if (Array.isArray(raw.collapsed)) collapsedGroups.value = new Set(raw.collapsed.map(String))
  } catch { /* corrupt prefs are discarded */ }
}

function saveRailPrefs() {
  try {
    localStorage.setItem(prefsKey, JSON.stringify({ groupBy: groupBy.value, view: indexView.value, collapsed: [...collapsedGroups.value] }))
  } catch { /* Preferences are optional. */ }
}

function toggleGroup(key: string) {
  const next = new Set(collapsedGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsedGroups.value = next
  saveRailPrefs()
}

const switcherGroups = computed(() => {
  const map = new Map<string, Array<{ value: string; label: string }>>()
  for (const doc of documents.value) {
    const cat = doc.category ? sentenceCase(doc.category.replace(/_/g, ' ')) : 'Not yet read'
    const list = map.get(cat) ?? []
    list.push({ value: doc.id, label: doc.source || doc.title || doc.id })
    map.set(cat, list)
  }
  return [...map.entries()].map(([label, items]) => ({ label, items }))
})

const inventoryReady = ref(!!inventory)
let inventorySeq = 0
async function loadDocuments() {
  const seq = ++inventorySeq
  let result: { items: AuditDocument[] }
  try {
    result = await api.get<{ items: AuditDocument[] }>(`/api/workspaces/${props.workspace.id}/documents`)
  } catch (error) {
    if (!disposed && seq === inventorySeq) {
      inventoryReady.value = true
      toast.add({ severity: 'error', summary: 'Could not load documents', detail: String(error), life: 5000 })
    }
    return
  }
  if (disposed || seq !== inventorySeq) return
  inventoryReady.value = true
  documents.value = result.items
  const requested = String(route.query.doc || '')
  if (requested && result.items.some(doc => doc.id === requested)) {
    selectedId.value = requested
  } else if (selectedId.value && !result.items.some(doc => doc.id === selectedId.value)) {
    selectedId.value = ''
  }
  if (!isPlan.value) await loadVocabulary()
}

defineExpose({ refresh: loadDocuments })

function closeDocument() {
  selectedId.value = ''
  void goToDocuments({})
}

let disposed = false
function scheduleIndexingPoll(delay = 800) {
  if (disposed) return
  if (indexingTimer !== undefined) window.clearTimeout(indexingTimer)
  indexingTimer = window.setTimeout(() => { void refreshIndexingStatus() }, delay)
}

async function refreshIndexingStatus() {
  if (disposed || indexingPollRunning) return
  indexingPollRunning = true
  const wasActive = indexingActive.value
  try {
    indexingStatus.value = await api.get<DocumentIndexingStatus>(`/api/workspaces/${props.workspace.id}/documents/indexing-status`)
    if (disposed) return
    if (indexingStatus.value.state === 'indexing' || wasActive) await loadDocuments()
  } catch {
    // Indexing is best-effort background work; ordinary document actions remain available.
  } finally {
    indexingPollRunning = false
  }
  if (indexingStatus.value?.state === 'indexing') scheduleIndexingPoll(900)
}

function beginIndexingPolling() {
  indexingStatus.value = indexingStatus.value || {
    state: 'indexing', job_count: 1, total_documents: 0, completed_documents: 0,
    remaining_documents: 0, active_document_id: null, pace_seconds: 0,
  }
  indexingStatus.value.state = 'indexing'
  scheduleIndexingPoll(150)
}

watch(selectedId, (_, previous) => {
  flushEditors()
  if (previous && dirtyReading.value && analysis.value?.document_id === previous) {
    drafts.set(previous, {
      summary: summaryDraft.value, notes: notesDraft.value, editing: editingReading.value,
      reviewRevision: analysis.value.review_revision, readingId: analysis.value.effective?.id, tab: readingTab.value,
    })
  }
  detailSeq++
  analysisSeq++
  searchSeq++
  searchBusy.value = false
  sourceView.value = 'original'
  pane.value = 'original'
  readingTab.value = 'reading'
  findOpen.value = false
  previewPages.value = []
  activity.value = []
  sourceSearch.value = ''
  sourceResults.value = []
  fullVisualCoverage.value = false
  editingReading.value = false
  readingChanged.value = false
  compareCandidate.value = false
  showAllObservations.value = false
  hoveredHighlightKey.value = null
  selectedHighlightKey.value = null
  activeNoteKey.value = null
  activeDocxCitationId.value = null
  highlights.value = null
  docxAnnotations.value = null
  // The previous document's reading must not stay editable under this one:
  // a Save before the new reading arrives would file it against this id.
  analysis.value = null
  summaryDraft.value = ''
  notesDraft.value = ''
}, { flush: 'sync' })

async function selectDocument(id: string, page?: number) {
  const fromIndex = !selectedId.value
  selectedId.value = id
  currentPage.value = validPage(page ?? route.query.page)
  await goToDocuments({ doc: id, page: currentPage.value }, fromIndex ? 'push' : 'replace')
  if (selectedId.value === id) await loadDetail()
}

// Each load is numbered; a response belongs on screen only while it is the
// latest load and its document is still the selected one. Without this, a
// slow response for the previous document overwrote the drafts of the next,
// and Save then filed one document's notes on the other's record.
let detailSeq = 0
let analysisSeq = 0

async function loadDetail() {
  const docId = selectedId.value
  if (!docId || disposed) return
  const seq = ++detailSeq
  const current = () => !disposed && seq === detailSeq && selectedId.value === docId
  try {
    const data = await api.get<{ pages: DocumentPage[] }>(`/api/workspaces/${props.workspace.id}/documents/${docId}/preview`)
    if (!current()) return
    previewPages.value = data.pages
    currentPage.value = Math.min(currentPage.value, totalViewerPages.value)
    const items = (await api.get<{ items: AIActivityEvent[] }>(`/api/workspaces/${props.workspace.id}/ai-activity?document_id=${docId}`)).items
    if (!current()) return
    activity.value = items
    await loadAnalysis()
  } catch (error) {
    if (current()) toast.add({ severity: 'error', summary: 'Document unavailable', detail: String(error), life: 5000 })
  }
}

async function loadAnalysis() {
  const docId = selectedId.value
  if (!docId || disposed) return
  const seq = ++analysisSeq
  const loaded = await api.get<DocumentAnalysisDetail>(`/api/workspaces/${props.workspace.id}/documents/${docId}/analysis`)
  if (disposed || seq !== analysisSeq || selectedId.value !== docId) return
  flushEditors()
  if (dirtyReading.value && analysis.value?.document_id === docId) {
    readingChanged.value = readingChanged.value || analysis.value.review_revision !== loaded.review_revision
      || analysis.value.effective?.id !== loaded.effective?.id
    return
  }
  const draft = drafts.get(docId)
  drafts.delete(docId)
  readingChanged.value = Boolean(draft && (draft.reviewRevision !== loaded.review_revision || draft.readingId !== loaded.effective?.id))
  analysis.value = loaded
  summaryDraft.value = draft?.summary ?? loaded.effective?.summary_markdown ?? ''
  notesDraft.value = draft?.notes ?? loaded.effective?.audit_notes_markdown ?? ''
  if (draft) {
    editingReading.value = draft.editing
    readingTab.value = draft.tab
  }
  await loadHighlights(docId, seq)
}

async function loadHighlights(docId: string, seq: number) {
  if (!isPdf.value || !analysis.value?.effective) {
    highlights.value = null
    if (sourceView.value === 'annotated') sourceView.value = 'original'
    return
  }
  try {
    const payload = await api.get<DocumentHighlightsPayload>(
      `/api/workspaces/${props.workspace.id}/documents/${docId}/analysis/highlights`,
    )
    if (disposed || seq !== analysisSeq || selectedId.value !== docId) return
    highlights.value = payload
    const hasAny = payload.items.length > 0 || (payload.notes?.length ?? 0) > 0
    if (hasAny && (sourceView.value === 'original' || sourceView.value === 'annotated')) {
      sourceView.value = 'annotated'
    } else if (!hasAny && sourceView.value === 'annotated') {
      sourceView.value = 'original'
    }
  } catch {
    if (disposed || seq !== analysisSeq || selectedId.value !== docId) return
    highlights.value = null
    if (sourceView.value === 'annotated') sourceView.value = 'original'
  }
}

async function waitForAnalysis(runId: string, docId: string) {
  for (let attempt = 0; attempt < 300; attempt++) {
    if (disposed || selectedId.value !== docId) return
    const run = await api.get<AgentRun>(`/api/workspaces/${props.workspace.id}/agent/runs/${runId}`)
    if ([...TERMINAL_STATUSES, 'paused', 'interrupted'].includes(run.status)) return run
    await new Promise(resolve => window.setTimeout(resolve, 500))
  }
  throw new Error('Analysis is still running. Its progress remains available in the assistant.')
}

type AnalysisAction = 'analyze' | 'refresh' | 'revise_vocabulary'

// `force` had to split, because under an accumulating master one button was
// being asked two different questions and could only answer one of them.
// `refresh` re-reads this document under the vocabulary its siblings were read
// under — cheap, and it reports rather than applies a field the vocabulary has
// no place for. `revise_vocabulary` re-reads every document of this type and
// rebuilds that vocabulary from the pass. Naming them separately is the point:
// one is a document, one is a type, and the expensive one is only ever reached
// deliberately.
const ANALYSIS_REQUESTS: Record<AnalysisAction, (title: string) => string> = {
  analyze: title => `Analyse ${title}.`,
  refresh: title => `Re-read ${title} under its type's current vocabulary.`,
  revise_vocabulary: title => `Re-read every document of ${title}'s type and rebuild that type's vocabulary.`,
}

async function startAnalysis(action: AnalysisAction) {
  if (!selected.value) return
  analysisBusy.value = true
  try {
    const documentId = selected.value.id
    await assistantChat.createChat()
    const sent = await assistantChat.send(
      isPlan.value && action === 'refresh'
        ? `Refresh the reading of ${selected.value.title || documentId}.`
        : ANALYSIS_REQUESTS[action](selected.value.title || documentId),
      'act', agent.launchMode.value,
      {
        command: 'analyze_documents', source: 'tab_button',
        runContext: {
          document_ids: [documentId],
          action,
          ...(fullVisualCoverage.value ? { full_visual_document_ids: [documentId] } : {}),
        },
      },
    )
    agent.openPanel()
    const outcome = (sent?.outcome ?? {}) as { kind?: string; run_id?: string }
    if (outcome.kind !== 'run_started' || !outcome.run_id) {
      // Queued behind a live run, or taken by it as a steer: the assistant
      // carries it from here, and the tab refreshes on the run's own signal.
      toast.add({ severity: 'info', summary: 'Document analysis queued', detail: 'Progress is visible in the assistant.', life: 3000 })
      return
    }
    const finished = await waitForAnalysis(outcome.run_id, documentId)
    if (!finished || disposed || selectedId.value !== documentId) return
    await loadDocuments(); await loadAnalysis()
    if (finished.status === 'failed') throw new Error(finished.error || 'Document analysis failed.')
    const open = finished.status === 'completed_with_open_items'
    toast.add({ severity: open ? 'warn' : 'success', summary: open ? 'Document analysis needs review' : 'Document analysis ready', life: 3200 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Analysis unavailable', detail: String(error), life: 5000 })
  } finally { analysisBusy.value = false }
}

async function saveAnalysis(reviewed = false): Promise<boolean> {
  flushEditors()
  if (readingChanged.value || !selected.value || !analysis.value || analysis.value.document_id !== selected.value.id) return false
  const docId = selected.value.id
  analysisBusy.value = true
  try {
    const payload: Record<string, unknown> = {
      review_revision: analysis.value.review_revision,
      audit_notes_markdown: notesDraft.value,
      review_state: reviewed ? 'reviewed' : 'needs_review',
    }
    if (!hasStructuredSummary.value) payload.summary_markdown = summaryDraft.value
    const saved = await api.patch<DocumentAnalysisDetail>(`/api/workspaces/${props.workspace.id}/documents/${selected.value.id}/analysis/review`, payload)
    if (disposed || docId !== selectedId.value) {
      const draft = drafts.get(docId)
      if (draft && draft.reviewRevision === payload.review_revision && draft.notes === payload.audit_notes_markdown
        && (payload.summary_markdown == null || draft.summary === payload.summary_markdown)) drafts.delete(docId)
      return false
    }
    analysisSeq++
    analysis.value = saved
    readingChanged.value = false
    await loadDocuments()
    toast.add({ severity: 'success', summary: reviewed ? 'Reading reviewed' : 'Reading edits saved', life: 2200 })
    return selectedId.value === docId && !dirtyReading.value
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Reading not saved', detail: String(error), life: 5000 })
    return false
  } finally { analysisBusy.value = false }
}

async function revertAnalysisField(field: 'summary' | 'notes') {
  if (!selected.value || !analysis.value || analysisBusy.value || readingChanged.value) return
  const docId = selected.value.id
  const payload: Record<string, unknown> = { review_revision: analysis.value.review_revision }
  payload[field === 'summary' ? 'summary_markdown' : 'audit_notes_markdown'] = null
  analysisBusy.value = true
  try {
    const saved = await api.patch<DocumentAnalysisDetail>(`/api/workspaces/${props.workspace.id}/documents/${docId}/analysis/review`, payload)
    if (disposed || selectedId.value !== docId) return
    analysisSeq++
    analysis.value = saved
    if (field === 'summary') summaryDraft.value = saved.effective?.summary_markdown || ''
    else notesDraft.value = saved.effective?.audit_notes_markdown || ''
    await loadDocuments()
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not revert reading', detail: String(error), life: 5000 })
  } finally { analysisBusy.value = false }
}

async function acceptCandidate() {
  if (!selected.value || !analysis.value?.candidate || analysisBusy.value) return
  if (dirtyReading.value) {
    toast.add({ severity: 'warn', summary: 'Save or discard your edits before accepting a new reading.', life: 5000 })
    return
  }
  const docId = selected.value.id
  analysisBusy.value = true
  try {
    await api.post<DocumentAnalysisDetail>(`/api/workspaces/${props.workspace.id}/documents/${docId}/analysis/accept-candidate`, {
      index_revision: analysis.value.index_revision, review_revision: analysis.value.review_revision,
    })
    if (disposed || selectedId.value !== docId) return
    compareCandidate.value = false
    await loadDocuments()
    await loadAnalysis()
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Reading not accepted', detail: String(error), life: 5000 })
  } finally { analysisBusy.value = false }
}

async function runContentSearch(documentIds?: string[]) {
  const query = (documentIds ? sourceSearch.value : search.value).trim()
  if (!query) return
  const seq = ++searchSeq
  searchBusy.value = true
  try {
    const result = await api.post<{ results: DocumentSearchResult[] }>(`/api/workspaces/${props.workspace.id}/documents/search`, { query, document_ids: documentIds, top_k: 6 })
    if (seq !== searchSeq || disposed) return
    if (documentIds) {
      sourceResults.value = result.results
      searchedIndex.value = true
    } else searchResults.value = result.results
  } catch (error) {
    if (seq === searchSeq && !disposed) toast.add({ severity: 'error', summary: 'Search failed', detail: String(error), life: 5000 })
  } finally { if (seq === searchSeq) searchBusy.value = false }
}

async function openSearchResult(result: DocumentSearchResult) {
  if (result.document_id !== selectedId.value) await selectDocument(result.document_id, result.page)
  if (result.document_id !== selectedId.value || disposed) return
  currentPage.value = validPage(result.page)
  pane.value = 'original'
  sourceResults.value = []
  searchedIndex.value = false
  matchIndex.value = matches.value.findIndex(hit => hit.page === result.page)
  if (matchIndex.value < 0 && (result.origin === 'vision_transcript' || result.origin === 'model_transcript')) showPage()
  else sourceView.value = 'text'
  await nextTick()
  viewport.value?.querySelector('mark')?.scrollIntoView({ block: 'center' })
}

async function openCitation(citation: DocumentAnalysisCitation) {
  if (!selected.value) return
  activeNoteKey.value = null
  currentPage.value = validPage(citation.page)
  pane.value = 'original'
  if (hasHighlights.value) {
    const match = highlights.value?.items.find(item => item.citation_id === citation.id)
    selectedHighlightKey.value = match?.key ?? null
    sourceView.value = 'annotated'
  } else if (isDocx.value) {
    activeDocxCitationId.value = citation.id
    sourceView.value = 'original'
    await nextTick()
    applyDocxAnnotations()
    const target = docxAnnotations.value?.elementByCitationId.get(citation.id)
    target?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  } else {
    sourceView.value = citation.evidence_kind === 'visual' ? 'original' : 'text'
  }
  await goToDocuments({ doc: selected.value.id, page: citation.page })
}

async function focusField(payload: { key: string; citation: DocumentAnalysisCitation | null }) {
  activeNoteKey.value = null
  selectedHighlightKey.value = payload.key
  if (hasHighlights.value) {
    const match = highlights.value?.items.find(item => item.key === payload.key)
    if (match) currentPage.value = match.page
    else if (payload.citation) currentPage.value = payload.citation.page
    sourceView.value = 'annotated'
    pane.value = 'original'
  } else if (payload.citation) {
    await openCitation(payload.citation)
  }
}

async function onHighlightSelect(item: DocumentHighlightItem) {
  activeNoteKey.value = null
  selectedHighlightKey.value = item.key
  focused.value = false
  readingTab.value = 'reading'
  await nextTick()
  const card = readingBodyRef.value?.querySelector<HTMLElement>(`[data-field-key="${CSS.escape(item.key)}"]`)
  card?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}

function onPdfNoteSelect(note: DocumentNoteMarker | null) {
  if (note) selectedHighlightKey.value = null
  activeNoteKey.value = note ? note.key : null
  if (note && note.number > 3) showAllObservations.value = true
}

async function focusObservation(index: number) {
  const key = `note:${index + 1}`
  const next = activeNoteKey.value === key ? null : key
  activeNoteKey.value = next
  if (!next) return
  selectedHighlightKey.value = null
  activeDocxCitationId.value = null
  if (isPdf.value && hasHighlights.value) {
    const match = highlights.value?.notes?.find(note => note.key === key)
    if (match) currentPage.value = match.page
    sourceView.value = 'annotated'
    pane.value = 'original'
  } else if (isDocx.value) {
    sourceView.value = 'original'
    pane.value = 'original'
    await nextTick()
    applyDocxAnnotations()
    const target = docxAnnotations.value?.elementByNoteKey.get(key)
    target?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
}

async function stepDocxNote(delta: number) {
  if (!docxNotes.value.length || openDocxNoteIndex.value < 0) return
  const nextIdx = (openDocxNoteIndex.value + delta + docxNotes.value.length) % docxNotes.value.length
  const targetNote = docxNotes.value[nextIdx]
  activeNoteKey.value = targetNote.key
  if (targetNote.number > 3) showAllObservations.value = true
  await nextTick()
  applyDocxAnnotations()
  const el = docxAnnotations.value?.elementByNoteKey.get(targetNote.key)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

async function reindexAll() {
  if (!documents.value.length) return
  busy.value = true
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/documents/reindex`, { document_ids: documents.value.map(document => document.id) })
    await loadDocuments(); beginIndexingPolling()
    toast.add({ severity: 'info', summary: 'Search indexing started', detail: 'Documents will become searchable in the background.', life: 3200 })
  } catch (error) { toast.add({ severity: 'error', summary: 'Reindex failed', detail: String(error), life: 5000 }) }
  finally { busy.value = false }
}

const typeReviewOpen = ref(false)

async function onRetyped(): Promise<void> {
  await loadDocuments()
}

async function batchAnalyze() {
  const eligible = eligibleDocuments.value
  if (!eligible.length) {
    toast.add({ severity: 'info', summary: 'All eligible documents already have current analysis', life: 2600 }); return
  }
  analysisBusy.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Analyse ${eligible.length === 1 ? 'this document' : `these ${eligible.length} documents`}.`,
      'act', agent.launchMode.value,
      {
        command: 'analyze_documents', source: 'tab_button',
        runContext: { document_ids: eligible.map(document => document.id), action: 'analyze' },
      },
    )
    agent.openPanel()
    toast.add({ severity: 'info', summary: 'Document analysis started', detail: 'Progress is visible in the assistant.', life: 3000 })
  } catch (error) { toast.add({ severity: 'error', summary: 'Batch analysis unavailable', detail: String(error), life: 5000 }) }
  finally { analysisBusy.value = false }
}

async function reextract() {
  if (!selected.value) return
  busy.value = true
  try { await api.post(`/api/workspaces/${props.workspace.id}/documents/${selected.value.id}/re-extract`); await loadDocuments(); await loadDetail(); beginIndexingPolling() }
  catch (error) { toast.add({ severity: 'error', summary: 'Extraction failed', detail: String(error), life: 5000 }) }
  finally { busy.value = false }
}

async function updateClassification(value: DocumentCategory) {
  const document = selected.value
  if (!document || value === document.category || classificationBusy.value) return
  classificationBusy.value = true
  try {
    const updated = await api.patch<AuditDocument>(`/api/workspaces/${props.workspace.id}/documents/${document.id}`, { category: value })
    documents.value = documents.value.map(item => item.id === updated.id ? updated : item)
    emit('changed')
    toast.add({ severity: 'success', summary: 'Classification updated', detail: updated.title, life: 2200 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Classification not updated', detail: String(error), life: 5000 })
  } finally {
    classificationBusy.value = false
  }
}

function remove() {
  const doc = selected.value
  if (!doc) return
  confirm.require({
    header: 'Delete document',
    message: `Delete "${doc.title}"? Existing evidence references will remain visibly stale.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Delete', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      await api.del(`/api/workspaces/${props.workspace.id}/documents/${doc.id}`)
      await assistantChat.removeDocument(doc.id)
      closeDocument(); await loadDocuments(); emit('changed')
    },
  })
}

async function attachToAssistant() {
  if (!selected.value) return
  const doc = selected.value
  try {
    await assistantChat.addDocument(doc)
    if (disposed) return
    agent.openPanel()
    toast.add({ severity: 'success', summary: 'Added to assistant', detail: doc.title, life: 2500 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not attach document', detail: String(error), life: 5000 })
  }
}

function applyDocxAnnotations() {
  if (!isDocx.value || sourceView.value !== 'original' || !docxContainer.value || docxLoading.value) return
  const citations = analysis.value?.effective?.citations ?? []
  return docxAnnotations.value = annotateDocxContainer(docxContainer.value, {
    citations,
    notes: docxNotes.value,
    showCitations: docxShowCitations.value,
    showNotes: docxShowNotes.value,
    activeNoteKey: activeNoteKey.value,
    activeCitationId: activeDocxCitationId.value,
    onSelectNote: note => {
      activeNoteKey.value = activeNoteKey.value === note.key ? null : note.key
      if (activeNoteKey.value && note.number > 3) showAllObservations.value = true
    },
  })
}

// Render away from the live DOM. A slow previous file cannot replace the
// current preview and only sanitized nodes reach the viewer.
watch([docxContainer, () => selected.value?.sha1], async ([container], _, cleanup) => {
  docxAnnotations.value = null
  docxLoading.value = Boolean(container)
  if (!container) return
  const request = new AbortController()
  cleanup(() => request.abort())
  container.replaceChildren()
  try {
    const [{ renderAsync }, response] = await Promise.all([
      import('docx-preview'),
      fetch(fileUrl.value, { signal: request.signal }),
    ])
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const data = await response.arrayBuffer()
    if (request.signal.aborted) return
    const rendered = document.createElement('div')
    await renderAsync(data, rendered, undefined, DOCX_RENDER_OPTIONS)
    if (request.signal.aborted || container !== docxContainer.value) return
    sanitizeRenderedDocx(rendered)
    container.replaceChildren(...rendered.childNodes)
    docxLoading.value = false
    const first = container.querySelector<HTMLElement>('section.docx')
    if (first) {
      const size = () => measure(first.offsetWidth, first.offsetHeight)
      size()
      const observer = new ResizeObserver(size)
      observer.observe(first)
      request.signal.addEventListener('abort', () => observer.disconnect(), { once: true })
    }
    const annotations = applyDocxAnnotations()
    const target = activeNoteKey.value
      ? annotations?.elementByNoteKey.get(activeNoteKey.value)
      : annotations?.elementByCitationId.get(activeDocxCitationId.value ?? '')
    target?.scrollIntoView({ block: 'center' })
  } catch (error) {
    if (request.signal.aborted || container !== docxContainer.value) return
    sourceView.value = 'text'
    toast.add({ severity: 'warn', summary: 'Original view unavailable', detail: `Showing extracted text instead. ${error}`, life: 4000 })
  }
}, { flush: 'post' })
watch(
  [() => analysis.value?.effective?.id, docxShowCitations, docxShowNotes, activeNoteKey, activeDocxCitationId],
  applyDocxAnnotations,
  { flush: 'post' },
)
watch(notesDraft, (_, __, cleanup) => {
  if (!docxContainer.value) return
  const timer = window.setTimeout(applyDocxAnnotations, 250)
  cleanup(() => window.clearTimeout(timer))
})
// A document with nothing structured to show falls back to its original
// rather than to a blank Fields view the toggle no longer offers.
watch(hasRecords, has => { if (!has && sourceView.value === 'fields') sourceView.value = 'original' })



function validPage(raw: unknown) {
  const page = Number(raw)
  return Number.isInteger(page) && page > 0 ? Math.min(page, selected.value?.pages || page) : 1
}
watch([() => route.query.doc, () => route.query.page], ([id, page]) => {
  const nextId = String(id || '')
  if (nextId && nextId !== selectedId.value) void selectDocument(nextId, Number(route.query.page || 1))
  else if (!nextId && selectedId.value) selectedId.value = ''
  else if (nextId) currentPage.value = validPage(page)
})
watch(currentPage, page => {
  if (isPdf.value) {
    if (!highlights.value?.notes?.some(note => note.key === activeNoteKey.value && note.page === page)) activeNoteKey.value = null
    if (!highlights.value?.items.some(item => item.key === selectedHighlightKey.value && item.page === page)) selectedHighlightKey.value = null
    hoveredHighlightKey.value = null
  }
  if (selectedId.value && selectedId.value === route.query.doc && Number(route.query.page) !== page) {
    void goToDocuments({ doc: selectedId.value, page })
  }
})
watch([groupBy, indexView], saveRailPrefs)
watch([selected, groupBy], () => {
  const doc = selected.value
  if (!doc) return
  const key = `${groupBy.value}:${groupValue(doc)}`
  if (collapsedGroups.value.has(key)) toggleGroup(key)
})
onMounted(async () => {
  loadRailPrefs()
  await loadDocuments()
  if (disposed) return
  await refreshIndexingStatus()
  if (disposed) return
  unsubscribeWorkspaceChanged = agent.onWorkspaceInvalidated(() => {
    void loadDocuments().then(() => loadDetail())
    scheduleIndexingPoll(150)
  }, ['finding', 'report', 'ruleset', 'analysis', 'datatest', 'observation'])
  if (selectedId.value) await selectDocument(selectedId.value, Number(route.query.page || 1))
})
onUnmounted(() => {
  disposed = true
  if (indexingTimer !== undefined) window.clearTimeout(indexingTimer)
  unsubscribeWorkspaceChanged?.()
})
</script>

<template>
  <section class="documents-tab" :class="{ embedded: browser && !selected }">
    <div v-if="browser && route.query.doc && !selected" class="aw-type-meta">
      <template v-if="inventoryReady">
        Document unavailable. <Button label="Back to files" text @click="closeDocument" />
      </template>
      <template v-else>Loading document…</template>
    </div>
    <slot v-else-if="!selected && $slots.inventory" name="inventory" :documents="documents" :ready="inventoryReady" />
    <template v-else>
    <header v-if="!selected" class="page-head">
      <h1 v-if="!browser">Documents</h1>
      <div v-if="pipeline.total" class="pipeline" aria-label="Document analysis status">
        <span class="step" data-by="ai">
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
          <span>Analysed</span>
          <b class="aw-figure">{{ pipeline.analysed }}</b>
          <span class="muted">of {{ pipeline.total }}</span>
          <button
            v-if="eligibleDocuments.length"
            type="button"
            class="step-action"
            :disabled="analysisBusy"
            @click="batchAnalyze"
          >
            <i :class="analysisBusy ? 'aw-icon aw-icon-spin aw-icon-loader-circle' : 'aw-icon aw-icon-play'" aria-hidden="true" />
            Analyse {{ eligibleDocuments.length }}
          </button>
        </span>
      </div>
      <span class="grow" />
      <span
        v-if="indexingActive"
        class="indexing-chip"
        role="status"
        aria-live="polite"
        v-tooltip.bottom="indexingDetail"
      >
        <i class="aw-icon aw-icon-spin aw-icon-loader-circle" />Indexing<template v-if="indexingProgress"> {{ indexingProgress }}</template>
      </span>
      <Button v-if="documents.length && !browser" label="Add documents" icon="aw-icon aw-icon-plus" size="small" outlined severity="secondary" @click="emit('import-requested')" />
      <UiOverflowMenu :items="secondaryActions" tooltip="More document actions" />
    </header>

    <header v-else class="page-head review-head">
      <button type="button" class="back-to-index" @click="closeDocument">
        <i class="aw-icon aw-icon-arrow-left" aria-hidden="true" />
        <span>{{ browser ? (browser.scope === 'sources' ? 'Source documents' : 'All files') : 'Documents' }}</span>
      </button>
      <span class="head-sep" aria-hidden="true">/</span>
      <Select
        class="doc-switcher"
        :modelValue="selectedId"
        :options="switcherGroups"
        optionGroupLabel="label"
        optionGroupChildren="items"
        optionLabel="label"
        optionValue="value"
        filter
        filterPlaceholder="Switch document…"
        size="small"
        aria-label="Switch document"
        @update:modelValue="(id: string) => id && selectDocument(id, 1)"
      />
      <span v-if="listPosition" class="list-step head-step">
        <Button
          icon="aw-icon aw-icon-chevron-left"
          size="small"
          text
          severity="secondary"
          aria-label="Previous document"
          :disabled="!previousDoc"
          @click="previousDoc && selectDocument(previousDoc.id, 1)"
        />
        <span class="aw-figure">{{ listPosition }}</span>
        <Button
          icon="aw-icon aw-icon-chevron-right"
          size="small"
          text
          severity="secondary"
          aria-label="Next document"
          :disabled="!followingDoc"
          @click="followingDoc && selectDocument(followingDoc.id, 1)"
        />
      </span>
      <span class="grow" />
      <span
        v-if="indexingActive"
        class="indexing-chip"
        role="status"
        aria-live="polite"
        v-tooltip.bottom="indexingDetail"
      >
        <i class="aw-icon aw-icon-spin aw-icon-loader-circle" />Indexing<template v-if="indexingProgress"> {{ indexingProgress }}</template>
      </span>
      <UiOverflowMenu :items="secondaryActions" tooltip="More document actions" />
    </header>

    <!-- View 1: Full-width Documents Index -->
    <div v-if="documents.length && !selected" class="documents-index">
      <div class="index-toolbar">
        <IconField v-if="!browser" class="index-search">
          <InputIcon class="aw-icon aw-icon-search" />
          <InputText
            v-model="search"
            size="small"
            :placeholder="`Search ${plural(filtered.length, 'document')}…`"
            @keyup.enter="search.trim() && runContentSearch()"
          />
        </IconField>
        <Button
          v-if="!browser && search.trim()"
          label="Search inside"
          icon="aw-icon aw-icon-search"
          size="small"
          severity="secondary"
          outlined
          :loading="searchBusy"
          @click="runContentSearch()"
        />
        <div v-if="leftToReview > 0 || reviewOnly" class="aw-segmented" role="group" aria-label="Show">
          <button type="button" :class="{ on: reviewOnly }" :aria-pressed="reviewOnly" @click="setReviewOnly(true)">
            To review <span class="aw-figure">{{ leftToReview }}</span>
          </button>
          <button type="button" :class="{ on: !reviewOnly }" :aria-pressed="!reviewOnly" @click="setReviewOnly(false)">
            All <span class="aw-figure">{{ documents.length }}</span>
          </button>
        </div>
        <span class="grow" />
        <Select
          class="refine-select"
          :modelValue="refineValue"
          :options="refineOptions"
          optionLabel="label"
          optionValue="value"
          placeholder="Everything"
          size="small"
          aria-label="Narrow the list"
          @update:modelValue="setRefine"
        />
        <button type="button" class="group-by" @click="cycleGrouping">
          By {{ groupBy }} <i class="aw-icon aw-icon-chevron-down" aria-hidden="true" />
        </button>
        <UiViewModeToggle v-if="!browser" v-model="indexView" />
      </div>

      <div v-if="searchResults.length" class="index-results">
        <p class="rail-results-head">
          {{ plural(searchResults.length, 'content match') }}
          <button type="button" @click="searchResults = []">Clear</button>
        </p>
        <button v-for="result in searchResults" :key="result.citation_id" class="rail-result" @click="openSearchResult(result)">
          <span class="doc-name">{{ result.title }}</span>
          <span class="doc-meta">Page {{ result.page }}<template v-if="result.heading_path?.length"> · {{ result.heading_path.join(' › ') }}</template></span>
          <span class="excerpt">{{ result.excerpt }}</span>
        </button>
      </div>

      <div v-if="!filtered.length" class="rail-empty">No document matches this view.</div>

      <div v-else class="index-groups">
        <section
          v-for="group in groups"
          :key="group.key"
          class="doc-group index-group"
          :data-category="groupBy === 'type' ? group.value || 'unread' : null"
        >
          <button class="group-head" :aria-expanded="!collapsedGroups.has(group.key)" @click="toggleGroup(group.key)">
            <span v-if="groupBy === 'type'" class="cat-tile" aria-hidden="true"><i :class="['aw-icon', categoryMeta(group.value).icon]" /></span>
            <span class="group-copy">
              <span class="group-name">
                {{ sentenceCase(group.label) }}
                <span class="group-count aw-figure">{{ group.items.length }}</span>
              </span>
              <span v-if="groupBy === 'type' && categoryMeta(group.value).role" class="group-role">{{ categoryMeta(group.value).role }}</span>
            </span>
            <i :class="collapsedGroups.has(group.key) ? 'aw-icon aw-icon-chevron-right' : 'aw-icon aw-icon-chevron-down'" class="group-chev" />
          </button>
          <template v-if="!collapsedGroups.has(group.key)">
            <div v-for="part in group.sections" :key="part.key || 'all'" class="doc-section">
              <p v-if="part.label" class="type-head index-type-head" :data-warn="part.warn || null">
                {{ sentenceCase(part.label) }}
                <span class="aw-figure">{{ part.items.length }}</span>
              </p>
              <UiFileGrid v-if="(browser?.view ?? indexView) === 'grid'">
                <UiFileTile
                  v-for="doc in part.items"
                  :key="doc.id"
                  :title="doc.source || documentLabel(doc).name"
                  :tooltip="doc.source"
                  @click="selectDocument(doc.id, 1)"
                >
                  <template v-if="rowTone(doc)" #badge>
                    <span
                      class="dot"
                      :data-tone="rowTone(doc)"
                      role="img"
                      :aria-label="rowStatus(doc)"
                      :title="rowStatus(doc)"
                    />
                  </template>
                  <template #icon>
                    <FileBadge class="doc-tile-badge" :file="doc.file" />
                  </template>
                  <template #meta>
                    <span class="aw-figure">{{ doc.pages ? plural(doc.pages, 'page') : '—' }}</span>
                    <template v-if="rowTone(doc)">
                      <span aria-hidden="true">·</span>
                      <span>{{ rowStatus(doc) }}</span>
                    </template>
                    <template v-else-if="needsReview(doc)">
                      <span aria-hidden="true">·</span>
                      <span class="status-warn">To review</span>
                    </template>
                  </template>
                </UiFileTile>
              </UiFileGrid>
              <template v-else>
                <UiFileRow
                  v-for="doc in part.items"
                  :key="doc.id"
                  :name="doc.source || documentLabel(doc).name"
                  :title="doc.source"
                  @click="selectDocument(doc.id, 1)"
                >
                  <template #icon><FileBadge :file="doc.file" /></template>
                  <span class="aw-figure">{{ doc.pages ? plural(doc.pages, 'page') : '—' }}</span>
                  <span v-for="item in rowMeta(doc, Boolean(part.label))" :key="item.text" class="doc-meta">
                    · <span :data-tone="item.tone">{{ item.text }}</span>
                  </span>
                  <template #status>
                    <template v-if="rowTone(doc)">
                      <span class="dot" :data-tone="rowTone(doc)" aria-hidden="true" />
                      <span>{{ rowStatus(doc) }}</span>
                    </template>
                    <span v-else-if="isReviewed(doc)" class="status-ok">Reviewed</span>
                    <span v-else-if="needsReview(doc)" class="status-warn">Needs review</span>
                    <span v-else-if="isAnalysed(doc)" class="status-muted">Analysed</span>
                    <span v-else-if="browser" class="status-muted">Not analysed</span>
                  </template>
                </UiFileRow>
              </template>
            </div>
          </template>
        </section>
      </div>
    </div>

    <!-- View 2: 2-Column Document Review (Original | Reading) -->
    <div v-else-if="documents.length && selected" class="document-layout">
      <div class="document-grid" :class="{ focused }" :data-pane="pane">
        <!-- Only drawn when the original and the reading share one column. -->
        <div class="pane-switch" role="group" aria-label="Show">
          <button type="button" :class="{ on: pane === 'original' }" :aria-pressed="pane === 'original'" @click="pane = 'original'">Original</button>
          <button type="button" :class="{ on: pane === 'reading' }" :aria-pressed="pane === 'reading'" @click="pane = 'reading'">
            Reading<i v-if="needsReview(selected)" class="switch-dot" aria-label="needs review" />
          </button>
        </div>

        <!-- The original. One unified header for filename, page nav, overlay
             toggles, view mode, search, and document actions. -->
        <main v-if="selected" class="viewer-pane" @keydown="onViewerKey">
          <header class="viewer-head">
            <FileBadge :file="selected.file" />
            <h2 :title="selected.source">{{ selected.source }}</h2>
            <span class="grow" />
            <div v-if="hasOriginalView" class="source-toggle" role="group" aria-label="Preview mode">
              <button :aria-pressed="pageView" :class="{ active: pageView }" @click="showPage">Page</button>
              <button :aria-pressed="showTextView" :class="{ active: showTextView }" @click="sourceView = 'text'">Text</button>
            </div>
            <Button
              icon="aw-icon aw-icon-search"
              size="small"
              text
              severity="secondary"
              :class="{ 'find-on': showDocumentSearch }"
              aria-label="Find in this document"
              v-tooltip.bottom="'Find in this document'"
              @click="toggleFind"
            />
            <Button
              class="focus-view" :icon="focused ? 'aw-icon aw-icon-minimize-2' : 'aw-icon aw-icon-maximize-2'"
              :aria-label="focused ? 'Show reading pane' : 'Expand document'" :aria-pressed="focused"
              v-tooltip.bottom="focused ? 'Show reading pane' : 'Expand document'"
              text severity="secondary" @click="focused = !focused; pane = 'original'"
            />
            <UiOverflowMenu :items="documentActions" tooltip="Document actions" />
          </header>

          <DocumentControls
            v-if="!showFields" ref="controls" :key="selected.id" v-model:page="currentPage" v-model:zoom="zoom"
            :workspaceId="workspace.id" :document="selected" :pages="totalViewerPages" :pdf="showPdfSheet"
            :paged="showPageNav" :sheet="sheet" :scale="scale"
          >
            <div v-if="showPdfSheet && (pdfHighlightItems.length || pdfNoteItems.length)" class="viewer-layers" role="group" aria-label="Highlight overlays">
              <button
                v-if="pdfHighlightItems.length"
                type="button"
                class="layer-pill"
                :class="{ on: pdfShowFields }"
                :aria-pressed="pdfShowFields"
                v-tooltip.bottom="`${plural(pdfPageFieldCount, 'field')} on page ${currentPage}`"
                @click="pdfShowFields = !pdfShowFields"
              >
                <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
                <span>Fields</span>
              </button>
              <button
                v-if="pdfNoteItems.length"
                type="button"
                class="layer-pill warn"
                :class="{ on: pdfShowNotes }"
                :aria-pressed="pdfShowNotes"
                v-tooltip.bottom="`${plural(pdfPageNoteCount, 'audit note')} on page ${currentPage}`"
                @click="pdfShowNotes = !pdfShowNotes"
              >
                <span>Notes</span>
              </button>
            </div>
            <div v-else-if="isDocx && sourceView === 'original' && (docxAnnotations?.citedCount || docxNotes.length)" class="viewer-layers" role="group" aria-label="Document overlays">
              <button
                v-if="docxAnnotations?.citedCount"
                type="button"
                class="layer-pill"
                :class="{ on: docxShowCitations }"
                :aria-pressed="docxShowCitations"
                v-tooltip.bottom="plural(docxAnnotations.citedCount, 'cited passage')"
                @click="docxShowCitations = !docxShowCitations"
              >
                <span>Citations</span>
              </button>
              <button
                v-if="docxNotes.length"
                type="button"
                class="layer-pill warn"
                :class="{ on: docxShowNotes }"
                :aria-pressed="docxShowNotes"
                v-tooltip.bottom="plural(docxNotes.length, 'audit note')"
                @click="docxShowNotes = !docxShowNotes"
              >
                <span>Notes</span>
              </button>
            </div>
          </DocumentControls>
          <div v-if="showDocumentSearch" class="document-find" @keydown.esc.stop.prevent="toggleFind">
            <div class="source-search-bar">
              <InputText ref="findInput" v-model="sourceSearch" aria-label="Find text" maxlength="200"
                placeholder="Find text…" @keydown.enter.prevent="findNext" />
              <template v-if="!isImage">
                <span v-if="sourceSearch.trim()" role="status" class="aw-figure">
                  {{ matches.length ? (activeMatch ? (matchIndex + 1) + ' / ' + matches.length : plural(matches.length, 'match', 'matches')) : 'No text matches' }}
                </span>
                <Button icon="aw-icon aw-icon-chevron-up" aria-label="Previous match" severity="secondary" text
                  :disabled="!matches.length" @click="stepMatch(-1)" />
                <Button icon="aw-icon aw-icon-chevron-down" aria-label="Next match" severity="secondary" text
                  :disabled="!matches.length" @click="stepMatch(1)" />
              </template>
              <Button label="Search index" severity="secondary" outlined :loading="searchBusy" :disabled="!sourceSearch.trim()"
                v-tooltip.bottom="'Include transcripts and section notes'" @click="runContentSearch([selected.id])" />
              <Button icon="aw-icon aw-icon-x" aria-label="Close search" text severity="secondary" @click="toggleFind" />
            </div>
            <div v-if="searchedIndex" class="inline-search-results">
              <span v-if="!sourceResults.length" role="status">No indexed passages found.</span>
              <button v-for="result in sourceResults" :key="result.citation_id" @click="openSearchResult(result)">
                <strong>Page {{ result.page }}<template v-if="result.heading_path?.length"> · {{ result.heading_path.join(' › ') }}</template></strong>
                <span>{{ result.excerpt }}</span>
              </button>
            </div>
          </div>
          <div ref="viewport" class="detail-content preview-view" tabindex="0" aria-label="Document preview" :style="viewerStyle">
            <div v-if="current?.image_only && showTextView" class="scan-notice">
              <i class="aw-icon aw-icon-image" />
              <div>
                <strong>{{ selected.analysis_vision_used && selected.analysis_validity_state === 'current' ? 'Visual source—analysis available' : 'Visual source' }}</strong>
                <p v-if="selected.analysis_vision_used && selected.analysis_validity_state === 'current'">The extracted-text view is empty, but the current reading includes an AI-derived visual transcription.</p>
                <p v-else-if="visionAvailable">This page has insufficient extractable text. Analyse it with the configured vision profile; the original remains the authoritative source.</p>
                <p v-else>This page has insufficient extractable text. You can start analysis now; it will remain an open item without a model charge until a vision profile is configured.</p>
              </div>
            </div>
            <section v-if="showFields && analysis?.effective" class="fields-view">
              <StructuredEvidenceSheet
                :records="analysis.effective.records ?? []"
                :schema="analysis.effective.schema_ref"
                :citations="analysis.effective.citations"
                :validated="analysis.status.analysis_coverage_state === 'complete'"
                :documents="documents"
                :current-document-id="selected.id"
                :active-key="activeHighlightKey"
                @cite="openCitation"
                @open-document="selectDocument($event, 1)"
                @hover="hoveredHighlightKey = $event"
                @focus-field="focusField"
              />
            </section>
            <PdfHighlightViewer
              v-else-if="showPdfSheet"
              :workspace-id="props.workspace.id"
              :document-id="selected.id"
              :page="currentPage"
              :page-count="totalViewerPages"
              :items="pdfHighlightItems"
              :notes="pdfNoteItems"
              :active-key="activeHighlightKey"
              :active-note-key="activeNoteKey"
              :cache-bust="selected.sha1"
              :show-fields="pdfShowFields"
              :show-notes="pdfShowNotes"
              hide-bar
              @update:page="currentPage = $event"
              @hover="hoveredHighlightKey = $event"
              @select="onHighlightSelect"
              @select-note="onPdfNoteSelect"
              @edit-notes="editNotes"
              @loaded="measure"
            />
            <img v-else-if="isImage" :key="selected.sha1" class="document-image" @load="onImageLoad" :src="fileUrl" :alt="selected.title" />
            <div v-else-if="isDocx && sourceView === 'original'" :key="selected.id" class="docx-stage" @click="activeNoteKey && (activeNoteKey = null)">
              <article v-if="openDocxNote" class="docx-callout" role="dialog" :aria-label="`Audit note ${openDocxNote.number}`" @click.stop>
                <header class="docx-callout-head">
                  <span class="docx-callout-badge">Audit note #{{ openDocxNote.number }}</span>
                  <span class="docx-callout-scope">Highlighted in document</span>
                  <button type="button" class="docx-callout-close" aria-label="Close callout" @click="activeNoteKey = null">
                    <i class="aw-icon aw-icon-x" aria-hidden="true" />
                  </button>
                </header>
                <p class="docx-callout-body">{{ openDocxNote.text }}</p>
                <footer class="docx-callout-foot">
                  <div v-if="docxNotes.length > 1" class="docx-callout-nav">
                    <button type="button" class="docx-callout-step" @click="stepDocxNote(-1)">
                      <i class="aw-icon aw-icon-chevron-left" aria-hidden="true" /> Prev
                    </button>
                    <span class="aw-figure">{{ openDocxNoteIndex + 1 }} / {{ docxNotes.length }}</span>
                    <button type="button" class="docx-callout-step" @click="stepDocxNote(1)">
                      Next <i class="aw-icon aw-icon-chevron-right" aria-hidden="true" />
                    </button>
                  </div>
                  <span class="grow" />
                  <button type="button" class="docx-callout-edit" @click="editNotes">Edit in notes</button>
                </footer>
              </article>
              <span v-if="docxLoading" class="aw-type-meta" role="status">Loading document…</span>
              <div ref="docxContainer" class="docx-frame" :class="{ loading: docxLoading }" :aria-busy="docxLoading" />
            </div>
            <!-- The Text view renders the page's structured Markdown where the
                 extraction produced any, and the plain text where it did not. -->
            <pre v-else-if="activeMatch && current" class="page-text">{{ current.text.slice(0, activeMatch.start) }}<mark>{{ current.text.slice(activeMatch.start, activeMatch.end) }}</mark>{{ current.text.slice(activeMatch.end) }}</pre>
            <MarkdownView v-else-if="currentMarkdown" class="page-text page-markdown" :markdown="currentMarkdown" />
            <pre v-else class="page-text">{{ current?.text || 'No extractable text on this page.' }}</pre>
          </div>
        </main>

        <!-- What was read from it, and the review of that reading. -->
        <aside v-if="selected" class="reading-pane" aria-label="Reading">
          <!-- One reading, no tabs. The notes editor and the model log are
               places reached from its menu, with a way back. -->
          <nav v-if="readingTab !== 'reading'" class="reading-back">
            <button type="button" @click="readingTab = 'reading'">
              <i class="aw-icon aw-icon-chevron-left" aria-hidden="true" />Reading
            </button>
            <span class="reading-where">{{ readingTab === 'notes' ? notesTitle : 'Model activity' }}</span>
          </nav>

          <p v-if="readingChanged" class="strip warn" role="alert">
            <span>The saved reading changed. Copy your edits before reloading.</span>
            <button type="button" @click="discardDraft">Discard edits and reload</button>
          </p>
          <p v-else-if="dirtyReading" class="strip info" role="status">
            <span>Unsaved edits</span>
            <button type="button" :disabled="analysisBusy" @click="discardDraft">Discard edits</button>
          </p>
          <p v-if="selected.analysis_validity_state === 'stale' && !planCandidate" class="strip warn">
            <i class="aw-icon aw-icon-history" aria-hidden="true" />
            <span v-if="isPlan">The source or planning instructions have changed. Refresh this reading before relying on it.</span>
            <span v-else>This reading was made against an earlier version of the file. Refresh it before relying on it.</span>
            <button v-if="!planEvidence" type="button" :disabled="analysisBusy" @click="startAnalysis('refresh')">Refresh</button>
          </p>
          <p v-else-if="isPlan ? planCandidate : selected.candidate_analysis_id" class="strip info">
            <i class="aw-icon aw-icon-git-compare" aria-hidden="true" />
            <span v-if="isPlan && !planReading">The current reading uses the earlier audit format. A planning reading is ready to compare.</span>
            <span v-else>A refreshed reading is waiting.</span>
            <button type="button" @click="readingTab = 'reading'; compareCandidate = true">Compare</button>
          </p>

          <div ref="readingBodyRef" class="reading-body">
            <template v-if="readingTab === 'reading'">
              <!-- AI Classification & Rationale: visible whether or not full analysis has finished. -->
              <section v-if="selectedClassification" class="ai-class-card" :class="{ thin: selectedVocabulary?.thin, other: selectedClassification.isOther }">
                <div class="ai-class-head">
                  <i
                    class="aw-icon by"
                    :class="readingSource?.edited || !selectedClassification.isModel ? 'aw-icon-user-pen' : 'aw-icon-sparkles'"
                    :data-edited="(!selectedClassification.isModel && !readingSource) || readingSource?.edited || null"
                    v-tooltip.top="readingSource?.edited ? 'Edited by auditor' : selectedClassification.isModel ? 'AI classified' : 'Classified by auditor'"
                    role="img"
                    :aria-label="readingSource?.edited ? 'Edited by auditor' : selectedClassification.isModel ? 'AI classified' : 'Classified by auditor'"
                  />
                  <button
                    v-if="isEvidence && !isPlan"
                    type="button"
                    class="ai-class-type ai-class-type-btn"
                    v-tooltip.bottom="'Change document type'"
                    @click="typeReviewOpen = true"
                  >{{ selectedClassification.primary }}</button>
                  <strong v-else class="ai-class-type">{{ selectedClassification.primary }}</strong>
                  <span class="grow" />
                  <Select
                    class="held-select"
                    :modelValue="selected.category"
                    :options="documentCategoryOptions"
                    optionLabel="label"
                    optionValue="value"
                    :disabled="classificationBusy"
                    placeholder="Category"
                    size="small"
                    aria-label="Document category"
                    @update:modelValue="updateClassification"
                  />
                  <UiOverflowMenu :items="readingActions" tooltip="Reading actions" />
                </div>
                <div v-if="selectedClassification.confidence || selectedClassification.rationale || selectedVocabulary || readingSource?.meta" class="ai-class-meta">
                  <template v-if="selectedClassification.confidence">
                    <button
                      v-if="selectedClassification.rationale"
                      type="button"
                      class="conf conf-btn"
                      :data-level="selectedClassification.confidence"
                      :aria-expanded="whyOpen"
                      v-tooltip.bottom="'Show classification rationale'"
                      @click="whyOpen = !whyOpen"
                    >
                      <span class="conf-bars" aria-hidden="true">
                        <i v-for="bar in 3" :key="bar" :class="{ on: bar <= selectedClassification.confidenceBars }" />
                      </span>
                      <span>{{ sentenceCase(selectedClassification.confidence) }} confidence</span>
                      <i class="aw-icon" :class="whyOpen ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" aria-hidden="true" />
                    </button>
                    <span v-else class="conf" :data-level="selectedClassification.confidence">
                      <span class="conf-bars" aria-hidden="true">
                        <i v-for="bar in 3" :key="bar" :class="{ on: bar <= selectedClassification.confidenceBars }" />
                      </span>
                      {{ sentenceCase(selectedClassification.confidence) }} confidence
                    </span>
                  </template>
                  <button
                    v-else-if="selectedClassification.rationale"
                    type="button"
                    class="fields-link"
                    :aria-expanded="whyOpen"
                    @click="whyOpen = !whyOpen"
                  >
                    Why
                    <i class="aw-icon" :class="whyOpen ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" aria-hidden="true" />
                  </button>
                  <template v-if="selectedVocabulary">
                    <span v-if="selectedClassification.confidence || selectedClassification.rationale" aria-hidden="true">·</span>
                    <button
                      type="button"
                      class="fields-link"
                      v-tooltip.bottom="`Induced from ${plural(selectedVocabulary.documents_read.length, 'document')}`"
                      @click="fieldsOpen = !fieldsOpen"
                    >
                      {{ plural(selectedVocabulary.fields.length, 'schema field') }}
                      <i class="aw-icon" :class="fieldsOpen ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" />
                    </button>
                    <template v-if="selectedHeldFields.length">
                      <span aria-hidden="true">·</span>
                      <span class="aw-type-meta held-count">{{ plural(selectedHeldFields.length, 'held field') }}</span>
                    </template>
                  </template>
                  <template v-if="readingSource?.meta">
                    <span v-if="selectedClassification.confidence || selectedClassification.rationale || selectedVocabulary" aria-hidden="true">·</span>
                    <span class="aw-type-meta">{{ readingSource.meta }}</span>
                  </template>
                </div>
                <p v-if="whyOpen && selectedClassification.rationale" class="ai-class-rationale">{{ selectedClassification.rationale }}</p>
                <p v-if="selectedVocabulary?.thin" class="strip warn inline">
                  <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
                  <span>{{ thinReason(selectedVocabulary) }}</span>
                </p>
                <div v-if="selectedHeldFields.length" class="held-fields-box">
                  <p class="strip warn inline">
                    <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
                    <span>{{ plural(selectedHeldFields.length, 'candidate field') }} pending review.</span>
                  </p>
                  <table class="vocabulary-fields">
                    <tbody>
                      <tr v-for="held in selectedHeldFields" :key="held.name">
                        <td class="vf-name">{{ held.name }}</td>
                        <td class="vf-role">{{ held.source_document_id ? documentTitleById(held.source_document_id) : '' }}</td>
                        <td class="vf-unread">{{ held.detail || held.reason }}</td>
                        <td class="vf-actions">
                          <Button
                            label="Accept"
                            size="small"
                            text
                            severity="success"
                            :loading="heldFieldBusy === held.name"
                            :disabled="heldFieldBusy !== null"
                            @click="decideHeldField(held.name, 'accept')"
                          />
                          <Button
                            label="Reject"
                            size="small"
                            text
                            severity="secondary"
                            :loading="heldFieldBusy === held.name"
                            :disabled="heldFieldBusy !== null"
                            @click="decideHeldField(held.name, 'reject')"
                          />
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <table v-if="selectedVocabulary && fieldsOpen" class="vocabulary-fields">
                  <tbody>
                    <tr v-for="field in selectedVocabulary.fields" :key="field.name">
                      <td class="vf-name">{{ field.name }}</td>
                      <td class="vf-role">{{ field.role }}</td>
                      <td class="vf-fill aw-figure" :class="{ partial: field.fill_count < selectedVocabulary.documents_read.length }">
                        {{ field.fill_count }} / {{ selectedVocabulary.documents_read.length }}
                      </td>
                      <td class="vf-unread">
                        <span
                          v-if="field.unread.length"
                          v-tooltip.left="`${field.unread.length} document(s) were read before this field existed, so their silence about it means nobody asked — not that they do not state it.`"
                        >{{ field.unread.length }} never asked</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </section>

              <UiEmptyState
                v-if="!analysis?.effective"
                icon="aw-icon aw-icon-sparkles"
                :title="planEvidence ? 'Transaction evidence' : 'Not analysed yet'"
                :description="planEvidence
                  ? 'Transaction evidence is analysed in audit engagements. If this is a planning document, correct its category above.'
                  : isPlan ? 'Generate a summary and planning notes with references to the source.' : 'Analyse this document to extract key fields and summary notes.'"
                compact
              >
                <Button v-if="!planEvidence" label="Analyse document" icon="aw-icon aw-icon-sparkles" :loading="analysisBusy" @click="startAnalysis('analyze')" />
              </UiEmptyState>
              <template v-else>
                <section v-if="compareCandidate && planCandidate" class="candidate-compare">
                  <h4>Refreshed planning reading</h4>
                  <MarkdownView
                    :markdown="chipCitationsInMarkdown(planCandidate.summary_markdown, planCandidate.citations)"
                    @click="previewCandidateCitation"
                  />
                  <h4>Planning implications</h4>
                  <MarkdownView
                    :markdown="chipCitationsInMarkdown(planCandidate.audit_notes_markdown, planCandidate.citations)"
                    @click="previewCandidateCitation"
                  />
                  <div v-if="candidatePassages.length" class="candidate-passages" aria-live="polite">
                    <blockquote v-for="passage in candidatePassages" :key="passage.id">
                      p.{{ passage.page }} · {{ passage.excerpt || passage.description }}
                    </blockquote>
                  </div>
                  <p v-if="planCandidate.coverage?.state === 'partial'" class="coverage-warning">Partial source coverage</p>
                  <div class="candidate-actions">
                    <Button label="Accept it as the reading" icon="aw-icon aw-icon-check" size="small" severity="secondary" outlined @click="acceptCandidate" />
                    <Button label="Close comparison" text size="small" @click="compareCandidate = false" />
                  </div>
                </section>
                <h4 v-if="compareCandidate && planCandidate">Current reading</h4>
                <!-- What the AI noticed that a person should weigh. -->
                <section v-if="findings.length" class="observations-card">
                  <header class="observations-head">
                    <span class="observations-title">
                      <i class="aw-icon" :class="isPlan ? 'aw-icon-sparkles' : 'aw-icon-triangle-alert'" aria-hidden="true" />
                      <strong v-if="planReading">{{ plural(findings.length, 'planning implication') }}</strong>
                      <strong v-else-if="isPlan">Earlier notes</strong>
                      <strong v-else>AI noted {{ plural(findings.length, 'observation') }}</strong>
                    </span>
                    <button type="button" class="obs-link" @click="readingTab = 'notes'">Edit</button>
                  </header>
                  <ol class="observations-list">
                    <li v-for="(obs, index) in observationParts" :key="index">
                      <button
                        type="button"
                        class="obs-item"
                        :class="{ active: activeNoteKey === `note:${index + 1}` }"
                        @click="focusObservation(index)"
                      >
                        <span class="obs-num aw-figure">{{ index + 1 }}</span>
                        <span class="obs-text">{{ obs.text }}</span>
                      </button>
                      <!-- Chips sit beside the button, not in it: a button cannot hold buttons. -->
                      <span v-if="obs.chips.length" class="obs-cites">
                        <button
                          v-for="chip in obs.chips"
                          :key="chip.page"
                          type="button"
                          class="cite-chip"
                          :title="plural(chip.ids.length, 'passage') + ' on page ' + chip.page"
                          @click="openCitationById(chip.ids[0])"
                        >p.{{ chip.page }}</button>
                      </span>
                    </li>
                  </ol>
                  <button
                    v-if="findings.length > 3"
                    type="button"
                    class="obs-more"
                    @click="showAllObservations = !showAllObservations"
                  >
                    {{ showAllObservations ? 'Show fewer' : `Show all ${findings.length} ${planReading ? 'implications' : 'observations'}` }}
                  </button>
                </section>

                <div v-if="analysis.status.analysis_coverage_state === 'partial'" class="coverage-warning">
                  <i class="aw-icon aw-icon-triangle-alert" />
                  <div>
                    <strong>Partial source coverage</strong>
                    <p>Text pages: {{ analysis.effective.coverage.text_analyzed_pages?.join(', ') || '—' }} · Visual pages: {{ analysis.effective.coverage.vision_analyzed_pages?.join(', ') || '—' }}</p>
                    <ul v-if="analysis.effective.coverage.omissions?.length">
                      <li v-for="item in analysis.effective.coverage.omissions" :key="`${item.page}:${item.reason}`">Page {{ item.page }} — {{ item.reason.replaceAll('_', ' ') }}</li>
                    </ul>
                    <p v-else>Omitted pages: {{ analysis.effective.coverage.omitted_pages.join(', ') || '—' }}</p>
                  </div>
                </div>

                <!-- Prose summary for planning/policy/minutes documents -->
                <template v-if="!hasStructuredSummary">
                  <MarkdownEditor v-if="editingReading" ref="summaryEditor" v-model="summaryDraft" class="reading-editor" />
                  <MarkdownView v-else :markdown="summaryChipped" class="reading-text" @click="onChipClick" />
                </template>

                <!-- Structured extracted fields right beside the PDF -->
                <section v-if="analysis.effective.records?.length" class="inline-fields-section">
                  <header class="inline-fields-head">
                    <h4 class="fields-title">
                      <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
                      {{ plural(structuredFieldCount, 'field') }} read by AI
                    </h4>
                    <span class="grow" />
                    <button
                      type="button"
                      class="expand-fields-link"
                      @click="sourceView = 'fields'; pane = 'original'"
                    >
                      Expand <i class="aw-icon aw-icon-arrow-right" aria-hidden="true" />
                    </button>
                  </header>
                  <p v-if="fieldsContext" class="fields-context">{{ fieldsContext }}</p>
                  <StructuredEvidenceSheet
                    compact
                    :records="analysis.effective.records ?? []"
                    :schema="analysis.effective.schema_ref"
                    :citations="analysis.effective.citations"
                    :validated="analysis.status.analysis_coverage_state === 'complete'"
                    :documents="documents"
                    :current-document-id="selected.id"
                    :active-key="activeHighlightKey"
                    @cite="openCitation"
                    @open-document="selectDocument($event, 1)"
                    @hover="hoveredHighlightKey = $event"
                    @focus-field="focusField"
                  />
                </section>

                <section v-if="!isPlan && compareCandidate && analysis.candidate" class="candidate-compare">
                  <h4>The refreshed reading</h4>
                  <MarkdownView :markdown="analysis.candidate.summary_markdown" />
                  <div class="candidate-actions">
                    <Button v-if="!hasStructuredSummary" label="Use its summary" size="small" severity="secondary" outlined @click="summaryDraft = analysis.candidate.summary_markdown; editingReading = true" />
                    <Button label="Use its notes" size="small" severity="secondary" outlined @click="notesDraft = analysis.candidate.audit_notes_markdown; readingTab = 'notes'" />
                    <Button label="Accept it as the reading" icon="aw-icon aw-icon-check" size="small" severity="secondary" outlined @click="acceptCandidate" />
                  </div>
                </section>

                <!-- When structured fields already carry inline p.N badges, tuck raw source fragments behind a disclosure so they don't dominate the pane. -->
                <!-- The passages behind the reading: folded, then by page, one line each.
                     The chips in the prose are the way in; this is the full record. -->
                <details v-if="analysis.effective.citations.length" class="source-excerpts">
                  <summary>
                    Sources · <span class="aw-figure">{{ plural(analysis.effective.citations.length, 'passage') }}</span>
                    <span v-if="citedCount" class="sources-cited"> · {{ citedCount }} cited above</span>
                  </summary>
                  <div v-if="citedCount && citedCount < analysis.effective.citations.length" class="sources-scope" role="group" aria-label="Which passages to list">
                    <button type="button" :class="{ active: effectiveSourceScope === 'cited' }" @click="sourceScope = 'cited'">Cited above <span class="aw-figure">{{ citedCount }}</span></button>
                    <button type="button" :class="{ active: effectiveSourceScope === 'all' }" @click="sourceScope = 'all'">All <span class="aw-figure">{{ analysis.effective.citations.length }}</span></button>
                  </div>
                  <details
                    v-for="group in sourceGroups"
                    :key="group.page"
                    class="source-page"
                    :open="group.page === currentPage || undefined"
                  >
                    <summary>
                      <span>Page {{ group.page }}</span>
                      <span class="source-count aw-figure">{{ group.items.length }}</span>
                    </summary>
                    <button
                      v-for="citation in group.items"
                      :key="citation.id"
                      type="button"
                      class="source-line"
                      :class="{ cited: citedInReading.has(citation.id) }"
                      :title="citationLine(citation)"
                      @click="openCitation(citation)"
                    >
                      <span class="source-id aw-figure">{{ citation.id }}</span>
                      <span v-if="citation.evidence_kind === 'visual'" class="visual-tag">AI visual</span>
                      <span class="source-text">{{ citationLine(citation) }}</span>
                    </button>
                  </details>
                </details>
                <p v-else class="muted">No citations.</p>
              </template>
            </template>

            <template v-else-if="readingTab === 'notes'">
              <p v-if="isPlan" class="aw-type-meta notes-hint">Record possible exposures and questions for planning. Editing these notes leaves risk assessments unchanged.</p>
              <p v-else class="aw-type-meta notes-hint">Auditor notes (not control-test evidence).</p>
              <MarkdownEditor ref="notesEditor" v-model="notesDraft" class="reading-editor" />
              <div class="notes-actions">
                <Button v-if="analysis?.review.audit_notes_override != null" label="Revert to generated" text size="small" severity="secondary" @click="revertAnalysisField('notes')" />
                <span class="grow" />
                <Button label="Save notes" icon="aw-icon aw-icon-save" size="small" severity="secondary" outlined :disabled="!analysis?.effective || readingChanged" :loading="analysisBusy" @click="saveAnalysis(false)" />
              </div>
            </template>

            <div v-else class="timeline">
              <article v-for="item in activity" :key="item.id"><i class="aw-icon aw-icon-sparkles" /><div><strong>{{ sentenceCase(item.purpose) }} · {{ sentenceCase(item.disposition) }}</strong><p>{{ item.at }}</p><p v-if="item.page_ranges?.length">Pages {{ item.page_ranges.join(', ') }}</p></div></article>
              <p v-if="!activity.length" class="muted">No activity recorded for this document.</p>
              <details class="technical-details">
                <summary>File details</summary>
                <dl><div v-if="selected.relative_path"><dt>Imported path</dt><dd>{{ selected.relative_path }}</dd></div><div><dt>Added</dt><dd>{{ selected.created }}</dd></div><div v-if="selected.updated"><dt>Replaced</dt><dd>{{ selected.updated }}</dd></div></dl>
              </details>
            </div>
          </div>

          <!-- Human-in-the-loop review bar where the reading ends. -->
          <footer v-if="analysis?.effective" class="reading-foot">
            <!-- The hand-over, said plainly: the AI drafted this, and it is
                 yours to accept. -->
            <p class="foot-state" :data-reviewed="isReviewed(selected) || null">
              <template v-if="isReviewed(selected)">
                <i class="aw-icon aw-icon-check" aria-hidden="true" />
                <span>Reviewed by you<template v-if="readingSource?.edited"> · edited</template></span>
              </template>
              <template v-else>
                <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
                <span>Drafted by AI<template v-if="readingSource?.edited">, edited by you</template> · <b>waiting for your review</b></span>
              </template>
            </p>
            <div class="foot-row">
              <span class="list-step">
                <Button
                  icon="aw-icon aw-icon-chevron-left"
                  size="small"
                  text
                  severity="secondary"
                  aria-label="Previous document"
                  :disabled="!previousDoc"
                  @click="previousDoc && selectDocument(previousDoc.id, 1)"
                />
                <span class="aw-figure">{{ listPosition }}</span>
                <Button
                  icon="aw-icon aw-icon-chevron-right"
                  size="small"
                  text
                  severity="secondary"
                  aria-label="Next document"
                  :disabled="!followingDoc"
                  @click="followingDoc && selectDocument(followingDoc.id, 1)"
                />
              </span>
              <template v-if="editingReading">
                <Button label="Cancel" size="small" text severity="secondary" @click="cancelReadingEdit" />
                <Button label="Save edits" icon="aw-icon aw-icon-save" size="small" severity="secondary" outlined :loading="analysisBusy" :disabled="readingChanged" @click="saveReadingEdit" />
              </template>
              <Button
                v-else-if="readingTab === 'reading' && !hasStructuredSummary"
                label="Edit"
                icon="aw-icon aw-icon-pencil"
                size="small"
                severity="secondary"
                outlined
                @click="editingReading = true"
              />
              <span class="grow" />
            <Button
              v-if="!isReviewed(selected)"
              :label="nextToReview ? 'Mark reviewed and next' : 'Mark reviewed'"
              icon="aw-icon aw-icon-check"
              size="small"
              :loading="analysisBusy"
              :disabled="readingChanged"
              @click="markReviewedAndNext"
            />
            <Button
              v-else
              label="Next to review"
              icon="aw-icon aw-icon-arrow-right"
              iconPos="right"
              size="small"
              severity="secondary"
              outlined
              :disabled="!nextToReview"
              @click="nextToReview && selectDocument(nextToReview.id, 1)"
            />
            </div>
          </footer>
        </aside>
      </div>
    </div>
    <p v-else-if="!inventoryReady" class="aw-type-meta">Loading documents…</p>
    <UiEmptyState
      v-else
      icon="aw-icon aw-icon-file-plus"
      :title="isPlan ? 'Add planning documents' : 'Add engagement documents'"
      :description="isPlan ? 'Upload policies, regulations, minutes or background material.' : 'Upload policies, contracts, evidence, and reports.'"
    >
      <Button label="Add documents" icon="aw-icon aw-icon-plus" @click="emit('import-requested')" />
    </UiEmptyState>
    </template>

    <VisionSettingsDrawer
      v-model:visible="visionSettingsOpen"
      @saved="() => void agent.refreshStatus()"
    />

    <DocumentTypeReview
      v-if="!isPlan"
      v-model="typeReviewOpen"
      :workspace-id="props.workspace.id"
      @retyped="onRetyped"
      @error="(summary, error) => toast.add({ severity: 'error', summary, detail: String(error), life: 5000 })"
    />
  </section>
</template>

<style scoped>
.documents-tab { display: flex; flex-direction: column; gap: .75rem; height: 100%; min-height: 36rem; min-width: 0; }
.documents-tab.embedded { height: auto; min-height: 0; }
.embedded .documents-index { overflow: visible; }
.embedded .index-toolbar { padding: 0; border: none; background: transparent; }
.grow { flex: 1; }

/* --- the header: the AI's steps, then yours ------------------------------ */
.pipeline {
  display: flex; align-items: center; flex-wrap: wrap; gap: 2px;
  margin: 0 0 0 .5rem; padding: 3px; list-style: none;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}
.step {
  display: inline-flex; align-items: center; gap: .35rem;
  padding: .25rem .6rem; border-radius: calc(var(--aw-radius-control) - 2px);
  color: var(--aw-ink-soft); font-size: var(--aw-text-xs); white-space: nowrap;
}
.step[data-by='ai'] { background: color-mix(in srgb, var(--aw-accent-soft) 70%, transparent); }
.step[data-by='ai'] > .aw-icon { color: var(--aw-accent); }
.step[data-by='you'] > .aw-icon { color: var(--aw-teal); }
.step b { color: var(--aw-ink-strong); font-weight: 600; }
.step .muted { color: var(--aw-muted); }
.step-sep { color: var(--aw-border-strong); font-size: var(--aw-text-xs); }
.step-action {
  display: inline-flex; align-items: center; gap: .25rem;
  margin-left: .15rem; padding: .05rem .45rem;
  border: 1px solid var(--aw-accent-line); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-accent);
  font: inherit; font-size: var(--aw-text-2xs); font-weight: 600; cursor: pointer;
}
.step-action:hover:not(:disabled) { border-color: var(--aw-accent); }
.step-action:disabled { opacity: .6; cursor: default; }
.step-action[data-tone='warn'] { border-color: var(--aw-warn-line); color: var(--aw-warn-ink); }
.step-action[data-tone='warn']:hover { border-color: var(--aw-warn); }
.step-action .aw-icon { font-size: var(--aw-text-2xs); }

/* A running background job, not a problem to be solved. */
.indexing-chip { display: inline-flex; align-items: center; gap: .4rem; min-height: var(--aw-control-height-sm); padding: .2rem .6rem; border: 1px solid var(--aw-info-line); border-radius: var(--aw-radius-pill); background: var(--aw-info-soft); color: var(--aw-info); font-size: var(--aw-text-xs); font-weight: 600; white-space: nowrap; }

/* --- review header (back + switcher + stepper) ---------------------------- */
.review-head { gap: .5rem; }
.back-to-index {
  display: inline-flex; align-items: center; gap: .35rem;
  padding: .25rem .45rem; border: 0; border-radius: var(--aw-radius-control);
  background: transparent; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-sm); font-weight: 600;
  cursor: pointer; white-space: nowrap;
}
.back-to-index:hover { background: var(--aw-raised); color: var(--aw-ink-strong); }
.head-sep { color: var(--aw-border-strong); font-size: var(--aw-text-sm); }
.review-head :deep(.doc-switcher.p-select) { width: min(24rem, 42vw); min-width: 11rem; }
.head-step { margin-left: .125rem; }

/* --- View 1: Full-width Documents Index ----------------------------------- */
.documents-index {
  flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; gap: .75rem;
  overflow-y: auto; overscroll-behavior: contain; padding-bottom: 1rem;
}
.index-toolbar {
  display: flex; align-items: center; flex-wrap: wrap; gap: .5rem;
  padding: .625rem .75rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.index-search { flex: 1 1 14rem; max-width: 24rem; min-width: 10rem; }
.index-search :deep(.p-inputtext) { width: 100%; }
.index-toolbar :deep(.refine-select.p-select) { min-width: 10rem; min-height: 1.75rem; }
.index-toolbar :deep(.refine-select .p-select-label) { padding: .125rem .25rem .125rem .5rem; font-size: var(--aw-text-xs); }
.index-results { display: flex; flex-direction: column; gap: .35rem; padding: .75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.index-groups { display: flex; flex-direction: column; gap: .75rem; }
.index-group { margin-bottom: 0; padding: .25rem .625rem .625rem; }
.index-type-head { padding: 0 .25rem .25rem; }
.doc-tile-badge { transform: scale(1.25); }
.status-ok { color: var(--aw-ok); font-weight: 500; }
.status-warn { color: var(--aw-warn-ink); font-weight: 600; }
.status-muted { color: var(--aw-muted); }

/* --- View 2: Two-column Document Review (Original | Reading) -------------- */
.document-layout { container: documents / inline-size; flex: 1 1 auto; min-height: 0; display: flex; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); overflow: hidden; }
.document-grid {
  flex: 1; min-width: 0; min-height: 0; display: grid;
  grid-template-columns: minmax(0, 1.25fr) minmax(22rem, .85fr);
  grid-template-rows: minmax(0, 1fr);
  grid-template-areas: "viewer reading";
}
@container documents (width > 50rem) {
  .document-grid.focused { grid-template-columns:minmax(0,1fr); grid-template-areas:"viewer"; }
  .document-grid.focused .reading-pane { display:none; }
}
.viewer-pane { grid-area: viewer; }
.reading-pane { grid-area: reading; }
.pane-switch { display: none; }

/* Too narrow for two columns: the original and the reading share one, and
   a switch above it says which is showing. */
@container documents (max-width: 50rem) {
  .focus-view { display:none; }
  .document-grid {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
    grid-template-areas: "switch" "pane";
  }
  .pane-switch { grid-area: switch; display: flex; gap: 2px; margin: .5rem .75rem 0; padding: 3px; border-radius: var(--aw-radius-control); background: var(--aw-raised); align-self: start; justify-self: start; }
  .pane-switch button { display: inline-flex; align-items: center; gap: .375rem; height: 1.75rem; padding: 0 .75rem; border: 0; border-radius: 6px; background: transparent; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-sm); cursor: pointer; }
  .pane-switch button.on { background: var(--aw-panel); color: var(--aw-ink-strong); font-weight: 600; box-shadow: var(--aw-shadow-sm); }
  .switch-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--aw-warn); }
  .viewer-pane, .reading-pane { grid-area: pane; border-left: 0; }
  .document-grid[data-pane='reading'] .viewer-pane,
  .document-grid[data-pane='original'] .reading-pane { display: none; }
}

/* --- the list ------------------------------------------------------------- */
.document-rail { min-height: 0; padding: .75rem; border-right: 1px solid var(--aw-border); background: var(--aw-canvas); overflow-x: hidden; overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; }
.rail-tools { position: sticky; top: -.75rem; z-index: 1; display: flex; flex-direction: column; gap: .45rem; margin: -.75rem -.75rem .625rem; padding: .75rem; border-bottom: 1px solid var(--aw-border); background: var(--aw-canvas); }
.rail-tools :deep(.p-iconfield) { width: 100%; min-width: 0; }
.rail-tools :deep(.p-inputtext) { width: 100%; }
.rail-review-seg { align-self: flex-start; }
.rail-filters { display: flex; align-items: center; gap: .5rem; min-width: 0; }
.rail-filters :deep(.refine-select.p-select) { flex: 1 1 auto; min-width: 0; min-height: 1.75rem; }
.rail-filters :deep(.refine-select .p-select-label) { padding: .125rem .25rem .125rem .5rem; font-size: var(--aw-text-xs); }
.group-by { display: inline-flex; align-items: center; gap: .2rem; flex: none; padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; text-transform: capitalize; white-space: nowrap; cursor: pointer; }
.rail-empty { padding: 2rem .5rem; text-align: center; color: var(--aw-muted); }

/* Each category is its own band, so the rules and the transactions tested
   against them never read as one list: a different icon, and a different
   ground, so the difference survives without colour. */
.doc-group { display: grid; gap: .125rem; margin-bottom: .625rem; padding: 0 .25rem .375rem; border-radius: var(--aw-radius-surface); }
.doc-group[data-category='regulation'], .doc-group[data-category='policy'] { background: color-mix(in srgb, var(--aw-info-soft) 75%, transparent); }
.doc-group[data-category='minutes'], .doc-group[data-category='background'] { background: var(--aw-raised); }
.doc-group[data-category='evidence'] { border: 1px solid var(--aw-border); background: var(--aw-panel); }
.group-head { display: flex; align-items: center; gap: .6rem; width: 100%; margin: 0; padding: .55rem .4rem .4rem; border: 0; border-radius: var(--aw-radius-control); background: transparent; color: var(--aw-muted); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; text-align: left; cursor: pointer; }
.group-head:hover .group-name { color: var(--aw-teal-strong); }
.cat-tile { display: inline-grid; place-items: center; flex: none; width: 1.75rem; height: 1.75rem; border-radius: var(--aw-radius-control); background: var(--aw-panel); color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.doc-group[data-category='regulation'] .cat-tile, .doc-group[data-category='policy'] .cat-tile { background: var(--aw-info-line); color: var(--aw-info); }
.doc-group[data-category='evidence'] .cat-tile { background: var(--aw-ink-strong); color: var(--aw-panel); }
.group-copy { display: flex; flex-direction: column; min-width: 0; flex: 1; }
.group-name { overflow: hidden; color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 700; text-overflow: ellipsis; white-space: nowrap; }
.group-count { color: var(--aw-muted); font-weight: 500; }
.group-role { overflow: hidden; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.group-chev { flex: none; color: var(--aw-muted); }
.doc-section { display: grid; gap: .125rem; }
.type-head { display: flex; align-items: center; gap: .35rem; margin: .35rem 0 0; padding: 0 .5rem 0 2.75rem; color: var(--aw-ink-soft); font-size: var(--aw-text-2xs); font-weight: 600; }
.type-head .aw-figure { color: var(--aw-muted); font-weight: 500; }
.type-head .ai-mark { color: var(--aw-accent); font-size: var(--aw-text-2xs); }
.type-head[data-warn] { color: var(--aw-warn-ink); }
.doc-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: .55rem; width: 100%; padding: .3rem .5rem .3rem .6rem; border: 1px solid transparent; border-radius: var(--aw-radius-control); background: transparent; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.doc-row:hover { border-color: var(--aw-border); background: var(--aw-panel); }
.doc-row.active { border-color: var(--aw-teal-line); background: var(--aw-teal-soft); }
.dot { width: 8px; height: 8px; flex: none; border-radius: 50%; background: var(--aw-border-strong); }
.dot[data-tone='ok'] { background: var(--aw-ok); }
.dot[data-tone='warn'] { background: var(--aw-warn); }
.dot[data-tone='bad'] { background: var(--aw-danger); }
.dot[data-tone='info'] { background: var(--aw-info); }
.doc-name { overflow: hidden; color: var(--aw-ink); font-size: var(--aw-text-sm); font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.doc-ref { font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); letter-spacing: -0.01em; }
.doc-row.active .doc-name { color: var(--aw-teal-strong); font-weight: 600; }
.doc-meta { overflow: hidden; color: var(--aw-muted); font-size: var(--aw-text-xs); text-overflow: ellipsis; white-space: nowrap; }
.doc-meta [data-tone='warn'] { color: var(--aw-warn-ink); }
.doc-meta [data-tone='bad'] { color: var(--aw-danger); }
.doc-meta [data-tone='agent'] { color: var(--aw-accent); }
.reviewed-mark { color: var(--aw-ok); font-size: var(--aw-text-sm); }
.rail-deep-search { display: flex; align-items: center; gap: .45rem; width: 100%; margin-top: .7rem; padding: .5rem .6rem; border: 1px dashed var(--aw-border); border-radius: var(--aw-radius-control); background: transparent; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); text-align: left; cursor: pointer; }
.rail-deep-search:hover { border-color: var(--aw-teal); background: var(--aw-teal-soft); }
.rail-deep-search span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rail-results { display: flex; flex-direction: column; gap: .3rem; margin-top: .6rem; }
.rail-results-head { display: flex; align-items: baseline; justify-content: space-between; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
.rail-results-head button { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); cursor: pointer; }
.rail-result { display: flex; flex-direction: column; gap: 2px; width: 100%; padding: .45rem .55rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); font: inherit; text-align: left; cursor: pointer; }
.rail-result:hover { border-color: var(--aw-teal-line); background: var(--aw-teal-soft); }
.rail-result .excerpt { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; overflow: hidden; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.4; }

/* --- the original --------------------------------------------------------- */
.viewer-pane { min-width: 0; min-height: 0; display: flex; flex-direction: column; overflow: hidden; background: var(--aw-raised); }
/* One row. A control keeps its label whole and the filename gives way. */
.viewer-head { display: flex; align-items: center; gap: .375rem; min-height: 3rem; padding: .375rem .75rem; border-bottom: 1px solid var(--aw-border); background: var(--aw-panel); }
.viewer-head > :deep(.p-button), .viewer-head > .source-toggle, .viewer-head > .viewer-layers { flex: none; }
.viewer-head h2 { flex: 0 1 auto; min-width: 3rem; margin: 0 0 0 .25rem; overflow: hidden; color: var(--aw-ink-strong); font-size: var(--aw-text-base); font-weight: 600; letter-spacing: 0; text-overflow: ellipsis; white-space: nowrap; }
.viewer-head :deep(.find-on) { color: var(--aw-teal); }
.viewer-layers { margin-left:auto; display: inline-flex; align-items: center; gap: .25rem; }
.layer-pill {
  display: inline-flex; align-items: center; gap: .25rem;
  height: 1.625rem; padding: 0 .5rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-pill);
  background: var(--aw-canvas); color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600;
  cursor: pointer; white-space: nowrap;
}
.layer-pill:hover { border-color: var(--aw-border-strong); color: var(--aw-ink-strong); }
.layer-pill.on { border-color: var(--aw-accent-line); background: var(--aw-accent-soft); color: var(--aw-accent); }
.layer-pill.warn.on { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.layer-pill .aw-icon { font-size: var(--aw-text-2xs); }
.source-toggle { display: flex; padding: 2px; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.source-toggle button { height: 1.5rem; padding: 0 .625rem; border: 0; border-radius: 6px; background: transparent; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); cursor: pointer; white-space: nowrap; }
.source-toggle button.active { background: var(--aw-panel); color: var(--aw-ink-strong); font-weight: 600; box-shadow: var(--aw-shadow-sm); }
.detail-content { flex: 1 1 auto; min-height: 0; padding: 1rem; overflow-y: auto; overscroll-behavior: contain; }
.preview-view { display:flex; flex-direction:column; overflow:auto; scrollbar-gutter:stable; overflow-anchor:none; }
.preview-view:focus-visible { outline:2px solid var(--aw-teal); outline-offset:-2px; }
.preview-view .page-text { font-size:calc(1rem * var(--doc-scale)); overflow-wrap:anywhere; }
.preview-view > * { flex: none; }
.document-find { padding:.35rem .75rem; border-bottom:1px solid var(--aw-border); background:var(--aw-panel); font-size:var(--aw-text-xs); color:var(--aw-muted); }
.source-search-bar { display:flex; align-items:center; flex-wrap:wrap; gap:.2rem; }
.source-search-bar .p-inputtext { flex:1; min-width:7rem; }
.source-search-bar .aw-figure { padding:0 .25rem; }
.inline-search-results { display:grid; gap:.5rem; margin-top:.35rem; max-height:20vh; overflow:auto; }
.page-text mark { background:var(--aw-warn-soft); color:var(--aw-warn-ink); outline:2px solid var(--aw-warn); }
.inline-search-results button { display: grid; gap: .35rem; width: 100%; padding: .75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); color: inherit; font: inherit; text-align: left; cursor: pointer; }
.inline-search-results button:hover { border-color: var(--aw-teal); }
.inline-search-results span { color: var(--aw-muted); line-height: 1.45; }
.scan-notice { display: flex; gap: .75rem; padding: .9rem; margin-bottom: .75rem; border: 1px solid var(--aw-warn-line); border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); }
.scan-notice p { margin: .25rem 0 0; }
.document-image { display: block; width:var(--doc-page-width); max-width:none; margin:auto; }
/* `flex: 1`, not a height guessed from the chrome above it. */
.docx-stage { display: flex; flex-direction: column; gap: .625rem; flex: 1 1 auto; min-height: 0; position: relative; }
.docx-hl-bar {
  display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .75rem;
  padding: .4rem .65rem;
  border: 1px solid var(--aw-accent-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-accent-soft);
  font-size: var(--aw-text-xs);
}
.docx-hl-stat { display: inline-flex; align-items: center; gap: .35rem; color: var(--aw-ink-strong); }
.docx-hl-stat .aw-icon { color: var(--aw-accent); }
.docx-hl-stat .stat-notes { color: var(--aw-warn-ink); }
.docx-layer-toggle { display: inline-flex; align-items: center; gap: .3rem; color: var(--aw-ink-soft); font-weight: 600; cursor: pointer; user-select: none; }
.docx-layer-toggle input { accent-color: var(--aw-accent); cursor: pointer; }
.docx-layer-toggle.warn input { accent-color: var(--aw-warn); }

.docx-callout {
  position: sticky; top: 0; z-index: 6;
  display: flex; flex-direction: column; gap: .45rem;
  padding: .7rem .85rem;
  border: 1px solid var(--aw-warn-line);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  box-shadow: var(--aw-shadow-lg);
}
.docx-callout-head { display: flex; align-items: center; gap: .45rem; }
.docx-callout-badge { padding: .08rem .45rem; border-radius: var(--aw-radius-pill); background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-2xs); font-weight: 700; }
.docx-callout-scope { flex: 1; min-width: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.docx-callout-close { display: grid; place-items: center; width: 1.4rem; height: 1.4rem; padding: 0; border: 0; border-radius: var(--aw-radius-control); background: transparent; color: var(--aw-muted); cursor: pointer; }
.docx-callout-close:hover { background: var(--aw-raised); color: var(--aw-ink-strong); }
.docx-callout-body { margin: 0; color: var(--aw-ink); font-size: var(--aw-text-xs); line-height: 1.5; }
.docx-callout-foot { display: flex; align-items: center; gap: .5rem; padding-top: .45rem; border-top: 1px solid var(--aw-border); font-size: var(--aw-text-2xs); }
.docx-callout-nav { display: inline-flex; align-items: center; gap: .35rem; color: var(--aw-muted); }
.docx-callout-step { display: inline-flex; align-items: center; gap: .15rem; padding: .15rem .4rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas); color: var(--aw-ink-soft); font: inherit; font-weight: 600; cursor: pointer; }
.docx-callout-step:hover { border-color: var(--aw-teal); color: var(--aw-teal); }
.docx-callout-edit { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-weight: 600; text-decoration: underline; text-underline-offset: 2px; cursor: pointer; }

.docx-frame { width:fit-content; margin-inline:auto; zoom:var(--doc-scale); border-radius: var(--aw-radius-surface); }
.docx-frame.loading { opacity: .5; }
.docx-frame :deep(.docx-wrapper > section.docx:last-child) { margin-bottom:0; }
.docx-frame :deep(.docx-wrapper) { background: transparent; padding: 0; }
.docx-frame :deep(.docx-wrapper > section.docx) { margin: 0 auto 1rem; box-shadow: var(--aw-shadow-md); }
.docx-frame :deep(.aw-docx-cited) {
  background: color-mix(in srgb, var(--aw-accent) 10%, transparent) !important;
  box-shadow: inset 3px 0 0 var(--aw-accent);
  border-radius: 3px;
  transition: background-color 140ms ease, box-shadow 140ms ease;
}
.docx-frame :deep(.aw-docx-cited-active) {
  background: color-mix(in srgb, var(--aw-accent) 22%, transparent) !important;
  box-shadow: inset 4px 0 0 var(--aw-accent), 0 0 0 2px color-mix(in srgb, var(--aw-accent) 30%, transparent);
}
.docx-frame :deep(.aw-docx-note-active) {
  background: color-mix(in srgb, var(--aw-warn) 16%, transparent) !important;
  box-shadow: inset 3px 0 0 var(--aw-warn);
  border-radius: 3px;
}
.docx-frame :deep(.aw-docx-pin) {
  display: inline-flex; align-items: center; justify-content: center;
  width: 1.3rem; height: 1.3rem;
  margin-left: .4rem;
  padding: 0;
  border: 2px solid var(--aw-panel);
  border-radius: 50%;
  background: var(--aw-warn);
  color: var(--aw-on-dark);
  font-family: var(--aw-font-sans);
  font-size: var(--aw-text-2xs);
  font-weight: 800;
  line-height: 1;
  vertical-align: middle;
  cursor: pointer;
  box-shadow: var(--aw-shadow-sm);
  transition: transform 120ms ease, box-shadow 120ms ease;
}
.docx-frame :deep(.aw-docx-pin:hover),
.docx-frame :deep(.aw-docx-pin.active) {
  transform: scale(1.18);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--aw-warn) 32%, transparent), var(--aw-shadow-md);
}
.fields-view { max-width: 56rem; width: 100%; margin: 0 auto; padding: 1rem 1.25rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); box-shadow: var(--aw-shadow-sm); }
.fields-door { display: flex; align-items: center; gap: .5rem; width: 100%; padding: .625rem .75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas); color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-sm); text-align: left; cursor: pointer; }
.fields-door:hover { border-color: var(--aw-teal-line); background: var(--aw-teal-soft); }
.fields-door > span { flex: 1; min-width: 0; }
.fields-door b { color: var(--aw-ink-strong); font-weight: 600; }
.fields-door .aw-icon { color: var(--aw-teal); }
.page-text { min-height: 25rem; margin: 0; padding: 1.35rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); font-family: var(--aw-font-sans); white-space: pre-wrap; line-height: 1.65; box-shadow: var(--aw-shadow-sm); }
/* Rendered Markdown wraps itself; pre-wrap would turn its source newlines into gaps. */
.page-text.page-markdown { white-space: normal; line-height: 1.55; }

/* --- the reading ---------------------------------------------------------- */
.reading-pane { min-width: 0; min-height: 0; display: flex; flex-direction: column; border-left: 1px solid var(--aw-border); background: var(--aw-panel); }
.reading-back { display: flex; align-items: center; gap: .5rem; min-height: 3rem; padding: 0 1rem 0 .5rem; border-bottom: 1px solid var(--aw-border); }
.reading-back button {
  display: inline-flex; align-items: center; gap: .2rem; padding: .25rem .35rem;
  border: 0; border-radius: var(--aw-radius-control); background: none;
  color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer;
}
.reading-back button:hover { background: var(--aw-teal-soft); }
.reading-where { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; }
.reading-body { flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; gap: .75rem; padding: .875rem; overflow-y: auto; overscroll-behavior: contain; font-size: var(--aw-text-sm); line-height: 1.5; }

/* AI classification & rationale header */
.ai-class-card {
  display: flex; flex-direction: column; gap: .35rem;
  padding: 0 0 .625rem;
  border-bottom: 1px solid var(--aw-border);
}
.ai-class-card.thin, .ai-class-card.other {
  padding: .5rem .625rem;
  border: 1px solid var(--aw-warn-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-warn-soft);
}
/* One non-wrapping line: icon, type, category select, overflow menu. */
.ai-class-head { display: flex; align-items: center; flex-wrap: nowrap; gap: .375rem; min-width: 0; }
.ai-class-head .by { flex: none; color: var(--aw-accent); font-size: var(--aw-text-sm); }
.ai-class-head .by[data-edited] { color: var(--aw-ink-soft); }
.ai-class-head :deep(.p-button) { flex: none; width: 1.75rem; height: 1.75rem; }
.ai-class-head :deep(.held-select.p-select) { flex: none; min-height: 1.75rem; }
.ai-class-head :deep(.held-select .p-select-label) { padding: .125rem .25rem .125rem .5rem; font-size: var(--aw-text-xs); font-weight: 600; }
.ai-class-type {
  min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  color: var(--aw-ink-strong); font-size: var(--aw-text-lg); font-weight: 600; line-height: 1.25;
}
.ai-class-type-btn {
  padding: 0; border: 0; background: none; font-family: inherit; text-align: left; cursor: pointer;
}
.ai-class-type-btn:hover { color: var(--aw-teal-strong); text-decoration: underline; text-underline-offset: 3px; }
/* Confidence as three bars and a word: the word is the meaning. */
.conf { display: inline-flex; align-items: center; gap: .35rem; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); white-space: nowrap; }
.conf-btn { padding: 0; border: 0; background: none; font: inherit; cursor: pointer; }
.conf-btn:hover { color: var(--aw-ink-strong); }
.conf-btn .aw-icon { font-size: var(--aw-text-2xs); color: var(--aw-muted); }
.conf-bars { display: inline-flex; gap: 2px; }
.conf-bars i { width: .65rem; height: 4px; border-radius: 2px; background: var(--aw-accent-line); }
.conf-bars i.on { background: var(--aw-accent); }
.conf[data-level='medium'], .conf[data-level='low'] { color: var(--aw-warn-ink); font-weight: 600; }
.ai-class-rationale {
  margin: .15rem 0 0;
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-xs);
  line-height: 1.45;
}
.ai-class-meta {
  display: flex; align-items: center; flex-wrap: wrap; gap: .2rem .35rem;
  color: var(--aw-muted); font-size: var(--aw-text-xs);
}

/* AI audit observations card */
.observations-card {
  display: flex; flex-direction: column; gap: .45rem;
  padding: .65rem .75rem;
  border: 1px solid var(--aw-warn-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-warn-soft);
}
.observations-head { display: flex; align-items: center; justify-content: space-between; gap: .5rem; }
.observations-title {
  display: inline-flex; align-items: center; gap: .375rem;
  color: var(--aw-warn-ink); font-size: var(--aw-text-xs);
}
.observations-title .aw-icon { color: var(--aw-warn); font-size: var(--aw-text-sm); }
.obs-link, .obs-more {
  padding: 0; border: 0; background: none;
  color: var(--aw-warn-ink); font: inherit; font-size: var(--aw-text-xs); font-weight: 600;
  text-decoration: underline; text-underline-offset: 2px; cursor: pointer;
}
.obs-more { align-self: flex-start; }
.observations-list {
  margin: 0; padding: 0; list-style: none;
  display: flex; flex-direction: column; gap: .3rem;
}
.obs-item {
  display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: start; gap: .45rem;
  width: 100%; padding: .35rem .45rem;
  border: 1px solid transparent; border-radius: var(--aw-radius-control);
  background: transparent; color: var(--aw-ink); font: inherit; font-size: var(--aw-text-xs); line-height: 1.45;
  text-align: left; cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease;
}
.obs-item:hover { background: var(--aw-panel); border-color: var(--aw-warn-line); }
.obs-item.active { background: var(--aw-panel); border-color: var(--aw-warn); box-shadow: var(--aw-shadow-sm); }
.obs-num {
  display: grid; place-items: center;
  width: 1.25rem; height: 1.25rem;
  margin-top: .05rem;
  border-radius: 50%;
  background: var(--aw-warn); color: var(--aw-on-dark);
  font-size: var(--aw-text-2xs); font-weight: 800; line-height: 1;
}
.obs-text { min-width: 0; overflow-wrap: anywhere; }

/* Inline structured fields inside the Reading pane */
.inline-fields-section { display: flex; flex-direction: column; gap: .5rem; }
.inline-fields-head { display: flex; align-items: center; gap: .45rem; }
.inline-fields-head h4 { margin: 0; }
.fields-title {
  display: inline-flex; align-items: center; gap: .35rem; margin: 0;
  color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600;
}
.fields-title .aw-icon { color: var(--aw-accent); font-size: var(--aw-text-xs); }
.fields-context { margin: -.15rem 0 .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.4; }
.expand-fields-link {
  display: inline-flex; align-items: center; gap: .25rem;
  padding: 0; border: 0; background: none;
  color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600;
  cursor: pointer;
}
.expand-fields-link:hover { color: var(--aw-teal-strong); text-decoration: underline; text-underline-offset: 2px; }

/* Collapsible raw source citations when structured fields already carry inline p.N chips */
.source-excerpts {
  padding: .55rem .7rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
}
.source-excerpts summary {
  cursor: pointer;
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.source-excerpts .sources-cited { color: var(--aw-muted); font-weight: 400; }
.sources-scope { display: inline-flex; gap: 2px; margin: .5rem 0 .25rem; padding: 2px; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.sources-scope button {
  padding: .1rem .5rem; border: 0; border-radius: calc(var(--aw-radius-control) - 2px);
  background: transparent; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); cursor: pointer;
}
.sources-scope button.active { background: var(--aw-panel); color: var(--aw-ink-strong); font-weight: 600; box-shadow: var(--aw-shadow-sm); }
/* One group per page; the page on screen opens itself. */
.source-page { border-top: 1px solid var(--aw-border); }
.source-page:first-of-type { margin-top: .4rem; }
.source-page > summary {
  display: flex; align-items: center; gap: .4rem; padding: .3rem 0;
  color: var(--aw-ink); font-weight: 600;
}
.source-count { color: var(--aw-muted); font-weight: 400; }
/* A passage is one line; the whole excerpt is its tooltip, the page its target. */
.source-line {
  display: flex; align-items: baseline; gap: .4rem; width: 100%;
  padding: .2rem .35rem; border: 0; border-radius: var(--aw-radius-control);
  background: transparent; color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); text-align: left; cursor: pointer;
}
.source-line:hover { background: var(--aw-panel); color: var(--aw-ink); }
.source-id { flex: none; color: var(--aw-muted); }
.source-line.cited .source-id { color: var(--aw-accent); }
.source-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* A page chip: where a sentence of the reading comes from. */
.cite-chip, .reading-text :deep(a[href^='#cite-']) {
  display: inline-block; padding: 0 .35rem;
  border: 1px solid var(--aw-accent-line); border-radius: var(--aw-radius-pill);
  background: var(--aw-accent-soft); color: var(--aw-accent);
  font-family: var(--aw-font-mono); font-size: var(--aw-text-2xs); font-weight: 600; line-height: 1.5;
  text-decoration: none; cursor: pointer; vertical-align: 1px;
}
.cite-chip:hover, .reading-text :deep(a[href^='#cite-']):hover { border-color: var(--aw-accent); }
.obs-cites { display: flex; flex-wrap: wrap; gap: .25rem; padding: 0 .45rem .2rem 2.15rem; }

.reading-text { color: var(--aw-ink); }
.reading-editor { min-height: 14rem; }
.notes-hint { margin: 0; }
.notes-actions { display: flex; align-items: center; gap: .5rem; }
.reading-foot { display: flex; flex-direction: column; gap: .4rem; padding: .5rem .75rem .625rem; border-top: 1px solid var(--aw-border); background: var(--aw-panel); }
.foot-state { display: flex; align-items: center; gap: .35rem; margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.foot-state .aw-icon { color: var(--aw-accent); font-size: var(--aw-text-xs); }
.foot-state b { color: var(--aw-ink-strong); font-weight: 600; }
.foot-state[data-reviewed] { color: var(--aw-ok); font-weight: 600; }
.foot-state[data-reviewed] .aw-icon { color: var(--aw-ok); }
.foot-row { display: flex; align-items: center; flex-wrap: wrap; gap: .375rem .5rem; }
.foot-row > :deep(.p-button) { flex: none; }
.list-step { display: inline-flex; align-items: center; gap: .1rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.list-step :deep(.p-button) { width: 1.75rem; height: 1.75rem; }

/* The two states that need a sentence, in the fieldwork strip form. */
.strip { display: flex; align-items: center; gap: .5rem; margin: 0; padding: .5rem 1rem; border-bottom: 1px solid var(--aw-border); font-size: var(--aw-text-sm); line-height: 1.4; }
.strip.warn { border-bottom-color: var(--aw-warn-line); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.strip.info { border-bottom-color: var(--aw-info-line); background: var(--aw-info-soft); color: var(--aw-info); }
.strip span { flex: 1; min-width: 0; }
.strip button { flex: none; padding: 0; border: 0; background: none; color: inherit; font: inherit; font-weight: 700; text-decoration: underline; text-underline-offset: 2px; cursor: pointer; }
.strip.inline { margin: .4rem 0 0; padding: .4rem .625rem; border: 1px solid var(--aw-warn-line); border-radius: var(--aw-radius-control); }

.vocabulary-card { display: flex; flex-direction: column; gap: .2rem; padding: .625rem .75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas); }
.vocabulary-card.thin { border-color: var(--aw-warn-line); }
.vocabulary-line { display: flex; align-items: baseline; flex-wrap: wrap; gap: .35rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.vocabulary-line b { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); }
.fields-link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer; }
.vocabulary-fields { width: 100%; border-collapse: collapse; font-size: var(--aw-text-xs); }
.vocabulary-fields td { padding: .18rem .35rem; border-top: 1px solid var(--aw-border); }
.vf-name { font-family: var(--aw-font-mono); }
.vf-role { color: var(--aw-muted); }
.vf-fill { text-align: right; }
.vf-fill.partial { color: var(--aw-warn); }
.vf-unread { color: var(--aw-muted); text-align: right; }

.coverage-warning { display: flex; align-items: flex-start; gap: .6rem; padding: .75rem; border: 1px solid var(--aw-warn-line); border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.coverage-warning p { margin: .25rem 0 0; }
.coverage-warning ul { margin: .35rem 0 0; padding-left: 1.1rem; }
.analysis-section { display: flex; flex-direction: column; gap: .5rem; }
.analysis-section h4 { margin: 0; }
.visual-tag { padding: 0 .375rem; border-radius: var(--aw-radius-pill); background: var(--aw-accent-soft); color: var(--aw-accent); font-size: var(--aw-text-2xs); font-weight: 600; }
.candidate-compare { display: grid; gap: .625rem; padding: .75rem; border: 1px solid var(--aw-info-line); border-radius: var(--aw-radius-control); background: var(--aw-info-soft); }
.candidate-compare h4 { margin: 0; font-size: var(--aw-text-sm); }
.candidate-passages blockquote { margin: .5rem 0; padding-left: .75rem; border-left: 2px solid var(--aw-teal-line); }
.candidate-actions { display: flex; flex-wrap: wrap; gap: .375rem; }

.technical-details, .timeline details { padding: .65rem .75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas); color: var(--aw-muted); font-size: var(--aw-text-xs); }
.technical-details summary, .timeline summary { cursor: pointer; font-weight: 600; }
.technical-details dl { display: grid; gap: .45rem; margin: .7rem 0 0; }
.technical-details dl div { display: grid; grid-template-columns: 7rem minmax(0, 1fr); gap: .6rem; }
.technical-details dt { font-weight: 600; }
.technical-details dd { display: flex; align-items: center; gap: .3rem; margin: 0; overflow-wrap: anywhere; }
.technical-details dd code { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.timeline { display: grid; gap: .75rem; }
.timeline article { display: grid; grid-template-columns: auto 1fr; gap: .75rem; padding: .75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); }
.timeline p { margin: .25rem 0; color: var(--aw-muted); }
.timeline code { overflow-wrap: anywhere; font-size: var(--aw-text-xs); }

/* --- drawers -------------------------------------------------------------- */
.pack-toolbar { display: flex; gap: .5rem; margin-bottom: 1rem; }
.pack-toolbar .p-inputtext { flex: 1; }
.pack-list { display: flex; flex-direction: column; gap: .5rem; }
.pack-list article, .search-results article { padding: .7rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); }
.pack-scope { float: right; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.search-results { margin-top: 1.2rem; display: grid; gap: .55rem; }
.search-results p { margin: .4rem 0 0; color: var(--aw-muted); }
</style>
