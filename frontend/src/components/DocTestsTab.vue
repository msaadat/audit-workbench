<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import SplitButton from 'primevue/splitbutton'

import { api, ApiError } from '../api'
import { useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import { useSession } from '../composables/useSession'
import { useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import type {
  AuditDocument,
  AuditFinding,
  DocTest,
  DocTestDispositionState,
  DocTestItem,
  DocTestKind,
  DocTestSummaryEntry,
  DocTestSummaryCycleTest,
  DocTestSummaryPayload,
  EvidenceRef,
  PlanningPayload,
  WorkspaceSummary,
  CycleRulesetDefinition, CycleVouchMetadata,
  EvidenceRequest,
} from '../types'
import EvidenceAnchorDialog from './EvidenceAnchorDialog.vue'
import DocTestDefinitionForm from './doc-tests/DocTestDefinitionForm.vue'
import type { DocTestDraft } from './doc-tests/DocTestDefinitionForm.vue'
import CycleVouchGrid from './doc-tests/CycleVouchGrid.vue'
import CycleRulesetReview from './doc-tests/CycleRulesetReview.vue'
import DocTestItemDetail from './doc-tests/DocTestItemDetail.vue'
import PopulationGrid from './doc-tests/PopulationGrid.vue'
import DocTestTestList from './doc-tests/DocTestTestList.vue'
import DocTestView from './doc-tests/DocTestView.vue'
import EvidenceRequestPanel from './doc-tests/EvidenceRequestPanel.vue'
import { groupByStage, requestGroups, testRows } from './doc-tests/docTestReading'
import UiDefinitionDrawer from './ui/UiDefinitionDrawer.vue'
import UiEmptyState from './ui/UiEmptyState.vue'
import UiOverflowMenu from './ui/UiOverflowMenu.vue'
import UiReviewBar from './ui/UiReviewBar.vue'
import {
  DOC_TEST_CHIPS, docTestStatus, filterDocTestEntries,
} from './doc-tests/docTestStatus'
import type { DocTestFilter } from './doc-tests/docTestStatus'
import type { ConclusionChanges } from './doc-tests/conclusionDraft'
import { findingCoverage } from './findings/findingCoverage'
import { plural } from '../format'

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()
const agent = useAgentRun(props.workspace.id)
const assistantChat = useAssistantChat(props.workspace.id)
const { launchMode } = agent

const summary = ref<DocTestSummaryPayload | null>(null)
const documents = ref<AuditDocument[]>([])
const planning = ref<PlanningPayload | null>(null)
const documentTypes = ref<string[]>([])
const cycleMetadata = ref<CycleVouchMetadata | null>(null)
const currentTest = ref<DocTest | null>(null)
const selectedItemId = ref<string | null>(String(route.query.item || '') || null)
const selectedCycleTestId = ref<string | null>(null)
const focusedAssertionKey = ref<string | null>(null)
const cycleGrid = ref<{
  focusSelectedCell: () => void
  loadGrid: () => Promise<void>
} | null>(null)
const requestedTestId = ref<string | null>(String(route.query.test || '') || null)
// Read the deep link before any selection rewrites the query, otherwise the
// RCM grid's "Add Document Test" link loses its own parameters.
const createRequested = route.query.create === '1'
const requestedRcmId = String(route.query.rcm || '')
// The narrowings in force. This used to be three separate controls — a status
// filter, an outcome row and a conclusion row — whose counts restated each
// other and whose resting state was two permanent rows of chips saying
// "nothing is filtered". One vocabulary now, from the status model, still
// composing across axes: "exceptions nobody has concluded on" is two at once.
const statusFilter = ref<DocTestFilter[]>([])
const search = ref('')
const createOpen = ref(false)
const createShape = ref('vouching')
const createDraft = ref<DocTestDraft>(emptyDocDraft())
const createReady = ref(false)
const createForm = ref<{ payload: () => Parameters<typeof createTest>[0] } | null>(null)
const creating = ref(false)
const running = ref(false)
const runningAll = ref(false)
const runningOutstanding = ref(false)
const generatingFindings = ref(false)
const redrafting = ref(false)
const anchorOpen = ref(false)
const anchor = ref<EvidenceRef | null>(null)
/**
 * The page reads one test at a time (`DocTestView`). The item detail, the
 * record grid and the cycle grid stay one click away for the work they do best
 * — attaching documents, adding columns, every comparison on every deal — and
 * `legacy` is whether one of them is open in the test's place.
 */
const legacy = ref(false)
const requests = ref<EvidenceRequest[]>([])
const requestsOpen = ref(false)

// One coverage view behind every count on this page: the bar, the filters, the
// drawer's linked findings and the batch button all read it, so none of them
// can claim a write-up is owed while another says it exists.
const coverage = computed(() => findingCoverage(
  planning.value?.findings ?? [], planning.value?.observations ?? [],
))
// The bar counts every entry, not the filtered worklist: a count that shrank
// as you filtered by it could never be clicked back out of.
const status = computed(() => docTestStatus(
  summary.value, planning.value?.findings ?? [], planning.value?.observations ?? [],
))
const statusBusy = computed(() =>
  runningAll.value || runningOutstanding.value || generatingFindings.value)
// Folded rather than combined: each narrowing runs the same predicate over
// what the last one left, so the filters compose without a second code path.
const statusScope = computed(() => statusFilter.value.reduce(
  (entries, key) => filterDocTestEntries(
    entries, key, planning.value?.findings ?? [], planning.value?.observations ?? [],
  ),
  summary.value?.entries ?? [],
))
const visibleItems = computed(() => {
  const query = search.value.trim().toLowerCase()
  if (!query) return statusScope.value
  return statusScope.value.filter(item => {
    const values = item.entry_type === 'cycle_test'
      ? [item.title, item.assurance_label, item.rcm_id ?? '']
      : [item.label, item.test_title, item.instruction, item.question, item.response]
    return values.some(value => value.toLowerCase().includes(query))
  })
})
const currentItem = computed<DocTestItem | null>(() =>
  currentTest.value?.items.find(item => item.id === selectedItemId.value) ?? null)
/**
 * An item written against a document *type* reads as a table of records, not as
 * a stack of answer cards. The item list stays one row per item, which is
 * right; what changes is the detail, because eighty-four records behind one
 * card is a card nobody can review.
 */
const currentPopulation = computed(() => currentItem.value?.population ?? null)
const selectedCycleEntry = computed<DocTestSummaryCycleTest | null>(() => {
  const entry = summary.value?.entries.find(item =>
    item.entry_type === 'cycle_test' && item.test_id === selectedCycleTestId.value,
  )
  return entry?.entry_type === 'cycle_test' ? entry : null
})
const selectedEntryId = computed(() =>
  selectedCycleTestId.value
    ? selectedCycleTestId.value
    : selectedItemId.value)
const linkedFindings = computed<AuditFinding[]>(() => {
  const testId = currentTest.value?.id ?? selectedCycleTestId.value
  return testId ? coverage.value.forTest(testId) : []
})
const assistantUnavailable = computed(() => agent.isActive.value || assistantChat.state.busy)
const hasTests = computed(() => Boolean(summary.value?.test_counts.total))
/** The tests as the list shows them, under the RCM's stages. */
const rows = computed(() => testRows(visibleItems.value))
const cycleOrder = computed(() => {
  const cycle = planning.value?.planning?.cycle
  if (!cycle?.steps?.length) return []
  const names = cycle.steps.map(step => String(step.name ?? '').trim()).filter(Boolean)
  const cross = String(cycle.cross_cutting?.name ?? '').trim()
  if (cross && !names.includes(cross)) names.push(cross)
  return names
})
const stageGroups = computed(() => groupByStage(rows.value, planning.value?.rcm ?? [], cycleOrder.value))
const allRows = computed(() => testRows(summary.value?.entries ?? []))
const headCount = computed(() => {
  const total = allRows.value.length
  const concluded = allRows.value.filter(row => row.need === 'done').length
  return total ? `${plural(total, 'test')} · you have concluded ${concluded}` : ''
})
const selectedTestId = computed(() => currentTest.value?.id ?? selectedCycleTestId.value)
const titles = computed(() => new Map(allRows.value.map(row => [row.id, row.title])))
const waitingIds = computed(() => new Set(allRows.value.filter(row => row.need === 'waiting').map(row => row.id)))
const requestList = computed(() => requestGroups(requests.value, waitingIds.value))
const testRequests = computed(() => requests.value.filter(request =>
  request.status === 'open' && request.document_test_id === currentTest.value?.id))
const allTestIds = computed(() => {
  const ids = new Set<string>()
  for (const entry of summary.value?.entries ?? []) ids.add(entry.test_id)
  return Array.from(ids)
})
// The tests that ran, found something, and are still waiting on the finding
// that says so. Drafting is per RCM row — the same scope the single-test
// button uses — so the row behind each test is what the batch names.
const findingsPending = computed(() => {
  const rows = new Map<string, string>()
  for (const entry of summary.value?.entries ?? []) {
    if (entry.test_status !== 'completed_with_exception') continue
    if (!entry.rcm_id || coverage.value.spokenFor(entry.test_id)) continue
    rows.set(entry.test_id, entry.rcm_id)
  }
  return rows
})
const outstandingTestIds = computed(() => {
  const ids = new Set<string>()
  for (const entry of summary.value?.entries ?? []) {
    if (entry.classification !== 'confirmed') ids.add(entry.test_id)
  }
  return Array.from(ids)
})

function entryId(entry: DocTestSummaryEntry) {
  return entry.entry_type === 'cycle_test' ? entry.test_id : entry.item_id
}

function fail(summary_: string, error: unknown) {
  toast.add({ severity: 'error', summary: summary_, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

async function loadSummary() {
  const previousEntryId = selectedEntryId.value
  const preserveCycleDetail = Boolean(
    selectedCycleTestId.value && currentTest.value?.kind === 'cycle_vouch' && selectedItemId.value,
  )
  summary.value = await api.get<DocTestSummaryPayload>(`/api/workspaces/${props.workspace.id}/doc-tests/summary`)
  const items = summary.value.entries
  // A deep link can point to a test the current filter hides. Keep
  // the requested test visible instead of letting the selection watcher
  // replace it with the first item that happens to match.
  const requested = requestedTestId.value
    ? items.find(item => item.test_id === requestedTestId.value)
    : undefined
  if (requested && statusFilter.value.length && !statusScope.value.includes(requested)) {
    statusFilter.value = []
  }
  // Honour a deep link first, then keep the current selection, then fall back
  // to the most severe item so the tab opens on work that needs doing.
  const target = items.find(item => item.entry_type === 'item' && item.item_id === selectedItemId.value)
    ?? (requestedTestId.value ? items.find(item => item.test_id === requestedTestId.value) : undefined)
    ?? (previousEntryId ? items.find(item => entryId(item) === previousEntryId) : undefined)
    ?? items[0]
  requestedTestId.value = null
  if (legacy.value && target) await select(target, preserveCycleDetail)
  else if (target) await openTest(target.test_id)
  else {
    selectedItemId.value = null
    selectedCycleTestId.value = null
    currentTest.value = null
  }
}
async function loadDocuments() {
  documents.value = (await api.get<{ items: AuditDocument[] }>(`/api/workspaces/${props.workspace.id}/documents`)).items
}
async function loadPlanning() {
  planning.value = await api.get<PlanningPayload>(`/api/workspaces/${props.workspace.id}/planning`)
}
async function loadMeta() {
  const meta = await api.get<{ document_types: string[]; cycle_vouch: CycleVouchMetadata }>(
    `/api/workspaces/${props.workspace.id}/doc-tests/meta`,
  )
  documentTypes.value = meta.document_types
  cycleMetadata.value = meta.cycle_vouch
}
async function loadRequests() {
  const payload = await api.get<{ items?: EvidenceRequest[] } | EvidenceRequest[]>(
    `/api/workspaces/${props.workspace.id}/evidence-requests`,
  )
  requests.value = Array.isArray(payload) ? payload : payload.items ?? []
}
/** Open a test in the test view, closing any grid or item detail. */
async function openTest(testId: string) {
  legacy.value = false
  focusedAssertionKey.value = null
  const entry = summary.value?.entries.find(item => item.test_id === testId)
  selectedCycleTestId.value = entry?.entry_type === 'cycle_test' ? testId : null
  if (currentTest.value?.id !== testId) {
    try {
      await loadTest(testId)
    } catch (error) {
      fail('Could not open the test', error)
      return
    }
  }
  await syncUrl()
}
/** The test's item detail, for attaching documents and managing its requests. */
function openItem(itemId: string) {
  selectedItemId.value = itemId
  legacy.value = true
  void syncUrl()
}
/** The full cycle grid, for every comparison on every deal. */
function openFullCycleGrid() {
  selectedItemId.value = null
  legacy.value = true
}
async function backToTest() {
  const testId = currentTest.value?.id ?? selectedCycleTestId.value
  legacy.value = false
  if (testId) {
    await loadTest(testId)
    await syncUrl()
  }
}
async function loadTest(testId: string, itemId?: string | null) {
  currentTest.value = await api.get<DocTest>(`/api/workspaces/${props.workspace.id}/doc-tests/${testId}`)
  const requestedItem = itemId ?? selectedItemId.value
  // Cycle detail is opened from an exact grid row. It must never fall through
  // to a different item's evidence when the requested identity is stale.
  if (currentTest.value.kind === 'cycle_vouch') {
    selectedItemId.value = currentTest.value.items.some(item => item.id === requestedItem)
      ? requestedItem
      : null
    return
  }
  // Non-cycle work remains item-first and recovers to its first current item.
  selectedItemId.value = currentTest.value.items.some(item => item.id === requestedItem)
    ? requestedItem
    : currentTest.value.items[0]?.id ?? null
}
async function select(item: DocTestSummaryEntry, preserveCycleDetail = false) {
  if (item.entry_type === 'cycle_test') {
    const sameOpenDetail = preserveCycleDetail
      && selectedCycleTestId.value === item.test_id
      && currentTest.value?.kind === 'cycle_vouch'
      && selectedItemId.value
    selectedCycleTestId.value = item.test_id
    if (!sameOpenDetail) {
      selectedItemId.value = null
      currentTest.value = null
      focusedAssertionKey.value = null
    }
  } else {
    selectedCycleTestId.value = null
    focusedAssertionKey.value = null
    selectedItemId.value = item.item_id
    if (currentTest.value?.id !== item.test_id) await loadTest(item.test_id, item.item_id)
  }
  await syncUrl()
}
async function syncUrl() {
  await nav.replace('doc-tests', {
    test: currentTest.value?.id ?? selectedCycleTestId.value,
    item: selectedItemId.value || undefined,
  })
}
async function refresh() {
  const testId = currentTest.value?.id
  const itemId = selectedItemId.value
  await Promise.all([loadSummary(), loadRequests().catch(() => undefined)])
  if (testId && currentTest.value?.id === testId) await loadTest(testId, itemId)
  if (selectedCycleTestId.value) await cycleGrid.value?.loadGrid()
  emit('changed')
}

async function openCycleDetail(itemId: string, assertionKey: string | null) {
  const testId = selectedCycleTestId.value
  if (!testId) return
  try {
    focusedAssertionKey.value = assertionKey
    await loadTest(testId, itemId)
    if (!currentItem.value) throw new Error('The selected cycle item is no longer current.')
    await syncUrl()
  } catch (error) { fail('Could not load the cycle item detail', error) }
}

async function closeCycleDetail() {
  selectedItemId.value = null
  currentTest.value = null
  focusedAssertionKey.value = null
  await syncUrl()
  await nextTick()
  cycleGrid.value?.focusSelectedCell()
}

/** Leave the cycle grid and any open detail, holding no selection at all. */
function clearSelection() {
  selectedCycleTestId.value = null
  selectedItemId.value = null
  currentTest.value = null
  focusedAssertionKey.value = null
}

async function closeCycleGrid() {
  await backToTest()
}

/**
 * The lanes name what they want done; the tab still owns how. Both routes reuse
 * the batch paths the header buttons already use, scoped to what the lane
 * counted rather than to everything outstanding.
 */
/**
 * The chips narrow the worklist, so applying one from inside a cycle grid has
 * to go back to the list it narrows — otherwise the click lands on a view that
 * cannot show the result and appears to do nothing.
 */
function pickStatusFilter(value: DocTestFilter[]) {
  statusFilter.value = value
  if (value.length && selectedCycleTestId.value) clearSelection()
}
function emptyDocDraft(): DocTestDraft {
  return {
    title: '', rcmId: requestedRcmId, table: '', size: 10, seed: 42,
    frozenFields: [], identifierFields: [], requiredDocumentTypes: [],
    evidenceAware: true, attributes: [], documentId: '', pages: '', questions: '',
    qaScope: 'documents', populationType: '', populationFields: [],
    populationCriteria: [], populationAll: true, populationSize: 25,
    populationSeed: 42,
    procedureKey: 'cycle-vouch', selectionMode: 'evidence_linked',
    sampleMethod: 'random', stratifyBy: '',
  }
}
function openCreate() {
  createShape.value = 'vouching'
  createDraft.value = emptyDocDraft()
  createOpen.value = true
}
/**
 * The drawer's primary runs the test it just wrote; `Save only` leaves it
 * ready. Running a document test is an assistant run rather than a request, so
 * "run" here means starting one.
 */
async function saveDefinition(thenRun: boolean) {
  const payload = createForm.value?.payload()
  if (!payload) return
  const created = await createTest(payload)
  if (created && thenRun) await runTestIds([created.id], runningAll, 'Could not start the document test')
}

async function createTest({ kind, direction, draft }: {
  kind: DocTestKind
  direction: string
  draft: {
    title: string; rcmId: string; table: string; size: number; seed: number
    frozenFields: string[]; identifierFields: string[]; requiredDocumentTypes: string[]
    evidenceAware: boolean; attributes: string[]; documentId: string; pages: string; questions: string
    procedureKey: string
    /** Present when the Q&A form asked for every record of a type instead of
     *  one named document. The two are alternatives, never a merge. */
    population?: Record<string, unknown>
    cycleRulesetDefinition?: CycleRulesetDefinition
    requirementRefs?: string[]
  }
}) {
  creating.value = true
  try {
    const common = {
      title: draft.title,
      rcm_id: draft.rcmId || null,
      rcm_refs: draft.rcmId ? [draft.rcmId] : [],
    }
    let created: DocTest
    if (kind === 'cycle_vouch') {
      if (!draft.cycleRulesetDefinition) {
        throw new Error('The Cycle vouch definition is incomplete.')
      }
      const result = await api.post<DocTest | { status: 'selection_confirmation'; selection_confirmation: { reason: string } }>(
        `/api/workspaces/${props.workspace.id}/doc-tests/build/cycle-vouch`,
        {
          ...common,
          objective: 'Vouch each selected transaction against the approved cycle rules.',
          requirement_refs: draft.requirementRefs ?? [],
          procedure_key: draft.procedureKey,
          definition: draft.cycleRulesetDefinition,
        },
      )
      if ('selection_confirmation' in result) {
        throw new Error(result.selection_confirmation.reason)
      }
      created = result as DocTest
    } else if (kind === 'vouching') {
      const path = draft.evidenceAware ? 'prepare-evidence-aware' : 'build/vouching'
      created = await api.post(`/api/workspaces/${props.workspace.id}/doc-tests/${path}`, {
        ...common,
        table: draft.table,
        direction,
        size: draft.size,
        seed: draft.seed,
        frozen_fields: draft.frozenFields,
        identifier_fields: draft.identifierFields,
        required_document_types: draft.requiredDocumentTypes,
      })
    } else if (kind === 'attribute') {
      created = await api.post(`/api/workspaces/${props.workspace.id}/doc-tests/build/attribute`, {
        ...common,
        document_ids: [draft.documentId],
        attributes: draft.attributes.map(name => ({ name, expected: 'present' })),
      })
    } else if (kind === 'review') {
      const pages = draft.pages.split(',').map(value => Number(value.trim())).filter(Boolean)
      created = await api.post(`/api/workspaces/${props.workspace.id}/doc-tests/build/review`, {
        ...common,
        document_id: draft.documentId,
        ...(pages.length ? { pages } : {}),
      })
    } else if (kind === 'qa') {
      created = await api.post(`/api/workspaces/${props.workspace.id}/doc-tests/build/qa`, {
        ...common,
        // One source per test: a population resolves its own documents, so
        // sending both would be sending two answers to the same question.
        ...(draft.population
          ? { population: draft.population }
          : { document_ids: draft.documentId ? [draft.documentId] : [] }),
        questions: draft.questions.split('\n').map(value => value.trim()).filter(Boolean),
      })
    } else {
      throw new Error('Cycle vouch authoring is introduced by the canonical Phase 2 builder.')
    }
    createOpen.value = false
    requestedTestId.value = created.id
    selectedItemId.value = null
    // A new test has run nothing yet, so any active narrowing would hide it.
    statusFilter.value = []
    await loadSummary()
    emit('changed')
    return created
  } catch (error) { fail('Could not create the document test', error) }
  finally { creating.value = false }
  return null
}

async function attachDocument(documentId: string) {
  if (!currentTest.value || !currentItem.value) return
  try {
    await api.post(
      `/api/workspaces/${props.workspace.id}/doc-tests/${currentTest.value.id}/items/${currentItem.value.id}/documents`,
      { document_id: documentId },
    )
    await refresh()
  } catch (error) { fail('Could not attach the document', error) }
}
async function saveChecks() {
  if (!currentTest.value || !currentItem.value) return
  try {
    await api.patch(
      `/api/workspaces/${props.workspace.id}/doc-tests/${currentTest.value.id}/items/${currentItem.value.id}/comparisons`,
      { checks: currentItem.value.checks ?? [] },
    )
    await refresh()
    toast.add({ severity: 'success', summary: 'Matching rules saved', life: 1800 })
  } catch (error) { fail('Could not save the matching rules', error) }
}
async function saveAttributes() {
  if (!currentTest.value || !currentItem.value) return
  try {
    await api.patch(
      `/api/workspaces/${props.workspace.id}/doc-tests/${currentTest.value.id}/items/${currentItem.value.id}`,
      { attributes: currentItem.value.attributes ?? [] },
    )
    await refresh()
    toast.add({ severity: 'success', summary: 'Attribute notes saved', life: 1800 })
  } catch (error) { fail('Could not save the attribute notes', error) }
}
async function setItemState(state: DocTestDispositionState, note?: string) {
  if (!currentTest.value || !currentItem.value) return
  try {
    await api.patch(
      `/api/workspaces/${props.workspace.id}/doc-tests/${currentTest.value.id}/items/${currentItem.value.id}`,
      { state, ...(note ? { disposition_note: note } : {}) },
    )
    await refresh()
    toast.add({
      severity: 'success',
      summary: state === 'pending' ? 'Your call cleared' : 'Your call recorded',
      life: 1800,
    })
  } catch (error) { fail('Could not record your call', error) }
}

/** The conclusion and the scope limitation, saved together in one PATCH.
 *  They were two handlers, and the one that saved the scope limitation
 *  reloaded the test over a conclusion the auditor had chosen but not saved.
 *  The cycle grid works from its paged projection rather than a loaded test
 *  (which keeps a large population cheap to open), so its test id travels
 *  with the event. */
async function saveConclusion(changes: ConclusionChanges, testId?: string) {
  const id = testId ?? currentTest.value?.id
  if (!id || !Object.keys(changes).length) return
  try {
    await api.patch(`/api/workspaces/${props.workspace.id}/doc-tests/${id}`, changes)
    await refresh()
    if (testId) await cycleGrid.value?.loadGrid()
    const both = 'control_conclusion' in changes && 'scope_limitations' in changes
    toast.add({
      severity: 'success',
      summary: both ? 'Conclusion and scope limitation saved'
        : 'control_conclusion' in changes ? 'Conclusion saved' : 'Scope limitation saved',
      life: 1800,
    })
  } catch (error) { fail('Could not save the conclusion', error) }
}
function saveCycleConclusion(changes: ConclusionChanges) {
  return saveConclusion(changes, selectedCycleTestId.value ?? undefined)
}
async function updateEvidenceRequest(requestId: string, status: 'received' | 'cancelled') {
  try {
    await api.patch(`/api/workspaces/${props.workspace.id}/evidence-requests/${requestId}`, {
      status,
      auditor_note: status === 'received' ? 'Evidence reviewed by auditor.' : 'Request no longer required.',
    })
    await refresh()
    toast.add({
      severity: 'success',
      summary: status === 'received' ? 'Evidence request cleared' : 'Evidence request cancelled',
      life: 1800,
    })
  } catch (error) { fail('Could not update the evidence request', error) }
}
async function runTest() {
  const testId = currentTest.value?.id ?? selectedCycleEntry.value?.test_id
  if (!testId) return
  running.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Run document test ${testId} and preserve its results.`,
      'act', launchMode.value,
      { command: 'run_document_tests', source: 'tab_button', runContext: { test_id: testId } },
    )
    agent.openPanel()
    toast.add({ severity: 'info', summary: 'Document test started', detail: 'Progress is visible in the assistant.', life: 3000 })
  } catch (error) { fail('Could not start the document test', error) }
  finally { running.value = false }
}
async function runTestIds(testIds: string[], busy: typeof runningAll, failSummary: string) {
  if (!testIds.length) return
  busy.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Run all ${testIds.length} Document Test${testIds.length === 1 ? '' : 's'} and preserve the results.`,
      'act', launchMode.value,
      { command: 'run_document_tests', source: 'tab_button', runContext: { test_ids: testIds } },
    )
    agent.openPanel()
    toast.add({
      severity: 'info',
      summary: `Running ${testIds.length} Document Test${testIds.length === 1 ? '' : 's'}`,
      detail: 'Progress is visible in the assistant.',
      life: 4000,
    })
  } catch (error) { fail(failSummary, error) }
  finally { busy.value = false }
}
async function runAllTests() {
  await runTestIds(allTestIds.value, runningAll, 'Could not start the document tests')
}
async function runOutstandingTests() {
  await runTestIds(outstandingTestIds.value, runningOutstanding, 'Could not start the outstanding document tests')
}
async function generateFinding(regenerate: boolean) {
  // A cycle test is reviewed in its grid with no test loaded — `currentTest`
  // is null there — so the row and status come from its worklist entry.
  // Reading only `currentTest` made the grid's button do nothing at all.
  const cycle = currentTest.value ? null : selectedCycleEntry.value
  const rcmId = currentTest.value?.rcm_id ?? cycle?.rcm_id ?? null
  const status = currentTest.value?.status ?? cycle?.test_status ?? ''
  if (!rcmId) {
    toast.add({ severity: 'warn', summary: 'Not linked to an RCM row', detail: 'A finding is drafted against the RCM row a test covers.', life: 3600 })
    return
  }
  if (!status.startsWith('completed')) {
    toast.add({ severity: 'warn', summary: 'Run the test first', detail: 'A finding is drafted from a completed run.', life: 3600 })
    return
  }
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `${regenerate ? 'Regenerate' : 'Draft'} findings for RCM row ${rcmId}.`,
      'act', launchMode.value,
      { command: 'draft_findings', source: 'tab_button', runContext: { rcm_id: rcmId } },
    )
    agent.openPanel()
    toast.add({ severity: 'success', summary: regenerate ? 'Finding regeneration started' : 'Finding-draft workflow started', detail: 'Exception observations will be used directly.', life: 3600 })
  } catch (error) { fail('Could not start the finding-draft workflow', error) }
}
async function draftPendingFindings(testIds?: string[]) {
  const scope = testIds?.length
    ? [...findingsPending.value].filter(([testId]) => testIds.includes(testId))
    : [...findingsPending.value]
  const count = scope.length
  const rcmIds = [...new Set(scope.map(([, rcmId]) => rcmId))]
  if (!rcmIds.length) return
  generatingFindings.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Draft findings for ${rcmIds.length} RCM row${rcmIds.length === 1 ? '' : 's'} with undrafted exceptions.`,
      'act', launchMode.value,
      { command: 'draft_findings', source: 'tab_button', runContext: { rcm_ids: rcmIds } },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: `Generating findings for ${count} test${count === 1 ? '' : 's'}`,
      detail: 'Exception observations will be used directly.',
      life: 3600,
    })
  } catch (error) { fail('Could not start the finding-draft workflow', error) }
  finally { generatingFindings.value = false }
}
function openFinding(findingId: string) {
  void nav.replace('findings', { finding: findingId })
}
// Redrafting *this* test, not the row it sits on. The row's other tests are
// work someone is already relying on, and regenerating them because a
// neighbour reads badly is the behaviour that made this action unaskable
// before the request could name a test.
async function redraftTest() {
  const test = currentTest.value
  const testId = test?.id ?? selectedCycleEntry.value?.test_id
  if (!testId) return
  redrafting.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Document test ${testId} does not look right; redraft it.`,
      'act', launchMode.value,
      {
        source: 'tab_button',
        requestedOutcomes: ['tests.specified'],
        runContext: {
          target_refs: [`doctest:${testId}`],
          generation_mode: 'force',
        },
      },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: 'Redraft started',
      detail: `${testId} will be rewritten; the row's other tests are left as they are.`,
      life: 3600,
    })
  } catch (error) { fail('Could not start the redraft', error) }
  finally { redrafting.value = false }
}
function deleteTest() {
  const test = currentTest.value
  const cycle = selectedCycleEntry.value
  const testId = test?.id ?? cycle?.test_id
  const testTitle = test?.title ?? cycle?.title
  const itemCount = test?.item_count ?? test?.items.length ?? cycle?.item_count ?? 0
  if (!testId) return
  const itemText = itemCount === 1 ? '1 worklist item' : `${itemCount} worklist items`
  confirm.require({
    header: 'Delete document test',
    message: `Delete "${testTitle}" and its ${itemText}? This cannot be undone.`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Delete', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await api.del(`/api/workspaces/${props.workspace.id}/doc-tests/${testId}`)
        selectedItemId.value = null
        selectedCycleTestId.value = null
        currentTest.value = null
        await loadSummary()
        emit('changed')
        toast.add({ severity: 'success', summary: 'Document test deleted', life: 1800 })
      } catch (error) { fail('Could not delete the document test', error) }
    },
  })
}
async function prepareTests() {
  if (assistantUnavailable.value) {
    toast.add({
      severity: 'info', summary: 'The assistant is already working',
      detail: 'Finish or cancel the active run before preparing another batch.',
      life: 3000,
    })
    return
  }
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      'Draft the executable tests the RCM rows still need, prioritizing imported evidence-covered transactions and creating explicit evidence requests for missing support.',
      'act', launchMode.value, { command: 'prepare_document_tests', source: 'tab_button' },
    )
    agent.openPanel()
    toast.add({ severity: 'info', summary: 'Drafting missing tests', detail: 'Review progress in the assistant.', life: 3000 })
  } catch (error) { fail('Could not start test drafting', error) }
}
function openRcm(rcmId: string) {
  void nav.replace('rcm', { rcm: rcmId })
}
function openDocument(documentId: string) {
  void nav.replace('documents', { doc: documentId })
}
function showAnchor(value: EvidenceRef) {
  anchor.value = value
  anchorOpen.value = true
}

/**
 * Running is one act with two scopes, so it is one split button rather than
 * two. `Run outstanding` was a second full-width button for the narrower case
 * of the same thing, and the header had six of these.
 */
const runOptions = computed(() => [
  {
    label: `Run all ${allTestIds.value.length}`,
    icon: 'aw-icon aw-icon-play',
    disabled: assistantUnavailable.value || !allTestIds.value.length,
    command: () => void runAllTests(),
  },
  {
    label: `Run ${plural(outstandingTestIds.value.length, 'outstanding test')}`,
    icon: 'aw-icon aw-icon-fast-forward',
    disabled: assistantUnavailable.value || !outstandingTestIds.value.length,
    command: () => void runOutstandingTests(),
  },
])
// The occasional actions, behind one menu. Cycle rules is read once per
// engagement; deleting is rarer still and destructive. Drafting the findings
// the file still owes is here rather than in the header because the write-up
// is offered on each test's own footer row, where the exception is read — the
// batch is the shortcut, not the route.
const menuItems = computed(() => [
  ...(findingsPending.value.size
    ? [{
        label: `Draft ${plural(findingsPending.value.size, 'finding')}`,
        icon: 'aw-icon aw-icon-flag',
        disabled: statusBusy.value || assistantUnavailable.value,
        command: () => void draftPendingFindings(),
      }]
    : []),
  {
    label: 'Cycle rules',
    icon: 'aw-icon aw-icon-network',
    command: () => { rulesetReviewOpen.value = true },
  },
  {
    label: 'Redraft this test',
    icon: 'aw-icon aw-icon-pencil',
    disabled:
      assistantUnavailable.value
      || (!currentTest.value && !selectedCycleEntry.value),
    command: () => void redraftTest(),
  },
  {
    label: 'Delete this test',
    icon: 'aw-icon aw-icon-trash-2',
    disabled: !currentTest.value && !selectedCycleEntry.value,
    command: () => deleteTest(),
  },
])

// A filter change can hide the selected test; move to the first visible one.
// Only once a test is open: the first load chooses its own test (a deep link,
// else the first in the list), and acting before it lands raced that choice.
watch(rows, list => {
  if (!currentTest.value || legacy.value) return
  if (!list.length || list.some(row => row.id === selectedTestId.value)) return
  void openTest(stageGroups.value[0]?.rows[0]?.id ?? list[0].id)
})

onMounted(() => {
  if (createRequested) openCreate()
  void Promise.all([loadSummary(), loadDocuments(), loadPlanning(), loadMeta(), loadRequests()])
    .catch(error => fail('Could not load document tests', error))
})
const unsubscribe = agent.onWorkspaceInvalidated(() => {
  void Promise.all([loadSummary(), loadDocuments(), loadPlanning(), loadRequests()])
    .catch(error => fail('Could not refresh document tests', error))
})
onUnmounted(unsubscribe)
const rulesetReviewOpen = ref(false)
const session = useSession()

/** Approving is an auditor act, so it is signed with who they are. The route
 *  refuses an anonymous approval rather than recording rules as approved by
 *  nobody. */
const approverId = computed(() => session.user.value?.email ?? '')

function onRulesetApproved(): void {
  rulesetReviewOpen.value = false
  toast.add({
    severity: 'success',
    summary: 'Cycle rules approved',
    detail: 'Results will be produced under these rules.',
    life: 3200,
  })
}

</script>

<template>
  <div class="doc-tests">
    <!-- One title, one count sentence, at most one primary. The six buttons
         and a delete icon this row used to carry are a split button, a
         secondary and a kebab. -->
    <header class="page-head">
      <div class="head-copy">
        <h1>Document tests</h1>
        <span v-if="headCount" class="head-count">{{ headCount }}</span>
      </div>
      <span class="grow" />
      <Button label="New test" icon="aw-icon aw-icon-plus" size="small" outlined severity="secondary" @click="openCreate" />
      <SplitButton
        v-if="hasTests"
        label="Run"
        icon="aw-icon aw-icon-play"
        size="small"
        outlined
        severity="secondary"
        :model="runOptions"
        :loading="runningAll || runningOutstanding"
        :disabled="assistantUnavailable || !allTestIds.length"
        @click="runAllTests"
      />
      <!-- Named for what it runs. "Prepare with assistant" beside a populated
           worklist promised a second pass over tests that already carry their
           executable part, and its only possible answer was "nothing needed
           doing". What it actually requests is generation for the rows that
           still lack a test. -->
      <Button
        v-if="requestList.length"
        :label="`Evidence to request · ${waitingIds.size}`"
        icon="aw-icon aw-icon-hourglass"
        size="small"
        outlined
        severity="secondary"
        :aria-pressed="requestsOpen"
        @click="requestsOpen = !requestsOpen"
      />
      <Button
        v-if="hasTests"
        label="Draft missing tests"
        icon="aw-icon aw-icon-sparkles"
        size="small"
        outlined
        severity="secondary"
        :disabled="assistantUnavailable"
        @click="prepareTests"
      />
      <UiOverflowMenu :items="menuItems" tooltip="More document test actions" />
    </header>

    <UiReviewBar
      v-if="hasTests"
      :lanes="status.lanes"
      :chips="DOC_TEST_CHIPS"
      :filters="status.filters"
      allLabel="All items"
      :total="summary?.entries.length ?? 0"
      :filter="statusFilter"
      @filter="pickStatusFilter($event as DocTestFilter[])"
    />

    <template v-if="hasTests">
      <div v-if="legacy && selectedCycleTestId" class="cycle-review">
        <div v-show="!currentItem" class="detail-return">
          <Button label="Back to the test" icon="aw-icon aw-icon-arrow-left" text @click="backToTest" />
        </div>
        <CycleVouchGrid
          v-show="!currentItem"
          :key="selectedCycleTestId"
          ref="cycleGrid"
          :workspaceId="workspace.id"
          :testId="selectedCycleTestId"
          :running="running"
          :busy="agent.isActive.value"
          :metadata="cycleMetadata"
          :findings="linkedFindings"
          @close="closeCycleGrid"
          @error="fail"
          @openDetail="openCycleDetail"
          @run="runTest"
          @changed="refresh"
          @saveConclusion="saveCycleConclusion"
          @generateFinding="generateFinding"
          @openFinding="openFinding"
          @openRules="rulesetReviewOpen = true"
        />
        <template v-if="currentTest && currentItem">
          <div class="detail-return">
            <Button label="Back to Cycle vouch grid" icon="aw-icon aw-icon-arrow-left" text @click="closeCycleDetail" />
            <span v-if="focusedAssertionKey">Opened at assertion <code>{{ focusedAssertionKey }}</code></span>
          </div>
          <DocTestItemDetail
            :key="currentItem.id"
            :test="currentTest"
            :workspaceId="workspace.id"
            :item="currentItem"
            :documents="documents"
            :findings="linkedFindings"
            :running="running"
            :busy="agent.isActive.value"
            :focusAssertionKey="focusedAssertionKey"
            @anchor="showAnchor"
            @attach="attachDocument"
            @saveChecks="saveChecks"
            @saveAttributes="saveAttributes"
            @setState="setItemState"
            @saveConclusion="saveConclusion"
            @generateFinding="generateFinding"
            @openFinding="openFinding"
            @updateEvidenceRequest="updateEvidenceRequest"
            @run="runTest"
            @openRcm="openRcm"
          />
        </template>
      </div>

      <div v-else class="layout" :data-requests="requestsOpen && requestList.length > 0">
        <section class="list-panel">
          <div class="list-head">
            <IconField>
              <InputIcon class="aw-icon aw-icon-search" />
              <InputText v-model="search" size="small" placeholder="Search tests and answers" />
            </IconField>
          </div>
          <div class="list-body">
            <DocTestTestList :groups="stageGroups" :selectedId="selectedTestId" @select="openTest" />
          </div>
        </section>

        <!-- The item detail and the record grid, opened from the test for the
             work they do best, with the way back above them. -->
        <div v-if="legacy && currentTest && currentItem" class="legacy">
          <div class="detail-return">
            <Button label="Back to the test" icon="aw-icon aw-icon-arrow-left" text @click="backToTest" />
          </div>
          <PopulationGrid
            v-if="currentPopulation"
            :key="`population:${currentItem.id}`"
            :workspaceId="workspace.id"
            :testId="currentTest.id"
            :itemId="currentItem.id"
            :test="currentTest"
            :findings="linkedFindings"
            :running="running"
            :busy="agent.isActive.value"
            @error="fail"
            @changed="refresh"
            @run="runTest"
            @openDocument="openDocument"
            @saveConclusion="saveConclusion"
            @generateFinding="generateFinding"
            @openFinding="openFinding"
            @openRcm="openRcm"
          />
          <DocTestItemDetail
            v-else
            :key="currentItem.id"
            :test="currentTest"
            :workspaceId="workspace.id"
            :item="currentItem"
            :documents="documents"
            :findings="linkedFindings"
            :running="running"
            :busy="agent.isActive.value"
            @anchor="showAnchor"
            @attach="attachDocument"
            @saveChecks="saveChecks"
            @saveAttributes="saveAttributes"
            @setState="setItemState"
            @saveConclusion="saveConclusion"
            @generateFinding="generateFinding"
            @openFinding="openFinding"
            @updateEvidenceRequest="updateEvidenceRequest"
            @run="runTest"
            @openRcm="openRcm"
          />
        </div>
        <DocTestView
          v-else-if="currentTest"
          :key="currentTest.id"
          :test="currentTest"
          :workspaceId="workspace.id"
          :findings="linkedFindings"
          :requests="testRequests"
          :running="running"
          :busy="agent.isActive.value"
          @run="runTest"
          @changed="refresh"
          @error="fail"
          @saveConclusion="saveConclusion($event, currentTest.id)"
          @generateFinding="generateFinding"
          @openFinding="openFinding"
          @openRcm="openRcm"
          @openDocument="openDocument"
          @openItem="openItem"
          @openCycleGrid="openFullCycleGrid"
          @redraft="redraftTest"
        />
        <UiEmptyState
          v-else-if="!rows.length"
          icon="aw-icon aw-icon-circle-check"
          title="Nothing in this view"
          description="Pick All items above to review every worklist item."
        />
        <UiEmptyState v-else icon="aw-icon aw-icon-badge-check" title="Loading the test" description="Opening the selected document test." />
        <EvidenceRequestPanel
          v-if="requestsOpen && requestList.length"
          :groups="requestList"
          :titles="titles"
          :waitingTests="waitingIds.size"
          @close="requestsOpen = false"
          @select="openTest"
        />
      </div>
    </template>

    <UiEmptyState
      v-else
      icon="aw-icon aw-icon-badge-check"
      title="Prepare document fieldwork"
      description="Create document tests for the RCM rows they cover, prioritising transactions that already have imported evidence."
    >
      <Button label="Prepare with assistant" icon="aw-icon aw-icon-sparkles" :disabled="assistantUnavailable" @click="prepareTests" />
      <Button label="New test" icon="aw-icon aw-icon-plus" severity="secondary" outlined @click="openCreate" />
    </UiEmptyState>

    <!-- The same drawer the data tests author in, with the shape picker as
         its first section: the two-step stepper chose the shape on a screen
         that could not show the scope fields the shape decides. -->
    <UiDefinitionDrawer
      v-model="createOpen"
      eyebrow="New test"
      :title="createDraft.title || 'Untitled document test'"
      :ready="createReady"
      :saving="creating"
      :running="runningAll"
      @save="saveDefinition"
    >
      <DocTestDefinitionForm
        ref="createForm"
        v-model="createDraft"
        v-model:shape="createShape"
        :workspace="workspace"
        :documents="documents"
        :planning="planning"
        :documentTypes="documentTypes"
        :cycleMetadata="cycleMetadata"
        @valid="createReady = $event"
        @error="fail"
      />
    </UiDefinitionDrawer>
    <EvidenceAnchorDialog v-model="anchorOpen" :anchor="anchor" :documents="documents" />
    <CycleRulesetReview
      v-model="rulesetReviewOpen"
      :workspace-id="props.workspace.id"
      :approver-id="approverId"
      @approved="onRulesetApproved"
      @error="(summary, error) => fail(summary, error)"
    />
  </div>
</template>

<style scoped>
.doc-tests { display: flex; flex-direction: column; gap: .75rem; min-width: 0; min-height: 0; height: 100%; }

.grow { flex: 1; }
.head-copy { display: flex; align-items: center; gap: .625rem; flex-wrap: wrap; min-width: 0; }
.head-count { color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }

.layout { display: grid; grid-template-columns: 18.75rem minmax(0, 1fr); gap: .875rem; flex: 1; min-height: 12rem; }
.layout[data-requests='true'] { grid-template-columns: 17rem minmax(0, 1fr) 21rem; }
.legacy { min-width: 0; overflow-y: auto; }

.list-panel { display: flex; flex-direction: column; min-width: 0; overflow: hidden; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.list-head { display: flex; align-items: center; gap: .5rem; padding: .625rem .75rem; border-bottom: 1px solid var(--aw-border); }
.list-head :deep(.p-iconfield) { flex: 1; min-width: 0; }
.list-head :deep(.p-inputtext) { width: 100%; }
.list-body { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; }

/* The detail column is its own container so the panels inside it size against
   the space they have, not against the window. */
.layout > :deep(.detail) { container: master-detail-content / inline-size; overflow-y: auto; }

.cycle-review { min-width: 0; }
.detail-return { display: flex; align-items: center; justify-content: space-between; gap: .7rem; margin-bottom: .55rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.detail-return code { font-family: var(--aw-font-mono); }

@container workspace-panel (max-width: 60rem) {
  .layout, .layout[data-requests='true'] { grid-template-columns: minmax(0, 1fr); }
  .list-body { max-height: 18rem; }
}
</style>
