<script setup lang="ts">
import { usePageRefresh } from '../composables/usePageRefresh'
import { usePageValue, useScrollMemory } from '../composables/usePageMemory'
import { snapshot } from '../workspaceReads'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'
import Drawer from 'primevue/drawer'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import Listbox from 'primevue/listbox'
import Popover from 'primevue/popover'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'

import { api, ApiError } from '../api'
import { useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import { useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import type {
  AuditFinding, ConsolidationAcceptResult, ConsolidationGroup, ConsolidationPayload, ConsolidationRelation, CriteriaItem,
  EvidenceRef, FindingsPayload, FindingsRegister, WorkspaceSummary,
} from '../types'
import EvidenceAnchorDialog from './EvidenceAnchorDialog.vue'
import MarkdownEditor from './MarkdownEditor.vue'
import ProvenanceRail from './agent/ProvenanceRail.vue'
import ConsolidationPanel from './findings/ConsolidationPanel.vue'
import FindingNarrative from './findings/FindingNarrative.vue'
import FindingsList from './findings/FindingsList.vue'
import UiEmptyState from './ui/UiEmptyState.vue'
import UiOverflowMenu from './ui/UiOverflowMenu.vue'
import UiReviewBar from './ui/UiReviewBar.vue'
import {
  FINDING_CHIPS, SEVERITY_ORDER, filterFindings, findingCriteria, findingsStatus, openItems,
} from './findings/findingsStatus'
import type { FindingsFilter } from './findings/findingsStatus'
import { plural, sentenceCase } from '../format'

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const vRememberScroll = useScrollMemory()
const toast = useToast()
const confirm = useConfirm()
const agent = useAgentRun(props.workspace.id)
const { isActive, launchMode } = agent
const assistantChat = useAssistantChat(props.workspace.id)

const registerUrl = `/api/workspaces/${props.workspace.id}/findings?compact=true`
const data = ref(snapshot<FindingsRegister>(registerUrl))
const selectedId = usePageValue<string | null>('findings.selected', null)
const saving = ref(false)
const confirmingAll = ref(false)
const generatingFindings = ref(false)
const reaffirming = ref(false)
const redrafting = ref(false)
const anchor = ref<EvidenceRef | null>(null)
const anchorOpen = ref(false)
const search = usePageValue('findings.search', '')
const listHead = ref<HTMLElement | null>(null)
const statusFilter = usePageValue<FindingsFilter[]>('findings.filter', [])
if (route.query.finding && selectedId.value !== route.query.finding) {
  selectedId.value = String(route.query.finding)
  statusFilter.value = []
  search.value = ''
}
function clearSearch() {
  search.value = ''
  listHead.value?.querySelector('input')?.focus()
}
/** The finding header (title & severity) is read-first; editing opens on ask. */
const editingHeader = ref<Pick<AuditFinding, 'title' | 'severity'> | null>(null)
function editHeader() {
  if (selected.value) editingHeader.value = { title: selected.value.title, severity: selected.value.severity }
}
/** The narrative is a document until somebody says otherwise. */
const editingNarrative = ref(false)
/** Management's own words are recorded, not drafted, so the box opens on ask. */
const editingResponse = ref(false)
/** Ids, authorship and sources: asked about once, never on the way to reporting. */
const moreOpen = ref(false)
const riskPicker = ref<InstanceType<typeof Popover> | null>(null)
const testPicker = ref<InstanceType<typeof Popover> | null>(null)
const evidencePicker = ref<InstanceType<typeof Popover> | null>(null)

/** The consolidation suggestions for the current exceptions, or null before load. */
const consolidation = ref(snapshot<ConsolidationPayload>(`/api/workspaces/${props.workspace.id}/findings/consolidation`))
const consolidating = ref(false)
const consolidationOpen = ref(false)
const manualConsolidation = ref(false)
/** Absorbed findings leave the register by default; the toggle brings them back. */
const showAbsorbed = usePageValue('findings.absorbed', false)

const undecidedConsolidations = computed(() =>
  (consolidation.value?.suggestion?.groups ?? []).filter(group => !group.decision),
)
const consolidationBanner = computed(() => {
  const payload = consolidation.value
  if (!payload || (payload.candidates ?? 0) < 2) return null
  if (payload.current && undecidedConsolidations.value.length) {
    const count = undecidedConsolidations.value.length
    const members = undecidedConsolidations.value.reduce(
      (sum, group) => sum + (group.members?.length ?? group.observation_ids.length), 0,
    )
    return {
      tone: 'warn' as const,
      title: `${plural(count, 'consolidation suggestion')} (${plural(members, 'observation')})`,
      detail: '',
      action: `Review ${plural(count, 'consolidation')}`,
      openDrawer: true,
    }
  }
  if (!payload.current && (payload.groupable ?? 0) >= 2) {
    return {
      tone: 'neutral' as const,
      title: payload.stale_suggestion
        ? 'Exceptions changed since last consolidation review'
        : 'Exceptions not reviewed for consolidation',
      detail: '',
      action: 'Check consolidations',
      openDrawer: false,
    }
  }
  return null
})

const selected = computed(() => data.value?.items.find(item => item.id === selectedId.value) ?? null)
const allItems = computed(() => data.value?.items ?? [])
function isAbsorbed(item: AuditFinding): boolean {
  return item.consolidation?.role === 'absorbed'
}
const absorbed = computed(() => allItems.value.filter(isAbsorbed))
// The register the page counts and confirms: findings that stand on their own.
// An absorbed finding is reported under its lead and is not a row of its own.
const items = computed(() => allItems.value.filter(item => !isAbsorbed(item)))
// The bar counts the whole register, not the filtered list: a count that shrank
// as you filtered by it could never be clicked back out of.
const status = computed(() => findingsStatus(items.value))
const statusBusy = computed(() => generatingFindings.value || confirmingAll.value || consolidating.value)
const scoped = computed(() => statusFilter.value.reduce<AuditFinding[]>(
  (rows, key) => filterFindings(rows, key), showAbsorbed.value ? allItems.value : items.value,
))
const filtered = computed(() => {
  const needle = search.value.trim().toLowerCase()
  if (!needle) return scoped.value
  return scoped.value.filter(
    item => `${item.id} ${item.title} ${item.narrative}`.toLowerCase().includes(needle),
  )
})
/**
 * The criteria a finding can cite, from every source in scope. A payload
 * without `criteria` (one from before it) is read from its matrix rows.
 */
const criteriaInScope = computed<CriteriaItem[]>(() => data.value?.criteria ?? (data.value?.rcm ?? []).map(row => ({
  ref: `rcm:${row.id}`, kind: 'rcm', id: row.id, file_id: 'rcm.default',
  criterion: row.criteria ?? row.control ?? '', title: row.risk ?? '', group: row.process ?? '',
  semantic_id: row.semantic_id ?? '', rating: row.risk_rating ?? '', procedures: [],
  result: { state: 'no_conclusion', label: '', procedures: 0, completed: 0, exceptions: 0, open_exceptions: 0, limitation: '' },
})))
const criteriaOptions = computed(() => criteriaInScope.value.map(item => ({ label: `${item.id} · ${item.title}`, value: item.ref })))
/** The selected finding's criteria, written back as typed refs. */
const linkedCriteria = computed<string[]>({
  get: () => (selected.value ? findingCriteria(selected.value) : []),
  set: value => { if (selected.value) selected.value.criteria_refs = value },
})
const testOptions = computed(() => [
  ...(data.value?.data_tests ?? []).map(item => ({ label: `${item.id} · ${item.title}`, value: item.id })),
  ...(data.value?.document_tests ?? []).map(item => ({ label: `${item.id} · ${item.title}`, value: item.id })),
])
const evidence = ref<FindingsPayload['evidence_options']>([])
const evidenceState = ref<'loading' | 'ready' | 'error'>('loading')
let evidenceRequest: AbortController | undefined
function clearEvidence() {
  evidenceRequest?.abort()
  evidence.value = []
  evidenceState.value = 'loading'
}
async function loadEvidence() {
  clearEvidence()
  const request = evidenceRequest = new AbortController()
  try {
    const response = await api.get<{ items: FindingsPayload['evidence_options'] }>(
      `/api/workspaces/${props.workspace.id}/findings/evidence-options`, { signal: request.signal },
    )
    if (request.signal.aborted) return
    evidence.value = response.items
    evidenceState.value = 'ready'
  } catch {
    if (!request.signal.aborted) evidenceState.value = 'error'
  }
}
const availableEvidence = computed(() => evidence.value.filter(
  option => !selected.value?.evidence_refs.some(item => item.id === option.anchor.id),
))
const unconfirmed = computed(() => items.value.filter(item => !item.auditor_confirmed))
const agentBusy = computed(() => isActive.value || !agent.state.status?.configured)

/** The criteria a finding names, resolved against those this payload carries. */
const riskLinks = computed(() => linkedCriteria.value.map(ref => {
  const item = criteriaInScope.value.find(value => value.ref === ref)
  const [kind, ...rest] = ref.split(':')
  return {
    ref,
    kind: item?.kind ?? kind,
    id: item?.id ?? rest.join(':'),
    risk: item?.title ?? '',
    process: item?.group ?? '',
    rating: item?.rating ?? '',
  }
}))
const owed = computed(() => (selected.value ? openItems(selected.value) : []))
/** The absorbed findings a lead carries, resolved against this payload. */
const memberLinks = computed(() => (selected.value?.consolidation?.members ?? []).map(id => ({
  id, title: allItems.value.find(item => item.id === id)?.title ?? id,
})))
/**
 * The observations a lead reports that were grouped before drafting: they
 * never had a finding of their own, so they are named by the observation and
 * its test rather than linked.
 */
const memberObservations = computed(() => (selected.value?.consolidation?.observations ?? []).map(id => {
  const member = (consolidation.value?.suggestion?.groups ?? [])
    .flatMap(group => group.members ?? [])
    .find(item => item.id === id)
  return { id, title: member?.test_title || member?.title || id }
}))
const absorbedInto = computed(() => {
  const into = selected.value?.consolidation?.into
  return into ? { id: into, title: allItems.value.find(item => item.id === into)?.title ?? into } : null
})
const authorship = computed(() => {
  const item = selected.value
  if (!item) return ''
  if (item.source === 'agent') return 'AI drafted'
  return item.source === 'promoted' ? 'Promoted from observation' : 'Auditor authored'
})

function when(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.valueOf())
    ? ''
    : date.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

const editing = computed(() => !!editingHeader.value || editingNarrative.value || editingResponse.value)
let loadSeq = 0
async function reload(preferred?: string) {
  const seq = ++loadSeq
  const next = await api.get<FindingsRegister>(registerUrl)
  if (seq !== loadSeq) return
  if (!preferred && editing.value) { void refreshFindings(); return }
  evidencePicker.value?.hide()
  data.value = next
  const requested = preferred || String(route.query.finding || '')
  const wanted = data.value.items.find(item => item.id === requested)
  if (wanted) {
    // An absorbed finding is hidden by default; asking for it by id is
    // asking to see it, so the toggle opens rather than the selection sliding
    // to the first visible row.
    if (isAbsorbed(wanted)) showAbsorbed.value = true
    selectedId.value = requested
  } else if (!selected.value) selectedId.value = data.value.items[0]?.id ?? null
  // Read after the register so a suggestion never names a finding the page
  // has not loaded. A failure here leaves the panel closed, never the page.
  try {
    const payload = await api.get<ConsolidationPayload>(`/api/workspaces/${props.workspace.id}/findings/consolidation`)
    if (seq !== loadSeq) return
    consolidation.value = payload && typeof payload.drafts === 'number' ? payload : null
  } catch { if (seq === loadSeq) consolidation.value = null }
}

/** The findings a manual group may pick from: everything not already absorbed. */
const consolidationCandidates = computed(() => items.value)

async function refreshConsolidation() {
  if ((consolidation.value?.groupable ?? 0) < 2) return
  consolidating.value = true
  try {
    const force = Boolean(consolidation.value?.current)
    await assistantChat.createChat()
    await assistantChat.send(
      'Review the exceptions for consolidation.',
      'act', launchMode.value,
      {
        source: 'tab_button',
        requestedOutcomes: ['findings.consolidated'],
        ...(force ? { runContext: { generation_mode: 'force', requested_only: true } } : {}),
      },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: 'Reviewing exceptions for consolidation',
      detail: 'Suggestions appear in Review consolidations when the review lands.',
      life: 4000,
    })
  } catch (error) { fail('Could not start the consolidation review', error) }
  finally { consolidating.value = false }
}

/**
 * The lead keeps its own narrative until the finding worker has redrafted it
 * from every member observation. Naming the finding is the instruction to
 * redraft it; the run is queued through the assistant like every other draft.
 */
async function redraftLead(lead: AuditFinding) {
  redrafting.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      `Redraft finding ${lead.id} from its consolidated observations.`,
      'act', launchMode.value,
      { command: 'draft_findings', source: 'tab_button', runContext: { finding_id: lead.id } },
    )
    agent.openPanel()
  } catch (error) {
    toast.add({
      severity: 'warn', summary: 'Consolidated, narrative pending redraft',
      detail: `The narrative of ${lead.id} still reads as one draft. ${error instanceof ApiError ? error.message : String(error)}`,
      life: 8000,
    })
  } finally { redrafting.value = false }
}

async function acceptConsolidation(group: ConsolidationGroup, choice: { lead_observation_id: string; title: string; include_confirmed: boolean }) {
  const proceed = async () => {
    consolidating.value = true
    try {
      const { lead } = await api.post<ConsolidationAcceptResult>(
        `/api/workspaces/${props.workspace.id}/findings/consolidation/${group.group_id}/accept`, choice,
      )
      await reload(lead?.id)
      emit('changed')
      if (!manualConsolidation.value && !undecidedConsolidations.value.length) {
        consolidationOpen.value = false
      }
      if (lead) {
        // Its members were already drafted: the drafts are merged and the
        // lead's narrative is redrafted from every member.
        toast.add({ severity: 'success', summary: `Consolidated into ${lead.id}`, detail: 'The absorbed findings are kept and report under the lead.', life: 3500 })
        await redraftLead(lead)
      } else {
        toast.add({ severity: 'success', summary: 'Group accepted', detail: 'Its exceptions are drafted as one finding the next time findings are generated.', life: 3500 })
      }
    } catch (error) { fail('Could not accept the consolidation', error) }
    finally { consolidating.value = false }
  }
  if (!choice.include_confirmed) return proceed()
  confirm.require({
    header: 'Consolidate a confirmed finding',
    message: 'This group includes an auditor-confirmed finding. Merging it produces one unconfirmed finding to confirm again. Continue?',
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Consolidate' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: () => void proceed(),
  })
}

async function dismissConsolidation(group: ConsolidationGroup) {
  consolidating.value = true
  try {
    consolidation.value = await api.post<ConsolidationPayload>(
      `/api/workspaces/${props.workspace.id}/findings/consolidation/${group.group_id}/dismiss`,
    )
    if (!manualConsolidation.value && !undecidedConsolidations.value.length) {
      consolidationOpen.value = false
    }
    toast.add({ severity: 'info', summary: 'Suggestion dismissed', detail: 'It will not be raised again until the findings change.', life: 3000 })
  } catch (error) { fail('Could not dismiss the suggestion', error) }
  finally { consolidating.value = false }
}

async function consolidateSelected(choice: { finding_ids: string[]; lead_finding_id: string; relation: ConsolidationRelation; title: string; include_confirmed: boolean }) {
  consolidating.value = true
  try {
    const lead = await api.post<AuditFinding>(`/api/workspaces/${props.workspace.id}/findings/consolidate`, choice)
    manualConsolidation.value = false
    consolidationOpen.value = false
    await reload(lead.id)
    emit('changed')
    toast.add({ severity: 'success', summary: `Consolidated into ${lead.id}`, life: 3000 })
    await redraftLead(lead)
  } catch (error) { fail('Could not consolidate the findings', error) }
  finally { consolidating.value = false }
}

/** Take a grouped observation back out, to be drafted as its own finding. */
async function separateObservation(observationId: string) {
  consolidating.value = true
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/findings/consolidation/observations/${observationId}/ungroup`)
    await reload(selected.value?.id)
    emit('changed')
    toast.add({ severity: 'success', summary: `${observationId} separated`, detail: 'It is drafted as its own finding the next time findings are generated.', life: 3000 })
  } catch (error) { fail('Could not separate the observation', error) }
  finally { consolidating.value = false }
}

async function restoreFinding(item: AuditFinding) {
  consolidating.value = true
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/findings/${item.id}/unconsolidate`)
    await reload(item.id)
    emit('changed')
    toast.add({ severity: 'success', summary: `${item.id} restored as a draft`, life: 2500 })
  } catch (error) { fail('Could not restore the finding', error) }
  finally { consolidating.value = false }
}

onMounted(() => void reload().catch(error => fail('Could not load findings', error)))
const refreshFindings = usePageRefresh(agent, () => reload().catch(error => fail('Could not refresh findings', error)),
  ['report'], () => editing.value || saving.value)
onUnmounted(() => { loadSeq++; clearEvidence() })
watch(() => route.query.finding, value => {
  const id = String(value || '')
  if (id && data.value?.items.some(item => item.id === id)) selectedId.value = id
})
watch(selectedId, id => {
  evidencePicker.value?.hide()
  // A different finding is a different document; none of the editors stay open
  // across the change, or the next finding opens in a mode nobody chose.
  editingHeader.value = null
  editingNarrative.value = false
  editingResponse.value = false
  if (id && route.query.finding !== id) void nav.replace('findings', { finding: id })
})
// A finding filtered out from under the selection leaves the detail showing a
// row the list no longer has.
watch(filtered, rows => {
  if (!rows.length || rows.some(item => item.id === selectedId.value)) return
  selectedId.value = rows[0].id
})

async function addManual() {
  try {
    const item = await api.post<AuditFinding>(`/api/workspaces/${props.workspace.id}/findings`, {
      title: 'New audit finding', severity: 'medium',
    })
    await reload(item.id)
    emit('changed')
  } catch (error) { fail('Could not add the finding', error) }
}

/** True once the finding is saved. A false leaves the screen as it was. */
async function save(changes?: Partial<AuditFinding>): Promise<boolean> {
  if (!selected.value) return false
  saving.value = true
  try {
    const item = selected.value
    const saved = await api.patch<AuditFinding>(`/api/workspaces/${props.workspace.id}/findings/${item.id}`, {
      title: item.title, severity: item.severity, narrative: item.narrative,
      management_response: item.management_response,
      criteria_refs: findingCriteria(item), test_refs: item.test_refs,
      execution_refs: item.execution_refs, cause_pending: item.cause_pending,
      auditor_confirmed: item.auditor_confirmed,
      evidence_refs: item.evidence_refs,
      ...changes,
    })
    await reload(item.id)
    emit('changed')
    if (saved.evidence_warnings?.length) {
      toast.add({ severity: 'warn', summary: 'Finding saved with evidence warning', detail: saved.evidence_warnings.join(' '), life: 7000 })
    } else {
      toast.add({ severity: 'success', summary: 'Finding saved', life: 1800 })
    }
    return true
  } catch (error) {
    fail('Could not save the finding', error)
    return false
  } finally { saving.value = false }
}

/**
 * Confirmation is a decision about the file, not a field on a form: it is
 * written as soon as it is made rather than waiting for whatever else the
 * detail happens to be holding.
 */
async function setConfirmed(value: boolean) {
  if (!selected.value) return
  // Sent as a change rather than written onto the finding first: a refused
  // save left the verdict bar reading "Confirmed for reporting" over a
  // finding the server still held as unconfirmed. Success reloads it.
  await save({ auditor_confirmed: value })
}

function remove() {
  const item = selected.value
  if (!item) return
  confirm.require({
    header: 'Remove finding',
    message: `Remove "${item.id} — ${item.title}"? This cannot be undone.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Remove', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await api.del(`/api/workspaces/${props.workspace.id}/findings/${item.id}`)
        selectedId.value = null
        await reload()
        emit('changed')
        toast.add({ severity: 'success', summary: 'Finding removed', life: 1800 })
      } catch (error) { fail('Could not remove the finding', error) }
    },
  })
}

/**
 * Re-read the evidence against the run it has moved to. The hash the finding
 * was drafted from is recomputed on the server, which is the only place that
 * knows what an evidentiary projection covers.
 */
async function reaffirmEvidence() {
  const item = selected.value
  if (!item) return
  reaffirming.value = true
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/findings/${item.id}/evidence/reaffirm`)
    await reload(item.id)
    emit('changed')
    toast.add({ severity: 'success', summary: 'Evidence re-affirmed against the current run', life: 2500 })
  } catch (error) { fail('Could not re-affirm the evidence', error) }
  finally { reaffirming.value = false }
}

function confirmAll() {
  const targets = unconfirmed.value
  if (!targets.length) return
  confirm.require({
    header: 'Confirm all findings',
    message: `Mark ${plural(targets.length, 'finding')} as auditor confirmed for formal reporting? Findings missing a complete narrative, required links, or evidence will be skipped.`,
    icon: 'aw-icon aw-icon-square-check',
    acceptProps: { label: `Confirm ${targets.length}` },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      confirmingAll.value = true
      try {
        const result = await api.post<{
          confirmed: string[]
          skipped: Array<{ id: string; reason: string }>
        }>(`/api/workspaces/${props.workspace.id}/findings/confirm`, {
          finding_ids: targets.map(item => item.id),
        })
        const confirmed = result.confirmed.length
        const skipped = result.skipped.map(item => `${item.id}: ${item.reason}`)
        await reload(selectedId.value ?? undefined)
        emit('changed')
        if (confirmed) toast.add({ severity: 'success', summary: `${plural(confirmed, 'finding')} confirmed`, life: 2500 })
        if (skipped.length) {
          toast.add({ severity: 'warn', summary: `${plural(skipped.length, 'finding')} could not be confirmed`, detail: skipped.join(' · '), life: 9000 })
        }
      } catch (error) { fail('Could not confirm findings', error) }
      finally { confirmingAll.value = false }
    },
  })
}

async function draftFromRcm() {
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
      summary: 'Generating all eligible findings',
      detail: 'Exception observations are used directly for finding drafts.',
      life: 4000,
    })
  } catch (error) { fail('Could not start finding generation', error) }
  finally { generatingFindings.value = false }
}

function openTemplate() {
  void nav.push('setup', { tab: 'templates', template: 'finding' })
}

function copyMarkdown() {
  const item = selected.value
  if (!item) return
  void navigator.clipboard?.writeText(`# ${item.title}\n\n${item.narrative}`)
    .then(() => toast.add({ severity: 'success', summary: 'Finding copied as Markdown', life: 1800 }))
    .catch(error => fail('Could not copy the finding', error))
}

const menuItems = computed(() => [
  ...((consolidation.value?.candidates ?? 0) >= 2 && !consolidationBanner.value
    ? [{
        label: undecidedConsolidations.value.length
          ? `Review consolidations (${undecidedConsolidations.value.length})`
          : 'Review consolidations',
        icon: 'aw-icon aw-icon-sparkles',
        disabled: statusBusy.value,
        command: () => { manualConsolidation.value = false; consolidationOpen.value = true },
      }]
    : []),
  {
    label: 'Consolidate selected…',
    icon: 'aw-icon aw-icon-columns-3',
    disabled: statusBusy.value || items.value.length < 2,
    command: () => { manualConsolidation.value = true; consolidationOpen.value = true },
  },
  { label: 'Finding template', icon: 'aw-icon aw-icon-file-pen', command: () => void openTemplate() },
])

/** What is done to the one finding open, rather than to the register. */
const detailMenu = computed(() => [
  { label: 'Edit title and severity', icon: 'aw-icon aw-icon-pencil', command: editHeader },
  ...(selected.value?.auditor_confirmed && !absorbedInto.value
    ? [{ label: 'Withdraw confirmation', icon: 'aw-icon aw-icon-undo-2', command: () => void setConfirmed(false) }]
    : []),
  { label: 'Copy Markdown', icon: 'aw-icon aw-icon-copy', command: copyMarkdown },
  { label: 'Remove finding', icon: 'aw-icon aw-icon-trash-2', command: remove },
])

/** What keeps the finding out of the report, in short words. */
const owedText = computed(() => owed.value.map(item => item.short).join(', '))

/** The cause is recorded in the narrative, so recording it opens the editor. */
function recordCause() { editingNarrative.value = true }

// Each editor closes only once its edit is saved; a failed save keeps it open.
async function doneEditingHeader() {
  if (editingHeader.value && await save(editingHeader.value)) editingHeader.value = null
}
async function doneEditingNarrative() {
  if (await save()) editingNarrative.value = false
}
async function doneEditingResponse() {
  if (await save()) editingResponse.value = false
}

function showAnchor(value: EvidenceRef) { anchor.value = value; anchorOpen.value = true }
async function addEvidence(value: EvidenceRef) {
  if (!selected.value || selected.value.evidence_refs.some(item => item.id === value.id)) return
  evidencePicker.value?.hide()
  await save({ evidence_refs: [...selected.value.evidence_refs, value] })
}
async function removeEvidence(ids: string | string[]) {
  if (!selected.value) return
  const gone = new Set(Array.isArray(ids) ? ids : [ids])
  await save({ evidence_refs: selected.value.evidence_refs.filter(item => !gone.has(item.id)) })
}
function openPlanning(rcmId: string) {
  void nav.replace('rcm', { rcm: rcmId })
}
function openCriterion(link: { kind: string; id: string }) {
  if (link.kind === 'rcm') openPlanning(link.id)
  else if (link.kind === 'requirement') void nav.replace('registers', { register: link.id.split('/')[0] })
}
/**
 * A test link resolved against the tests this payload already carries. The id
 * prefixes (`DAT-` for data tests, `DT-` for document tests) are too close to
 * parse by hand, so membership decides which surface answers for the id.
 */
type TestLink = {
  id: string
  destination: 'data-tests' | 'doc-tests'
  title: string
  icon: string
  engine: 'Data test' | 'Document test'
  exceptions: number
}
function resolveTest(id: string): TestLink | null {
  const dataTest = (data.value?.data_tests ?? []).find(item => item.id === id)
  if (dataTest) {
    return {
      id, destination: 'data-tests', title: dataTest.title, icon: 'aw-icon aw-icon-shield',
      engine: 'Data test',
      exceptions: dataTest.open_exception_count || dataTest.evaluation?.exception_count || 0,
    }
  }
  const docTest = (data.value?.document_tests ?? []).find(item => item.id === id)
  if (docTest) {
    return {
      id, destination: 'doc-tests', title: docTest.title, icon: 'aw-icon aw-icon-file-check',
      engine: 'Document test', exceptions: 0,
    }
  }
  return null
}

const EVIDENCE_KIND_LABELS: Record<string, string> = {
  datatest: 'Data test',
  doctest: 'Document test',
  document: 'Source document',
  analysis: 'Data analysis',
  ruleset: 'Validation rule',
  control_gap: 'Risk with no control',
}
function evidenceKindLabel(kind: string): string {
  return EVIDENCE_KIND_LABELS[kind] ?? sentenceCase(kind.replaceAll('_', ' '))
}
/** An anchor named by what it points at, not by its ids. */
function evidenceLabel(value: EvidenceRef): string {
  if (value.source_kind === 'datatest' || value.source_kind === 'doctest') {
    const test = resolveTest(value.source_id.split(':')[0])
    if (test) return test.title
  }
  return value.source_id
}
/** Test anchors, keyed by test: cited on the test's own line, not twice. */
function anchoredTest(value: EvidenceRef): string | null {
  return value.source_kind === 'datatest' || value.source_kind === 'doctest' ? value.source_id.split(':')[0] : null
}
function anchorsFor(testId: string): EvidenceRef[] {
  return (selected.value?.evidence_refs ?? []).filter(value => anchoredTest(value) === testId)
}
const looseEvidence = computed(() => (selected.value?.evidence_refs ?? []).filter(value => {
  const test = anchoredTest(value)
  return !test || !testLinks.value.some(link => link.id === test)
}))
const testLinks = computed(() => (selected.value?.test_refs ?? [])
  .map(resolveTest)
  .filter((link): link is TestLink => link !== null))
/** `push`, not `replace`: leaving a finding for its test has to be walkable back. */
function openTest(id: string) {
  const link = resolveTest(id)
  if (link) void nav.push(link.destination, { test: id })
}
function openEvidence(value: EvidenceRef) {
  if (value.source_kind === 'doctest') {
    void nav.replace('doc-tests', { test: value.source_id, item: value.item_id })
  } else if (value.source_kind === 'datatest') {
    void nav.replace('data-tests', { test: value.source_id.split(':')[0] })
  } else if (value.source_kind === 'analysis' || value.source_kind === 'ruleset') {
    void nav.replace('data-tests')
  } else if (value.source_kind === 'answer') {
    // `<register>/<item>/<column>`: the checklist the answer was given in.
    void nav.replace('registers', { register: value.source_id.split('/')[0] })
  } else if (value.source_kind === 'control_gap') {
    // The matrix row whose risk shows no control.
    void nav.replace('rcm', { rcm: value.source_id })
  } else showAnchor(value)
}
/** Whether one anchor is the one the finding's warning is about. */
function anchorMoved(value: EvidenceRef): boolean {
  return (selected.value?.evidence_warnings ?? []).some(
    warning => warning.includes(`${value.source_kind}:${value.source_id}`),
  )
}
/**
 * The stale strip's sentence, naming the source that moved rather than
 * restating the server's warning list. It is the only place the page says the
 * evidence has drifted.
 */
const staleSentence = computed(() => {
  const item = selected.value
  if (!item?.evidence_warnings?.length) return undefined
  const moved = item.evidence_refs.filter(anchorMoved)
  const names = moved.map(value => value.source_id).join(', ')
  return `${names ? `Cited evidence (${names})` : 'Cited evidence'} changed since drafting — review and re-affirm.`
})
</script>

<template>
  <div class="findings">
    <header class="page-head">
      <h1>Findings</h1>
      <Button v-if="items.length" label="New finding" icon="aw-icon aw-icon-plus" size="small" outlined severity="secondary" @click="addManual" />
      <Button
        label="Draft findings"
        icon="aw-icon aw-icon-sparkles"
        size="small"
        outlined
        severity="secondary"
        :disabled="statusBusy || agentBusy"
        @click="draftFromRcm"
      />
      <!-- Consolidation is owed before the findings it would merge are
           confirmed, so it sits beside the confirmation rather than in a
           strip of its own. -->
      <Button
        v-if="consolidationBanner"
        :label="consolidationBanner.action"
        icon="aw-icon aw-icon-columns-3"
        size="small"
        outlined
        severity="secondary"
        data-testid="consolidation-banner"
        :title="consolidationBanner.title"
        :disabled="consolidating || (!consolidationBanner.openDrawer && agentBusy)"
        @click="consolidationBanner.openDrawer ? (manualConsolidation = false, consolidationOpen = true) : refreshConsolidation()"
      />
      <Button
        v-if="unconfirmed.length"
        :label="`Confirm ${unconfirmed.length}`"
        icon="aw-icon aw-icon-check"
        size="small"
        :loading="confirmingAll"
        :disabled="statusBusy"
        @click="confirmAll"
      />
      <UiOverflowMenu :items="menuItems" tooltip="More findings actions" />
    </header>

    <UiReviewBar
      v-if="items.length"
      :lanes="status.lanes"
      :chips="FINDING_CHIPS"
      :filters="status.filters"
      allLabel="All findings"
      :total="items.length"
      :filter="statusFilter"
      @filter="statusFilter = ($event as FindingsFilter[])"
    />

    <div v-if="allItems.length" class="layout">
      <section class="list-panel" aria-label="Findings register">
        <div ref="listHead" class="list-head">
          <IconField>
            <InputIcon class="aw-icon aw-icon-search" />
            <InputText v-model="search" size="small" placeholder="Search findings"
              aria-label="Search findings" @keydown.esc="clearSearch" />
            <button v-if="search" type="button" class="clear-search" aria-label="Clear search" @click="clearSearch">
              <i class="aw-icon aw-icon-x" aria-hidden="true" />
            </button>
          </IconField>
          <button
            v-if="absorbed.length"
            type="button"
            class="absorbed-toggle"
            :aria-pressed="showAbsorbed"
            @click="showAbsorbed = !showAbsorbed"
          >
            {{ showAbsorbed ? 'Hide absorbed findings' : `Show absorbed (${absorbed.length})` }}
          </button>
        </div>
        <div v-remember-scroll="'findings.list'" class="list-body">
          <FindingsList :findings="filtered" :selectedId="selectedId" @select="selectedId = $event.id"
            @reset="statusFilter = []; clearSearch()" />
        </div>
      </section>

      <!-- The finding read as the tests are: its title, what it is for and
           whether it is confirmed (a mark on the title), then the body. The audit
           trail rail that took a third of the width is the "Supported by"
           part; ids, authorship and dates are under "More about this
           finding". -->
      <section v-if="selected" class="detail">
        <header class="detail-head">
          <div class="detail-copy">
            <div v-if="editingHeader" class="head-edit">
              <InputText v-model="editingHeader.title" class="title-field" aria-label="Finding title" />
              <Select
                v-model="editingHeader.severity"
                :options="SEVERITY_ORDER"
                size="small"
                class="severity-select"
                :data-tone="editingHeader.severity"
                aria-label="Severity"
              />
              <Button label="Save" icon="aw-icon aw-icon-check" size="small" :loading="saving" @click="doneEditingHeader" />
              <Button label="Cancel" size="small" text severity="secondary" @click="editingHeader = null" />
            </div>
            <h2 v-else class="detail-title">
              {{ selected.title }}
              <!-- Confirmation is a mark on the title, not a bar of its own:
                   the one thing it adds is whether a person has agreed it. -->
              <i
                v-if="selected.auditor_confirmed && !absorbedInto"
                class="aw-icon aw-icon-circle-check confirmed-mark"
                :data-ready="!owed.length"
                role="img"
                :aria-label="owed.length ? 'Confirmed, held out of the report' : 'Confirmed, in the report'"
                :title="owed.length ? 'Confirmed — held out of the report until the items below are settled' : 'Confirmed — in the report'"
              />
            </h2>
            <p class="detail-meta">
              <span class="sev" :data-tone="selected.severity">
                <span class="sev-dot" aria-hidden="true" />{{ sentenceCase(selected.severity) }}
              </span>
              <button
                v-for="link in riskLinks"
                :key="link.ref"
                type="button"
                class="quiet-link"
                :title="link.risk"
                @click="openCriterion(link)"
              >
                For {{ link.kind === 'rcm' ? 'risk' : 'requirement' }} {{ link.id }}<i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
              </button>
              <button v-if="!riskLinks.length" type="button" class="quiet-link missing-link" @click="riskPicker?.toggle($event)">
                Not linked to a risk
              </button>
              <span v-if="absorbedInto" class="held" data-testid="absorbed-into">
                Absorbed into
                <button type="button" class="quiet-link" @click="selectedId = absorbedInto.id">{{ absorbedInto.title }}</button>
              </span>
              <!-- What keeps it out of the report, said once, where the
                   finding is named. Each item is settled in the body below. -->
              <span v-else-if="owedText" class="held" data-testid="held-out">Not in report: {{ owedText }}</span>
              <span v-if="selected.consolidation?.role === 'lead' && selected.consolidation?.narrative_pending" class="pill warn" data-testid="narrative-pending">
                Narrative pending redraft
              </span>
            </p>
          </div>
          <Button
            v-if="absorbedInto"
            label="Restore"
            icon="aw-icon aw-icon-undo-2"
            size="small"
            outlined
            severity="secondary"
            :loading="consolidating"
            @click="restoreFinding(selected)"
          />
          <!-- The redraft is queued automatically when a consolidation is
               accepted. A run that never landed leaves the lead reading as one
               member's draft with no way back to it, so the pending state
               carries its own way to ask again. -->
          <Button
            v-if="selected.consolidation?.role === 'lead' && selected.consolidation?.narrative_pending"
            label="Redraft narrative"
            icon="aw-icon aw-icon-sparkles"
            size="small"
            outlined
            severity="secondary"
            data-testid="redraft-lead"
            :loading="redrafting"
            @click="redraftLead(selected)"
          />
          <Button
            v-if="!absorbedInto && !selected.auditor_confirmed"
            label="Confirm"
            icon="aw-icon aw-icon-check"
            size="small"
            :loading="saving"
            @click="setConfirmed(true)"
          />
          <UiOverflowMenu :items="detailMenu" tooltip="Finding actions" />
        </header>
        <p v-if="staleSentence" class="stale">
          <i class="aw-icon aw-icon-history" aria-hidden="true" />{{ staleSentence }}
          <button type="button" class="link" :disabled="reaffirming" @click="reaffirmEvidence">Re-affirm</button>
        </p>

        <div :key="selected.id" v-remember-scroll="`finding.${selected.id}`" class="detail-body">
          <section class="part" aria-label="Narrative">
            <div class="part-bar">
              <p class="part-label">Narrative</p>
              <button
                v-if="!editingNarrative"
                type="button"
                class="link quiet"
                @click="editingNarrative = true"
              ><i class="aw-icon aw-icon-pencil" aria-hidden="true" /> Edit</button>
              <button v-else type="button" class="link" :disabled="saving" @click="doneEditingNarrative">Done</button>
            </div>
            <div v-if="editingNarrative" class="narrative-editor">
              <MarkdownEditor v-model="selected.narrative" />
              <label class="cause-flag">
                <input v-model="selected.cause_pending" type="checkbox" />
                Root cause pending
              </label>
            </div>
            <FindingNarrative
              v-else
              :markdown="selected.narrative"
              :causePending="selected.cause_pending"
              @recordCause="recordCause"
            />
          </section>

          <section class="part" aria-label="Management response">
            <div class="part-bar">
              <p class="part-label">Management response</p>
              <button v-if="!editingResponse" type="button" class="link quiet" @click="editingResponse = true">
                <i class="aw-icon" :class="selected.management_response.trim() ? 'aw-icon-pencil' : 'aw-icon-plus'" aria-hidden="true" />
                {{ selected.management_response.trim() ? 'Edit' : 'Add' }}
              </button>
              <button v-else type="button" class="link" :disabled="saving" @click="doneEditingResponse">Done</button>
            </div>
            <Textarea
              v-if="editingResponse"
              v-model="selected.management_response"
              rows="4"
              autoResize
              class="response-editor"
              aria-label="Management response"
              placeholder="Management response…"
            />
            <p v-else class="response" :class="{ none: !selected.management_response.trim() }">
              {{ selected.management_response.trim() || 'None received.' }}
            </p>
          </section>

          <section class="part" aria-label="Supported by">
            <div class="part-bar">
              <p class="part-label">Supported by</p>
            </div>
            <ul class="support">
              <li v-for="link in testLinks" :key="`test:${link.id}`">
                <i :class="link.icon" aria-hidden="true" />
                <button type="button" class="support-name" @click="openTest(link.id)">{{ link.title }}</button>
                <small>
                  {{ link.engine }}<template v-if="link.exceptions"> · <span data-tone="bad">{{ plural(link.exceptions, 'exception') }}</span></template><template v-if="anchorsFor(link.id).length"> · cited</template>
                  <span v-if="anchorsFor(link.id).some(anchorMoved)" class="pill warn">Changed</span>
                </small>
                <button
                  v-if="anchorsFor(link.id).length"
                  type="button"
                  class="remove"
                  aria-label="Remove evidence link"
                  @click="removeEvidence(anchorsFor(link.id).map(value => value.id))"
                >
                  <i class="aw-icon aw-icon-x" aria-hidden="true" />
                </button>
              </li>
              <li v-for="value in looseEvidence" :key="`ev:${value.id}`" class="evidence">
                <i class="aw-icon aw-icon-paperclip" aria-hidden="true" />
                <button type="button" class="support-name" @click="openEvidence(value)">{{ evidenceLabel(value) }}</button>
                <small>
                  {{ evidenceKindLabel(value.source_kind) }}
                  <span v-if="anchorMoved(value)" class="pill warn">Changed</span>
                </small>
                <button type="button" class="remove" aria-label="Remove evidence link" @click="removeEvidence(value.id)">
                  <i class="aw-icon aw-icon-x" aria-hidden="true" />
                </button>
              </li>
              <li v-if="!testLinks.length && !selected.evidence_refs.length" class="none">No test or evidence linked.</li>
            </ul>
            <span class="part-links">
              <button type="button" class="link quiet" @click="riskPicker?.toggle($event)">{{ riskLinks.length ? 'Change risk' : 'Link a risk' }}</button>
              <button type="button" class="link quiet" @click="testPicker?.toggle($event)">Link a test</button>
              <button type="button" class="link quiet" @click="evidencePicker?.toggle($event)">Add evidence</button>
            </span>
          </section>

          <!-- A lead names what it absorbed, so the reader sees each control
               that observed the issue without the issue reported once per
               control. -->
          <section v-if="memberLinks.length || memberObservations.length" class="part" aria-label="Consolidates" data-testid="lead-members">
            <div class="part-bar">
              <p class="part-label" data-testid="lead-badge">Consolidates {{ plural(memberLinks.length + memberObservations.length, 'procedure') }}</p>
            </div>
            <ul class="support">
              <li v-for="member in memberLinks" :key="member.id">
                <i class="aw-icon aw-icon-flag" aria-hidden="true" />
                <button type="button" class="support-name" @click="showAbsorbed = true; selectedId = member.id">{{ member.title }}</button>
                <small>Absorbed finding</small>
              </li>
              <!-- Grouped before drafting: no finding of its own to open, so
                   the way back is to separate it and have it drafted alone. -->
              <li v-for="member in memberObservations" :key="member.id" data-testid="lead-member-observation">
                <i class="aw-icon aw-icon-eye" aria-hidden="true" />
                <span class="support-name static">{{ member.title }}</span>
                <small>Observation</small>
                <button type="button" class="link quiet" :disabled="consolidating" @click="separateObservation(member.id)">Separate</button>
              </li>
            </ul>
          </section>

          <div class="more">
            <button type="button" class="disclosure-link" :aria-expanded="moreOpen" @click="moreOpen = !moreOpen">
              <i class="aw-icon" :class="moreOpen ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" aria-hidden="true" />More about this finding
            </button>
            <template v-if="moreOpen">
              <p class="about aw-figure">
                {{ selected.id }} · {{ authorship }}<template v-if="when(selected.created)"> · {{ when(selected.created) }}</template>
              </p>
              <p class="aw-label">Sources</p>
              <ProvenanceRail :key="selected.id" :workspaceId="workspace.id" :artifactRef="`finding:${selected.id}`" />
            </template>
          </div>
        </div>
      </section>
      <UiEmptyState v-else icon="aw-icon aw-icon-flag" title="No finding selected" description="Select a finding or add one." />
    </div>
    <UiEmptyState v-else icon="aw-icon aw-icon-flag" title="Start the findings register" description="Add a finding when fieldwork identifies a reportable issue.">
      <Button label="Add finding" icon="aw-icon aw-icon-plus" @click="addManual" />
    </UiEmptyState>

    <!-- The three multiselects the detail used to carry, moved to where the
         card they fill is read. -->
    <template v-if="selected">
      <Popover ref="riskPicker">
        <Listbox
          v-model="linkedCriteria"
          :options="criteriaOptions"
          optionLabel="label"
          optionValue="value"
          multiple
          checkmark
          filter
          filterPlaceholder="Search risks"
          class="picker"
          @change="save()"
        />
      </Popover>
      <Popover ref="testPicker">
        <Listbox
          v-model="selected.test_refs"
          :options="testOptions"
          optionLabel="label"
          optionValue="value"
          multiple
          checkmark
          filter
          filterPlaceholder="Search tests"
          class="picker"
          @change="save()"
        />
      </Popover>
      <Popover ref="evidencePicker" @show="loadEvidence" @hide="clearEvidence">
        <div class="picker evidence-picker">
          <p v-if="evidenceState === 'loading'" class="none" role="status">Loading evidence…</p>
          <button v-else-if="evidenceState === 'error'" type="button" @click="loadEvidence">Could not load evidence. Retry</button>
          <p v-else-if="!availableEvidence.length" class="none">Nothing further has been captured in fieldwork.</p>
          <button v-for="option in availableEvidence" :key="option.anchor.id" type="button" @click="addEvidence(option.anchor)">
            <i class="aw-icon aw-icon-plus" aria-hidden="true" />{{ option.label }}
          </button>
        </div>
      </Popover>
    </template>

    <EvidenceAnchorDialog v-model="anchorOpen" :anchor="anchor" />
    <Drawer
      v-model:visible="consolidationOpen"
      position="right"
      header="Finding consolidations"
      :style="{ width: 'min(48rem, 96vw)' }"
      @hide="manualConsolidation = false"
    >
      <ConsolidationPanel
        embedded
        :payload="consolidation"
        :candidates="consolidationCandidates"
        :busy="consolidating"
        :agentBusy="agentBusy"
        :manual="manualConsolidation"
        @refresh="refreshConsolidation"
        @accept="acceptConsolidation"
        @dismiss="dismissConsolidation"
        @consolidate="consolidateSelected"
        @closeManual="manualConsolidation = false; if (!undecidedConsolidations.length) consolidationOpen = false"
      />
    </Drawer>
  </div>
</template>

<style scoped>
.findings { display: flex; flex-direction: column; gap: .75rem; min-width: 0; max-width: 100%; min-height: 0; height: 100%; }
.grow { flex: 1; }

.findings > .page-head { flex: none; gap: .5rem; justify-content: flex-end; }
.findings > .page-head h1 { margin-right: auto; }
.findings > .review-bar { flex: none; gap: .625rem 1rem; padding: .5rem .75rem; }
.findings > .review-bar :deep(.chips) { flex: 1 1 24rem; gap: .4rem; }
.findings > .review-bar :deep(.meters) { gap: .5rem 1rem; max-width: 100%; flex-wrap: wrap; }
.findings > .review-bar :deep(.meter-track) { width: 100%; }
.layout {
  display: grid; grid-template-columns: clamp(14rem, 30%, 21rem) minmax(0, 1fr);
  gap: var(--aw-space-3); flex: 1; min-height: 18rem;
}
.list-panel, .detail { box-shadow: var(--aw-shadow-sm); }

.list-panel { display: flex; flex-direction: column; min-width: 0; overflow: hidden; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.list-head { display: flex; flex-direction: column; gap: .5rem; padding: .625rem .75rem; border-bottom: 1px solid var(--aw-border); }
.list-head :deep(.p-iconfield), .list-head :deep(.p-inputtext) { width: 100%; }
.list-head :deep(.p-inputtext) { padding-right: 2rem; background: var(--aw-canvas); color: var(--aw-ink); }
.list-head :deep(.p-inputtext:focus) { background: var(--aw-panel); }
.clear-search {
  position: absolute; top: 50%; right: .125rem; transform: translateY(-50%);
  display: grid; place-items: center; width: var(--aw-control-height-sm); height: var(--aw-control-height-sm);
  border: none; border-radius: var(--aw-radius-control); cursor: pointer;
  background: transparent; color: var(--aw-muted); font-size: var(--aw-text-xs);
}
.clear-search:hover { color: var(--aw-ink); background: var(--aw-raised); }
.list-body { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; }
.absorbed-toggle {
  align-self: flex-start; padding: 0; border: 0; background: none;
  color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}

/* The finding, then its body, which scrolls — the frame the test pages use. */
.detail {
  --detail-inset: clamp(.875rem, 2vw, 1.375rem);
  overflow-wrap: anywhere;
  display: flex; flex-direction: column;
  min-width: 0; max-width: 100%; min-height: 0;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  container: master-detail-content / inline-size;
  overflow: hidden;
}
.detail-head { display: flex; align-items: flex-start; gap: .625rem; min-width: 0; padding: 1rem var(--detail-inset) .875rem; border-bottom: 1px solid var(--aw-border); }
.detail-head, .stale { max-height: 40%; overflow-y: auto; flex-shrink: 0; }
.detail-copy { display: flex; flex-direction: column; gap: .5rem; flex: 1; min-width: 0; }
.detail-title {
  margin: 0; color: var(--aw-ink-strong); font-size: var(--aw-text-xl);
  font-weight: var(--aw-weight-title); line-height: 1.3; letter-spacing: -.02em; text-wrap: balance;
}
.detail-meta { display: flex; align-items: center; flex-wrap: wrap; gap: .25rem .75rem; margin: 0; }
.sev {
  display: inline-flex; align-items: center; gap: .35rem; padding: .15rem .5rem;
  border-radius: var(--aw-radius-pill); background: var(--aw-raised);
  color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 600;
}
.sev-dot { width: .45rem; height: .45rem; border-radius: 50%; background: currentColor; }
.sev[data-tone='critical'] { color: var(--aw-danger-ink); background: var(--aw-danger-soft); }
.sev[data-tone='high'] { color: var(--aw-danger); background: var(--aw-danger-soft); }
.sev[data-tone='medium'] { color: var(--aw-warn-ink); background: var(--aw-warn-soft); }
.sev[data-tone='low'] { color: var(--aw-low-ink); background: var(--aw-low-soft); }
.sev[data-tone='info'] .sev-dot { color: var(--aw-info); }
.quiet-link {
  display: inline-flex; align-items: center; gap: .25rem;
  max-width: 100%; padding: 0; border: 0; background: none; color: var(--aw-teal);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 500; text-align: left; cursor: pointer;
}
.quiet-link:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.quiet-link .aw-icon { font-size: var(--aw-text-2xs); }
.quiet-link.missing-link { color: var(--aw-danger); }

.head-edit { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; }
.title-field { flex: 1 1 14rem; min-width: 0; width: 100%; color: var(--aw-ink-strong); font-size: var(--aw-text-md); font-weight: 600; }
.severity-select :deep(.p-select-label) { font-weight: 600; text-transform: capitalize; }

.stale { display: flex; align-items: center; gap: .4rem; margin: 0; padding: .5rem var(--detail-inset); background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); }
.detail-body { display: flex; flex-direction: column; gap: 1.25rem; flex: 1; min-height: 0; overflow-y: auto; padding: .875rem var(--detail-inset) 1.25rem; }

.part { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
.part + .part, .more { border-top: 1px solid var(--aw-border); padding-top: 1rem; }
.part-bar { display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
.part-bar .link {
  display: inline-flex; align-items: center; gap: .35rem; min-height: var(--aw-control-height-sm);
  padding: .2rem .5rem; border-radius: var(--aw-radius-control); color: var(--aw-teal); font-weight: 600;
}
.part-bar .link:hover { background: var(--aw-teal-soft); text-decoration: none; }
.part-label { margin: 0; color: var(--aw-ink-strong); font-size: var(--aw-text-md); font-weight: var(--aw-weight-title); }
.part-links { display: flex; flex-wrap: wrap; gap: .25rem 1rem; }

.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer; }
.link.quiet { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 500; }
.link.quiet:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.link:disabled { opacity: .5; cursor: default; text-decoration: none; }

.narrative-editor { display: flex; flex-direction: column; gap: .6rem; }
.narrative-editor :deep(.markdown-editor) { min-height: 24rem; }
.cause-flag { display: flex; align-items: center; gap: .4rem; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.response-editor { width: 100%; max-width: var(--aw-measure); font-size: var(--aw-text-sm); }
.response { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-base); line-height: 1.55; white-space: pre-wrap; }
.response.none { color: var(--aw-muted); font-size: var(--aw-text-sm); }

/* What stands behind the finding, one line each: the procedure or the
   evidence by name, then what kind it is. */
.support { display: flex; flex-direction: column; gap: .125rem; margin: 0; padding: 0; list-style: none; }
.support li {
  display: grid; grid-template-columns: 1rem minmax(0, 1fr) auto auto; align-items: center; gap: .5rem;
  padding: .45rem .5rem; border-radius: var(--aw-radius-control); background: var(--aw-canvas); font-size: var(--aw-text-sm);
}
.support li > .aw-icon { color: var(--aw-muted); font-size: var(--aw-text-sm); align-self: center; }
.support-name {
  padding: 0; border: 0; background: none;
  color: var(--aw-ink); font: inherit; line-height: 1.45; text-align: left; cursor: pointer;
}
button.support-name:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.support-name.static { cursor: default; }
.support small { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.support .remove {
  display: grid; place-items: center; width: var(--aw-control-height-sm); height: var(--aw-control-height-sm);
  border: 0; border-radius: var(--aw-radius-control); background: none; color: var(--aw-muted); cursor: pointer;
}
.support .remove:hover { color: var(--aw-danger); background: var(--aw-danger-soft); }
.support li.none { display: block; color: var(--aw-muted); }
.pill { margin-left: .3rem; padding: .05rem .4rem; border-radius: var(--aw-radius-pill); font-size: var(--aw-text-2xs); font-weight: 700; }
.pill.warn { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
[data-tone='bad'] { color: var(--aw-danger); }
[data-tone='warn'] { color: var(--aw-warn-ink); }

.more { display: flex; flex-direction: column; gap: .5rem; }
.disclosure-link {
  display: inline-flex; align-items: center; gap: .35rem; align-self: flex-start;
  padding: 0; border: 0; background: none; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-sm); cursor: pointer;
}
.disclosure-link:hover { color: var(--aw-teal-strong); }
.about { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }

.confirmed-mark { margin-left: .4rem; color: var(--aw-warn); font-size: var(--aw-text-md); vertical-align: -.1em; }
.confirmed-mark[data-ready='true'] { color: var(--aw-ok); }
.held { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); }
.held .quiet-link { color: var(--aw-teal); }
.stale .link { flex: none; margin-left: auto; color: var(--aw-warn-ink); }

.picker { width: min(26rem, 80vw); }
.picker :deep(.p-listbox-list-container) { max-height: 18rem; }
.evidence-picker { display: flex; flex-direction: column; gap: .2rem; max-height: 20rem; overflow-y: auto; }
.evidence-picker button {
  display: flex; align-items: center; gap: .4rem;
  padding: .4rem .5rem; border: 0; border-radius: var(--aw-radius-control);
  background: none; color: var(--aw-ink); font: inherit; font-size: var(--aw-text-sm);
  text-align: left; cursor: pointer;
}
.evidence-picker button:hover { background: var(--aw-raised); }
.none { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-sm); }

.template-note { margin: 0 0 .6rem; color: var(--aw-muted); font-size: var(--aw-text-sm); line-height: 1.5; }
.template-editor { width: 100%; font-family: var(--aw-font-mono); font-size: var(--aw-text-sm); }
.template-foot { display: flex; justify-content: flex-end; gap: .5rem; margin-top: .75rem; }

@container workspace-panel (max-width: 50rem) {
  .findings > .review-bar { padding: .5rem; }
  .findings > .review-bar :deep(.meters) { flex: 1 1 100%; justify-content: space-between; }
  .list-head { padding: .4rem .625rem; }
}
@container workspace-panel (max-width: 38rem) {
  .layout {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: clamp(12rem, 32%, 16rem) minmax(22rem, 1fr);
    min-height: 35rem;
  }
  .list-body { overscroll-behavior: auto; }
}
@container master-detail-content (max-width: 42rem) {
  .detail-title { font-size: var(--aw-text-lg); }
}
@container master-detail-content (max-width: 36rem) {
  .detail-head { padding-block: .75rem; gap: .5rem; flex-wrap: wrap; }
  .detail-copy { flex-basis: min(100%, 12rem); }
  .detail-meta { gap: .35rem .625rem; }
  .support li { grid-template-columns: 1rem minmax(0, 1fr) auto; row-gap: .125rem; }
  .support small { grid-column: 2; grid-row: 2; }
  .support .remove, .support .link { grid-column: 3; grid-row: 1 / 3; }
}
</style>
