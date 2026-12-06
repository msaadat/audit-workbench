<script setup lang="ts">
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
  EvidenceRef, FindingsPayload, WorkspaceSummary,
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
import UiVerdictBar from './ui/UiVerdictBar.vue'
import {
  FINDING_CHIPS, SEVERITY_ORDER, filterFindings, findingCriteria, findingsStatus, openItems,
} from './findings/findingsStatus'
import type { FindingsFilter } from './findings/findingsStatus'
import { plural, sentenceCase } from '../format'

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()
const agent = useAgentRun(props.workspace.id)
const { isActive, launchMode } = agent
const assistantChat = useAssistantChat(props.workspace.id)

const data = ref<FindingsPayload | null>(null)
const selectedId = ref<string | null>(String(route.query.finding || '') || null)
const saving = ref(false)
const confirmingAll = ref(false)
const generatingFindings = ref(false)
const reaffirming = ref(false)
const redrafting = ref(false)
const anchor = ref<EvidenceRef | null>(null)
const anchorOpen = ref(false)
const search = ref('')
const statusFilter = ref<FindingsFilter[]>([])
const template = ref<{ markdown: string; source: string } | null>(null)
const templateOpen = ref(false)
/** The finding header (title & severity) is read-first; editing opens on ask. */
const editingHeader = ref(false)
/** The narrative is a document until somebody says otherwise. */
const editingNarrative = ref(false)
/** Management's own words are recorded, not drafted, so the box opens on ask. */
const editingResponse = ref(false)
const riskPicker = ref<InstanceType<typeof Popover> | null>(null)
const testPicker = ref<InstanceType<typeof Popover> | null>(null)
const evidencePicker = ref<InstanceType<typeof Popover> | null>(null)

/** The consolidation suggestions for the current exceptions, or null before load. */
const consolidation = ref<ConsolidationPayload | null>(null)
const consolidating = ref(false)
const consolidationOpen = ref(false)
const manualConsolidation = ref(false)
/** Absorbed findings leave the register by default; the toggle brings them back. */
const showAbsorbed = ref(false)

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
      title: `${plural(count, 'suggested consolidation')} awaiting review`,
      detail: `${plural(members, 'related observation')} can be merged into ${plural(count, 'finding')}`,
      action: `Review (${count})`,
      openDrawer: true,
    }
  }
  if (!payload.current && (payload.groupable ?? 0) >= 2) {
    return {
      tone: 'neutral' as const,
      title: payload.stale_suggestion
        ? 'Exceptions changed since the last consolidation review'
        : 'Exceptions have not been reviewed for consolidation',
      detail: 'Group overlapping exceptions before finalizing the register',
      action: 'Refresh suggestions',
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
const availableEvidence = computed(() => (data.value?.evidence_options ?? []).filter(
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
const registerSubtitle = computed(() => {
  if (!items.value.length) return ''
  const parts: string[] = [plural(items.value.length, 'finding')]
  const critical = items.value.filter(item => item.severity === 'critical').length
  const high = items.value.filter(item => item.severity === 'high').length
  if (critical) parts.push(`${critical} critical`)
  if (high) parts.push(`${high} high`)
  const confirmed = items.value.length - unconfirmed.value.length
  parts.push(`${confirmed} of ${items.value.length} confirmed`)
  return parts.join(' · ')
})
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

async function reload(preferred?: string) {
  data.value = await api.get<FindingsPayload>(`/api/workspaces/${props.workspace.id}/findings`)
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
    consolidation.value = payload && typeof payload.drafts === 'number' ? payload : null
  } catch { consolidation.value = null }
}

/** The findings a manual group may pick from: everything not already absorbed. */
const consolidationCandidates = computed(() => items.value)

async function refreshConsolidation() {
  consolidating.value = true
  try {
    await assistantChat.createChat()
    await assistantChat.send(
      'Review the exceptions for consolidation.',
      'act', launchMode.value,
      { command: 'consolidate_findings', source: 'tab_button' },
    )
    agent.openPanel()
    toast.add({
      severity: 'success',
      summary: 'Reviewing exceptions for consolidation',
      detail: 'Suggestions appear above the register when the review lands. An accepted group is drafted as one finding.',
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
const unsubscribe = agent.onWorkspaceInvalidated(() => {
  void reload().catch(error => fail('Could not refresh findings', error))
})
onUnmounted(unsubscribe)
watch(() => route.query.finding, value => {
  const id = String(value || '')
  if (id && data.value?.items.some(item => item.id === id)) selectedId.value = id
})
watch(selectedId, id => {
  // A different finding is a different document; none of the editors stay open
  // across the change, or the next finding opens in a mode nobody chose.
  editingHeader.value = false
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
      let confirmed = 0
      const skipped: string[] = []
      try {
        for (const item of targets) {
          try {
            await api.patch<AuditFinding>(`/api/workspaces/${props.workspace.id}/findings/${item.id}`, { auditor_confirmed: true })
            confirmed += 1
          } catch (error) {
            skipped.push(`${item.id}: ${error instanceof ApiError ? error.message : String(error)}`)
          }
        }
        await reload(selectedId.value ?? undefined)
        emit('changed')
        if (confirmed) toast.add({ severity: 'success', summary: `${plural(confirmed, 'finding')} confirmed`, life: 2500 })
        if (skipped.length) {
          toast.add({ severity: 'warn', summary: `${plural(skipped.length, 'finding')} could not be confirmed`, detail: skipped.join(' · '), life: 9000 })
        }
      } finally { confirmingAll.value = false }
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

async function openTemplate() {
  try { template.value = await api.get(`/api/workspaces/${props.workspace.id}/templates/finding`); templateOpen.value = true }
  catch (error) { fail('Could not load the finding template', error) }
}
async function saveTemplate(reset = false) {
  if (!template.value) return
  try {
    template.value = await api.put(`/api/workspaces/${props.workspace.id}/templates/finding`, reset ? { reset: true } : { markdown: template.value.markdown })
    await reload(selectedId.value ?? undefined)
    toast.add({ severity: 'success', summary: reset ? 'Default finding template restored' : 'Finding template saved', life: 1800 })
  } catch (error) { fail('Could not save the finding template', error) }
}

function copyMarkdown() {
  const item = selected.value
  if (!item) return
  void navigator.clipboard?.writeText(`# ${item.title}\n\n${item.narrative}`)
    .then(() => toast.add({ severity: 'success', summary: 'Finding copied as Markdown', life: 1800 }))
    .catch(error => fail('Could not copy the finding', error))
}

const menuItems = computed(() => [
  ...(unconfirmed.value.length
    ? [{ label: 'Add finding', icon: 'aw-icon aw-icon-plus', command: () => void addManual() }]
    : []),
  ...((consolidation.value?.candidates ?? 0) >= 2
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
  {
    label: showAbsorbed.value ? 'Hide absorbed findings' : `Show absorbed (${absorbed.value.length})`,
    icon: 'aw-icon aw-icon-eye',
    disabled: !absorbed.value.length,
    command: () => { showAbsorbed.value = !showAbsorbed.value },
  },
  { label: 'Finding template', icon: 'aw-icon aw-icon-file-pen', command: () => void openTemplate() },
  {
    label: 'Copy Markdown',
    icon: 'aw-icon aw-icon-copy',
    disabled: !selected.value,
    command: copyMarkdown,
  },
  {
    label: 'Remove finding',
    icon: 'aw-icon aw-icon-trash-2',
    disabled: !selected.value,
    command: remove,
  },
])

/** The cause is recorded in the narrative, so recording it opens the editor. */
function recordCause() { editingNarrative.value = true }

// Each editor closes only once its edit is saved; a failed save keeps it open.
async function doneEditingHeader() {
  if (await save()) editingHeader.value = false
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
async function removeEvidence(id: string) {
  if (!selected.value) return
  await save({ evidence_refs: selected.value.evidence_refs.filter(item => item.id !== id) })
}
function openPlanning(rcmId: string) {
  void nav.replace('rcm', { rcm: rcmId })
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
  engine: 'Local Polars' | 'Document test'
  exceptions: number
}
function resolveTest(id: string): TestLink | null {
  const dataTest = (data.value?.data_tests ?? []).find(item => item.id === id)
  if (dataTest) {
    return {
      id, destination: 'data-tests', title: dataTest.title, icon: 'aw-icon aw-icon-shield',
      engine: 'Local Polars',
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
  datatest: 'Local Polars test',
  doctest: 'Document test',
  document: 'Source document',
  analysis: 'Data analysis',
  ruleset: 'Validation rule',
  control_gap: 'Risk with no control',
}
function evidenceKindLabel(kind: string): string {
  return EVIDENCE_KIND_LABELS[kind] ?? sentenceCase(kind.replaceAll('_', ' '))
}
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
  return `${names ? `The evidence this finding cites (${names})` : 'The evidence this finding cites'} has changed since the narrative was drafted. Re-read the condition against the source, then re-affirm the evidence.`
})
</script>

<template>
  <div class="findings">
    <!-- One title, one count sentence, at most one primary. What is
         outstanding takes the primary slot when anything is. -->
    <header class="page-head">
      <div class="head-copy">
        <h1>Findings</h1>
        <span v-if="registerSubtitle" class="head-sub">{{ registerSubtitle }}</span>
      </div>
      <span class="grow" />
      <Button
        label="Draft from the RCM"
        icon="aw-icon aw-icon-sparkles"
        size="small"
        outlined
        severity="secondary"
        :disabled="statusBusy || agentBusy"
        @click="draftFromRcm"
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
      <!-- An empty register's empty state offers this; the header does not
           say it twice. -->
      <Button v-else-if="items.length" label="Add finding" icon="aw-icon aw-icon-plus" size="small" @click="addManual" />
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

    <section
      v-if="consolidationBanner"
      class="consolidation-bar"
      :data-tone="consolidationBanner.tone"
      data-testid="consolidation-banner"
    >
      <i class="aw-icon aw-icon-sparkles bar-icon" aria-hidden="true" />
      <span class="bar-copy">
        <strong>{{ consolidationBanner.title }}</strong>
        <span class="bar-detail">{{ consolidationBanner.detail }}</span>
      </span>
      <span class="grow" />
      <Button
        v-if="consolidationBanner.openDrawer"
        label="Review again"
        size="small"
        text
        severity="secondary"
        :disabled="consolidating || agentBusy"
        @click="refreshConsolidation"
      />
      <Button
        :label="consolidationBanner.action"
        :icon="consolidationBanner.openDrawer ? 'aw-icon aw-icon-columns-3' : 'aw-icon aw-icon-sparkles'"
        size="small"
        outlined
        severity="secondary"
        :disabled="consolidating || (!consolidationBanner.openDrawer && agentBusy)"
        @click="consolidationBanner.openDrawer ? (manualConsolidation = false, consolidationOpen = true) : refreshConsolidation()"
      />
    </section>

    <div v-if="allItems.length" class="layout">
      <section class="list-panel">
        <div class="list-head">
          <IconField>
            <InputIcon class="aw-icon aw-icon-search" />
            <InputText v-model="search" size="small" placeholder="Search findings" />
          </IconField>
          <button
            v-if="absorbed.length"
            type="button"
            class="absorbed-toggle"
            @click="showAbsorbed = !showAbsorbed"
          >
            {{ showAbsorbed ? 'Hide absorbed findings' : `Show absorbed (${absorbed.length})` }}
          </button>
        </div>
        <div class="list-body">
          <FindingsList :findings="filtered" :selectedId="selectedId" @select="selectedId = $event.id" />
        </div>
      </section>

      <section v-if="selected" class="detail">
        <header class="detail-head">
          <div class="detail-copy">
            <div class="detail-meta">
              <span class="sev-pill" :data-tone="selected.severity">
                <span class="sev-dot" aria-hidden="true" />{{ sentenceCase(selected.severity) }}
              </span>
              <span class="finding-id">{{ selected.id }}</span>
              <span class="source-pill" :data-agent="selected.source === 'agent'">
                <i
                  class="aw-icon"
                  :class="selected.source === 'agent' ? 'aw-icon-sparkles' : 'aw-icon-user-pen'"
                  aria-hidden="true"
                />
                {{ authorship }}
              </span>
              <span v-if="when(selected.created)" class="created-at aw-figure">{{ when(selected.created) }}</span>
            </div>

            <div v-if="editingHeader" class="head-edit">
              <InputText v-model="selected.title" class="title-field" aria-label="Finding title" />
              <Select
                v-model="selected.severity"
                :options="SEVERITY_ORDER"
                size="small"
                class="severity-select"
                :data-tone="selected.severity"
                aria-label="Severity"
              />
              <Button label="Save" icon="aw-icon aw-icon-check" size="small" :loading="saving" @click="doneEditingHeader" />
              <Button label="Cancel" size="small" text severity="secondary" @click="editingHeader = false" />
            </div>
            <h2 v-else class="detail-title">{{ selected.title }}</h2>
          </div>
          <Button
            v-if="!editingHeader"
            label="Edit"
            icon="aw-icon aw-icon-pencil"
            size="small"
            text
            severity="secondary"
            @click="editingHeader = true"
          />
        </header>

        <!-- Human-in-the-loop sign-off & report eligibility bar. -->
        <UiVerdictBar
          :tone="absorbedInto ? 'neutral' : selected.auditor_confirmed && !owed.length ? 'ok' : 'warn'"
          :stale="staleSentence"
        >
          <template #found>
            <template v-if="absorbedInto">
              <span class="absorbed-note" data-testid="absorbed-into">
                Absorbed into
                <button type="button" class="link" @click="selectedId = absorbedInto.id">{{ absorbedInto.id }}</button>
                · {{ absorbedInto.title }}
              </span>
            </template>
            <template v-else-if="selected.auditor_confirmed">
              <span>Confirmed for reporting</span>
              <span class="meta aw-figure">· {{ when(selected.updated) }}</span>
            </template>
            <span v-else>Not confirmed for reporting</span>
            <span v-if="selected.consolidation?.role === 'lead'" class="pill lead" data-testid="lead-badge">
              Consolidated: {{ plural(memberLinks.length + memberObservations.length, 'procedure') }}
            </span>
            <span v-if="selected.consolidation?.role === 'lead' && selected.consolidation?.narrative_pending" class="pill warn" data-testid="narrative-pending">
              Narrative pending redraft
            </span>
          </template>

          <template #recorded>
            <template v-if="absorbedInto">
              Reported under its lead as a supporting procedure; kept here as the record of what its control showed.
            </template>
            <template v-else-if="!owed.length">In the report.</template>
            <template v-else>
              Left out of the report until it is supported:
              <template v-for="(item, index) in owed" :key="item.key">
                <span v-if="index" aria-hidden="true"> · </span>
                <span :data-tone="item.tone">{{ item.label }}</span>
              </template>
            </template>
          </template>

          <template #actions>
            <Button
              v-if="absorbedInto"
              label="Restore"
              icon="aw-icon aw-icon-undo-2"
              size="small"
              severity="secondary"
              :loading="consolidating"
              @click="restoreFinding(selected)"
            />
            <!-- The redraft is queued automatically when a consolidation is
                 accepted. A run that never landed leaves the lead reading as
                 one member's draft with no way back to it, so the pending
                 state carries its own way to ask again. -->
            <Button
              v-if="selected.consolidation?.role === 'lead' && selected.consolidation?.narrative_pending"
              label="Redraft narrative"
              icon="aw-icon aw-icon-sparkles"
              size="small"
              severity="secondary"
              outlined
              data-testid="redraft-lead"
              :loading="redrafting"
              @click="redraftLead(selected)"
            />
            <Button
              v-if="selected.evidence_warnings?.length"
              label="Re-affirm"
              icon="aw-icon aw-icon-badge-check"
              size="small"
              severity="secondary"
              outlined
              :loading="reaffirming"
              @click="reaffirmEvidence"
            />
            <Button
              v-if="!linkedCriteria.length"
              label="Link to a risk"
              icon="aw-icon aw-icon-map"
              iconPos="left"
              size="small"
              @click="riskPicker?.toggle($event)"
            />
            <Button
              v-if="!absorbedInto && selected.auditor_confirmed"
              label="Withdraw confirmation"
              size="small"
              text
              severity="secondary"
              :loading="saving"
              @click="setConfirmed(false)"
            />
            <Button
              v-else-if="!absorbedInto"
              label="Confirm for reporting"
              icon="aw-icon aw-icon-check"
              size="small"
              :loading="saving"
              @click="setConfirmed(true)"
            />
          </template>
        </UiVerdictBar>

        <!-- A lead lists what it absorbed, so the reader sees each control
             that observed the issue without the issue reported once per control. -->
        <section v-if="memberLinks.length || memberObservations.length" class="members" data-testid="lead-members">
          <h3 class="aw-label">Consolidated procedures</h3>
          <button
            v-for="member in memberLinks"
            :key="member.id"
            type="button"
            class="card"
            @click="showAbsorbed = true; selectedId = member.id"
          >
            <span class="card-id">{{ member.id }}</span>
            <span class="clamp">{{ member.title }}</span>
          </button>
          <!-- Grouped before drafting: no finding of its own to open, so the
               way back is to separate it and have it drafted on its own. -->
          <div v-for="member in memberObservations" :key="member.id" class="card-row" data-testid="lead-member-observation">
            <span class="card static">
              <span class="card-id">{{ member.id }}</span>
              <span class="clamp">{{ member.title }}</span>
            </span>
            <Button
              label="Separate"
              size="small"
              text
              severity="secondary"
              :loading="consolidating"
              @click="separateObservation(member.id)"
            />
          </div>
        </section>

        <div class="body">
          <div class="main">
            <section>
              <div class="section-head">
                <h3 class="aw-label">Narrative</h3>
                <Button
                  :label="editingNarrative ? 'Done' : 'Edit'"
                  :icon="editingNarrative ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-pencil'"
                  size="small"
                  text
                  severity="secondary"
                  :loading="saving"
                  @click="editingNarrative ? doneEditingNarrative() : (editingNarrative = true)"
                />
              </div>
              <div v-if="editingNarrative" class="narrative-editor">
                <MarkdownEditor v-model="selected.narrative" />
                <label class="cause-flag">
                  <input v-model="selected.cause_pending" type="checkbox" />
                  The root cause is still pending auditor follow-up
                </label>
              </div>
              <FindingNarrative
                v-else
                :markdown="selected.narrative"
                :causePending="selected.cause_pending"
                @recordCause="recordCause"
              />
            </section>

            <section>
              <div class="section-head">
                <h3 class="aw-label">Management response</h3>
                <Button
                  v-if="!editingResponse"
                  label="Record as received"
                  icon="aw-icon aw-icon-pencil"
                  size="small"
                  text
                  severity="secondary"
                  @click="editingResponse = true"
                />
                <Button
                  v-else
                  label="Done"
                  icon="aw-icon aw-icon-check"
                  size="small"
                  text
                  severity="secondary"
                  :loading="saving"
                  @click="doneEditingResponse"
                />
              </div>
              <Textarea
                v-if="editingResponse"
                v-model="selected.management_response"
                rows="4"
                autoResize
                class="response-editor"
                placeholder="Management's own response, recorded as received."
              />
              <p v-else class="response" :class="{ none: !selected.management_response.trim() }">
                {{ selected.management_response.trim() || 'None received.' }}
              </p>
            </section>
          </div>

          <aside class="rail" aria-label="Audit trail and evidence">
            <p class="rail-heading">Audit trail</p>

            <section class="trace-step">
              <div class="section-head">
                <h3 class="aw-label"><span class="step-num" aria-hidden="true">1</span>Control &amp; risk</h3>
                <Button
                  v-if="riskLinks.length"
                  label="Change"
                  size="small"
                  text
                  severity="secondary"
                  @click="riskPicker?.toggle($event)"
                />
              </div>
              <template v-if="riskLinks.length">
                <button
                  v-for="link in riskLinks"
                  :key="link.ref"
                  type="button"
                  class="card"
                  @click="link.kind === 'rcm' && openPlanning(link.id)"
                >
                  <span class="card-top">
                    <span class="card-id">{{ link.id }}</span>
                    <span v-if="link.process" class="card-tag">{{ link.process }}</span>
                  </span>
                  <span class="clamp">{{ link.risk }}</span>
                </button>
              </template>
              <!-- The one gap the report cannot write around, said where the
                   link is made rather than as a lane count. -->
              <div v-else class="missing">
                <p>Not linked to a risk. The report cannot place this finding in a process until it names the row it answers.</p>
                <Button label="Choose a row" size="small" @click="riskPicker?.toggle($event)" />
              </div>
            </section>

            <section class="trace-step">
              <div class="section-head">
                <h3 class="aw-label"><span class="step-num" aria-hidden="true">2</span>Tests executed</h3>
                <Button label="Add" icon="aw-icon aw-icon-plus" size="small" text severity="secondary" @click="testPicker?.toggle($event)" />
              </div>
              <button
                v-for="link in testLinks"
                :key="link.id"
                type="button"
                class="card"
                @click="openTest(link.id)"
              >
                <span class="card-top">
                  <span class="card-id"><i :class="link.icon" aria-hidden="true" />{{ link.id }}</span>
                  <span class="card-badges">
                    <span class="engine-pill" :data-engine="link.destination">{{ link.engine }}</span>
                    <span v-if="link.exceptions" class="pill warn aw-figure">{{ plural(link.exceptions, 'exception') }}</span>
                  </span>
                </span>
                <span class="clamp">{{ link.title }}</span>
              </button>
              <p v-if="!testLinks.length" class="none">No test linked.</p>
            </section>

            <section class="trace-step">
              <div class="section-head">
                <h3 class="aw-label"><span class="step-num" aria-hidden="true">3</span>Evidence anchors</h3>
                <Button
                  label="Add"
                  icon="aw-icon aw-icon-plus"
                  size="small"
                  text
                  severity="secondary"
                  :disabled="!availableEvidence.length"
                  @click="evidencePicker?.toggle($event)"
                />
              </div>
              <div v-for="value in selected.evidence_refs" :key="value.id" class="card-row">
                <button
                  type="button"
                  class="card"
                  :title="value.source_sha1 ? `Pinned to source hash ${value.source_sha1.slice(0, 8)}` : undefined"
                  @click="openEvidence(value)"
                >
                  <span class="card-top">
                    <span class="card-id">{{ value.id }}</span>
                    <span v-if="anchorMoved(value)" class="pill warn">Changed</span>
                  </span>
                  <span class="clamp">{{ evidenceKindLabel(value.source_kind) }} · {{ value.source_id }}</span>
                </button>
                <Button
                  class="remove-ev"
                  icon="aw-icon aw-icon-x"
                  text
                  rounded
                  severity="danger"
                  size="small"
                  aria-label="Remove evidence link"
                  @click="removeEvidence(value.id)"
                />
              </div>
              <p v-if="!selected.evidence_refs.length" class="none">No evidence anchored.</p>
            </section>

            <section class="provenance">
              <details>
                <summary>Where this came from</summary>
                <ProvenanceRail :key="selected.id" :workspaceId="workspace.id" :artifactRef="`finding:${selected.id}`" />
              </details>
              <p v-if="selected.agent_run_id" class="run-id aw-figure">Run {{ selected.agent_run_id }}</p>
            </section>
          </aside>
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
      <Popover ref="evidencePicker">
        <div class="picker evidence-picker">
          <button v-for="option in availableEvidence" :key="option.anchor.id" type="button" @click="addEvidence(option.anchor)">
            <i class="aw-icon aw-icon-plus" aria-hidden="true" />{{ option.label }}
          </button>
          <p v-if="!availableEvidence.length" class="none">Nothing further has been captured in fieldwork.</p>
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
    <Drawer
      v-model:visible="templateOpen"
      position="right"
      header="Finding template"
      :style="{ width: 'min(45rem, 96vw)' }"
    >
      <p class="template-note">
        The <code>##</code> headings below are the sections every finding must complete before it can
        be confirmed for formal reporting. Comments are guidance for the auditor and the agent, and
        never appear in a finding or the report.
      </p>
      <Textarea v-if="template" v-model="template.markdown" rows="24" spellcheck="false" class="template-editor" />
      <div class="template-foot">
        <Button label="Restore default" severity="secondary" text size="small" @click="saveTemplate(true)" />
        <Button label="Save override" icon="aw-icon aw-icon-save" size="small" @click="saveTemplate(false)" />
      </div>
    </Drawer>
  </div>
</template>

<style scoped>
.findings { display: flex; flex-direction: column; gap: .75rem; min-width: 0; max-width: 100%; min-height: 0; height: 100%; }

.head-copy { display: flex; align-items: baseline; flex-wrap: wrap; gap: .25rem .75rem; min-width: 0; }
.head-sub { color: var(--aw-muted); font-size: var(--aw-text-xs); font-variant-numeric: tabular-nums; }
.grow { flex: 1; }

.consolidation-bar {
  display: flex; align-items: center; gap: .625rem; flex-wrap: wrap;
  padding: .45rem .75rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  font-size: var(--aw-text-sm);
}
.consolidation-bar[data-tone='warn'] {
  border-color: var(--aw-warn-line);
  background: color-mix(in srgb, var(--aw-warn-soft) 70%, var(--aw-panel));
}
.consolidation-bar .bar-icon { flex: none; color: var(--aw-accent); font-size: var(--aw-text-sm); }
.consolidation-bar[data-tone='warn'] .bar-icon { color: var(--aw-warn-ink); }
.bar-copy { display: flex; align-items: baseline; flex-wrap: wrap; gap: .15rem .5rem; min-width: 0; }
.bar-copy strong { color: var(--aw-ink-strong); font-weight: 600; }
.consolidation-bar[data-tone='warn'] .bar-copy strong { color: var(--aw-warn-ink); }
.bar-detail { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }

.layout { display: grid; grid-template-columns: 18.75rem minmax(0, 1fr); gap: .875rem; flex: 1; min-height: 12rem; }

.list-panel { display: flex; flex-direction: column; min-width: 0; overflow: hidden; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.list-head { display: flex; flex-direction: column; gap: .5rem; padding: .625rem .75rem; border-bottom: 1px solid var(--aw-border); }
.list-head :deep(.p-iconfield), .list-head :deep(.p-inputtext) { width: 100%; }
.absorbed-toggle {
  align-self: flex-start; padding: 0; border: 0; background: none;
  color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.absorbed-note { display: inline-flex; align-items: center; gap: .3rem; flex-wrap: wrap; }
.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-weight: 600; cursor: pointer; }
.pill.lead { background: var(--aw-teal-soft); color: var(--aw-teal); margin-left: .5rem; }
.members { display: flex; flex-direction: column; gap: .4rem; }
.list-body { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-gutter: stable; }

.detail {
  display: flex; flex-direction: column; gap: 1rem;
  min-width: 0; max-width: 100%; min-height: 100%;
  padding: 1.125rem 1.375rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  container: master-detail-content / inline-size;
  overflow-y: auto;
}
/* The column scrolls; nothing in it is squeezed to fit the viewport. Without
   this the verdict bar — a flex child with no intrinsic minimum — collapsed to
   a 2px line under a long narrative. */
.detail > * { flex: none; }
.detail-head { display: flex; align-items: flex-start; gap: .75rem; min-width: 0; }
.detail-copy { display: flex; flex-direction: column; gap: .4rem; flex: 1; min-width: 0; }
.detail-meta { display: flex; align-items: center; flex-wrap: wrap; gap: .4rem .55rem; }

.sev-pill {
  display: inline-flex; align-items: center; gap: .3rem;
  padding: .1rem .5rem; border-radius: var(--aw-radius-pill);
  border: 1px solid var(--aw-border); background: var(--aw-raised);
  color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 700;
}
.sev-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.sev-pill[data-tone='critical'] { border-color: var(--aw-danger-line); background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.sev-pill[data-tone='high'] { border-color: var(--aw-danger-line); background: var(--aw-danger-soft); color: var(--aw-danger); }
.sev-pill[data-tone='medium'] { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.sev-pill[data-tone='low'] { border-color: var(--aw-low); background: var(--aw-low-soft); color: var(--aw-low-ink); }

.finding-id {
  color: var(--aw-muted); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); font-weight: 600;
}
.source-pill {
  display: inline-flex; align-items: center; gap: .25rem;
  padding: .1rem .45rem; border-radius: var(--aw-radius-pill);
  border: 1px solid var(--aw-border); background: var(--aw-raised);
  color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 600;
}
.source-pill .aw-icon { font-size: var(--aw-text-2xs); }
.source-pill[data-agent='true'] {
  border-color: var(--aw-accent-line); background: var(--aw-accent-soft); color: var(--aw-accent);
}
.created-at { color: var(--aw-muted); font-size: var(--aw-text-xs); }

.detail-title {
  margin: 0; color: var(--aw-ink-strong);
  font-size: var(--aw-text-xl); font-weight: var(--aw-weight-title);
  letter-spacing: -.015em; line-height: 1.25;
}
.head-edit { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; }
.title-field {
  flex: 1; min-width: 14rem;
  color: var(--aw-ink-strong); font-size: var(--aw-text-md); font-weight: 600;
}

.severity-select :deep(.p-select-label) { font-weight: 600; text-transform: capitalize; }
.severity-select[data-tone='critical'] { border-color: var(--aw-danger-line); color: var(--aw-danger-ink); }
.severity-select[data-tone='high'] { border-color: var(--aw-danger-line); color: var(--aw-danger); }
.severity-select[data-tone='medium'] { border-color: var(--aw-warn-line); color: var(--aw-warn-ink); }
.severity-select[data-tone='low'] { border-color: var(--aw-low); color: var(--aw-low-ink); }

.meta { color: var(--aw-muted); font-size: var(--aw-text-sm); font-weight: 500; }
[data-tone='bad'] { color: var(--aw-danger); }
[data-tone='warn'] { color: var(--aw-warn-ink); }

.body { display: grid; grid-template-columns: minmax(0, 1fr) 20rem; gap: 1.375rem; min-width: 0; }
.main { display: flex; flex-direction: column; gap: 1.25rem; min-width: 0; }
.section-head { display: flex; align-items: center; justify-content: space-between; gap: .5rem; min-height: 1.75rem; }
.section-head h3 { margin: 0; }

.narrative-editor { display: flex; flex-direction: column; gap: .6rem; }
.narrative-editor :deep(.markdown-editor) { min-height: 24rem; }
.cause-flag { display: flex; align-items: center; gap: .4rem; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.response-editor { width: 100%; font-size: var(--aw-text-sm); }
.response {
  margin: 0; padding: .625rem .75rem;
  border-radius: var(--aw-radius-control); background: var(--aw-raised);
  color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.5; white-space: pre-wrap;
}
.response.none, .none { color: var(--aw-muted); }
.none { margin: 0; font-size: var(--aw-text-sm); }

.rail {
  display: flex; flex-direction: column; gap: 1rem; min-width: 0;
  padding: .875rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: color-mix(in srgb, var(--aw-raised) 45%, var(--aw-panel));
  align-self: start;
}
.rail-heading {
  margin: 0; padding-bottom: .45rem; border-bottom: 1px solid var(--aw-border);
  color: var(--aw-ink-strong); font-size: var(--aw-text-xs); font-weight: 700;
  text-transform: uppercase; letter-spacing: .04em;
}
.rail section { display: flex; flex-direction: column; gap: .4rem; min-width: 0; }
.trace-step .section-head h3 { display: inline-flex; align-items: center; gap: .4rem; }
.step-num {
  display: inline-grid; place-items: center; flex: none;
  width: 1.1rem; height: 1.1rem; border-radius: 50%;
  background: var(--aw-teal-soft); color: var(--aw-teal-strong);
  font-family: var(--aw-font-mono); font-size: var(--aw-text-2xs); font-weight: 700;
}
.card {
  display: flex; flex-direction: column; gap: .25rem;
  width: 100%; min-width: 0;
  padding: .55rem .65rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel); color: var(--aw-ink);
  font: inherit; font-size: var(--aw-text-sm); text-align: left; cursor: pointer;
  transition: border-color .12s ease, background-color .12s ease;
}
.card:hover { border-color: var(--aw-teal-line); background: var(--aw-teal-soft); }
.card:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }
.card-top { display: flex; align-items: center; justify-content: space-between; gap: .4rem; flex-wrap: wrap; }
.card-id { display: inline-flex; align-items: center; gap: .3rem; color: var(--aw-teal-strong); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); font-weight: 700; }
.card-tag {
  max-width: 10rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  padding: .05rem .4rem; border-radius: var(--aw-radius-pill);
  background: var(--aw-raised); color: var(--aw-ink-soft);
  font-size: var(--aw-text-2xs); font-weight: 600;
}
.card-badges { display: inline-flex; align-items: center; gap: .3rem; flex-wrap: wrap; }
.engine-pill {
  padding: .05rem .4rem; border-radius: var(--aw-radius-pill);
  border: 1px solid var(--aw-border); background: var(--aw-raised); color: var(--aw-ink-soft);
  font-size: var(--aw-text-2xs); font-weight: 600; white-space: nowrap;
}
.engine-pill[data-engine='data-tests'] {
  border-color: var(--aw-teal-line); background: var(--aw-teal-soft); color: var(--aw-teal-strong);
}
.card-row { display: flex; align-items: flex-start; gap: .2rem; }
.card-row .card { flex: 1; }
.remove-ev { opacity: .45; transition: opacity .12s ease; }
.card-row:hover .remove-ev, .remove-ev:focus-visible { opacity: 1; }
/* A member with nothing to open: the same card, without the affordance. */
.card.static { cursor: default; }
.card.static:hover { border-color: var(--aw-border); background: var(--aw-panel); }
.clamp { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; overflow: hidden; color: var(--aw-ink-soft); line-height: 1.4; }
.pill {
  flex: none; padding: .05rem .4rem;
  border-radius: var(--aw-radius-pill);
  font-size: var(--aw-text-2xs); font-weight: 700;
}
.pill.warn { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }

.missing {
  display: flex; flex-direction: column; align-items: flex-start; gap: .5rem;
  padding: .625rem .75rem;
  border: 1px dashed var(--aw-danger-line); border-radius: var(--aw-radius-control);
  background: var(--aw-danger-soft);
}
.missing p { margin: 0; color: var(--aw-danger-ink); font-size: var(--aw-text-sm); line-height: 1.45; }

.provenance summary { color: var(--aw-teal); font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer; }
.provenance :deep(.provenance-rail) { margin-top: .5rem; }
.run-id { margin: .4rem 0 0; color: var(--aw-muted); font-size: var(--aw-text-xs); font-family: var(--aw-font-mono); }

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

.template-note { margin: 0 0 .6rem; color: var(--aw-muted); font-size: var(--aw-text-sm); line-height: 1.5; }
.template-editor { width: 100%; font-family: var(--aw-font-mono); font-size: var(--aw-text-sm); }
.template-foot { display: flex; justify-content: flex-end; gap: .5rem; margin-top: .75rem; }

@container workspace-panel (max-width: 60rem) {
  .layout { grid-template-columns: minmax(0, 1fr); }
  .list-body { max-height: 18rem; }
}
@container master-detail-content (max-width: 46rem) {
  .body { grid-template-columns: minmax(0, 1fr); }
}
</style>
