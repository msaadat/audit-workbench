<script setup lang="ts">
import { usePageRefresh } from '../composables/usePageRefresh'
import { usePageValue, useScrollMemory } from '../composables/usePageMemory'
import { snapshot } from '../workspaceReads'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import Popover from 'primevue/popover'
import Select from 'primevue/select'
import SplitButton from 'primevue/splitbutton'
import Textarea from 'primevue/textarea'

import { api, ApiError } from '../api'
import { useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import { useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import type {
  AuditFinding,
  DataTest,
  DataTestEngine,
  DataTestResult,
  DataTestStep,
  TestPlanning,
  WorkspaceSummary,
} from '../types'
import DataTestDefinitionForm from './data-tests/DataTestDefinitionForm.vue'
import type { DataTestDraft } from './data-tests/DataTestDefinitionForm.vue'
import DataTestList from './data-tests/DataTestList.vue'
import DataTestResultPanel from './data-tests/DataTestResultPanel.vue'
import { emptyPolarsStep } from './data-tests/steps'
import UiDefinitionDrawer from './ui/UiDefinitionDrawer.vue'
import UiEmptyState from './ui/UiEmptyState.vue'
import UiOverflowMenu from './ui/UiOverflowMenu.vue'
import UiReviewBar from './ui/UiReviewBar.vue'
import {
  DATA_TEST_CHIPS, dataTestStatus, filterDataTests,
} from './data-tests/dataTestStatus'
import type { DataTestFilter } from './data-tests/dataTestStatus'
import { findingCoverage } from './findings/findingCoverage'
import { plural } from '../format'

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const vRememberScroll = useScrollMemory()
const toast = useToast()
const confirm = useConfirm()
const assistantChat = useAssistantChat(props.workspace.id)
const agent = useAgentRun(props.workspace.id)
const { launchMode } = agent

type TestList = { items: (Omit<DataTest, 'steps'> & { steps?: DataTestStep[] })[] }
const testsUrl = `/api/workspaces/${props.workspace.id}/data-tests?compact=true`
function displayTests(payload: TestList | null): DataTest[] {
  return (payload?.items ?? []).map(item => ({
    ...item,
    // The API omits display steps only when they repeat the spec without IDs.
    steps: item.steps ?? (item.spec.steps as DataTestStep[]).map(({ step_id, ...step }) => step),
  }))
}
const tests = ref(displayTests(snapshot<TestList>(testsUrl)))
const planning = ref(snapshot<TestPlanning>(`/api/workspaces/${props.workspace.id}/planning?view=tests`))
const selectedId = usePageValue<string | null>('data-tests.selected', null)
// Captured before the first selection rewrites the query.
const createRequested = Boolean(route.query.create)
const requestedRcmId = String(route.query.rcm || '')
const requestedEngine: DataTestEngine = String(route.query.create) === 'polars' ? 'polars' : 'analytics'
const result = ref<DataTestResult | null>(null)
// Authoring is a mode, not a section of the record, and it is one mode whether
// the record exists yet or not: `New test` was a 56rem modal and `Edit
// definition` a right drawer, for the same fields.
const definitionOpen = ref(false)
const definitionMode = ref<'new' | 'edit'>('new')
const definitionReady = ref(false)
const definitionDraft = ref<DataTestDraft>(emptyDraft())
/** Remounts the authoring components when the record under edit changes. */
const definitionSession = ref('new')
const saving = ref(false)
const running = ref(false)
const runningAll = ref(false)
const generatingFindings = ref(false)
const redrafting = ref(false)
// The narrowings in force, at most one per axis. The review bar's chips are
// this same vocabulary: a count on the bar and a predicate here.
const statusFilter = usePageValue<DataTestFilter[]>('data-tests.filters', [])
const search = usePageValue('data-tests.search', '')
const changePanel = ref<InstanceType<typeof Popover> | null>(null)

// Short labels — see DocTestItemDetail: the field name already says "Control".
const controlConclusions = [
  { label: 'Not concluded', value: 'no_conclusion' },
  { label: 'Effective', value: 'effective' },
  { label: 'Partially effective', value: 'partially_effective' },
  { label: 'Ineffective', value: 'ineffective' },
  { label: 'Not applicable', value: 'not_applicable' },
]
const selected = computed(() => tests.value.find(item => item.id === selectedId.value) ?? null)
// The verdict bar edits a draft carrying the id it belongs to, never the record
// in `tests`. Binding the fields straight to the selected test made choosing a
// conclusion re-filter the list mid-edit: the test stopped matching "not
// concluded", left the list, the watcher below reselected whatever took its
// place, and Save then wrote the draft to *that* test. A working paper cannot
// have a conclusion land on a control the auditor never looked at.
const conclusionDraft = ref<{
  id: string
  control_conclusion: DataTest['control_conclusion']
  conclusion: string
} | null>(null)
function seedConclusion(item: DataTest | null) {
  conclusionDraft.value = item
    ? { id: item.id, control_conclusion: item.control_conclusion, conclusion: item.conclusion }
    : null
}
function conclusionLabel(value: string) {
  return controlConclusions.find(item => item.value === value)?.label ?? value
}
// A prompt, not a gate: the save goes through either way, and this is what
// tells the auditor the working paper will be thin until they write it up.
const departsWithoutReason = computed(() => {
  const item = selected.value
  const draft = conclusionDraft.value
  if (!item || !draft) return false
  return (
    draft.control_conclusion !== 'no_conclusion'
    && draft.control_conclusion !== item.evaluation.suggested_control_conclusion
    && !draft.conclusion.trim()
  )
})
const rcmRows = computed(() => planning.value?.rcm ?? [])
// The cycle's steps in order, so the list groups tests as the RCM groups risks.
const cycleOrder = computed(() => {
  const cycle = planning.value?.planning?.cycle
  if (!cycle?.steps?.length) return []
  const names = cycle.steps.map(step => String(step.name ?? '').trim()).filter(Boolean)
  const cross = String(cycle.cross_cutting?.name ?? '').trim()
  if (cross && !names.includes(cross)) names.push(cross)
  return names
})
const rcmOptions = computed(() => rcmRows.value.map(row => ({ label: `${row.id} · ${row.risk}`, value: row.id })))

// Only offer a facet that can actually split the list. With one engine and two
// statuses, three always-on dropdowns filtered nothing.
const rcmFacet = computed(() => {
  const linked = new Set(tests.value.map(test => test.rcm_id).filter(Boolean))
  return linked.size > 1 ? rcmOptions.value.filter(option => linked.has(option.value)) : []
})
const filterRcm = usePageValue<string | null>('data-tests.rcm', null)
if (route.query.test && selectedId.value !== route.query.test) {
  selectedId.value = String(route.query.test)
  statusFilter.value = []
  filterRcm.value = null
  search.value = ''
}
// One coverage view behind every count on this page: the bar, the filters, the
// drawer's linked findings and the batch button all read it, so none of them
// can claim a write-up is owed while another says it exists.
const coverage = computed(() => findingCoverage(
  planning.value?.findings ?? [], planning.value?.observations ?? [],
))
// The bar counts every test, not the filtered list: a count that shrank as you
// filtered by it could never be clicked back out of.
const status = computed(() => dataTestStatus(
  tests.value, planning.value?.findings ?? [], planning.value?.observations ?? [],
))
const BAR_CHIPS = DATA_TEST_CHIPS
const unrunTestIds = computed(() =>
  tests.value.filter(test => !test.last_run && test.status !== 'blocked' && test.status !== 'review_required').map(test => test.id),
)
const statusBusy = computed(() => running.value || runningAll.value || generatingFindings.value)
const canRunAgent = computed(() => !agent.isActive.value)
// Folded rather than combined: each narrowing runs the same predicate over
// what the last one left, so the filters compose without a second code path.
const statusScope = computed(() => statusFilter.value
  .reduce(
    (rows, key) => filterDataTests(
      rows, key, planning.value?.findings ?? [], planning.value?.observations ?? [],
    ),
    tests.value,
  )
  .filter(test => !filterRcm.value || test.rcm_id === filterRcm.value))
const visibleTests = computed(() => {
  const query = search.value.trim().toLowerCase()
  if (!query) return statusScope.value
  return statusScope.value.filter(test => [test.title, test.objective, test.criteria, test.rcm_id ?? '']
    .some(value => (value ?? '').toLowerCase().includes(query)))
})
const linkedFindings = computed<AuditFinding[]>(() => {
  const testId = selected.value?.id
  return testId ? coverage.value.forTest(testId) : []
})
// The tests that ran, found something, and are still waiting on the finding
// that says so. Drafting is per RCM row — the same scope the single-test
// button uses — so the button offers the rows behind these tests at once.
const findingsPending = computed(() => tests.value.filter(test =>
  test.rcm_id
  && test.last_run
  && test.status === 'completed_with_exception'
  && !coverage.value.spokenFor(test.id)))
const staleTestIds = computed(() => tests.value.filter(test => test.result_stale).map(test => test.id))
const concludingBatch = ref(false)
function hasUnreviewedDoubt(test: DataTest): boolean {
  const doubted = test.semantic_warnings.length > 0 || test.last_run?.semantic_valid === false
  return doubted && !test.semantic_review
}
const readyToConclude = computed(() => tests.value.filter(test =>
  test.evaluation.state !== 'not_run'
  && test.evaluation.state !== 'inconclusive'
  && test.evaluation.suggested_control_conclusion !== 'no_conclusion'
  && !hasUnreviewedDoubt(test)
  && (
    test.control_conclusion_source !== 'auditor'
    || test.control_conclusion === 'no_conclusion'
    || test.control_conclusion_stale
  )))
const cleanToConclude = computed(() => readyToConclude.value.filter(test =>
  test.evaluation.suggested_control_conclusion === 'effective'
  && test.evaluation.exception_count === 0))
const agentToConfirm = computed(() => readyToConclude.value.filter(test =>
  test.control_conclusion_source === 'agent'
  && test.control_conclusion !== 'no_conclusion'
  && !test.control_conclusion_stale))

/* ---- What the conclusion bar says ---------------------------------------- */

/**
 * Whether the run's own reading is still on offer.
 *
 * Anything but an auditor's current conclusion agreeing with the run leaves
 * something to accept: no conclusion at all, one the agent wrote, one recorded
 * against an earlier run, or one that simply differs.
 */
const canAccept = computed(() => {
  const test = selected.value
  if (!test || test.evaluation.state === 'not_run') return false
  return test.control_conclusion !== test.evaluation.suggested_control_conclusion
    || test.control_conclusion_source !== 'auditor'
    || test.control_conclusion_stale
})
const staleSentence = computed(() => (selected.value?.control_conclusion_stale
  ? 'Concluded against an earlier run — accept to re-affirm.'
  : selected.value?.result_stale
    ? 'Out of date — definition or data changed since this run.'
    : undefined))
/**
 * The exception groups nobody has ruled on yet. A ruling the AI recorded is a
 * suggestion, not a ruling; one made against evidence that has since moved
 * counts as undecided. Concluding waits until each group has a person's ruling,
 * so a conclusion is never accepted over rows nobody looked at.
 */
const unruledGroups = computed(() => {
  const test = selected.value
  if (!test) return []
  const byKey = new Map(test.exception_dispositions.map(item => [item.key, item]))
  return test.evaluation.reasons.filter(reason => {
    const ruling = byKey.get(reason.label)
    return !ruling || ruling.stale || ruling.state === 'pending' || ruling.source !== 'auditor'
  })
})
/**
 * The run doubts its own test — a comparison that can never match, two checks
 * that are one — and nobody has said the doubt does not matter. Concluding is
 * still possible, but not in one click: it opens the form, so the reason for
 * relying on the result anyway is asked for where it will be recorded.
 */
const hasDoubt = computed(() => {
  const test = selected.value
  if (!test) return false
  const doubted = test.semantic_warnings.length > 0 || test.last_run?.semantic_valid === false
  return doubted && !test.semantic_review
})
function concludeWithReason(event: Event) {
  const test = selected.value
  if (!test || !conclusionDraft.value) return
  conclusionDraft.value.control_conclusion = test.evaluation.suggested_control_conclusion
  changePanel.value?.toggle(event)
}
/** Where the conclusion stands, and who put it there. */
const conclusionState = computed(() => {
  const test = selected.value
  if (!test) return null
  if (test.control_conclusion_source === 'auditor' && test.control_conclusion !== 'no_conclusion') {
    return { by: 'you', label: conclusionLabel(test.control_conclusion) }
  }
  if (test.control_conclusion_source === 'agent' && test.control_conclusion !== 'no_conclusion') {
    return { by: 'ai', label: conclusionLabel(test.control_conclusion) }
  }
  if (test.evaluation.state !== 'not_run') {
    return { by: 'run', label: conclusionLabel(test.evaluation.suggested_control_conclusion) }
  }
  return { by: 'none', label: '' }
})
const findingNote = computed(() => {
  const test = selected.value
  if (!test) return ''
  if (!test.rcm_id) return 'Exploratory (unlinked).'
  if (test.open_exception_count) {
    return `${plural(test.open_exception_count, 'exception')} still open.`
  }
  return test.status === 'completed_with_exception' ? 'No finding drafted.' : ''
})

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

let loadSeq = 0
async function load(background = false) {
  const seq = ++loadSeq
  const [testPayload, planningPayload] = await Promise.all([
    api.get<TestList>(testsUrl),
    api.get<TestPlanning>(`/api/workspaces/${props.workspace.id}/planning?view=tests`),
  ])
  if (seq !== loadSeq) return
  const previous = selected.value
  tests.value = displayTests(testPayload)
  planning.value = planningPayload
  const target = tests.value.find(item => item.id === selectedId.value) ?? visibleTests.value[0] ?? tests.value[0]
  if (background && previous && target?.id === previous.id) {
    const draft = conclusionDraft.value
    if (!draft || (draft.conclusion === previous.conclusion && draft.control_conclusion === previous.control_conclusion)) seedConclusion(target)
    if (target.last_run?.id !== previous.last_run?.id) {
      result.value = null
      if (target.last_run) void loadResult(target, target.last_run.id)
    }
  } else if (target) selectTest(target)
}
/**
 * A blank definition. `requestedRcmId` and `requestedEngine` are what the RCM
 * row's "Add test" link carried over, so the drawer opens already answering
 * the two questions that link already answered.
 */
function emptyDraft(): DataTestDraft {
  return {
    title: '', objective: '', criteria: '',
    engine: requestedEngine,
    rcmId: requestedRcmId,
    table: '',
    analytics: { test_id: '', params: {} },
    steps: [emptyPolarsStep()],
  }
}
/** The record as the form reads it. The form edits a copy, never the record. */
function draftFrom(item: DataTest): DataTestDraft {
  const params = item.spec.params
  return {
    title: item.title,
    objective: item.objective,
    criteria: item.criteria,
    engine: item.engine ?? 'analytics',
    rcmId: item.rcm_id ?? '',
    table: item.table_refs[0] ?? '',
    analytics: {
      test_id: String(item.spec.test_id ?? ''),
      params: params && typeof params === 'object' && !Array.isArray(params)
        ? JSON.parse(JSON.stringify(params)) as Record<string, unknown>
        : {},
    },
    steps: Array.isArray(item.spec.steps) && item.spec.steps.length
      ? JSON.parse(JSON.stringify(item.spec.steps)) as DataTestStep[]
      : [emptyPolarsStep()],
  }
}
function openNewDefinition() {
  definitionMode.value = 'new'
  definitionDraft.value = emptyDraft()
  definitionSession.value = `new-${Date.now()}`
  definitionOpen.value = true
}
function openDefinition() {
  const item = selected.value
  if (!item) return
  definitionMode.value = 'edit'
  definitionDraft.value = draftFrom(item)
  definitionSession.value = item.id
  definitionOpen.value = true
}
/** The one shape the API takes, whichever half of the drawer is in force. */
function definitionPayload() {
  const value = definitionDraft.value
  return {
    title: value.title.trim(),
    objective: value.objective.trim(),
    criteria: value.criteria,
    engine: value.engine,
    rcm_id: value.rcmId,
    table_refs: value.table ? [value.table] : [],
    spec: value.engine === 'analytics'
      ? value.analytics
      : { schema_version: 2, steps: value.steps },
  }
}

function selectTest(item: DataTest) {
  selectedId.value = item.id
  seedConclusion(item)
  result.value = null
  void nav.replace('data-tests', { test: item.id })
  if (item.last_run) void loadResult(item, item.last_run.id)
}
// A stored result belongs on screen only while its test is still the one
// selected and no later load has started: switching tests quickly otherwise
// showed one test's exceptions under the other's title.
let resultSeq = 0
async function loadResult(item: DataTest, runId: string) {
  const seq = ++resultSeq
  try {
    const loaded = await api.get<DataTestResult>(`/api/workspaces/${props.workspace.id}/data-tests/${item.id}/runs/${runId}`)
    if (seq === resultSeq && selectedId.value === item.id) result.value = loaded
  } catch (error) {
    if (seq === resultSeq && selectedId.value === item.id) fail('Could not open the stored result', error)
  }
}

/**
 * Save the definition, and run it where asked.
 *
 * Creating a definition nobody ran was the commonest dead end, which is why
 * the create path ran unconditionally before. It still leads with running —
 * that is the primary — but writing one down to run later is now something the
 * drawer can do, because editing an existing definition always could.
 */
async function saveDefinition(thenRun: boolean) {
  saving.value = true
  const creating = definitionMode.value === 'new'
  // The test the drawer was opened on, not whatever is selected now: a reload
  // behind the drawer can move the selection, and the edit belongs to the
  // definition the auditor was looking at.
  const editingId = creating ? null : definitionSession.value
  try {
    const id = creating
      ? (await api.post<DataTest>(`/api/workspaces/${props.workspace.id}/data-tests`, definitionPayload())).id
      : editingId
    if (!id) return
    if (!creating) {
      await api.patch(`/api/workspaces/${props.workspace.id}/data-tests/${id}`, definitionPayload())
    }
    if (thenRun) {
      running.value = true
      resultSeq++
      result.value = await api.post<DataTestResult>(`/api/workspaces/${props.workspace.id}/data-tests/${id}/run`)
    }
    selectedId.value = id
    await load()
    emit('changed')
    definitionOpen.value = false
    toast.add({
      severity: 'success',
      summary: creating ? 'Test created' : thenRun ? 'Saved and run' : 'Definition saved',
      detail: thenRun ? undefined : 'Run it to produce a result.',
      life: 2000,
    })
  } catch (error) {
    fail(creating ? 'Could not create the data test' : 'Could not save the data test', error)
  } finally { saving.value = false; running.value = false }
}

async function saveConclusion() {
  // Against the draft's own id, not whatever is selected by the time the
  // request goes out: `load()` and the visible-tests watcher can both move the
  // selection while this is in flight.
  const draft = conclusionDraft.value
  if (!draft) return
  saving.value = true
  try {
    await api.patch(`/api/workspaces/${props.workspace.id}/data-tests/${draft.id}`, {
      conclusion: draft.conclusion,
      control_conclusion: draft.control_conclusion,
    })
    await load()
    emit('changed')
    changePanel.value?.hide()
    toast.add({ severity: 'success', summary: 'Conclusion saved', life: 1800 })
  } catch (error) { fail('Could not save the conclusion', error) }
  finally { saving.value = false }
}
// One click for the commonest case: the run read it one way and the auditor
// agrees. Any still-unruled exception groups are accepted as exceptions first
// so concluding never stalls on clicking each reason group individually.
async function acceptRunReading() {
  if (!selected.value || !conclusionDraft.value) return
  const testId = selected.value.id
  const pendingGroups = unruledGroups.value
  saving.value = true
  try {
    for (const reason of pendingGroups) {
      await api.post(
        `/api/workspaces/${props.workspace.id}/data-tests/${testId}/exception-dispositions`,
        { key: reason.label, state: 'exception', note: '' },
      )
    }
    await api.patch(`/api/workspaces/${props.workspace.id}/data-tests/${testId}`, {
      conclusion: conclusionDraft.value.conclusion,
      control_conclusion: selected.value.evaluation.suggested_control_conclusion,
    })
    await load()
    emit('changed')
    toast.add({ severity: 'success', summary: 'Conclusion saved', life: 1800 })
  } catch (error) {
    fail('Could not save the conclusion', error)
    await load()
  } finally { saving.value = false }
}
async function concludeBatch(mode: 'all_ready' | 'clean_only' | 'confirm_agent' | 'adopt_agent') {
  concludingBatch.value = true
  try {
    const res = await api.post<{ count: number; skipped: number }>(
      `/api/workspaces/${props.workspace.id}/data-tests/conclude-batch`,
      { mode },
    )
    await load()
    emit('changed')
    const verb = mode === 'confirm_agent' ? 'Confirmed' : mode === 'adopt_agent' ? 'Auto-concluded' : 'Concluded'
    toast.add({
      severity: res.count ? 'success' : 'info',
      summary: res.count
        ? `${verb} ${plural(res.count, 'data test')}`
        : 'No data tests needed concluding',
      detail: res.skipped ? `${plural(res.skipped, 'test')} skipped (unrun, semantic warnings, or already concluded).` : undefined,
      life: 3200,
    })
  } catch (error) { fail('Could not conclude data tests', error) }
  finally { concludingBatch.value = false }
}
async function ruleExceptionGroup(
  payload: { key: string; state: string; note: string },
) {
  if (!selected.value) return
  saving.value = true
  try {
    await api.post(
      `/api/workspaces/${props.workspace.id}/data-tests/${selected.value.id}/exception-dispositions`,
      payload,
    )
    await load()
    emit('changed')
  } catch (error) { fail('Could not record the ruling', error) }
  finally { saving.value = false }
}
async function ruleExceptionBatch(
  payloads: Array<{ key: string; state: string; note: string }>,
) {
  if (!selected.value || !payloads.length) return
  saving.value = true
  try {
    for (const payload of payloads) {
      await api.post(
        `/api/workspaces/${props.workspace.id}/data-tests/${selected.value.id}/exception-dispositions`,
        payload,
      )
    }
    await load()
    emit('changed')
    toast.add({ severity: 'success', summary: `Recorded ${plural(payloads.length, 'ruling')}`, life: 1800 })
  } catch (error) { fail('Could not record the rulings', error) }
  finally { saving.value = false }
}
async function reviewSemantics(note: string) {
  if (!selected.value) return
  saving.value = true
  try {
    await api.post(
      `/api/workspaces/${props.workspace.id}/data-tests/${selected.value.id}/semantic-review`,
      { note },
    )
    await load()
    emit('changed')
    toast.add({ severity: 'success', summary: 'Review recorded', life: 1800 })
  } catch (error) { fail('Could not record the review', error) }
  finally { saving.value = false }
}
async function execute(id: string) {
  running.value = true
  try {
    result.value = await api.post<DataTestResult>(`/api/workspaces/${props.workspace.id}/data-tests/${id}/run`)
    await load()
    emit('changed')
  } catch (error) { fail('Could not run the data test', error) }
  finally { running.value = false }
}
async function runTest() {
  const item = selected.value
  if (!item) return
  // A re-run no longer overwrites a conclusion, but it does replace the
  // evidence one was reached against, which can leave it stale. Say so before
  // it happens rather than showing a warning afterwards.
  if (item.control_conclusion_source === 'auditor' || item.exception_dispositions.some(
    value => value.source === 'auditor' && value.state !== 'pending',
  )) {
    confirm.require({
      header: 'Run again?',
      message:
        'This replaces the result your conclusion was recorded against. The '
        + 'conclusion is kept, but it will be flagged as out of date if the '
        + 'definition or the data has changed since.',
      icon: 'aw-icon aw-icon-refresh-cw',
      acceptProps: { label: 'Run again' },
      rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
      accept: () => { void execute(item.id) },
    })
    return
  }
  await execute(item.id)
}
/** `testIds` runs that subset; omitted, it re-runs every test in the tab. */
async function runAllTests(testIds?: string[]) {
  runningAll.value = true
  try {
    const batch = await api.post<{
      total: number
      completed: Array<{ data_test_id: string; status: string; exception_count: number }>
      failed: Array<{ data_test_id: string; error: string }>
    }>(`/api/workspaces/${props.workspace.id}/data-tests/run-all`, testIds ? { test_ids: testIds } : {})
    await load()
    emit('changed')
    toast.add({
      severity: batch.failed.length ? 'warn' : 'success',
      summary: `Ran ${batch.completed.length} of ${batch.total} Data Test${batch.total === 1 ? '' : 's'}`,
      detail: batch.failed.length
        ? `${plural(batch.failed.length, 'test')} could not run: ${batch.failed.map(item => item.data_test_id).join(', ')}`
        : undefined,
      life: 6000,
    })
  } catch (error) { fail('Could not run all data tests', error) }
  finally { runningAll.value = false }
}
function deleteTest() {
  const item = selected.value
  if (!item) return
  confirm.require({
    header: 'Delete data test',
    message: `Delete "${item.title}" and its stored results? This cannot be undone.`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Delete', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await api.del(`/api/workspaces/${props.workspace.id}/data-tests/${item.id}`)
        selectedId.value = null
        result.value = null
        await nav.replace('data-tests')
        await load()
        emit('changed')
        toast.add({ severity: 'success', summary: 'Data test deleted', life: 1800 })
      } catch (error) { fail('Could not delete the data test', error) }
    },
  })
}
// Redrafting *this* test, not the row it sits on. The row's other tests are
// work someone is already relying on, and regenerating them because a
// neighbour reads badly is the behaviour that made this button unaskable
// before the request could name a test.
async function redraftTest() {
  if (!selected.value) return
  redrafting.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Data test ${selected.value.id} does not look right; redraft it.`,
      'act', launchMode.value,
      {
        source: 'tab_button',
        requestedOutcomes: ['tests.specified'],
        runContext: {
          target_refs: [`datatest:${selected.value.id}`],
          generation_mode: 'force',
        },
      },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: 'Redraft started',
      detail: `${selected.value.id} will be rewritten; the row's other tests are left as they are.`,
      life: 3600,
    })
  } catch (error) { fail('Could not start the redraft', error) }
  finally { redrafting.value = false }
}
async function draftFinding(regenerate = false) {
  if (!selected.value?.rcm_id || !selected.value.last_run) return
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `${regenerate ? 'Regenerate' : 'Draft'} findings for RCM row ${selected.value.rcm_id}.`,
      'act', launchMode.value,
      { command: 'draft_findings', source: 'tab_button', runContext: { rcm_id: selected.value.rcm_id } },
    )
    agent.openPanel()
    toast.add({ severity: 'success', summary: regenerate ? 'Finding regeneration started' : 'Finding-draft workflow started', detail: 'Exception observations will be used directly.', life: 3600 })
  } catch (error) { fail('Could not start the finding-draft workflow', error) }
}
async function draftPendingFindings(testIds?: string[]) {
  const scope = testIds?.length
    ? findingsPending.value.filter(test => testIds.includes(test.id))
    : findingsPending.value
  const rcmIds = [...new Set(scope.map(test => test.rcm_id as string))]
  if (!rcmIds.length) return
  generatingFindings.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Draft findings for ${plural(rcmIds.length, 'RCM row')} with undrafted exceptions.`,
      'act', launchMode.value,
      { command: 'draft_findings', source: 'tab_button', runContext: { rcm_ids: rcmIds } },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: `Generating findings for ${plural(scope.length, 'test')}`,
      detail: 'Exception observations will be used directly.',
      life: 3600,
    })
  } catch (error) { fail('Could not start the finding-draft workflow', error) }
  finally { generatingFindings.value = false }
}
function openFinding(findingId: string) {
  void nav.replace('findings', { finding: findingId })
}
function openRcm() {
  if (!selected.value?.rcm_id) return
  void nav.replace('rcm', { rcm: selected.value.rcm_id })
}
function findingSeverity(id: string) {
  return linkedFindings.value.find(finding => finding.id === id)?.severity ?? ''
}

// The occasional actions, behind one menu rather than four more buttons in the
// header. Each was already a control on this page; none is frequent enough to
// stand permanently beside the one that says what is outstanding.
/** This test's own occasional actions, behind one menu on its header. */
const detailMenu = computed(() => [
  {
    label: 'Edit definition',
    icon: 'aw-icon aw-icon-sliders-horizontal',
    disabled: !selected.value,
    command: () => openDefinition(),
  },
  {
    label: 'Redraft with AI',
    icon: 'aw-icon aw-icon-sparkles',
    disabled: !selected.value?.rcm_id || redrafting.value,
    command: () => void redraftTest(),
  },
  { separator: true },
  {
    label: 'Delete',
    icon: 'aw-icon aw-icon-trash-2',
    disabled: !selected.value,
    command: () => deleteTest(),
  },
])
const concludeBatchOptions = computed(() => [
  {
    label: `Accept all ${readyToConclude.value.length} suggested conclusions`,
    icon: 'aw-icon aw-icon-check-check',
    disabled: !readyToConclude.value.length || concludingBatch.value,
    command: () => void concludeBatch('all_ready'),
  },
  {
    label: `Confirm ${cleanToConclude.value.length} clean as Effective`,
    icon: 'aw-icon aw-icon-circle-check',
    disabled: !cleanToConclude.value.length || concludingBatch.value,
    command: () => void concludeBatch('clean_only'),
  },
  {
    label: `Confirm ${agentToConfirm.value.length} AI-concluded`,
    icon: 'aw-icon aw-icon-sparkles',
    disabled: !agentToConfirm.value.length || concludingBatch.value,
    command: () => void concludeBatch('confirm_agent'),
  },
])
const menuItems = computed(() => [
  {
    label: `Re-run ${plural(staleTestIds.value.length, 'stale test')}`,
    icon: 'aw-icon aw-icon-refresh-cw',
    disabled: !staleTestIds.value.length || statusBusy.value,
    command: () => void runAllTests(staleTestIds.value),
  },
])

watch(visibleTests, items => {
  if (!items.length || items.some(item => item.id === selectedId.value)) return
  selectTest(items[0])
})

onMounted(() => {
  if (createRequested) openNewDefinition()
  void load().catch(error => fail('Could not load data tests', error))
})
usePageRefresh(agent, () => load(true).catch(error => fail('Could not refresh data tests', error)), ['report'])
onUnmounted(() => { loadSeq++ })
</script>

<template>
  <div class="data-tests">
    <!-- Clean Row 1: title and actions with one clear primary CTA. -->
    <header class="page-head">
      <h1>Data tests</h1>
      <span class="grow" />
      <Button v-if="tests.length" label="New test" icon="aw-icon aw-icon-plus" size="small" outlined severity="secondary" @click="openNewDefinition" />
      <SplitButton
        v-if="readyToConclude.length"
        :label="agentToConfirm.length === readyToConclude.length ? `Confirm ${agentToConfirm.length} AI` : `Conclude ${readyToConclude.length} ready`"
        icon="aw-icon aw-icon-check"
        size="small"
        outlined
        severity="secondary"
        :model="concludeBatchOptions"
        :loading="concludingBatch"
        :disabled="running || runningAll || concludingBatch"
        @click="concludeBatch(agentToConfirm.length === readyToConclude.length ? 'confirm_agent' : 'all_ready')"
      />
      <Button
        v-if="tests.length && (findingsPending.length || unrunTestIds.length)"
        label="Run all"
        icon="aw-icon aw-icon-play"
        size="small"
        outlined
        severity="secondary"
        :loading="runningAll"
        :disabled="running || runningAll"
        @click="runAllTests()"
      />
      <Button
        v-if="findingsPending.length"
        :label="`Draft ${plural(findingsPending.length, 'finding')}`"
        icon="aw-icon aw-icon-flag"
        size="small"
        :disabled="statusBusy || !canRunAgent"
        @click="draftPendingFindings()"
      />
      <Button
        v-else-if="unrunTestIds.length"
        :label="`Run ${plural(unrunTestIds.length, 'unrun test')}`"
        icon="aw-icon aw-icon-play"
        size="small"
        :loading="runningAll"
        :disabled="running || runningAll"
        @click="runAllTests(unrunTestIds)"
      />
      <Button
        v-else-if="tests.length"
        label="Run all"
        icon="aw-icon aw-icon-play"
        size="small"
        :loading="runningAll"
        :disabled="running || runningAll"
        @click="runAllTests()"
      />
      <UiOverflowMenu :items="menuItems" tooltip="More data test actions" />
    </header>

    <!-- Row 2: dedicated status, filters, and progress meters. -->
    <UiReviewBar
      v-if="tests.length"
      :lanes="status.lanes"
      :chips="BAR_CHIPS"
      :filters="status.filters"
      allLabel="All tests"
      :total="tests.length"
      :filter="statusFilter"
      @filter="statusFilter = ($event as DataTestFilter[])"
    />

    <div v-if="tests.length" class="layout">
      <section class="list-panel">
        <div class="list-head">
          <IconField>
            <InputIcon class="aw-icon aw-icon-search" />
            <InputText v-model="search" size="small" placeholder="Search titles and objectives" />
          </IconField>
          <Select
            v-if="rcmFacet.length"
            v-model="filterRcm"
            :options="rcmFacet"
            optionLabel="label"
            optionValue="value"
            placeholder="All RCM rows"
            size="small"
            showClear
          />
        </div>
        <div v-remember-scroll="'data-tests.list'" class="list-body">
          <DataTestList
            :tests="visibleTests"
            :selectedId="selectedId"
            :rcm="rcmRows"
            :cycleOrder="cycleOrder"
            @select="selectTest"
          />
        </div>
      </section>

      <section v-if="selected" class="detail">
        <header class="detail-head">
          <div class="detail-copy">
            <h2>{{ selected.title }}</h2>
            <p class="detail-meta">
              <button v-if="selected.rcm_id" type="button" class="quiet-link" @click="openRcm">
                For risk {{ selected.rcm_id }}<i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
              </button>
              <span v-else class="meta-tag">Exploratory</span>
              <span class="meta-tag">{{ selected.engine === 'polars' ? 'Polars' : 'Analytics library' }}</span>
            </p>
          </div>
          <Button label="Run" icon="aw-icon aw-icon-play" size="small" outlined severity="secondary" :loading="running" :disabled="runningAll" @click="runTest" />
          <UiOverflowMenu :items="detailMenu" tooltip="Test actions" />
        </header>
        <p v-if="staleSentence" class="stale">
          <i class="aw-icon aw-icon-history" aria-hidden="true" />{{ staleSentence }}
        </p>

        <!-- What was tested, how, and what it found. -->
        <div :key="selected.id" v-remember-scroll="`test.${selected.id}`" class="detail-body">
          <DataTestResultPanel
            :test="selected"
            :result="result"
            :busy="saving"
            :workspaceId="workspace.id"
            :tables="workspace.tables"
            @rule="ruleExceptionGroup"
            @rule-batch="ruleExceptionBatch"
            @review-semantics="reviewSemantics"
            @edit-code="openDefinition"
          />
        </div>

        <!-- The conclusion: what the AI suggests, and what a person decides.
             It waits on the rulings, so nothing is accepted over rows nobody
             has looked at. -->
        <footer class="decision">
          <div class="decision-copy">
            <p class="decision-label">
              Conclusion<span v-if="selected.evaluation.reasons.length" class="decision-count aw-figure">
                {{ selected.evaluation.reasons.length - unruledGroups.length }} of {{ selected.evaluation.reasons.length }} reasons ruled</span>
            </p>
            <p v-if="conclusionState" class="decision-state" :data-by="conclusionState.by">
              <template v-if="conclusionState.by === 'you'">
                <i class="aw-icon aw-icon-circle-check" aria-hidden="true" /><b>{{ conclusionState.label }}</b> · concluded
              </template>
              <template v-else-if="conclusionState.by === 'ai'">
                <i class="aw-icon aw-icon-sparkles" aria-hidden="true" /><b>{{ conclusionState.label }}</b> · AI suggestion
              </template>
              <template v-else-if="conclusionState.by === 'run'">
                <b>{{ conclusionState.label }}</b> · suggested
              </template>
              <template v-else>Not run yet</template>
            </p>
            <p v-if="selected.conclusion" class="decision-note">
              “{{ selected.conclusion }}”
            </p>
            <p v-if="linkedFindings.length || findingNote" class="decision-finding">
              <template v-if="linkedFindings.length">
                <button
                  v-for="finding in linkedFindings"
                  :key="finding.id"
                  type="button"
                  class="finding-flag"
                  :data-severity="findingSeverity(finding.id)"
                  :title="finding.title"
                  @click="openFinding(finding.id)"
                >
                  <i class="aw-icon aw-icon-flag" aria-hidden="true" />Finding<template v-if="findingSeverity(finding.id)"> · {{ findingSeverity(finding.id) }}</template>
                </button>
              </template>
              <template v-else>{{ findingNote }}</template>
            </p>
          </div>
          <span class="decision-actions">
            <span v-if="canAccept && hasDoubt" class="decision-hint">The run doubts this test</span>
            <Button
              v-if="selected.rcm_id && selected.last_run && (selected.status === 'completed_with_exception' || linkedFindings.length)"
              :label="linkedFindings.length ? 'Regenerate finding' : 'Draft finding'"
              :icon="linkedFindings.length ? 'aw-icon aw-icon-refresh-cw' : 'aw-icon aw-icon-sparkles'"
              size="small"
              outlined
              severity="secondary"
              @click="draftFinding(linkedFindings.length > 0)"
            />
            <Button
              label="Change"
              icon="aw-icon aw-icon-chevron-down"
              iconPos="right"
              size="small"
              outlined
              severity="secondary"
              aria-haspopup="true"
              @click="changePanel?.toggle($event)"
            />
            <Button
              v-if="canAccept && hasDoubt"
              :label="`Conclude ${conclusionLabel(selected.evaluation.suggested_control_conclusion)} anyway…`"
              size="small"
              outlined
              severity="secondary"
              aria-haspopup="true"
              @click="concludeWithReason($event)"
            />
            <Button
              v-else-if="canAccept"
              :label="unruledGroups.length
                ? `Accept exceptions & Conclude ${conclusionLabel(selected.evaluation.suggested_control_conclusion)}`
                : `Conclude ${conclusionLabel(selected.evaluation.suggested_control_conclusion)}`"
              icon="aw-icon aw-icon-check"
              size="small"
              :loading="saving"
              @click="acceptRunReading"
            />
          </span>
        </footer>
      </section>
      <UiEmptyState
        v-else
        icon="aw-icon aw-icon-shield"
        title="No data test selected"
        description="Pick a test from the list, or create one."
      />
    </div>

    <UiEmptyState
      v-else
      icon="aw-icon aw-icon-shield"
      title="No data tests yet"
      description="Pick an analytic from the library or write Polars code, then link it to an RCM risk."
    >
      <Button label="New test" icon="aw-icon aw-icon-plus" @click="openNewDefinition" />
    </UiEmptyState>

    <!-- Changing the recorded conclusion is the rarer half of the verdict bar,
         so it opens from it rather than standing as a permanent form. -->
    <Popover ref="changePanel">
      <div v-if="conclusionDraft" class="change-form">
        <label>
          Control conclusion
          <Select
            v-model="conclusionDraft.control_conclusion"
            :options="controlConclusions"
            optionLabel="label"
            optionValue="value"
          />
        </label>
        <label>
          Conclusion
          <Textarea v-model="conclusionDraft.conclusion" rows="3" autoResize placeholder="What this result means for the control, in your own words." />
        </label>
        <!-- Departing from the run is the judgement a working paper most wants
             to show, so the prompt stays. It does not block the save: deciding
             and writing up are separate acts. -->
        <small v-if="hasDoubt" class="needs-reason">
          The run doubts this test. Say above why its result can still be relied on.
        </small>
        <small v-if="departsWithoutReason" class="needs-reason">
          This departs from the run — a written reason above is worth having.
        </small>
        <Button label="Save" icon="aw-icon aw-icon-check" size="small" :loading="saving" @click="saveConclusion" />
      </div>
    </Popover>

    <!-- One drawer for both halves of authoring. `New test` was a 56rem modal
         and `Edit definition` a right drawer, for the same fields. -->
    <UiDefinitionDrawer
      v-model="definitionOpen"
      :eyebrow="definitionMode === 'edit' ? 'Definition' : 'New test'"
      :title="definitionDraft.title || 'Untitled data test'"
      :editing="definitionMode === 'edit'"
      :ready="definitionReady"
      :saving="saving"
      :running="running"
      consequence="Changing the definition marks the recorded conclusion out of date."
      @save="saveDefinition"
    >
      <DataTestDefinitionForm
        :key="definitionSession"
        v-model="definitionDraft"
        :workspace="workspace"
        :rcmRows="rcmRows"
        :session="definitionSession"
        :autoName="definitionMode === 'new'"
        @valid="definitionReady = $event"
        @error="fail"
      />
    </UiDefinitionDrawer>
  </div>
</template>

<style scoped>
.data-tests { display: flex; flex-direction: column; gap: .75rem; min-width: 0; max-width: 100%; min-height: 0; height: 100%; }

.grow { flex: 1; }
.head-count { color: var(--aw-muted); font-size: var(--aw-text-sm); }

.layout { display: grid; grid-template-columns: 18.75rem minmax(0, 1fr); gap: .875rem; flex: 1; min-height: 12rem; }

.list-panel { display: flex; flex-direction: column; min-width: 0; overflow: hidden; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.list-head { display: flex; flex-direction: column; gap: .5rem; padding: .625rem .75rem; border-bottom: 1px solid var(--aw-border); }
.list-head :deep(.p-iconfield), .list-head :deep(.p-inputtext), .list-head :deep(.p-select) { width: 100%; }
.list-body { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; }

/* The test, then its conclusion: the body scrolls, the decision stays put. */
.detail {
  display: flex; flex-direction: column;
  min-width: 0; max-width: 100%; min-height: 0;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  container: master-detail-content / inline-size;
  overflow: hidden;
}
.detail-head { display: flex; align-items: flex-start; gap: .625rem; min-width: 0; padding: 1.125rem 1.375rem .5rem; }
.detail-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1; min-width: 0; }
.detail-head h2 { margin: 0; color: var(--aw-ink-strong); font-size: var(--aw-text-lg); font-weight: 600; letter-spacing: -0.01em; }
.detail-meta { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; margin: 0; }
.meta-tag { padding: .05rem .45rem; border-radius: var(--aw-radius-pill); background: var(--aw-raised); color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 600; }
.detail-id { color: var(--aw-muted); font-family: var(--aw-font-mono); font-size: var(--aw-text-2xs); }
.quiet-link {
  display: inline-flex; align-items: center; gap: .25rem;
  padding: 0; border: 0; background: none; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-xs); cursor: pointer;
}
.quiet-link:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.quiet-link .aw-icon { font-size: var(--aw-text-2xs); }
.detail-head :deep(.p-button) { white-space: nowrap; }
.stale { display: flex; align-items: center; gap: .4rem; margin: 0 1.375rem; padding: .4rem .625rem; border-radius: var(--aw-radius-control); background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); }
.detail-body { flex: 1; min-height: 0; overflow-y: auto; padding: .75rem 1.375rem 1.25rem; }

.decision {
  display: flex; align-items: center; flex-wrap: wrap; gap: .5rem .625rem;
  padding: .75rem 1.375rem; border-top: 1px solid var(--aw-border); background: var(--aw-canvas);
}
.decision-label { display: flex; align-items: baseline; gap: .625rem; margin: 0 0 .125rem; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
.decision-note { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
.decision-count { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 500; letter-spacing: 0; text-transform: none; }
.decision-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1 1 20rem; min-width: 0; }
.decision-actions { display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: .5rem; margin-left: auto; }
.decision-state { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.45; }
.decision-state .aw-icon { margin-right: .35rem; vertical-align: -.1em; }
.decision-state b { color: var(--aw-ink-strong); font-weight: 600; }
.decision-state .aw-icon { font-size: var(--aw-text-sm); }
.decision-state[data-by='ai'] .aw-icon { color: var(--aw-accent); }
.decision-state[data-by='you'] .aw-icon { color: var(--aw-ok); }
.decision-finding { display: flex; flex-wrap: wrap; align-items: center; gap: .375rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.decision-hint { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.finding-flag {
  display: inline-flex; align-items: center; gap: .3rem;
  padding: .1rem .5rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-ink);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600; text-transform: capitalize; cursor: pointer;
}
.finding-flag:hover { border-color: var(--aw-teal); color: var(--aw-teal-strong); }
.finding-flag .aw-icon { font-size: var(--aw-text-xs); }
.finding-flag[data-severity='critical'] .aw-icon, .finding-flag[data-severity='high'] .aw-icon { color: var(--aw-danger); }
.finding-flag[data-severity='medium'] .aw-icon { color: var(--aw-warn); }

.change-form { display: flex; flex-direction: column; gap: .6rem; min-width: 18rem; max-width: 24rem; }
.needs-reason { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); }

label { display: flex; flex-direction: column; gap: 0.3rem; min-width: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); font-weight: 600; }
label :deep(.p-inputtext), label :deep(.p-textarea), label :deep(.p-select) { width: 100%; min-width: 0; }

@container workspace-panel (max-width: 60rem) {
  .layout { grid-template-columns: minmax(0, 1fr); }
  .list-body { max-height: 18rem; }
}
</style>
