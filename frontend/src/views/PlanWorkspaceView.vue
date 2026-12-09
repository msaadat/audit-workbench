<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Select from 'primevue/select'
import Tag from 'primevue/tag'

import { api } from '../api'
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
import PlanRevisionBox from '../components/plan/PlanRevisionBox.vue'
import PlanLinesPanel from '../components/plan/PlanLinesPanel.vue'
import PlanChangesPanel from '../components/plan/PlanChangesPanel.vue'

const props = defineProps<{ id: string }>()
const router = useRouter()
const toast = useToast()

type PlanTab = 'grid' | 'drivers' | 'plan' | 'methodology' | 'changes'

const activeTab = ref<PlanTab>('grid')
const workspace = ref<WorkspaceSummary | null>(null)
const workspaceDocs = ref<Array<{ id: string; title: string }>>([])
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

async function loadWorkspace() {
  loading.value = true
  try {
    const [ws, meth, list, docsRes] = await Promise.all([
      api.get<WorkspaceSummary>(`/api/workspaces/${props.id}`),
      api.get<PlanMethodologyPayload>(`/api/plan/${props.id}/methodology`),
      api.get<{ assessments: PlanAssessmentListItem[] }>(`/api/plan/${props.id}/assessments`),
      api.get<{ items: Array<{ id: string; title?: string; source_filename?: string }> }>(
        `/api/workspaces/${props.id}/documents`,
      ).catch(() => ({ items: [] })),
    ])
    workspace.value = ws
    workspaceDocs.value = (docsRes.items || []).map(d => ({
      id: d.id,
      title: d.title || d.source_filename || d.id,
    }))
    methPayload.value = meth
    assessments.value = list.assessments

    if (!meth.methodology) {
      activeTab.value = 'methodology'
      selectedYear.value = null
      assessment.value = null
    } else if (list.assessments.length > 0) {
      const keep = selectedYear.value && list.assessments.some(a => a.year === selectedYear.value)
        ? selectedYear.value
        : list.assessments[0].year
      selectedYear.value = keep
      await loadAssessment(keep)
    } else {
      selectedYear.value = null
      assessment.value = null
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

async function refreshAll() {
  const [meth, list] = await Promise.all([
    api.get<PlanMethodologyPayload>(`/api/plan/${props.id}/methodology`),
    api.get<{ assessments: PlanAssessmentListItem[] }>(`/api/plan/${props.id}/assessments`),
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
  try {
    const updated = await api.post<PlanAssessment>(`/api/plan/${props.id}/assessments/${selectedYear.value}/lock`, {})
    onAssessmentUpdated(updated)
    toast.add({ severity: 'success', summary: `${selectedYear.value} locked`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Lock failed', detail: String(error), life: 5000 })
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

watch(selectedYear, year => {
  if (year !== null) void loadAssessment(year)
})

watch(() => props.id, () => {
  selectedYear.value = null
  void loadWorkspace()
})

onMounted(loadWorkspace)
</script>

<template>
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
            <Tag v-if="assessment?.locked" value="Locked" severity="contrast" />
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
          class="year-select"
        />
        <Button
          label="New year"
          icon="aw-icon aw-icon-plus"
          size="small"
          :disabled="!methPayload.methodology"
          @click="openNewYearDialog"
        />
        <Button
          v-if="assessment && !assessment.locked"
          label="Lock year"
          icon="aw-icon aw-icon-lock"
          size="small"
          severity="secondary"
          outlined
          @click="lockYear"
        />
        <Button
          v-if="assessment && assessment.locked"
          label="Unlock"
          icon="aw-icon aw-icon-lock-open"
          size="small"
          severity="secondary"
          outlined
          @click="showUnlock = true"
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
          label="Export .xlsx"
          icon="aw-icon aw-icon-download"
          size="small"
          severity="secondary"
          outlined
          :disabled="!methPayload.methodology"
          @click="exportWorkbook"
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
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'grid' }"
        @click="activeTab = 'grid'"
      >
        Assessment grid
      </button>
      <button
        type="button"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'drivers' }"
        @click="activeTab = 'drivers'"
      >
        Top-down
        <span v-if="assessment?.drivers?.length" class="tab-count">{{ assessment.drivers.length }}</span>
      </button>
      <button
        type="button"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'plan' }"
        @click="activeTab = 'plan'"
      >
        Plan
        <span v-if="assessment" class="tab-count">{{ assessment.summary.planned_lines }}</span>
      </button>
      <button
        type="button"
        class="plan-tab"
        :class="{ 'plan-tab--active': activeTab === 'methodology' }"
        @click="activeTab = 'methodology'"
      >
        Methodology
        <span v-if="methPayload.methodology?.version" class="tab-count">v{{ methPayload.methodology.version }}</span>
      </button>
      <button
        type="button"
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

      <div v-else-if="activeTab === 'grid'" class="grid-stack">
        <PlanRevisionBox
          :workspace-id="id"
          :year="assessment.year"
          :locked="assessment.locked"
          :documents="workspaceDocs"
          @committed="refreshAll"
        />
        <PlanGridPanel
          :workspace-id="id"
          :assessment="assessment"
          @updated="onAssessmentUpdated"
        />
      </div>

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
  </div>
</template>

<style scoped>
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
  background: var(--aw-panel-alt, var(--aw-teal-soft));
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
  background: var(--aw-panel-alt, #f6f8fb);
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}
</style>
