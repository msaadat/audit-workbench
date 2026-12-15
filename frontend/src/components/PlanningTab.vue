<script setup lang="ts">
import { usePageRefresh } from '../composables/usePageRefresh'
import { usePageValue } from '../composables/usePageMemory'
import { snapshot } from '../workspaceReads'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'
import Drawer from 'primevue/drawer'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import SplitButton from 'primevue/splitbutton'

import { api, ApiError } from '../api'
import { useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import { useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import type { CycleShape, CycleVouchMetadata, DocumentSchemaCatalogEntry, FindingSummary, MatrixPlanning, RcmCompletion, RcmMatrix, RcmRow, TestRollup, WorkspaceSummary } from '../types'
import { RCM_CHIPS, filterRows, owesFinding, rcmStatus } from './planning/rcmStatus'
import type { RcmFilter } from './planning/rcmStatus'
import RcmCycleMap from './planning/RcmCycleMap.vue'
import RcmGrid from './planning/RcmGrid.vue'
import LinkTestDialog from './planning/LinkTestDialog.vue'
import RcmRowDrawer from './planning/RcmRowDrawer.vue'
import { removeRcmRowPrompt } from './planning/rcmRemoval'
import UiOverflowMenu from './ui/UiOverflowMenu.vue'
import RcmMatrices from './planning/RcmMatrices.vue'
import { plural } from '../format'

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const toast = useToast()
const confirm = useConfirm()
const route = useRoute()
const router = useRouter()
const nav = useWorkspaceNav()
const agent = useAgentRun(props.workspace.id)
const assistantChat = useAssistantChat(props.workspace.id)
const { isActive, launchMode } = agent

const data = ref(snapshot<MatrixPlanning>(`/api/workspaces/${props.workspace.id}/planning?view=matrix`))
const cycleMeta = ref<CycleVouchMetadata | null>(null)
// The vocabulary a cycle requirement may address. Empty until induction has
// run, which is what the RCM stage now waits for.
const documentSchemas = ref<DocumentSchemaCatalogEntry[]>([])
const saving = ref(false)
const selectedRcmId = ref<string | null>(null)
const rcmImportInput = ref<HTMLInputElement>()
const rcmExporting = ref(false)
const rcmImporting = ref(false)
const generatingTests = ref(false)
const generatingFindings = ref(false)
const generatingPapers = ref(false)
const runningAllDataTests = ref(false)
const runningAllDocumentTests = ref(false)
const markingReviewed = ref(false)
const detailOpen = ref(false)
const linkOpen = ref(false)
// The completion gates the status bar reports. Fetched beside the planning
// payload rather than derived here: the backend already owns what counts as an
// unreviewed conclusion or a capped one, and two definitions would drift.
const completion = ref<RcmCompletion | null>(null)
// Which subset of the matrix the bar has asked the grid to show, at most one
// per axis. A view over one array, so the counts above and the rows below can
// never disagree.
const rcmFilter = usePageValue<RcmFilter[]>('matrix.filter', [])
const selectedProcess = usePageValue<string | null>('matrix.process', null)
// The engagement's matrices (framework 4f) and the one on screen. With only
// the default there is nothing to choose and every row is in it.
const matrices = ref(snapshot<{ items: RcmMatrix[] }>(`/api/workspaces/${props.workspace.id}/rcm/files`)?.items ?? [])
const matricesPanel = ref<InstanceType<typeof RcmMatrices> | null>(null)
const matrix = usePageValue('matrix.id', 'default')
if (route.query.matrix) matrix.value = String(route.query.matrix)
const matrixOf = (row: RcmRow) => row.file_id || 'default'
const matrixRows = computed(() => (data.value?.rcm ?? []).filter(row => matrixOf(row) === matrix.value))
const currentMatrix = computed(() => matrices.value.find(entry => entry.id === matrix.value) ?? null)
/**
 * The matrix on screen's review, read from the backend's one sign-off act
 * (`rcm_matrix:<id>`): the matrix is reviewed as a whole, and a row added or
 * edited since leaves it open again.
 */
interface MatrixSignOff {
  ref: string
  state: 'open' | 'signed' | 'changed_since' | 'unverified' | 'not_applicable'
  sha1: string | null
  detail?: { rows?: number; reviewed?: number }
}
const matrixSignOff = ref<MatrixSignOff | null>(null)
const matrixOwed = computed(
  () => matrixSignOff.value?.state === 'open' || matrixSignOff.value?.state === 'changed_since',
)
async function loadMatrixSignOff() {
  const ref = `rcm_matrix:${matrix.value}`
  try {
    const reading = await api.get<MatrixSignOff>(
      `/api/workspaces/${props.workspace.id}/sign-off?ref=${encodeURIComponent(ref)}`,
    )
    if (reading.ref === `rcm_matrix:${matrix.value}`) matrixSignOff.value = reading
  } catch { matrixSignOff.value = null }
}
watch(matrix, () => { void loadMatrixSignOff() })
// The cycle the matrix on screen is read through: the default's is the
// engagement's designed cycle, another's the steps its own record holds.
const matrixCycle = computed<CycleShape | null>(() => (
  currentMatrix.value && !currentMatrix.value.default
    ? currentMatrix.value.cycle ?? null
    : data.value?.planning?.cycle ?? null
))
const matrixProcesses = computed(() => [...new Set(
  matrixRows.value.map(row => String(row.process ?? '').trim()).filter(Boolean),
)])
// Open by default. What the memorandum was drafted from is the first thing a
// reviewer asks about it, and a panel behind a button is a panel nobody opens.
const selectedRcm = computed(() => data.value?.rcm.find(item => item.id === selectedRcmId.value) ?? null)
// Folded rather than combined: each narrowing runs the same predicate over
// what the last one left, so the filters compose without a second code path.
const filteredByChips = computed(() => rcmFilter.value.reduce(
  (rows, key) => filterRows(rows, key, data.value?.finding_rollups, completion.value),
  matrixRows.value,
))
const search = usePageValue('matrix.search', '')
const lastMatrix = usePageValue('matrix.selected', matrix.value)
watch(matrix, id => {
  if (lastMatrix.value !== id) {
    search.value = ''
    selectedProcess.value = null
    rcmFilter.value = []
    lastMatrix.value = id
  }
}, { immediate: true })
const visibleRcm = computed(() => {
  const term = search.value.trim().toLowerCase()
  return filteredByChips.value.filter(row => {
    if (selectedProcess.value && (String(row.process ?? '').trim() || 'Unassigned') !== selectedProcess.value) return false
    return !term || `${row.id} ${row.risk} ${row.control}`.toLowerCase().includes(term)
  })
})
const cycleOrder = computed(() => {
  const cycle = matrixCycle.value
  if (!cycle?.steps?.length) return []
  const names = cycle.steps.map(step => String(step.name ?? '').trim()).filter(Boolean)
  const cross = String(cycle.cross_cutting?.name ?? '').trim()
  if (cross && !names.includes(cross)) names.push(cross)
  return names
})
const aiRcmSummary = computed(() => {
  const rows = matrixRows.value
  if (!rows.length) return null
  const aiCount = rows.filter(row => row.created_by === 'agent').length
  const policyCited = rows.filter(row => (row.criteria_refs?.length ?? 0) > 0).length
  const reviewed = rows.filter(row => row.review_status === 'reviewed').length
  let dataTests = 0
  let docTests = 0
  for (const row of rows) {
    const rollups = row.execution_rollup?.test_rollups ?? []
    if (rollups.length) {
      dataTests += rollups.filter(r => r.kind === 'datatest').length
      docTests += rollups.filter(r => r.kind === 'doctest').length
    } else {
      dataTests += (row.test_refs ?? []).filter(r => r.startsWith('datatest:')).length
      docTests += (row.test_refs ?? []).filter(r => r.startsWith('doctest:')).length
    }
  }
  let testsRun = 0
  let concludedRows = 0
  let adverse = 0
  let adverseCovered = 0
  let noControlCount = 0
  for (const row of rows) {
    testsRun += row.execution_rollup.completed ?? 0
    const cc = String(row.execution_rollup.control_conclusion ?? 'no_conclusion')
    if (cc && cc !== 'no_conclusion') concludedRows += 1
    if (cc === 'no_control') noControlCount += 1
    if (owesFinding(row, data.value?.finding_rollups)) {
      adverse += 1
      if (data.value?.finding_rollups.by_rcm[row.id]?.length) adverseCovered += 1
    }
  }
  return {
    total: rows.length, aiCount, policyCited, dataTests, docTests, reviewed,
    tests: dataTests + docTests, testsRun, concludedRows, adverse, adverseCovered, noControlCount,
  }
})
const concludingTests = ref(false)
const rcmTestConclusionCounts = computed(() => {
  const seen = new Set<string>()
  let unconcludedExecuted = 0
  let unconcludedWithExceptions = 0
  let agentConcluded = 0
  for (const row of matrixRows.value) {
    for (const item of row.execution_rollup.test_rollups ?? []) {
      const key = `${item.kind}:${item.test_id}`
      if (seen.has(key)) continue
      seen.add(key)
      const cc = String(item.control_conclusion ?? 'no_conclusion')
      const source = String(item.control_conclusion_source ?? 'none')
      const status = String(item.status ?? '')
      const isExecuted = status.startsWith('completed')
        || (
          item.kind === 'doctest'
          && status === 'review_required'
          && (item.tested_items ?? 0) > 0
          && (item.incomplete_items ?? 0) === 0
          && (item.needs_review_items ?? 0) === 0
        )
      if (cc === 'no_conclusion' && isExecuted) {
        unconcludedExecuted += 1
        if ((item.exception_count ?? 0) > 0 || (item.failed_items ?? 0) > 0) {
          unconcludedWithExceptions += 1
        }
      } else if (source === 'agent' && cc !== 'no_conclusion') {
        agentConcluded += 1
      }
    }
  }
  return { unconcludedExecuted, unconcludedWithExceptions, agentConcluded }
})
const rcmStatusModel = computed(() => rcmStatus(
  matrixRows.value, data.value?.finding_rollups, completion.value,
))
/**
 * The matrix's filters, as one segmented choice over the rows. The page used
 * to carry three progress meters and seven coloured chips above the stage
 * strip; the meters moved into the header's strip, and only the chips that
 * match something are drawn.
 */
const filterCounts = computed(() => new Map(
  (rcmStatusModel.value.filters ?? []).flatMap(group => group.options.map(option => [option.key, option.value] as const)),
))
const FILTER_SEGMENT_LABELS: Partial<Record<RcmFilter, string>> = {
  missing_finding: 'Need a finding',
  evidence_limit: 'Evidence limited',
  agent_concluded: 'AI-set, unread',
}
const filterSegments = computed(() => RCM_CHIPS
  .filter(chip => (filterCounts.value.get(chip.filter) ?? 0) > 0 || rcmFilter.value.includes(chip.filter as RcmFilter))
  .map(chip => ({
    key: chip.filter as RcmFilter,
    label: FILTER_SEGMENT_LABELS[chip.filter as RcmFilter] ?? chip.label ?? chip.filter,
    count: filterCounts.value.get(chip.filter) ?? 0,
  })))
function setRcmFilter(key: RcmFilter | null) {
  rcmFilter.value = key ? [key] : []
}
const selectedFindings = computed(
  () => data.value?.finding_rollups.by_rcm[selectedRcmId.value ?? ''] ?? [],
)
const rowsWithoutTests = computed(() => matrixRows.value.filter(row => (row.execution_rollup.tests ?? row.test_refs.length) === 0))
const linkedDataTestCount = computed(() => (data.value?.data_tests ?? []).filter(test => test.rcm_id).length)
const linkedDocumentTestIds = computed(() => (data.value?.document_tests ?? [])
  .filter(test => Boolean(test.rcm_id || test.rcm_refs?.length))
  .map(test => test.id))

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}
async function loadMatrices() {
  try {
    matrices.value = (await api.get<{ items: RcmMatrix[] }>(`/api/workspaces/${props.workspace.id}/rcm/files`)).items ?? []
  } catch {
    matrices.value = []
  }
  if (!matrices.value.some(entry => entry.id === matrix.value)) matrix.value = 'default'
  showRequestedMatrix()
}

/**
 * `?matrix=` names the matrix on screen: the binder's rail opens each matrix
 * so. A link that names none leaves the one on screen where it is, and a
 * switch made on the page carries into a URL that named one.
 */
function showRequestedMatrix() {
  const asked = String(route.query.matrix || '')
  if (asked && asked !== matrix.value && matrices.value.some(entry => entry.id === asked)) matrix.value = asked
}
watch(() => route.query.matrix, showRequestedMatrix)
watch(matrix, id => {
  const named = String(route.query.matrix || '')
  if (named && named !== id) void router.replace({ query: { ...route.query, matrix: id } })
})
// `?create=matrix` opens the dialog that makes another, once the switcher
// that owns it is drawn; the key is dropped so a reload does not reopen it.
watch([() => route.query.create, matricesPanel], ([create, panel]) => {
  if (create !== 'matrix' || !panel) return
  panel.openCreate()
  const rest = { ...route.query }
  delete rest.create
  void router.replace({ query: rest })
}, { immediate: true })
async function onMatricesChanged() {
  await reload()
  emit('changed')
}
async function reload() {
  data.value = await api.get<MatrixPlanning>(`/api/workspaces/${props.workspace.id}/planning?view=matrix`)
  void loadMatrices()
  void loadMatrixSignOff()
  // The gates only feed the bar's disclosures. A matrix that loads is more use
  // than an error toast, so losing them costs the disclosures and nothing else.
  api.get<RcmCompletion>(`/api/workspaces/${props.workspace.id}/rcm/completion`)
    .then(payload => { completion.value = payload })
    .catch(() => { completion.value = null })
  if (!cycleMeta.value) {
    cycleMeta.value = (await api.get<{ cycle_vouch: CycleVouchMetadata }>(
      `/api/workspaces/${props.workspace.id}/doc-tests/meta`,
    )).cycle_vouch
  }
  // Reloaded every time: induction runs before the RCM stage and can also be
  // rerun after a retyping, so a cached list would offer fields that moved.
  // Losing it costs the schema surface, not the matrix.
  api.get<{ items: DocumentSchemaCatalogEntry[] }>(
    `/api/workspaces/${props.workspace.id}/documents/schemas`,
  )
    .then(payload => { documentSchemas.value = payload.items ?? [] })
    .catch(() => { documentSchemas.value = [] })
  const requestedRcm = String(route.query.rcm || '')
  const requestedObservation = String(route.query.observation || '')
  // Read before anything opens: `openRcm` rewrites the query, and the paper
  // link would be gone by the time it was looked for.
  const requestedPaper = String(route.query.paper || '')
  const observationParent = requestedObservation
    ? data.value.rcm.find(row => data.value?.observations.some(item => item.id === requestedObservation && item.rcm_id === row.id))
    : undefined
  if (requestedRcm && data.value.rcm.some(item => item.id === requestedRcm)) openRcm(data.value.rcm.find(item => item.id === requestedRcm)!)
  else if (observationParent) openRcm(observationParent)
  // A working-paper link opens the paper itself, over the detail dialog when
  // the same URL asked for one. Closing it drops the key, so a reload driven by
  // an agent commit cannot reopen a paper the auditor has already put down.
  const paperRow = requestedPaper ? data.value.rcm.find(item => item.id === requestedPaper) : undefined
  if (paperRow) openWorkingPaper(paperRow.id)
}
onMounted(() => {
  void reload().catch(error => fail('Could not load planning', error))
})

usePageRefresh(agent, () => reload().catch(error => fail('Could not refresh planning', error)), ['report'])

/** True once the server has the planning context; false says nothing may follow. */
async function savePlanning(): Promise<boolean> {
  if (!data.value) return false
  saving.value = true
  try {
    data.value.planning = await api.patch(`/api/workspaces/${props.workspace.id}/planning`, {
      context: data.value.planning.context,
      apm_markdown: data.value.planning.apm_markdown,
    })
    emit('changed')
    toast.add({ severity: 'success', summary: 'Planning saved', life: 1800 })
    return true
  } catch (error) {
    fail('Could not save planning', error)
    return false
  } finally { saving.value = false }
}
async function generate() {
  try {
    // Planning from context the server never received would plan from the
    // old context while the screen showed the new.
    if (!(await savePlanning())) return
    await assistantChat.createChat()
    await assistantChat.send(
      'Update the planning context and APM, then create or reconcile the RCM and the Document and Data Tests that cover it. Do not create a separate audit program.',
      'act', launchMode.value, { command: 'plan', source: 'tab_button' },
    )
    agent.openPanel()
  } catch (error) { fail('Could not start planning', error) }
}
async function addRcm() {
  try {
    const row = await api.post<RcmRow>(`/api/workspaces/${props.workspace.id}/rcm`, {
      process: 'New process', risk: 'Describe the audit risk', risk_rating: 'medium',
      ...(matrix.value !== 'default' ? { file_id: matrix.value } : {}),
      control_attributes: [{ key: 'manual_inspection', assertion: 'Operational', requirement: 'Describe the control requirement', evidence_kind: 'manual_inspection' }],
    })
    // A new row rarely matches the filter that was on, and a risk that is added
    // and immediately invisible reads as a failure to add it.
    rcmFilter.value = []
    selectedProcess.value = null
    await reload(); openRcm(row); emit('changed')
  } catch (error) { fail('Could not add the risk', error) }
}
/** True once the row is saved. A caller announcing success must check it. */
async function updateRcm(id: string, changes: Partial<RcmRow>): Promise<boolean> {
  try {
    await api.patch(`/api/workspaces/${props.workspace.id}/rcm/${id}`, changes)
    emit('changed')
    return true
  } catch (error) {
    fail('Could not update the risk', error)
    return false
  }
}
async function exportRcm() {
  rcmExporting.value = true
  const scoped = matrices.value.length > 1
  const query = scoped ? `?file=${encodeURIComponent(matrix.value)}` : ''
  const name = scoped ? currentMatrix.value?.title ?? 'RCM' : 'RCM'
  try { await api.downloadGet(`/api/workspaces/${props.workspace.id}/rcm/export${query}`, `${props.workspace.name}_${name}.xlsx`) }
  catch (error) { fail('Could not export the RCM', error) }
  finally { rcmExporting.value = false }
}
function triggerRcmImport() { rcmImportInput.value?.click() }
async function importRcm(event: Event) {
  const input = event.target as HTMLInputElement
  const file = (input.files ?? [])[0]
  input.value = ''
  if (!file) return
  rcmImporting.value = true
  try {
    const result = await api.uploadOne<{ updated: number; matched: number; unmatched: string[] }>(
      `/api/workspaces/${props.workspace.id}/rcm/import`, file,
    )
    await reload()
    emit('changed')
    toast.add({
      severity: result.unmatched.length ? 'warn' : 'success',
      summary: `RCM imported — ${plural(result.updated, 'row')} updated`,
      detail: result.unmatched.length
        ? `${plural(result.unmatched.length, 'row id')} not found and skipped (no rows are added or removed): ${result.unmatched.join(', ')}`
        : undefined,
      life: 7000,
    })
  } catch (error) { fail('Could not import the RCM', error) }
  finally { rcmImporting.value = false }
}
async function moveRcmRow(target: string) {
  const row = selectedRcm.value
  if (!row) return
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/rcm/files/${encodeURIComponent(target)}/rows`, { row_ids: [row.id] })
    matrix.value = target
    await reload()
    emit('changed')
  } catch (error) { fail('Could not move the row', error) }
}
function openRcm(row: RcmRow) {
  const current = data.value?.rcm.find(item => item.id === row.id) ?? row
  matrix.value = matrixOf(current)
  selectedRcmId.value = current.id
  detailOpen.value = true
  void nav.replace('rcm', { rcm: current.id })
}
function closeRcm() {
  detailOpen.value = false
  selectedRcmId.value = null
  void nav.replace('rcm')
}
/** The row's own page, for everything the drawer does not hold. */
function openRcmRow(tab?: string) {
  if (!selectedRcmId.value) return
  void nav.push('rcm-row', { rcm: selectedRcmId.value, tab })
}
function openTest(rollup: TestRollup) {
  void nav.push(rollup.kind === 'datatest' ? 'data-tests' : 'doc-tests', { test: rollup.test_id })
}
function openFinding(finding: FindingSummary) {
  void nav.push('findings', { finding: finding.id })
}
/**
 * The rows in the order the grid draws them — grouped by process, groups in
 * cycle order — so the drawer's previous and next walk the matrix as it is
 * read rather than as it is stored.
 */
const drawnOrder = computed(() => {
  const groups = new Map<string, RcmRow[]>()
  for (const row of visibleRcm.value) {
    const key = String(row.process ?? '').trim() || 'Unassigned'
    const bucket = groups.get(key)
    if (bucket) bucket.push(row)
    else groups.set(key, [row])
  }
  const order = new Map(cycleOrder.value.map((name, idx) => [name, idx]))
  return [...groups]
    .sort((a, b) => (order.get(a[0]) ?? Number.MAX_SAFE_INTEGER) - (order.get(b[0]) ?? Number.MAX_SAFE_INTEGER))
    .flatMap(([, rows]) => rows)
})
const drawnAt = computed(() => drawnOrder.value.findIndex(row => row.id === selectedRcmId.value))
const drawerPosition = computed(() => (
  drawnAt.value >= 0 ? { at: drawnAt.value + 1, of: drawnOrder.value.length } : null
))
function stepRcm(delta: number) {
  const target = drawnOrder.value[drawnAt.value + delta]
  if (target) openRcm(target)
}
function addTestTo(kind: 'data' | 'document' | 'link' | 'generate') {
  const id = selectedRcmId.value
  if (!id) return
  if (kind === 'link') return void (linkOpen.value = true)
  if (kind === 'generate') return void generatePlannedTests([id])
  void nav.push(kind === 'data' ? 'data-tests' : 'doc-tests', { create: '1', rcm: id })
}
async function afterLink() {
  try {
    await reload()
    emit('changed')
  } catch (error) { fail('Could not reload the matrix', error) }
}
/** The drawer edits a copy; this is what it hands back. */
async function saveRcmRow(changes: Partial<RcmRow>) {
  const id = selectedRcmId.value
  if (!id) return
  saving.value = true
  try {
    // A failed save keeps the drawer open on the edit, so nothing is lost.
    if (!(await updateRcm(id, changes))) return
    await reload()
    closeRcm()
    toast.add({ severity: 'success', summary: 'RCM row saved', life: 1800 })
  } catch (error) {
    fail('Saved, but could not reload the matrix', error)
  } finally { saving.value = false }
}
/** The drawer asks for removal; the prompt is the one the row's own page asks. */
function removeRcmRow() {
  const current = selectedRcm.value
  if (!current) return
  confirm.require(removeRcmRowPrompt(current, async () => {
    try {
      await api.del(`/api/workspaces/${props.workspace.id}/rcm/${current.id}`)
      closeRcm()
      await reload()
      emit('changed')
      toast.add({ severity: 'success', summary: 'RCM row removed', life: 1800 })
    } catch (error) { fail('Could not remove the risk', error) }
  }))
}
async function refreshRollup() {
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/rcm/rollup`)
    await reload()
    emit('changed')
    toast.add({ severity: 'success', summary: 'Execution roll-up refreshed', life: 1800 })
  }
  catch (error) { fail('Could not refresh the roll-up', error) }
}
async function concludeReadyTests(mode: 'adopt_agent' | 'all_ready' | 'clean_only' | 'confirm_agent') {
  concludingTests.value = true
  try {
    const res = await api.post<{ count: number; skipped: number }>(
      `/api/workspaces/${props.workspace.id}/rcm/conclude-ready`,
      { mode },
    )
    await reload()
    emit('changed')
    const verb = mode === 'adopt_agent'
      ? 'Auto-concluded'
      : mode === 'confirm_agent'
        ? 'Confirmed'
        : 'Concluded'
    toast.add({
      severity: res.count ? 'success' : 'info',
      summary: res.count
        ? `${verb} ${plural(res.count, 'test')} and updated the RCM`
        : 'No ready tests needed concluding',
      detail: res.skipped ? `${plural(res.skipped, 'test')} still need manual review (waiting, unclear, or semantic warnings).` : undefined,
      life: 3600,
    })
  } catch (error) { fail('Could not conclude ready tests', error) }
  finally { concludingTests.value = false }
}
async function generatePlannedTests(rowIds: string[] = rowsWithoutTests.value.map(row => row.id)) {
  if (!rowIds.length) return
  generatingTests.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Generate planned test${rowIds.length === 1 ? '' : 's'} for ${rowIds.length} RCM row${rowIds.length === 1 ? '' : 's'}.`,
      'act', launchMode.value,
      {
        source: 'tab_button', requestedOutcomes: ['tests.specified'],
        runContext: { target_refs: rowIds.map(id => `rcm:${id}`) },
      },
    )
    agent.openPanel()
    toast.add({ severity: 'success', summary: `Generating planned test${rowIds.length === 1 ? '' : 's'} for ${rowIds.length} RCM row${rowIds.length === 1 ? '' : 's'}`, life: 3000 })
  } catch (error) { fail('Could not start planned test generation', error) }
  finally { generatingTests.value = false }
}
async function generateAllFindings() {
  generatingFindings.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      'Draft all eligible findings from the RCM observations.',
      'act', launchMode.value,
      { command: 'draft_findings', source: 'tab_button' },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: 'Generating findings',
      life: 4000,
    })
  } catch (error) { fail('Could not start finding generation', error) }
  finally { generatingFindings.value = false }
}
/**
 * One paper per row, written from the roll-up as it stands. Forced and scoped
 * to the papers alone, as the report's own button is: a paper exists after its
 * first run, so an unforced request would leave a stale set untouched, and
 * nothing upstream needs redoing to assemble one. Deterministic, so it waits
 * on a run in flight but never on the model.
 */
async function generateWorkingPapers() {
  generatingPapers.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Generate the working papers for ${plural(data.value?.rcm.length ?? 0, 'RCM row')}.`,
      'act', launchMode.value,
      {
        source: 'tab_button',
        requestedOutcomes: ['working_papers.generated'],
        runContext: { generation_mode: 'force', requested_only: true },
      },
    )
    agent.openPanel()
    toast.add({ severity: 'success', summary: 'Generating working papers', life: 3000 })
  } catch (error) { fail('Could not start working paper generation', error) }
  finally { generatingPapers.value = false }
}
/** `testIds` runs the outstanding subset; omitted, it re-runs every linked test. */
async function runAllDataTests(testIds?: string[]) {
  runningAllDataTests.value = true
  try {
    const result = await api.post<{ total: number; completed: Array<Record<string, unknown>>; failed: Array<{ data_test_id: string; error: string }> }>(
      `/api/workspaces/${props.workspace.id}/data-tests/run-all-rcm`,
      testIds ? { test_ids: testIds } : {},
    )
    await reload()
    emit('changed')
    toast.add({
      severity: result.failed.length ? 'warn' : 'success',
      summary: `Ran ${result.completed.length} of ${result.total} RCM Data Test${result.total === 1 ? '' : 's'}`,
      detail: result.failed.length ? `${plural(result.failed.length, 'test')} could not run: ${result.failed.map(item => item.data_test_id).join(', ')}` : undefined,
      life: 6000,
    })
  } catch (error) { fail('Could not run RCM Data Tests', error) }
  finally { runningAllDataTests.value = false }
}
async function runAllDocumentTests(only?: string[]) {
  const testIds = only?.length ? only : linkedDocumentTestIds.value
  if (!testIds.length) return
  runningAllDocumentTests.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Run all ${testIds.length} RCM-linked Document Test${testIds.length === 1 ? '' : 's'} and preserve the results.`,
      'act', launchMode.value,
      {
        command: 'run_document_tests',
        source: 'tab_button',
        runContext: { test_ids: testIds },
      },
    )
    agent.openPanel()
    toast.add({
      severity: 'info',
      summary: `Running ${plural(testIds.length, 'Document Test')}`,
      life: 4000,
    })
  } catch (error) { fail('Could not start RCM Document Tests', error) }
  finally { runningAllDocumentTests.value = false }
}
/**
 * Review the matrix as a whole.
 *
 * A real audit act, not a tidy-up, so it asks first and says what it changes:
 * every row is marked reviewed, which makes it auditor-owned, and the planning
 * executor preserves rather than rewrites a row whose `created_by` is no longer
 * `agent`. Sent with the hash the page read, so a matrix that moved meanwhile
 * is refused rather than signed unread.
 */
function markMatrixReviewed() {
  const reading = matrixSignOff.value
  if (!reading) return
  const rows = reading.detail?.rows ?? matrixRows.value.length
  confirm.require({
    header: 'Mark matrix reviewed',
    message: `Mark ${plural(rows, 'row')} as reviewed? Reviewed rows become auditor-owned and won't be overwritten by agent runs.`,
    icon: 'aw-icon aw-icon-circle-check',
    acceptProps: { label: 'Mark reviewed' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      markingReviewed.value = true
      try {
        await api.post(`/api/workspaces/${props.workspace.id}/sign-off`, {
          ref: reading.ref, sha1: reading.sha1 ?? undefined,
        })
        await reload()
        emit('changed')
        toast.add({ severity: 'success', summary: 'Matrix marked reviewed', life: 2200 })
      } catch (error) {
        const moved = error instanceof ApiError && error.status === 409
        if (moved) await reload()
        fail(moved ? 'The matrix changed since it was read; read it again' : 'Could not mark the matrix reviewed', error)
      } finally { markingReviewed.value = false }
    },
  })
}

/**
 * The paper is a tab on the row's own page, so this is a redirect rather than
 * a render. It stays because `?paper=` is what an agent milestone hands over,
 * and a link that used to open the engagement's most reviewable artifact must
 * not start landing on the matrix instead.
 */
function openWorkingPaper(rowId: string) {
  void router.replace(nav.to('rcm-row', { rcm: rowId, tab: 'paper' }))
}

// Everything the RCM bar used to spell out as its own button. Only generating
// the missing tests is frequent enough to earn a place in the header; the rest
// are occasional, so they live behind one menu instead of seven controls.
const agentBusy = computed(() => isActive.value || !agent.state.status?.configured)
// What the status bar's actions wait on. Deliberately not `agentBusy`: running
// Data Tests is deterministic and stays available on a workspace with no agent
// configured, so only work actually in flight disables the lane.
const rcmBusy = computed(() => isActive.value
  || generatingTests.value || generatingFindings.value || generatingPapers.value
  || runningAllDataTests.value || runningAllDocumentTests.value
  || markingReviewed.value || concludingTests.value)
const concludeRcmOptions = computed(() => [
  {
    label: 'Auto-conclude executed tests as AI',
    icon: 'aw-icon aw-icon-sparkles',
    disabled: concludingTests.value || !rcmTestConclusionCounts.value.unconcludedExecuted,
    command: () => void concludeReadyTests('adopt_agent'),
  },
  {
    label: 'Conclude all ready tests (as auditor)',
    icon: 'aw-icon aw-icon-check-check',
    disabled: concludingTests.value || !(rcmTestConclusionCounts.value.unconcludedExecuted + rcmTestConclusionCounts.value.agentConcluded),
    command: () => void concludeReadyTests('all_ready'),
  },
  {
    label: 'Confirm clean tests as Effective',
    icon: 'aw-icon aw-icon-circle-check',
    disabled: concludingTests.value || !(rcmTestConclusionCounts.value.unconcludedExecuted + rcmTestConclusionCounts.value.agentConcluded),
    command: () => void concludeReadyTests('clean_only'),
  },
  {
    label: `Confirm ${rcmTestConclusionCounts.value.agentConcluded} AI conclusions`,
    icon: 'aw-icon aw-icon-user-round-check',
    disabled: concludingTests.value || !rcmTestConclusionCounts.value.agentConcluded,
    command: () => void concludeReadyTests('confirm_agent'),
  },
])
/**
 * The rows the file still owes a finding.
 *
 * The header carries one primary, and this is what claims it whenever there is
 * one: an adverse conclusion nobody has written up is the only thing on this
 * page that is both outstanding and closable from here. With none, the page's
 * ordinary next act — adding a risk — takes the slot.
 */
const findingsPending = computed(() => matrixRows.value.filter(row =>
  owesFinding(row, data.value?.finding_rollups)
  && !(data.value?.finding_rollups.by_rcm[row.id]?.length),
))
/** Running is one act with three scopes, so it is one split button. */
const runOptions = computed(() => [
  {
    label: `Run ${plural(linkedDataTestCount.value, 'Data Test')}`,
    icon: 'aw-icon aw-icon-chart-column',
    disabled: !linkedDataTestCount.value || isActive.value || runningAllDataTests.value,
    command: () => void runAllDataTests(),
  },
  {
    label: `Run ${plural(linkedDocumentTestIds.value.length, 'Document Test')}`,
    icon: 'aw-icon aw-icon-file-check',
    disabled: !linkedDocumentTestIds.value.length || isActive.value || runningAllDocumentTests.value,
    command: () => void runAllDocumentTests(),
  },
  { separator: true },
  {
    label: 'Run everything linked',
    icon: 'aw-icon aw-icon-play',
    disabled: isActive.value || runningAllDataTests.value || runningAllDocumentTests.value,
    command: async () => { await runAllDataTests(); await runAllDocumentTests() },
  },
])
// Everything the header used to spell out as its own button. None of these is
// frequent enough to stand permanently beside the one that says what is
// outstanding, so they live behind one menu instead of seven controls.
const rcmActions = computed(() => [
  { label: 'Add risk', icon: 'aw-icon aw-icon-plus', command: () => void addRcm() },
  { separator: true },
  ...runOptions.value,
  {
    label: 'Generate working papers',
    icon: 'aw-icon aw-icon-file-text',
    disabled: !data.value?.rcm.length || rcmBusy.value,
    command: () => void generateWorkingPapers(),
  },
  { separator: true },
  {
    label: 'Generate planning drafts',
    icon: 'aw-icon aw-icon-sparkles',
    disabled: agentBusy.value,
    command: () => void generate(),
  },
  {
    label: 'Generate all findings',
    icon: 'aw-icon aw-icon-flag',
    disabled: agentBusy.value || generatingFindings.value,
    command: () => void generateAllFindings(),
  },
  {
    label: `Generate tests for ${plural(rowsWithoutTests.value.length, 'uncovered risk')}`,
    icon: 'aw-icon aw-icon-zap',
    disabled: agentBusy.value || !rowsWithoutTests.value.length || generatingTests.value,
    command: () => void generatePlannedTests(),
  },
  { separator: true },
  {
    label: 'Auto-conclude executed tests (AI)',
    icon: 'aw-icon aw-icon-sparkles',
    disabled: concludingTests.value,
    command: () => void concludeReadyTests('adopt_agent'),
  },
  {
    label: 'Refresh roll-up',
    icon: 'aw-icon aw-icon-refresh-cw',
    command: () => void refreshRollup(),
  },
  { separator: true },
  {
    label: 'Export RCM',
    icon: 'aw-icon aw-icon-download',
    disabled: rcmExporting.value,
    command: () => void exportRcm(),
  },
  {
    label: 'Import RCM',
    icon: 'aw-icon aw-icon-upload',
    disabled: rcmImporting.value,
    command: () => triggerRcmImport(),
  },
  { separator: true },
  {
    label: 'New matrix',
    icon: 'aw-icon aw-icon-table-properties',
    command: () => matricesPanel.value?.openCreate(),
  },
])
</script>

<template>
  <div v-if="data" class="planning-tab">
    <!-- One title, not two: the matrix used to carry `RCM` here and `Risk and
         control matrix` again over the grid. One count sentence, and at most
         one primary — the write-up the file owes, or adding a risk. -->
    <header class="page-head">
      <h1>Risk and control matrix</h1>
      <!-- Where the matrix stands: what the AI drafted and ran, then what a
           person has signed. One strip in place of a five-count pill and three
           progress meters. -->
      <ol v-if="aiRcmSummary" class="pipeline" aria-label="Where the matrix stands">
        <li class="step" data-by="ai">
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
          <span>AI drafted</span>
          <b class="aw-figure">{{ aiRcmSummary.aiCount }}</b>
          <span>{{ aiRcmSummary.aiCount === 1 ? 'risk' : 'risks' }}</span>
          <span v-if="aiRcmSummary.policyCited" class="muted">· {{ aiRcmSummary.policyCited }} cite a policy</span>
        </li>
        <li class="step-sep" aria-hidden="true">›</li>
        <li class="step" data-by="ai">
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
          <span>Tests run</span>
          <b class="aw-figure">{{ aiRcmSummary.testsRun }}</b>
          <span class="muted">of {{ aiRcmSummary.tests }}</span>
        </li>
        <template v-if="aiRcmSummary.adverse">
          <li class="step-sep" aria-hidden="true">›</li>
          <li class="step" data-by="ai">
            <i class="aw-icon aw-icon-flag" aria-hidden="true" />
            <span>Findings for</span>
            <b class="aw-figure">{{ aiRcmSummary.adverseCovered }}</b>
            <span class="muted">of {{ aiRcmSummary.adverse }} adverse</span>
          </li>
        </template>
        <li class="step-sep" aria-hidden="true">›</li>
        <li class="step" data-by="you">
          <i class="aw-icon aw-icon-user-round-check" aria-hidden="true" />
          <span>You reviewed</span>
          <b>{{ matrixSignOff?.state === 'signed' || matrixSignOff?.state === 'unverified'
            ? 'the matrix'
            : matrixSignOff?.state === 'changed_since' ? 'an earlier version' : 'not yet' }}</b>
        </li>
      </ol>
      <span class="grow" />
      <SplitButton
        v-if="rcmTestConclusionCounts.unconcludedExecuted || rcmTestConclusionCounts.agentConcluded"
        :label="rcmTestConclusionCounts.unconcludedExecuted
          ? `Conclude ${rcmTestConclusionCounts.unconcludedExecuted} tests`
          : `Confirm ${rcmTestConclusionCounts.agentConcluded} AI`"
        icon="aw-icon aw-icon-check"
        size="small"
        outlined
        severity="secondary"
        :model="concludeRcmOptions"
        :loading="concludingTests"
        :disabled="rcmBusy"
        @click="concludeReadyTests(rcmTestConclusionCounts.unconcludedExecuted ? 'all_ready' : 'confirm_agent')"
      />
      <Button
        v-if="!findingsPending.length"
        label="Add risk"
        icon="aw-icon aw-icon-plus"
        size="small"
        outlined
        severity="secondary"
        @click="addRcm"
      />
      <Button
        v-if="findingsPending.length"
        :label="`Draft ${plural(findingsPending.length, 'finding')}`"
        icon="aw-icon aw-icon-flag"
        size="small"
        :disabled="rcmBusy || agentBusy"
        @click="generateAllFindings"
      />
      <UiOverflowMenu :items="rcmActions" tooltip="More RCM actions" />
    </header>
    <div v-if="rcmTestConclusionCounts.unconcludedWithExceptions > 0" class="rcm-conclude-banner" role="status">
      <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
      <span class="rcm-conclude-copy">
        <b>{{ plural(rcmTestConclusionCounts.unconcludedWithExceptions, 'executed test') }} with exceptions {{ rcmTestConclusionCounts.unconcludedWithExceptions === 1 ? 'is' : 'are' }} not concluded yet.</b>
        <template v-if="findingsPending.length">
          “Draft {{ plural(findingsPending.length, 'finding') }}” currently reflects only
          {{ aiRcmSummary && aiRcmSummary.noControlCount === findingsPending.length
            ? `${aiRcmSummary.noControlCount} missing-control risks`
            : 'already-concluded adverse rows' }}.
          Conclude ready tests first so findings cover every adverse control.
        </template>
      </span>
      <span class="rcm-conclude-actions">
        <Button
          label="Auto-conclude as AI"
          icon="aw-icon aw-icon-sparkles"
          size="small"
          outlined
          severity="secondary"
          :loading="concludingTests"
          :disabled="rcmBusy"
          @click="concludeReadyTests('adopt_agent')"
        />
        <Button
          label="Conclude all ready"
          icon="aw-icon aw-icon-check"
          size="small"
          :loading="concludingTests"
          :disabled="rcmBusy"
          @click="concludeReadyTests('all_ready')"
        />
      </span>
    </div>
    <RcmMatrices
      v-if="matrices.length"
      ref="matricesPanel"
      v-model="matrix"
      :workspace-id="workspace.id"
      :matrices="matrices"
      :processes="matrixProcesses"
      :tables="(workspace.tables ?? []).map(table => table.name)"
      @changed="onMatricesChanged"
    />
    <section class="rcm-view" :class="{ solo: !matrixRows.length }">
      <input ref="rcmImportInput" type="file" accept=".xlsx,.xls,.csv,.tsv" hidden @change="importRcm"/>

      <!-- The cycle once, beside the matrix, as the way through it. -->
      <RcmCycleMap
        v-if="matrixRows.length"
        class="rcm-stages"
        :cycle="matrixCycle"
        :rows="filteredByChips"
        :selectedProcess="selectedProcess"
        @select="selectedProcess = $event"
      />

      <div class="rcm-main">
        <div v-if="matrixRows.length" class="rcm-toolbar">
          <div class="aw-segmented" role="group" aria-label="Show">
            <button type="button" :class="{ on: !rcmFilter.length }" :aria-pressed="!rcmFilter.length" @click="setRcmFilter(null)">
              All <span class="aw-figure">{{ matrixRows.length }}</span>
            </button>
            <button
              v-for="segment in filterSegments"
              :key="segment.key"
              type="button"
              :class="{ on: rcmFilter.includes(segment.key) }"
              :aria-pressed="rcmFilter.includes(segment.key)"
              @click="setRcmFilter(rcmFilter.includes(segment.key) ? null : segment.key)"
            >{{ segment.label }} <span class="aw-figure">{{ segment.count }}</span></button>
          </div>
          <span class="grow" />
          <span class="rating-key" aria-label="Risk rating key">
            <span><i data-rating="high" />High</span>
            <span><i data-rating="medium" />Medium</span>
            <span><i data-rating="low" />Low</span>
          </span>
          <IconField class="rcm-search">
            <InputIcon class="aw-icon aw-icon-search" />
            <InputText v-model="search" size="small" placeholder="Search risks and controls" aria-label="Search risks and controls" />
          </IconField>
          <!-- The matrix is reviewed as a whole: one act over every row,
               and it asks before it does anything. -->
          <Button
            v-if="matrixOwed"
            class="settle"
            :label="matrixSignOff?.state === 'changed_since' ? 'Review matrix again' : 'Mark matrix reviewed'"
            icon="aw-icon aw-icon-check"
            size="small"
            outlined
            severity="secondary"
            :disabled="rcmBusy"
            @click="markMatrixReviewed"
          />
        </div>

        <RcmGrid
          :rows="visibleRcm"
          :findingRollups="data.finding_rollups"
          :selectedId="detailOpen ? selectedRcmId : null"
          :cycleOrder="cycleOrder"
          @open="openRcm"
          @test="openTest"
          @finding="openFinding"
        />
      </div>
    </section>

    <!-- Quick edits open beside the matrix rather than over it. What the
         drawer does not hold — the criteria and their citations, the cycle
         comparison editor, provenance, the observations — is on the row's own
         page, which the id in its header links to. -->
    <Drawer
      v-model:visible="detailOpen"
      position="right"
      class="aw-drawer--bare"
      :style="{ width: 'min(32rem, 96vw)' }"
      @hide="closeRcm"
    >
      <RcmRowDrawer
        v-if="selectedRcm"
        :key="selectedRcm.id"
        :row="selectedRcm"
        :matrices="matrices"
        :findings="selectedFindings"
        :saving="saving"
        :position="drawerPosition"
        @save="saveRcmRow"
        @close="closeRcm"
        @remove="removeRcmRow"
        @move="moveRcmRow"
        @paper="openRcmRow('paper')"
        @openRow="openRcmRow"
        @openTest="openTest"
        @openFinding="openFinding"
        @addTest="addTestTo"
        @previous="stepRcm(-1)"
        @next="stepRcm(1)"
      />
    </Drawer>

    <!-- Linking writes on the test, so the matrix is redrawn from the reload
         rather than from anything this dialog knows. -->
    <LinkTestDialog
      v-if="selectedRcmId"
      v-model="linkOpen"
      :workspace-id="props.workspace.id"
      :rcm-id="selectedRcmId"
      @linked="afterLink"
    />
  </div>
</template>

<style scoped>
/* The cycle beside the matrix; stacked when there is no room for both. */
.rcm-view { display:grid; grid-template-columns: 17.5rem minmax(0, 1fr); gap:.75rem; align-items:start }
.rcm-stages { position:sticky; top:0 }
.rcm-main { display:flex; flex-direction:column; gap:.625rem; min-width:0; grid-column: 2 }
.rcm-view.solo { grid-template-columns: minmax(0, 1fr) }
.rcm-view.solo .rcm-main { grid-column: 1 }
@container workspace-panel (max-width: 60rem) {
  .rcm-view { grid-template-columns: minmax(0, 1fr) }
  .rcm-stages { position:static }
  .rcm-main { grid-column: 1 }
}
.rcm-toolbar { display:flex; align-items:center; flex-wrap:wrap; gap:.5rem .75rem }
.rcm-search :deep(.p-inputtext) { width: 15rem }
.rating-key { display:inline-flex; align-items:center; gap:.625rem; color:var(--aw-muted); font-size:var(--aw-text-xs) }
.rating-key span { display:inline-flex; align-items:center; gap:.3rem }
.rating-key i { width:9px; height:9px; border-radius:50%; background:var(--aw-border-strong) }
.rating-key i[data-rating='high'] { background:var(--aw-danger) }
.rating-key i[data-rating='medium'] { background:var(--aw-warn) }
.rating-key i[data-rating='low'] { background:transparent; border:1.5px solid var(--aw-muted); box-sizing:border-box }

.grow { flex:1 }
/* --- the header: the AI's steps, then yours ------------------------------ */
.pipeline {
  display:flex; align-items:center; flex-wrap:wrap; gap:2px;
  margin:0 0 0 .5rem; padding:3px; list-style:none;
  border:1px solid var(--aw-border); border-radius:var(--aw-radius-control);
  background:var(--aw-panel);
}
.step {
  display:inline-flex; align-items:center; gap:.35rem;
  padding:.25rem .6rem; border-radius:calc(var(--aw-radius-control) - 2px);
  color:var(--aw-ink-soft); font-size:var(--aw-text-xs); white-space:nowrap;
}
.step[data-by='ai'] { background:color-mix(in srgb, var(--aw-accent-soft) 70%, transparent) }
.step[data-by='ai'] > .aw-icon { color:var(--aw-accent) }
.step[data-by='you'] > .aw-icon { color:var(--aw-teal) }
.step b { color:var(--aw-ink-strong); font-weight:600 }
.step .muted { color:var(--aw-muted); font-size:var(--aw-text-xs) }
.step-sep { color:var(--aw-border-strong); font-size:var(--aw-text-xs) }
.planning-tab { display:flex; flex-direction:column; gap: var(--aw-section-gap); min-height:100% }
.rcm-conclude-banner {
  display:flex; align-items:center; flex-wrap:wrap; gap:.625rem .75rem;
  padding:.625rem .875rem; border:1px solid var(--aw-warn-line, var(--aw-border));
  border-radius:var(--aw-radius-control); background:var(--aw-warn-soft);
  color:var(--aw-ink); font-size:var(--aw-text-xs); line-height:1.45;
}
.rcm-conclude-banner > .aw-icon { color:var(--aw-warn-ink); font-size:var(--aw-text-sm); flex:none }
.rcm-conclude-copy { flex:1 1 20rem; min-width:0 }
.rcm-conclude-copy b { color:var(--aw-ink-strong) }
.rcm-conclude-actions { display:inline-flex; flex-wrap:wrap; gap:.5rem; margin-left:auto }
.muted { color:var(--aw-muted); font-size:var(--aw-text-sm) }
.section-toolbar { display:flex; align-items:center; gap:.55rem }
.section-toolbar>div { display:flex; flex-direction:column }
.section-toolbar>span { flex:1 }
.empty { padding:1rem; color:var(--aw-muted); border:1px dashed var(--aw-border); border-radius:var(--aw-radius-control) }
</style>
