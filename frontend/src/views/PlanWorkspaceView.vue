<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Select from 'primevue/select'
import Tag from 'primevue/tag'
import type { MenuItem } from 'primevue/menuitem'

import { api } from '../api'
import { useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import { sentenceCase } from '../format'
import UiOverflowMenu from '../components/ui/UiOverflowMenu.vue'
import AssistantPanel from '../components/agent/AssistantPanel.vue'
import { planDate } from '../components/plan/planFormat'
import type { WorkspaceSummary } from '../types'
import type {
  PlanAssessment,
  PlanAssessmentListItem,
  PlanChangeEntry,
  PlanDashboard,
  PlanImportPreview,
  PlanMethodologyPayload,
  PlanScenarioComparison,
} from '../planTypes'
import PlanMethodologyPanel from '../components/plan/PlanMethodologyPanel.vue'
import PlanGridPanel from '../components/plan/PlanGridPanel.vue'
import PlanDriversPanel from '../components/plan/PlanDriversPanel.vue'
import PlanLinesPanel from '../components/plan/PlanLinesPanel.vue'
import PlanChangesPanel from '../components/plan/PlanChangesPanel.vue'

const props = defineProps<{ id: string }>()
const router = useRouter()
const toast = useToast()
const confirm = useConfirm()

type PlanTab = 'grid' | 'drivers' | 'plan' | 'methodology' | 'changes'

interface PlanWorkspaceDoc {
  id: string
  title: string
  source?: string
  pages?: number
  text_state?: string
}

const activeTab = ref<PlanTab>('grid')
const workspace = ref<WorkspaceSummary | null>(null)
const workspaceDocs = ref<PlanWorkspaceDoc[]>([])
const agent = computed(() => useAgentRun(props.id))
const assistantOpen = computed(() => agent.value.state.panelMode !== 'closed')
const pageCovered = computed(() => agent.value.state.panelMode === 'expanded')
const assistantAttention = computed(() => {
  if (agent.value.state.childAttention) return true
  const status = agent.value.state.run?.status ?? ''
  return status === 'awaiting_approval' || status === 'awaiting_input' || status === 'failed'
})
const assistantLive = computed(() => agent.value.isActive.value)
const hasShellActions = ref(false)

// Documents dialog
const showDocuments = ref(false)
const uploadingDocs = ref(false)
const deletingDocId = ref<string | null>(null)
const docFileInput = ref<HTMLInputElement | null>(null)
const methPayload = ref<PlanMethodologyPayload>({
  methodology: null,
  effective_weights: [],
  versions: [],
})
const assessments = ref<PlanAssessmentListItem[]>([])
const selectedYear = ref<number | null>(null)
const assessment = ref<PlanAssessment | null>(null)
const dashboard = ref<PlanDashboard | null>(null)
const scenarios = ref<PlanScenarioComparison[]>([])
const changes = ref<PlanChangeEntry[]>([])
const loading = ref(true)

// New year / carry forward dialog
const showNewYear = ref(false)
const newYear = ref<number>(new Date().getFullYear())
const newAsOf = ref('')
const carryFromYear = ref<number | null>(null)
const creatingYear = ref(false)

// Approve (lock) confirmation
const showApprove = ref(false)
const approving = ref(false)

// The year is approved by locking it: scores freeze and the plan as it stands
// becomes the baseline later amendments are measured against. It is the page's
// one next step, so it is the one filled button, and it is not offered while
// the methodology is open, where saving a version is the step.
const canApprove = computed(
  () => Boolean(assessment.value && !assessment.value.locked && activeTab.value !== 'methodology'),
)

// Unlock dialog
const showUnlock = ref(false)
const unlockReason = ref('')
const unlocking = ref(false)

// Methodology upgrade dialog
const showUpgrade = ref(false)
const upgradePreview = ref<{
  from_version: number
  to_version: number
  problems: Array<{ unit_id: string; message: string }>
  moved_count: number
  moved_units: Array<{
    unit_id: string
    name: string
    before: { score: number | null; final_rating: string | null; coverage: string }
    after: { score: number | null; final_rating: string | null; coverage: string }
  }>
} | null>(null)
const upgrading = ref(false)

// Import dialog
const showImport = ref(false)
const importFile = ref<File | null>(null)
const importPreview = ref<PlanImportPreview | null>(null)
const importLoading = ref(false)
const importCommitting = ref(false)

const yearOptions = computed(() =>
  assessments.value.map(a => ({
    label: a.locked ? `${a.year} (Locked)` : String(a.year),
    value: a.year,
  })),
)

const carryOptions = computed(() => [
  { label: 'Start empty', value: null },
  ...assessments.value.map(a => ({ label: `Carry forward from ${a.year}`, value: a.year })),
])

function defaultTabForStage(
  meth: PlanMethodologyPayload['methodology'],
  assess: PlanAssessment | null,
): PlanTab {
  if (!meth) return 'methodology'
  if (!assess || assess.units.length === 0) return 'grid'
  const hasScoredUnit = assess.units.some(u => u.in_scope && u.final_rating !== null)
  if (!hasScoredUnit) return 'grid'
  return 'plan'
}

const topbarMenuItems = computed<MenuItem[]>(() => {
  const items: MenuItem[] = []
  if (methPayload.value.methodology) {
    items.push({
      label: 'New assessment year',
      icon: 'aw-icon aw-icon-plus',
      command: () => openNewYearDialog(),
    })
  }
  items.push({
    label: 'Download blank template (.xlsx)',
    icon: 'aw-icon aw-icon-file-spreadsheet',
    command: () => downloadTemplate(),
  })
  if (methPayload.value.methodology) {
    items.push({
      label: assessment.value ? `Export ${assessment.value.year} (.xlsx)` : 'Export methodology (.xlsx)',
      icon: 'aw-icon aw-icon-download',
      command: () => exportWorkbook(),
    })
  }
  if (assessment.value && assessment.value.locked) {
    items.push({
      label: `Unlock ${assessment.value.year} assessment`,
      icon: 'aw-icon aw-icon-lock-open',
      command: () => { showUnlock.value = true },
    })
  }
  return items
})

async function loadWorkspace() {
  loading.value = true
  try {
    const [ws, meth, list, docsRes] = await Promise.all([
      api.get<WorkspaceSummary>(`/api/workspaces/${props.id}`),
      api.get<PlanMethodologyPayload>(`/api/plan/${props.id}/methodology`),
      api.get<{ assessments: PlanAssessmentListItem[] }>(`/api/plan/${props.id}/assessments`),
      api.get<{ items: Array<{ id: string; title?: string; source?: string; source_filename?: string; pages?: number; text_state?: string }> }>(
        `/api/workspaces/${props.id}/documents`,
      ).catch(() => ({ items: [] })),
    ])
    workspace.value = ws
    workspaceDocs.value = (docsRes.items || []).map(d => ({
      id: d.id,
      title: d.title || d.source || d.source_filename || d.id,
      source: d.source || d.source_filename,
      pages: d.pages,
      text_state: d.text_state,
    }))
    methPayload.value = meth
    assessments.value = list.assessments

    if (!meth.methodology) {
      selectedYear.value = null
      assessment.value = null
      dashboard.value = null
      activeTab.value = 'methodology'
    } else if (list.assessments.length > 0) {
      const keep = selectedYear.value && list.assessments.some(a => a.year === selectedYear.value)
        ? selectedYear.value
        : list.assessments[0].year
      selectedYear.value = keep
      await loadAssessment(keep)
      activeTab.value = defaultTabForStage(meth.methodology, assessment.value)
    } else {
      selectedYear.value = null
      assessment.value = null
      dashboard.value = null
      activeTab.value = 'grid'
    }
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Failed to load audit plan', detail: String(error), life: 5000 })
  } finally {
    loading.value = false
  }
}

async function loadAssessment(year: number) {
  try {
    const [data, sc, ch, dash] = await Promise.all([
      api.get<PlanAssessment>(`/api/plan/${props.id}/assessments/${year}`),
      api.get<{ scenarios: PlanScenarioComparison[] }>(`/api/plan/${props.id}/assessments/${year}/scenarios`),
      api.get<{ changes: PlanChangeEntry[] }>(`/api/plan/${props.id}/assessments/${year}/changes`),
      api.get<PlanDashboard>(`/api/plan/${props.id}/assessments/${year}/dashboard`).catch(() => null),
    ])
    assessment.value = data
    scenarios.value = sc.scenarios
    changes.value = ch.changes
    dashboard.value = dash
  } catch (error) {
    toast.add({ severity: 'error', summary: `Failed to load ${year}`, detail: String(error), life: 5000 })
  }
}

async function loadDocuments() {
  const docsRes = await api.get<{ items: Array<{ id: string; title?: string; source?: string; source_filename?: string; pages?: number; text_state?: string }> }>(
    `/api/workspaces/${props.id}/documents`,
  ).catch(() => ({ items: [] }))
  workspaceDocs.value = (docsRes.items || []).map(d => ({
    id: d.id,
    title: d.title || d.source || d.source_filename || d.id,
    source: d.source || d.source_filename,
    pages: d.pages,
    text_state: d.text_state,
  }))
}

async function onDocumentsPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  uploadingDocs.value = true
  try {
    await api.upload(`/api/workspaces/${props.id}/documents`, files)
    await loadDocuments()
    agent.value.invalidateWorkspace()
    toast.add({
      severity: 'success',
      summary: `Uploaded ${files.length} document${files.length === 1 ? '' : 's'}`,
      life: 3000,
    })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Document upload failed', detail: String(error), life: 5000 })
  } finally {
    uploadingDocs.value = false
  }
}

function deleteDocument(doc: PlanWorkspaceDoc) {
  confirm.require({
    header: 'Remove document',
    message: `Remove "${doc.title}"? Drivers that cite it will keep a reference to a document that is gone.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Remove', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      deletingDocId.value = doc.id
      try {
        await api.del(`/api/workspaces/${props.id}/documents/${doc.id}`)
        await useAssistantChat(props.id).removeDocument(doc.id)
        await loadDocuments()
        agent.value.invalidateWorkspace()
        toast.add({ severity: 'info', summary: 'Document removed', life: 2500 })
      } catch (error) {
        toast.add({ severity: 'error', summary: 'Could not remove document', detail: String(error), life: 5000 })
      } finally {
        deletingDocId.value = null
      }
    },
  })
}

async function refreshAll() {
  const [meth, list] = await Promise.all([
    api.get<PlanMethodologyPayload>(`/api/plan/${props.id}/methodology`),
    api.get<{ assessments: PlanAssessmentListItem[] }>(`/api/plan/${props.id}/assessments`),
    loadDocuments(),
  ])
  methPayload.value = meth
  assessments.value = list.assessments
  if (selectedYear.value && list.assessments.some(a => a.year === selectedYear.value)) {
    await loadAssessment(selectedYear.value)
  } else if (list.assessments.length > 0) {
    selectedYear.value = list.assessments[0].year
    await loadAssessment(selectedYear.value)
  }
}

function onAssessmentUpdated(updated: PlanAssessment) {
  assessment.value = updated
  void refreshSideData(updated.year)
}

function onDashboardUpdated(updated: PlanDashboard) {
  dashboard.value = updated
  if (selectedYear.value) {
    void loadAssessment(selectedYear.value)
  }
}

async function refreshSideData(year: number) {
  const [list, sc, ch, dash] = await Promise.all([
    api.get<{ assessments: PlanAssessmentListItem[] }>(`/api/plan/${props.id}/assessments`),
    api.get<{ scenarios: PlanScenarioComparison[] }>(`/api/plan/${props.id}/assessments/${year}/scenarios`),
    api.get<{ changes: PlanChangeEntry[] }>(`/api/plan/${props.id}/assessments/${year}/changes`),
    api.get<PlanDashboard>(`/api/plan/${props.id}/assessments/${year}/dashboard`).catch(() => null),
  ])
  assessments.value = list.assessments
  scenarios.value = sc.scenarios
  changes.value = ch.changes
  dashboard.value = dash
}

function openNewYearDialog() {
  const latest = assessments.value[0]?.year
  newYear.value = latest ? latest + 1 : new Date().getFullYear()
  carryFromYear.value = latest ?? null
  newAsOf.value = ''
  showNewYear.value = true
}

async function createYear() {
  creatingYear.value = true
  try {
    const created = await api.post<PlanAssessment>(`/api/plan/${props.id}/assessments`, {
      year: newYear.value,
      as_of: newAsOf.value,
      carry_forward_from: carryFromYear.value,
    })
    showNewYear.value = false
    selectedYear.value = created.year
    assessment.value = created
    activeTab.value = 'grid'
    await refreshSideData(created.year)
    toast.add({
      severity: 'success',
      summary: carryFromYear.value ? `Carried ${carryFromYear.value} forward into ${created.year}` : `Created ${created.year} assessment`,
      life: 3000,
    })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not create year', detail: String(error), life: 5000 })
  } finally {
    creatingYear.value = false
  }
}

async function lockYear() {
  if (!selectedYear.value) return
  approving.value = true
  try {
    const updated = await api.post<PlanAssessment>(`/api/plan/${props.id}/assessments/${selectedYear.value}/lock`, {})
    onAssessmentUpdated(updated)
    showApprove.value = false
    toast.add({ severity: 'success', summary: `${selectedYear.value} plan approved and locked`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not approve the plan', detail: String(error), life: 5000 })
  } finally {
    approving.value = false
  }
}

async function unlockYear() {
  if (!selectedYear.value || !unlockReason.value.trim()) return
  unlocking.value = true
  try {
    const updated = await api.post<PlanAssessment>(`/api/plan/${props.id}/assessments/${selectedYear.value}/unlock`, {
      reason: unlockReason.value.trim(),
    })
    showUnlock.value = false
    unlockReason.value = ''
    onAssessmentUpdated(updated)
    toast.add({ severity: 'info', summary: `${selectedYear.value} unlocked`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Unlock failed', detail: String(error), life: 5000 })
  } finally {
    unlocking.value = false
  }
}

async function openUpgradePreview() {
  if (!selectedYear.value) return
  try {
    upgradePreview.value = await api.post(`/api/plan/${props.id}/assessments/${selectedYear.value}/methodology-upgrade/preview`, {})
    showUpgrade.value = true
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Preview failed', detail: String(error), life: 5000 })
  }
}

async function applyUpgrade() {
  if (!selectedYear.value) return
  upgrading.value = true
  try {
    const updated = await api.post<PlanAssessment>(`/api/plan/${props.id}/assessments/${selectedYear.value}/methodology-upgrade/apply`, {
      reason: 'Upgraded to latest methodology version',
    })
    showUpgrade.value = false
    onAssessmentUpdated(updated)
    toast.add({ severity: 'success', summary: `Upgraded to methodology v${updated.methodology_version}`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Upgrade failed', detail: String(error), life: 5000 })
  } finally {
    upgrading.value = false
  }
}

function openImportDialog() {
  importFile.value = null
  importPreview.value = null
  showImport.value = true
}

async function onImportFileChosen(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  importFile.value = file
  importPreview.value = null
  if (!file) return
  importLoading.value = true
  try {
    importPreview.value = await api.uploadOne<PlanImportPreview>(
      `/api/plan/${props.id}/import/preview`,
      file,
      selectedYear.value ? { target_year: String(selectedYear.value) } : {},
    )
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Import preview failed', detail: String(error), life: 5000 })
  } finally {
    importLoading.value = false
  }
}

async function commitImport() {
  if (!importFile.value) return
  importCommitting.value = true
  try {
    const result = await api.uploadOne<{
      ok: boolean
      assessment: PlanAssessment | null
    }>(
      `/api/plan/${props.id}/import/commit`,
      importFile.value,
      selectedYear.value ? { target_year: String(selectedYear.value) } : {},
    )
    showImport.value = false
    if (result.assessment) {
      selectedYear.value = result.assessment.year
      activeTab.value = 'grid'
    }
    await refreshAll()
    toast.add({ severity: 'success', summary: 'Workbook imported', life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Import commit failed', detail: String(error), life: 5000 })
  } finally {
    importCommitting.value = false
  }
}

async function downloadTemplate() {
  try {
    const query = selectedYear.value ? `?year=${selectedYear.value}` : ''
    await api.downloadGet(
      `/api/plan/${props.id}/template${query}`,
      `${workspace.value?.name || 'audit-plan'}-template.xlsx`,
    )
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Template download failed', detail: String(error), life: 5000 })
  }
}

async function exportWorkbook() {
  try {
    if (selectedYear.value) {
      await api.downloadGet(
        `/api/plan/${props.id}/assessments/${selectedYear.value}/export`,
        `${workspace.value?.name || 'audit-plan'}-${selectedYear.value}.xlsx`,
      )
    } else if (methPayload.value.methodology) {
      await api.downloadGet(
        `/api/plan/${props.id}/methodology/export`,
        `${workspace.value?.name || 'audit-plan'}-methodology.xlsx`,
      )
    }
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Export failed', detail: String(error), life: 5000 })
  }
}

let unsubscribeInvalidation: (() => void) | null = null

function subscribeInvalidation() {
  unsubscribeInvalidation?.()
  unsubscribeInvalidation = agent.value.onWorkspaceInvalidated(() => {
    void refreshAll()
  })
}

watch(selectedYear, year => {
  if (year !== null) void loadAssessment(year)
})

watch(() => props.id, () => {
  selectedYear.value = null
  subscribeInvalidation()
  void loadWorkspace()
})

onMounted(() => {
  hasShellActions.value = typeof document !== 'undefined' && Boolean(document.querySelector('#shell-actions'))
  subscribeInvalidation()
  void loadWorkspace()
})

onUnmounted(() => {
  unsubscribeInvalidation?.()
})
</script>

<template>
  <div class="plan-workspace-page">
    <Teleport to="#shell-actions" :disabled="!hasShellActions">
      <Button
        v-if="hasShellActions"
        :label="assistantAttention ? 'Assistant · needs you' : assistantLive ? 'Assistant · working' : 'Assistant'"
        icon="aw-icon aw-icon-sparkles"
        size="small"
        class="assistant-toggle"
        :class="{ on: assistantOpen, attention: assistantAttention }"
        :aria-pressed="assistantOpen"
        aria-label="Assistant"
        :title="assistantOpen ? 'Close the assistant' : 'Open the assistant'"
        @click="agent.togglePanel()"
      />
    </Teleport>

    <div class="plan-workspace-stage">
      <div class="plan-scroll" :inert="pageCovered">
        <div class="plan-page">
          <div class="plan-topbar">
            <div class="plan-topbar__left">
              <Button
                icon="aw-icon aw-icon-arrow-left"
                severity="secondary"
                text
                aria-label="Back to home"
                @click="router.push('/')"
              />
              <div>
                <div class="plan-title-row">
                  <h1>{{ workspace?.name || 'Audit plan' }}</h1>
                  <span
                    v-if="assessment?.locked"
                    class="approved-state"
                    :title="assessment.locked_by ? `Locked by ${assessment.locked_by}` : undefined"
                  >
                    <i class="aw-icon aw-icon-lock" aria-hidden="true" />
                    Approved{{ assessment.locked_at ? ` ${planDate(assessment.locked_at)}` : '' }}
                  </span>
                </div>
                <p v-if="workspace?.description" class="plan-sub">{{ workspace.description }}</p>
              </div>
            </div>

            <div class="plan-topbar__actions">
              <Select
                v-if="yearOptions.length"
                v-model="selectedYear"
                :options="yearOptions"
                option-label="label"
                option-value="value"
                placeholder="Select year"
                size="small"
                class="year-select"
              />
              <Button
                v-if="methPayload.methodology && !yearOptions.length"
                label="New year"
                icon="aw-icon aw-icon-plus"
                size="small"
                @click="openNewYearDialog"
              />
              <Button
                :label="workspaceDocs.length ? `Documents (${workspaceDocs.length})` : 'Documents'"
                icon="aw-icon aw-icon-file-text"
                size="small"
                severity="secondary"
                outlined
                @click="showDocuments = true"
              />
              <Button
                label="Import .xlsx"
                icon="aw-icon aw-icon-upload"
                size="small"
                severity="secondary"
                outlined
                @click="openImportDialog"
              />
              <Button
                v-if="!hasShellActions"
                :label="assistantAttention ? 'Assistant · needs you' : assistantLive ? 'Assistant · working' : 'Assistant'"
                icon="aw-icon aw-icon-sparkles"
                size="small"
                severity="secondary"
                outlined
                :aria-pressed="assistantOpen"
                @click="agent.togglePanel()"
              />
              <UiOverflowMenu :items="topbarMenuItems" tooltip="More plan actions" />
              <Button
                v-if="canApprove"
                :label="`Approve ${assessment!.year} plan`"
                icon="aw-icon aw-icon-lock"
                size="small"
                @click="showApprove = true"
              />
            </div>
          </div>

    <Message
      v-if="assessment && assessment.methodology_outdated"
      severity="warn"
      class="upgrade-banner"
    >
      <div class="upgrade-banner__row">
        <span>
          This {{ assessment.year }} assessment is scored under methodology
          <strong>v{{ assessment.methodology_version }}</strong> (latest is
          <strong>v{{ assessment.latest_methodology_version }}</strong>).
        </span>
        <Button
          v-if="!assessment.locked"
          label="Preview upgrade"
          size="small"
          severity="secondary"
          outlined
          @click="openUpgradePreview"
        />
      </div>
    </Message>

    <div class="plan-tabs">
      <button
        type="button"
        data-tab="plan"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'plan' }"
        @click="activeTab = 'plan'"
      >
        Plan
        <span v-if="dashboard" class="tab-count">
          {{ dashboard.headline.completed_total }}/{{ dashboard.headline.planned_lines }}
        </span>
        <span v-else-if="assessment" class="tab-count">{{ assessment.summary.planned_lines }}</span>
      </button>
      <button
        type="button"
        data-tab="grid"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'grid' }"
        @click="activeTab = 'grid'"
      >
        Assessment
        <span v-if="assessment?.summary.in_scope_units" class="tab-count">{{ assessment.summary.in_scope_units }}</span>
      </button>
      <button
        type="button"
        data-tab="drivers"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'drivers' }"
        @click="activeTab = 'drivers'"
      >
        Top-down
        <span v-if="assessment?.drivers?.length" class="tab-count">{{ assessment.drivers.length }}</span>
      </button>
      <button
        type="button"
        data-tab="methodology"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'methodology' }"
        @click="activeTab = 'methodology'"
      >
        Methodology
        <span v-if="methPayload.methodology?.version" class="tab-count">v{{ methPayload.methodology.version }}</span>
      </button>
      <button
        type="button"
        data-tab="changes"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'changes' }"
        @click="activeTab = 'changes'"
      >
        Changes
        <span v-if="changes.length" class="tab-count">{{ changes.length }}</span>
      </button>
    </div>

    <div v-if="loading" class="plan-loading">Loading…</div>

    <div v-else class="plan-body">
      <PlanMethodologyPanel
        v-if="activeTab === 'methodology'"
        :workspace-id="id"
        :payload="methPayload"
        @saved="refreshAll"
      />

      <template v-else-if="!methPayload.methodology">
        <div class="plan-placeholder">
          <h3>Configure a methodology first</h3>
          <p>Define your factor groups, factors, score formula, rating bands, and coverage cycle (or download and fill in the Excel template).</p>
          <div class="plan-placeholder__actions">
            <Button label="Go to Methodology" @click="activeTab = 'methodology'" />
            <Button label="Download template (.xlsx)" icon="aw-icon aw-icon-download" severity="secondary" outlined @click="downloadTemplate" />
            <Button label="Import .xlsx" icon="aw-icon aw-icon-upload" severity="secondary" outlined @click="openImportDialog" />
          </div>
        </div>
      </template>

      <template v-else-if="!assessment">
        <div class="plan-placeholder">
          <h3>Create your first assessment year</h3>
          <p>Start a yearly risk assessment under methodology v{{ methPayload.methodology.version }}, or download the template and import an Excel workbook.</p>
          <div class="plan-placeholder__actions">
            <Button label="New year" icon="aw-icon aw-icon-plus" @click="openNewYearDialog" />
            <Button label="Download template (.xlsx)" icon="aw-icon aw-icon-download" severity="secondary" outlined @click="downloadTemplate" />
            <Button label="Import .xlsx" icon="aw-icon aw-icon-upload" severity="secondary" outlined @click="openImportDialog" />
          </div>
        </div>
      </template>

      <PlanGridPanel
        v-else-if="activeTab === 'grid'"
        :workspace-id="id"
        :assessment="assessment"
        @updated="onAssessmentUpdated"
      />

      <PlanDriversPanel
        v-else-if="activeTab === 'drivers'"
        :workspace-id="id"
        :assessment="assessment"
        :documents="workspaceDocs"
        @updated="onAssessmentUpdated"
      />

      <PlanLinesPanel
        v-else-if="activeTab === 'plan'"
        :workspace-id="id"
        :assessment="assessment"
        :dashboard="dashboard"
        :scenarios="scenarios"
        @updated="onAssessmentUpdated"
        @dashboard-updated="onDashboardUpdated"
      />

      <PlanChangesPanel
        v-else-if="activeTab === 'changes'"
        :changes="changes"
        :assessment="assessment"
        :dashboard="dashboard"
      />
    </div>

    <!-- New year / carry-forward dialog -->
    <Dialog v-model:visible="showNewYear" header="Start a new assessment year" modal :style="{ width: '26rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Assessment year</span>
          <InputNumber v-model="newYear" :use-grouping="false" :min="1900" :max="2200" />
        </label>
        <label class="field-label">
          <span>Source</span>
          <Select
            v-model="carryFromYear"
            :options="carryOptions"
            option-label="label"
            option-value="value"
          />
        </label>
        <label class="field-label">
          <span>As-of date / label (optional)</span>
          <InputText v-model="newAsOf" placeholder="e.g. 2026-12-15" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showNewYear = false" />
        <Button label="Create year" :loading="creatingYear" @click="createYear" />
      </template>
    </Dialog>

    <!-- Approve (lock) dialog -->
    <Dialog
      v-model:visible="showApprove"
      :header="`Approve the ${assessment?.year ?? ''} plan`"
      modal
      :style="{ width: '28rem' }"
    >
      <div class="dialog-form">
        <p class="dialog-hint">
          Approving locks the {{ assessment?.year }} assessment. Scores and ratings freeze, and the plan as it stands
          ({{ assessment?.summary.planned_lines ?? 0 }} lines) becomes the approved baseline. Later changes to the plan
          are recorded as amendments against it.
        </p>
        <p class="dialog-hint">You can unlock the year again, with a reason that is kept in the change log.</p>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showApprove = false" />
        <Button label="Approve and lock" icon="aw-icon aw-icon-lock" :loading="approving" @click="lockYear" />
      </template>
    </Dialog>

    <!-- Unlock dialog -->
    <Dialog v-model:visible="showUnlock" header="Unlock approved assessment" modal :style="{ width: '26rem' }">
      <div class="dialog-form">
        <p class="dialog-hint">Unlocking is recorded in the change log. State why scores or units need to be edited.</p>
        <label class="field-label">
          <span>Reason</span>
          <InputText v-model="unlockReason" placeholder="e.g. Audit Committee requested rescoring" autofocus />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showUnlock = false" />
        <Button
          label="Unlock"
          severity="danger"
          outlined
          :loading="unlocking"
          :disabled="!unlockReason.trim()"
          @click="unlockYear"
        />
      </template>
    </Dialog>

    <!-- Upgrade methodology dialog -->
    <Dialog v-model:visible="showUpgrade" header="Upgrade methodology version" modal :style="{ width: '36rem' }">
      <div v-if="upgradePreview" class="dialog-form">
        <p>
          Moving <strong>{{ selectedYear }}</strong> from <strong>v{{ upgradePreview.from_version }}</strong>
          to <strong>v{{ upgradePreview.to_version }}</strong> moves
          <strong>{{ upgradePreview.moved_count }}</strong> unit{{ upgradePreview.moved_count === 1 ? '' : 's' }}.
        </p>
        <template v-if="upgradePreview.problems.length">
          <Message severity="error">
            {{ upgradePreview.problems.length }} score{{ upgradePreview.problems.length === 1 ? '' : 's' }}
            or override{{ upgradePreview.problems.length === 1 ? '' : 's' }} would break v{{ upgradePreview.to_version }}.
            Fix them before upgrading.
          </Message>
          <ul class="dialog-hint">
            <li v-for="(p, idx) in upgradePreview.problems" :key="idx">{{ p.message }}</li>
          </ul>
        </template>
        <table v-if="upgradePreview.moved_units.length" class="mini-table">
          <thead>
            <tr>
              <th>Unit</th>
              <th>Score</th>
              <th>Rating</th>
              <th>Coverage</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="u in upgradePreview.moved_units" :key="u.unit_id">
              <td>{{ u.name }}</td>
              <td>{{ u.before.score ?? '—' }} → {{ u.after.score ?? '—' }}</td>
              <td>{{ u.before.final_rating ?? '—' }} → {{ u.after.final_rating ?? '—' }}</td>
              <td>{{ u.before.coverage }} → {{ u.after.coverage }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showUpgrade = false" />
        <Button
          label="Apply upgrade"
          :loading="upgrading"
          :disabled="!!upgradePreview?.problems.length"
          @click="applyUpgrade"
        />
      </template>
    </Dialog>

    <!-- Import .xlsx dialog -->
    <Dialog v-model:visible="showImport" header="Import Excel workbook (.xlsx)" modal :style="{ width: '40rem' }">
      <div class="dialog-form">
        <p class="dialog-hint">
          Upload a template workbook (methodology sheets, assessment sheets, or both). Everything is validated and previewed before anything is written.
        </p>
        <div class="template-bar">
          <span>
            Need the format?
            <template v-if="methPayload.methodology">
              Download a blank template pre-configured with your saved methodology's factor columns.
            </template>
            <template v-else>
              Download a blank template with starter methodology sheets and instructions.
            </template>
          </span>
          <Button
            label="Download template (.xlsx)"
            icon="aw-icon aw-icon-download"
            size="small"
            severity="secondary"
            outlined
            @click="downloadTemplate"
          />
        </div>
        <input type="file" accept=".xlsx" @change="onImportFileChosen" />
        <div v-if="importLoading" class="dialog-hint">Validating workbook…</div>
        <template v-else-if="importPreview">
          <Message v-if="!importPreview.ok" severity="error">
            {{ importPreview.errors.length }} validation error(s) found. Fix them and re-upload.
          </Message>
          <table v-if="!importPreview.ok" class="mini-table">
            <thead>
              <tr>
                <th>Sheet</th>
                <th>Row</th>
                <th>Column</th>
                <th>Problem</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(err, idx) in importPreview.errors" :key="idx">
                <td>{{ err.sheet }}</td>
                <td>{{ err.row ?? '—' }}</td>
                <td>{{ err.column || '—' }}</td>
                <td>{{ err.message }}</td>
              </tr>
            </tbody>
          </table>

          <div v-else class="import-summary">
            <Message severity="success">
              Validation passed ({{ importPreview.recognized_sheets.join(', ') }}).
            </Message>
            <div v-if="importPreview.methodology_change" class="import-block">
              <strong>Methodology:</strong>
              {{ importPreview.methodology_change.action }} —
              {{ importPreview.methodology_change.name }}
              ({{ importPreview.methodology_change.group_count }} groups,
              {{ importPreview.methodology_change.factor_count }} factors)
            </div>
            <div v-if="importPreview.assessment_preview" class="import-block">
              <strong>Assessment {{ importPreview.assessment_preview.year }}:</strong>
              {{ importPreview.assessment_preview.action }} —
              +{{ importPreview.assessment_preview.units_added }} added,
              {{ importPreview.assessment_preview.units_updated }} updated,
              {{ importPreview.assessment_preview.history_rows }} history rows,
              {{ importPreview.assessment_preview.plan_lines_count }} manual plan lines.
            </div>
            <Message
              v-if="importPreview.assessment_preview
                && importPreview.assessment_preview.methodology_version_from !== null
                && importPreview.assessment_preview.methodology_version_from !== importPreview.assessment_preview.methodology_version_to"
              severity="warn"
            >
              This import moves {{ importPreview.assessment_preview.year }} from methodology
              v{{ importPreview.assessment_preview.methodology_version_from }} to
              v{{ importPreview.assessment_preview.methodology_version_to }}.
            </Message>
          </div>
        </template>
      </div>
      <template #footer>
        <Button label="Close" severity="secondary" outlined @click="showImport = false" />
        <Button
          label="Commit import"
          icon="aw-icon aw-icon-check"
          :loading="importCommitting"
          :disabled="!importPreview?.ok"
          @click="commitImport"
        />
      </template>
    </Dialog>

    <!-- Workspace documents dialog -->
    <Dialog v-model:visible="showDocuments" header="Plan documents" modal :style="{ width: '36rem' }">
      <div class="dialog-form">
        <p class="dialog-hint">
          Upload strategy decks, board packs, regulatory updates, or prior audit reports. Uploaded documents can be attached in the assistant or cited on top-down drivers.
        </p>
        <div class="docs-upload-bar">
          <input
            ref="docFileInput"
            type="file"
            multiple
            accept=".pdf,.docx,.doc,.xlsx,.xls,.csv,.txt,.md,.pptx"
            class="sr-only-input"
            @change="onDocumentsPicked"
          />
          <Button
            label="Upload documents"
            icon="aw-icon aw-icon-upload"
            size="small"
            :loading="uploadingDocs"
            @click="docFileInput?.click()"
          />
          <span class="dialog-hint">{{ workspaceDocs.length }} document{{ workspaceDocs.length === 1 ? '' : 's' }} uploaded</span>
        </div>

        <div v-if="workspaceDocs.length" class="docs-list">
          <div v-for="doc in workspaceDocs" :key="doc.id" class="doc-row">
            <i class="aw-icon aw-icon-file doc-row__icon" aria-hidden="true" />
            <div class="doc-row__info">
              <strong class="doc-row__title">{{ doc.title }}</strong>
              <span class="doc-row__meta">
                {{ doc.pages ? `${doc.pages} page${doc.pages === 1 ? '' : 's'}` : 'Document' }}
              </span>
            </div>
            <Tag
              v-if="doc.text_state"
              :value="sentenceCase(doc.text_state.replaceAll('_', ' '))"
              :severity="doc.text_state === 'extracted' ? 'success' : doc.text_state === 'failed' ? 'danger' : 'warn'"
            />
            <Button
              icon="aw-icon aw-icon-trash-2"
              size="small"
              severity="danger"
              text
              :aria-label="`Remove ${doc.title}`"
              :loading="deletingDocId === doc.id"
              @click="deleteDocument(doc)"
            />
          </div>
        </div>
        <p v-else class="docs-empty">No documents uploaded yet.</p>
      </div>
      <template #footer>
        <Button label="Close" severity="secondary" outlined @click="showDocuments = false" />
        <Button
          v-if="workspaceDocs.length"
          label="Open assistant"
          icon="aw-icon aw-icon-sparkles"
          severity="secondary"
          outlined
          @click="showDocuments = false; agent.openPanel()"
        />
      </template>
    </Dialog>
        </div>
      </div>
      <AssistantPanel v-if="workspace" :workspace="workspace" />
    </div>
  </div>
</template>

<style scoped>
.plan-workspace-page {
  flex: 1;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.plan-workspace-stage {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  align-items: stretch;
  overflow: hidden;
}

.plan-scroll {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
}

.plan-page {
  max-width: 1440px;
  width: 100%;
  margin: 0 auto;
  padding: 1rem 1.25rem 2rem;
}

.plan-topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.75rem;
  padding-bottom: 0.85rem;
  border-bottom: 1px solid var(--aw-border);
}

.plan-topbar__left {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.plan-title-row {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.plan-title-row h1 {
  margin: 0;
  font-size: var(--aw-text-xl);
}

.approved-state {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-sm);
  font-weight: 500;
}

.approved-state .aw-icon {
  color: var(--aw-muted);
}

.plan-sub {
  margin: 0.15rem 0 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

.plan-topbar__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}

.year-select {
  min-width: 8.5rem;
}

.upgrade-banner {
  margin-top: 0.75rem;
}

.upgrade-banner__row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  width: 100%;
}

.plan-tabs {
  display: flex;
  gap: 0.25rem;
  margin-top: 0.9rem;
  border-bottom: 1px solid var(--aw-border);
}

.plan-tab {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.55rem 0.9rem;
  border: none;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--aw-muted);
  font: inherit;
  font-size: var(--aw-text-sm);
  font-weight: 500;
  cursor: pointer;
}

.plan-tab:hover {
  color: var(--aw-ink);
}

.plan-tab--active {
  color: var(--aw-teal);
  border-bottom-color: var(--aw-teal);
}

.tab-count {
  padding: 0.05rem 0.4rem;
  border-radius: 999px;
  background: var(--aw-raised);
  font-size: var(--aw-text-xs);
}

.plan-loading {
  padding: 2rem;
  color: var(--aw-muted);
}

.plan-body {
  padding-top: 1rem;
}

.grid-stack {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.plan-placeholder {
  padding: 2rem;
  border: 1px dashed var(--aw-border);
  border-radius: var(--aw-radius-surface);
  text-align: center;
}

.plan-placeholder h3 {
  margin: 0 0 0.4rem;
}

.plan-placeholder p {
  margin: 0 0 1rem;
  color: var(--aw-muted);
}

.plan-placeholder__actions {
  display: flex;
  justify-content: center;
  gap: 0.5rem;
}

.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
}

.dialog-hint {
  margin: 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  font-size: var(--aw-text-sm);
  font-weight: 500;
}

.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-xs);
}

.mini-table th,
.mini-table td {
  padding: 0.35rem 0.5rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
}

.import-summary {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.import-block {
  font-size: var(--aw-text-sm);
}

.template-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.75rem;
  padding: 0.6rem 0.75rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-raised);
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.docs-upload-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
}

.sr-only-input {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}

.docs-list {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  max-height: 20rem;
  overflow-y: auto;
}

.doc-row {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 0.55rem 0.7rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
}

.doc-row__icon {
  color: var(--aw-teal);
  flex-shrink: 0;
}

.doc-row__info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 0.1rem;
}

.doc-row__title {
  font-size: var(--aw-text-sm);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-row__meta {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.docs-empty {
  margin: 0;
  padding: 1.5rem;
  border: 1px dashed var(--aw-border);
  border-radius: var(--aw-radius-control);
  text-align: center;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}
</style>
