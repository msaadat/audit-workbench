<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import MultiSelect from 'primevue/multiselect'
import Select from 'primevue/select'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type {
  AvailableEngagement,
  PlanAssessment,
  PlanDashboard,
  PlanDashboardLine,
  PlanDashboardOccurrence,
  PlanExecutionStatus,
  PlanScenarioComparison,
} from '../../planTypes'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
  dashboard: PlanDashboard | null
  scenarios: PlanScenarioComparison[]
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
  'dashboard-updated': [dashboard: PlanDashboard]
}>()

const router = useRouter()
const toast = useToast()

const ORIGIN_OPTIONS = [
  { label: 'Scope in unit(s)', value: 'scoped_in' },
  { label: 'Other engagement (regulatory / special / ad hoc)', value: 'other' },
]

const FREQ_OPTIONS = [
  { label: 'One-off', value: 'one_off' },
  { label: 'Monthly (12)', value: 'monthly' },
  { label: 'Quarterly (4)', value: 'quarterly' },
  { label: 'Semi-annual (2)', value: 'semi_annual' },
  { label: 'Custom count', value: 'custom' },
]

const STATUS_LABELS: Record<PlanExecutionStatus, string> = {
  not_started: 'Not started',
  planning: 'Planning',
  fieldwork: 'Fieldwork',
  reporting: 'Reporting',
  completed: 'Completed',
  completed_outside: 'Completed outside',
  deferred: 'Deferred',
  cancelled: 'Cancelled',
  inaccessible: 'No access',
}

// Filters
const statusFilter = ref<string>('all')
const ratingFilter = ref<string>('all')
const groupFilter = ref<string>('all')

// Add plan line dialog
const showAddLine = ref(false)
const lineForm = ref({
  origin: 'other' as 'scoped_in' | 'other',
  title: '',
  type: '',
  unit_ids: [] as string[],
  reason: '',
  frequency: 'one_off' as 'one_off' | 'monthly' | 'quarterly' | 'semi_annual' | 'custom',
  occurrence_count: 2 as number | null,
  due_days_after_period: null as number | null,
  entities: 1 as number | null,
  recurring: false,
  notes: '',
})
const savingLine = ref(false)

// Defer / Cancel reason dialog
const showReasonDialog = ref(false)
const reasonDialogTitle = ref('')
const reasonText = ref('')
const reasonAction = ref<(() => Promise<void>) | null>(null)
const runningAction = ref(false)

// Start engagement dialog
const showStartDialog = ref(false)
const startTarget = ref<{ lineId: string; occurrenceId: string | null } | null>(null)
const startName = ref('')
const startDesc = ref('')
const startingEng = ref(false)

// Link existing engagement dialog
const showLinkDialog = ref(false)
const linkTarget = ref<{ lineId: string; occurrenceId: string | null; label: string } | null>(null)
const availableEngagements = ref<AvailableEngagement[]>([])
const selectedEngId = ref<string | null>(null)
const loadingAvailable = ref(false)
const linkingEng = ref(false)

// Complete outside app dialog
const showOutsideDialog = ref(false)
const outsideTarget = ref<{ lineId: string; occurrenceId: string | null; label: string } | null>(null)
const outsideOpinion = ref('')
const outsideReason = ref('')
const savingOutside = ref(false)

// Normalized lines: prefer live dashboard lines, fall back to assessment lines
const dashboardLines = computed<PlanDashboardLine[]>(() => {
  if (props.dashboard) return props.dashboard.plan_lines
  return props.assessment.plan_lines.map(l => ({
    ...l,
    business_groups: [],
    execution_status: (l.status === 'cancelled' ? 'cancelled' : 'not_started') as PlanExecutionStatus,
    progress_summary: null,
    occurrences: l.occurrences.map(o => ({
      ...o,
      execution_status: (o.status === 'cancelled' ? 'cancelled' : 'not_started') as PlanExecutionStatus,
      linked_workspace_id: o.linked_workspace_id || null,
      linked_workspace_name: null,
      audit_rating: null,
      overdue: false,
      status_note: null,
      outside_opinion: null,
      outside_reason: null,
      deleted_note: null,
    })),
    occurrences_total: l.occurrences.length,
    occurrences_completed: 0,
    occurrences_overdue: 0,
    linked_workspace_id: null,
    linked_workspace_name: null,
    audit_rating: null,
    overdue: false,
    status_note: null,
    outside_opinion: null,
    outside_reason: null,
    deleted_note: null,
  }))
})

const statusFilterOptions = computed(() => [
  { label: 'All statuses', value: 'all' },
  { label: 'Not started', value: 'not_started' },
  { label: 'Planning', value: 'planning' },
  { label: 'Fieldwork', value: 'fieldwork' },
  { label: 'Reporting', value: 'reporting' },
  { label: 'Completed', value: 'completed_any' },
  { label: 'Cancelled', value: 'cancelled' },
])

const ratingFilterOptions = computed(() => [
  { label: 'All ratings', value: 'all' },
  ...props.assessment.methodology.ratings.map(r => ({ label: `${r.id} — ${r.label}`, value: r.id })),
  { label: 'Unrated', value: 'unrated' },
])

const groupFilterOptions = computed(() => {
  const groups = new Set<string>()
  for (const line of dashboardLines.value) {
    for (const bg of line.business_groups) groups.add(bg)
  }
  return [
    { label: 'All business groups', value: 'all' },
    ...[...groups].sort().map(g => ({ label: g, value: g })),
  ]
})

const filteredLines = computed(() =>
  dashboardLines.value.filter(line => {
    if (statusFilter.value === 'completed_any') {
      if (line.execution_status !== 'completed' && line.execution_status !== 'completed_outside') return false
    } else if (statusFilter.value !== 'all' && line.execution_status !== statusFilter.value) {
      return false
    }
    if (ratingFilter.value === 'unrated') {
      if (line.rating !== null) return false
    } else if (ratingFilter.value !== 'all' && line.rating !== ratingFilter.value) {
      return false
    }
    if (groupFilter.value !== 'all' && !line.business_groups.includes(groupFilter.value)) {
      return false
    }
    return true
  }),
)

const unitOptions = computed(() =>
  props.assessment.units
    .filter(u => u.in_scope)
    .map(u => ({ label: `${u.name} (${u.business_group || 'Unassigned'})`, value: u.id })),
)

const lineTypeOptions = computed(() =>
  props.assessment.methodology.plan_line_types.length
    ? props.assessment.methodology.plan_line_types
    : ['Risk-based', 'Regulatory', 'Special', 'Ad hoc'],
)

// N/A is always offered: some engagements (a certification, a special review)
// issue no rating. The backend accepts it beside any methodology's scale.
const opinionOptions = computed(() => [
  ...(props.assessment.methodology.opinions.length
    ? props.assessment.methodology.opinions
    : ['Satisfactory', 'Fair', 'Marginal', 'Unsatisfactory']),
  'N/A',
])

function openAddLine() {
  lineForm.value = {
    origin: 'other',
    title: '',
    type: lineTypeOptions.value[0] || 'Risk-based',
    unit_ids: [],
    reason: '',
    frequency: 'one_off',
    occurrence_count: 2,
    due_days_after_period: null,
    entities: 1,
    recurring: false,
    notes: '',
  }
  showAddLine.value = true
}

async function submitPlanLine() {
  savingLine.value = true
  try {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines`,
      lineForm.value,
    )
    showAddLine.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not add plan line', detail: String(error), life: 5000 })
  } finally {
    savingLine.value = false
  }
}

function promptReason(title: string, fn: (reason: string) => Promise<void>) {
  reasonDialogTitle.value = title
  reasonText.value = ''
  reasonAction.value = () => fn(reasonText.value.trim())
  showReasonDialog.value = true
}

async function confirmReasonAction() {
  if (!reasonAction.value || !reasonText.value.trim()) return
  runningAction.value = true
  try {
    await reasonAction.value()
    showReasonDialog.value = false
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Action failed', detail: String(error), life: 5000 })
  } finally {
    runningAction.value = false
  }
}

function deferDueLine(line: PlanDashboardLine) {
  promptReason(`Defer "${line.title}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/defer`,
      { engagement: line.title, reason },
    )
    emit('updated', updated)
  })
}

async function removeDeferral(deferralId: string) {
  if (props.assessment.locked) {
    promptReason('Restore deferred line (post-approval amendment)', async reason => {
      const updated = await api.del<PlanAssessment>(
        `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/defer/${deferralId}?reason=${encodeURIComponent(reason)}`,
      )
      emit('updated', updated)
    })
    return
  }
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/defer/${deferralId}`,
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not remove deferral', detail: String(error), life: 5000 })
  }
}

function cancelLine(line: PlanDashboardLine) {
  promptReason(`Cancel "${line.title}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${line.id}/cancel`,
      { reason },
    )
    emit('updated', updated)
  })
}

function cancelOccurrence(line: PlanDashboardLine, occ: PlanDashboardOccurrence) {
  if (occ.execution_status === 'cancelled') return
  promptReason(`Cancel occurrence "${occ.label}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${line.id}/occurrences/${encodeURIComponent(occ.id)}/cancel`,
      { reason },
    )
    emit('updated', updated)
  })
}

async function activateScenario(scenarioId: string) {
  if (props.assessment.locked) return
  try {
    const updated = await api.put<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/scenarios/${encodeURIComponent(scenarioId)}/activate`,
      {},
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not switch scenario', detail: String(error), life: 5000 })
  }
}

// --- Phase 5: Start / Link / Unlink / Complete outside ---
function openStartEngagement(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  startTarget.value = { lineId: line.id, occurrenceId: occ ? occ.id : null }
  startName.value = occ ? occ.label : `${line.title} ${props.assessment.year}`
  startDesc.value = ''
  showStartDialog.value = true
}

async function submitStartEngagement() {
  if (!startTarget.value || !startName.value.trim()) return
  startingEng.value = true
  try {
    const res = await api.post<{ workspace: { id: string; name: string }; dashboard: PlanDashboard }>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(startTarget.value.lineId)}/start-engagement`,
      {
        name: startName.value.trim(),
        description: startDesc.value.trim() || undefined,
        occurrence_id: startTarget.value.occurrenceId || undefined,
      },
    )
    showStartDialog.value = false
    emit('dashboard-updated', res.dashboard)
    toast.add({ severity: 'success', summary: `Started "${res.workspace.name}"`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not start engagement', detail: String(error), life: 5000 })
  } finally {
    startingEng.value = false
  }
}

async function openLinkEngagement(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  linkTarget.value = {
    lineId: line.id,
    occurrenceId: occ ? occ.id : null,
    label: occ ? occ.label : line.title,
  }
  selectedEngId.value = null
  showLinkDialog.value = true
  loadingAvailable.value = true
  try {
    const res = await api.get<{ engagements: AvailableEngagement[] }>(
      `/api/plan/${props.workspaceId}/available-engagements`,
    )
    availableEngagements.value = res.engagements || []
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not load audit workspaces', detail: String(error), life: 5000 })
  } finally {
    loadingAvailable.value = false
  }
}

async function submitLinkEngagement() {
  if (!linkTarget.value || !selectedEngId.value) return
  linkingEng.value = true
  try {
    const res = await api.post<{ dashboard: PlanDashboard }>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(linkTarget.value.lineId)}/link-engagement`,
      {
        workspace_id: selectedEngId.value,
        occurrence_id: linkTarget.value.occurrenceId || undefined,
      },
    )
    showLinkDialog.value = false
    emit('dashboard-updated', res.dashboard)
    toast.add({ severity: 'success', summary: 'Engagement linked', life: 2500 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not link engagement', detail: String(error), life: 5000 })
  } finally {
    linkingEng.value = false
  }
}

async function unlinkEngagement(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  const qs = occ ? `?occurrence_id=${encodeURIComponent(occ.id)}` : ''
  try {
    const dash = await api.del<PlanDashboard>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(line.id)}/link-engagement${qs}`,
    )
    emit('dashboard-updated', dash)
    toast.add({ severity: 'info', summary: 'Engagement unlinked', life: 2500 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not unlink engagement', detail: String(error), life: 5000 })
  }
}

function openCompleteOutside(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  outsideTarget.value = {
    lineId: line.id,
    occurrenceId: occ ? occ.id : null,
    label: occ ? occ.label : line.title,
  }
  outsideOpinion.value = opinionOptions.value[0] || 'Satisfactory'
  outsideReason.value = ''
  showOutsideDialog.value = true
}

async function submitCompleteOutside() {
  if (!outsideTarget.value || !outsideOpinion.value || !outsideReason.value.trim()) return
  savingOutside.value = true
  try {
    const dash = await api.post<PlanDashboard>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(outsideTarget.value.lineId)}/complete-outside`,
      {
        opinion: outsideOpinion.value,
        reason: outsideReason.value.trim(),
        occurrence_id: outsideTarget.value.occurrenceId || undefined,
      },
    )
    showOutsideDialog.value = false
    emit('dashboard-updated', dash)
    toast.add({ severity: 'success', summary: 'Marked completed outside the app', life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not mark completed', detail: String(error), life: 5000 })
  } finally {
    savingOutside.value = false
  }
}

function openAuditWorkspace(workspaceId: string) {
  void router.push(`/workspace/${workspaceId}`)
}

function originSeverity(origin: string): 'info' | 'warn' | 'secondary' {
  if (origin === 'due') return 'info'
  if (origin === 'scoped_in') return 'warn'
  return 'secondary'
}

function statusSeverity(status: PlanExecutionStatus): 'success' | 'info' | 'warn' | 'danger' | 'secondary' {
  if (status === 'completed' || status === 'completed_outside') return 'success'
  if (status === 'reporting' || status === 'fieldwork') return 'info'
  if (status === 'planning' || status === 'deferred') return 'warn'
  if (status === 'cancelled' || status === 'inaccessible') return 'danger'
  return 'secondary'
}

function statusLabel(status: PlanExecutionStatus): string {
  return STATUS_LABELS[status] || status
}
</script>

<template>
  <div class="plan-lines-panel">
    <!-- Headline dashboard strip -->
    <div class="summary-strip">
      <div class="stat-box">
        <span>Planned</span>
        <strong>{{ dashboard ? dashboard.headline.planned_lines : assessment.summary.planned_lines }}</strong>
      </div>
      <div class="stat-box">
        <span>Not started</span>
        <strong>{{ dashboard ? dashboard.headline.not_started : assessment.summary.planned_lines }}</strong>
      </div>
      <div class="stat-box">
        <span>Planning</span>
        <strong>{{ dashboard?.headline.planning ?? 0 }}</strong>
      </div>
      <div class="stat-box">
        <span>Fieldwork</span>
        <strong>{{ dashboard?.headline.fieldwork ?? 0 }}</strong>
      </div>
      <div class="stat-box">
        <span>Reporting</span>
        <strong>{{ dashboard?.headline.reporting ?? 0 }}</strong>
      </div>
      <div class="stat-box stat-box--done">
        <span>Completed</span>
        <strong>{{ dashboard?.headline.completed_total ?? 0 }}</strong>
      </div>
      <div class="stat-box">
        <span>Deferred</span>
        <strong>{{ dashboard ? dashboard.headline.deferred : assessment.summary.deferred_count }}</strong>
      </div>
      <div class="stat-box">
        <span>Cancelled</span>
        <strong>{{ dashboard ? dashboard.headline.cancelled : assessment.summary.cancelled_lines }}</strong>
      </div>
      <div v-if="(dashboard?.headline.overdue_occurrences ?? 0) > 0" class="stat-box stat-box--overdue">
        <span>Overdue</span>
        <strong>{{ dashboard?.headline.overdue_occurrences }}</strong>
      </div>
      <div v-if="assessment.approved_plan_snapshot" class="stat-box stat-box--approved">
        <span>Approved baseline</span>
        <strong>{{ assessment.approved_plan_snapshot.summary.planned_lines }} lines</strong>
      </div>
      <div class="spacer" />
      <Button label="Add to plan" icon="aw-icon aw-icon-plus" size="small" @click="openAddLine" />
    </div>

    <!-- Rating & Origin / Type breakdown -->
    <div v-if="dashboard" class="breakdown-grid">
      <section class="plan-card">
        <h3>Progress by risk rating</h3>
        <div class="split-list">
          <div v-for="row in dashboard.by_rating" :key="row.label" class="split-row">
            <strong>{{ row.rating ? `${row.rating} (${row.label})` : row.label }}</strong>
            <span>{{ row.completed }} / {{ row.total }} completed</span>
            <span class="muted">
              {{ row.in_progress }} active · {{ row.not_started }} not started
            </span>
          </div>
          <p v-if="dashboard.by_rating.length === 0" class="empty">No planned lines yet.</p>
        </div>
      </section>

      <section class="plan-card">
        <h3>Mix by origin &amp; type</h3>
        <div class="split-list">
          <div v-for="o in dashboard.by_origin" :key="o.origin" class="split-row">
            <strong>{{ o.label }}</strong>
            <span>{{ o.total }} ({{ Math.round(o.share * 100) }}%)</span>
            <span class="muted">{{ o.completed }} completed</span>
          </div>
          <div v-if="dashboard.by_type.length" class="type-chips">
            <Tag
              v-for="t in dashboard.by_type"
              :key="t.type"
              :value="`${t.type}: ${t.total} (${Math.round(t.share * 100)}%)`"
              severity="secondary"
            />
          </div>
        </div>
      </section>
    </div>

    <!-- Coverage scenarios comparison -->
    <section v-if="scenarios.length > 1" class="plan-card">
      <h3>Coverage scenarios</h3>
      <div class="scenario-row">
        <button
          v-for="sc in scenarios"
          :key="sc.id"
          type="button"
          class="scenario-chip"
          :class="{ 'scenario-chip--active': sc.active }"
          :disabled="assessment.locked"
          @click="activateScenario(sc.id)"
        >
          <div class="scenario-chip__head">
            <strong>{{ sc.name }}</strong>
            <Tag v-if="sc.active" value="Active" severity="info" />
          </div>
          <div class="scenario-chip__meta">
            {{ sc.planned_lines }} planned lines · {{ sc.due_units }} due units
          </div>
        </button>
      </div>
    </section>

    <!-- Plan lines table with filters & engagement actions -->
    <section class="plan-card">
      <div class="card-head">
        <h3>Audit plan lines ({{ filteredLines.length }} of {{ dashboardLines.length }})</h3>
        <div class="filter-bar">
          <Select v-model="statusFilter" :options="statusFilterOptions" option-label="label" option-value="value" size="small" />
          <Select v-model="ratingFilter" :options="ratingFilterOptions" option-label="label" option-value="value" size="small" />
          <Select
            v-if="groupFilterOptions.length > 1"
            v-model="groupFilter"
            :options="groupFilterOptions"
            option-label="label"
            option-value="value"
            size="small"
          />
        </div>
      </div>

      <table v-if="filteredLines.length" class="plan-table">
        <thead>
          <tr>
            <th>Engagement</th>
            <th>Origin / Type</th>
            <th>Rating</th>
            <th>Units</th>
            <th>Last audit</th>
            <th>Status</th>
            <th>Linked audit</th>
            <th class="actions-col">Actions</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="line in filteredLines" :key="line.id">
            <tr :class="{ 'row--cancelled': line.execution_status === 'cancelled' }">
              <td>
                <strong>{{ line.title }}</strong>
                <div v-if="line.reason" class="sub-note">{{ line.reason }}</div>
                <div v-if="line.deleted_note" class="sub-note sub-note--warn">{{ line.deleted_note }}</div>
                <div v-if="line.outside_reason" class="sub-note">
                  Completed outside: {{ line.outside_opinion }} — {{ line.outside_reason }}
                </div>
              </td>
              <td>
                <div class="origin-stack">
                  <Tag :value="line.origin.replace('_', ' ')" :severity="originSeverity(line.origin)" />
                  <span class="sub-note">{{ line.type }}</span>
                </div>
              </td>
              <td>
                <Tag v-if="line.rating" :value="line.rating" severity="secondary" />
                <span v-else class="muted">—</span>
              </td>
              <td>
                <span v-if="line.unit_names.length" :title="line.unit_names.join(', ')">
                  {{ line.unit_names.length }} unit{{ line.unit_names.length === 1 ? '' : 's' }}
                </span>
                <span v-else class="muted">Outside universe ({{ line.entities }})</span>
              </td>
              <td>{{ line.last_audit_year ?? '—' }}</td>
              <td>
                <div class="status-cell">
                  <Tag
                    :value="statusLabel(line.execution_status)"
                    :severity="statusSeverity(line.execution_status)"
                  />
                  <span v-if="line.audit_rating" class="rating-pill">{{ line.audit_rating }}</span>
                  <span v-if="line.progress_summary" class="sub-note">{{ line.progress_summary }}</span>
                  <span v-if="line.execution_status === 'inaccessible' && line.status_note" class="sub-note sub-note--warn">
                    {{ line.status_note }}
                  </span>
                </div>
              </td>
              <td>
                <template v-if="line.frequency === 'one_off'">
                  <Button
                    v-if="line.linked_workspace_id"
                    :label="line.linked_workspace_name || 'Open engagement'"
                    icon="aw-icon aw-icon-arrow-up-right"
                    size="small"
                    text
                    @click="openAuditWorkspace(line.linked_workspace_id)"
                  />
                  <span v-else class="muted">—</span>
                </template>
                <span v-else class="muted">Per occurrence below</span>
              </td>
              <td class="actions-cell">
                <template v-if="line.frequency === 'one_off' && line.execution_status !== 'cancelled'">
                  <Button
                    v-if="!line.linked_workspace_id && line.execution_status !== 'completed_outside'"
                    label="Start"
                    icon="aw-icon aw-icon-play"
                    size="small"
                    outlined
                    severity="secondary"
                    @click="openStartEngagement(line)"
                  />
                  <Button
                    v-if="!line.linked_workspace_id && line.execution_status !== 'completed_outside'"
                    icon="aw-icon aw-icon-link"
                    size="small"
                    text
                    severity="secondary"
                    title="Link existing audit workspace"
                    @click="openLinkEngagement(line)"
                  />
                  <Button
                    v-if="!line.linked_workspace_id && line.execution_status !== 'completed_outside'"
                    icon="aw-icon aw-icon-check"
                    size="small"
                    text
                    severity="secondary"
                    title="Mark completed outside the app"
                    @click="openCompleteOutside(line)"
                  />
                  <Button
                    v-if="line.linked_workspace_id"
                    icon="aw-icon aw-icon-unlink"
                    size="small"
                    text
                    severity="secondary"
                    title="Unlink engagement"
                    @click="unlinkEngagement(line)"
                  />
                </template>
                <Button
                  v-if="line.origin === 'due' && line.execution_status !== 'cancelled'"
                  label="Defer"
                  size="small"
                  text
                  severity="secondary"
                  @click="deferDueLine(line)"
                />
                <Button
                  v-else-if="line.origin !== 'due' && line.execution_status !== 'cancelled'"
                  label="Cancel"
                  size="small"
                  text
                  severity="danger"
                  @click="cancelLine(line)"
                />
              </td>
            </tr>

            <!-- Occurrence period strip for frequency-based lines -->
            <tr v-if="line.occurrences.length" class="occ-row">
              <td colspan="8">
                <div class="occ-strip">
                  <div
                    v-for="occ in line.occurrences"
                    :key="occ.id"
                    class="occ-chip"
                    :class="[
                      `occ-chip--${occ.execution_status}`,
                      { 'occ-chip--overdue': occ.overdue },
                    ]"
                  >
                    <div class="occ-chip__top">
                      <strong>{{ occ.label }}</strong>
                      <Tag
                        :value="occ.overdue ? 'Overdue' : statusLabel(occ.execution_status)"
                        :severity="occ.overdue ? 'danger' : statusSeverity(occ.execution_status)"
                      />
                    </div>
                    <div v-if="occ.due_date || occ.audit_rating" class="occ-chip__meta">
                      <span v-if="occ.due_date">Due {{ occ.due_date }}</span>
                      <span v-if="occ.audit_rating">· {{ occ.audit_rating }}</span>
                    </div>
                    <div v-if="occ.deleted_note" class="sub-note sub-note--warn">{{ occ.deleted_note }}</div>
                    <div v-if="occ.execution_status !== 'cancelled'" class="occ-chip__actions">
                      <Button
                        v-if="occ.linked_workspace_id"
                        label="Open"
                        icon="aw-icon aw-icon-arrow-up-right"
                        size="small"
                        text
                        @click="openAuditWorkspace(occ.linked_workspace_id)"
                      />
                      <Button
                        v-else-if="occ.execution_status !== 'completed_outside'"
                        label="Start"
                        icon="aw-icon aw-icon-play"
                        size="small"
                        text
                        severity="secondary"
                        @click="openStartEngagement(line, occ)"
                      />
                      <Button
                        v-if="!occ.linked_workspace_id && occ.execution_status !== 'completed_outside'"
                        icon="aw-icon aw-icon-link"
                        size="small"
                        text
                        severity="secondary"
                        title="Link existing audit"
                        @click="openLinkEngagement(line, occ)"
                      />
                      <Button
                        v-if="!occ.linked_workspace_id && occ.execution_status !== 'completed_outside'"
                        icon="aw-icon aw-icon-check"
                        size="small"
                        text
                        severity="secondary"
                        title="Mark completed outside the app"
                        @click="openCompleteOutside(line, occ)"
                      />
                      <Button
                        icon="aw-icon aw-icon-x"
                        size="small"
                        text
                        severity="danger"
                        title="Cancel occurrence"
                        @click="cancelOccurrence(line, occ)"
                      />
                    </div>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
      <p v-else class="empty">No plan lines match the current filter.</p>
    </section>

    <!-- Coverage & Heat list by business group -->
    <section v-if="dashboard && dashboard.heat_list.length" class="plan-card">
      <div class="card-head">
        <h3>Universe coverage &amp; heat list</h3>
        <div class="cov-pills">
          <Tag :value="`Planned: ${dashboard.coverage.planned ?? 0}`" severity="info" />
          <Tag :value="`Covered last year: ${dashboard.coverage.covered_last_year ?? 0}`" severity="secondary" />
          <Tag :value="`Subsequent: ${dashboard.coverage.subsequent ?? 0}`" severity="secondary" />
        </div>
      </div>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Business group</th>
            <th>Units</th>
            <th v-for="r in assessment.methodology.ratings" :key="r.id">{{ r.id }}</th>
            <th>Planned</th>
            <th>Completed</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in dashboard.heat_list" :key="row.business_group">
            <td><strong>{{ row.business_group }}</strong></td>
            <td>{{ row.total }}</td>
            <td v-for="r in assessment.methodology.ratings" :key="r.id">
              {{ row.rating_counts[r.id] ?? 0 }}
            </td>
            <td>{{ row.planned }}</td>
            <td>{{ row.completed_units }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Completed ratings beside risk ratings -->
    <section v-if="dashboard && dashboard.completed_vs_risk.length" class="plan-card">
      <h3>Completed engagement ratings vs risk rating</h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Unit</th>
            <th>Business group</th>
            <th>Engagement</th>
            <th>Risk rating</th>
            <th>Audit opinion</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in dashboard.completed_vs_risk" :key="`${row.line_id}-${row.unit_id}`">
            <td><strong>{{ row.unit_name }}</strong></td>
            <td>{{ row.business_group }}</td>
            <td>{{ row.engagement }}</td>
            <td><Tag :value="row.risk_rating || '—'" severity="secondary" /></td>
            <td><Tag :value="row.audit_opinion" severity="success" /></td>
            <td>
              <Tag
                v-if="row.contrast === 'high_risk_satisfactory'"
                value="High risk → Satisfactory"
                severity="info"
              />
              <Tag
                v-else-if="row.contrast === 'low_risk_unsatisfactory'"
                value="Low risk → Unsatisfactory"
                severity="danger"
              />
              <span v-else class="muted">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Deferred due lines -->
    <section v-if="assessment.deferrals.length" class="plan-card">
      <h3>Deferred due lines ({{ assessment.deferrals.length }})</h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Engagement / Unit</th>
            <th>Rating</th>
            <th>Reason</th>
            <th>By</th>
            <th class="actions-col">Actions</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="def in assessment.deferrals" :key="def.id">
            <td><strong>{{ def.engagement || def.unit_names.join(', ') || def.unit_id }}</strong></td>
            <td><Tag v-if="def.rating" :value="def.rating" severity="secondary" /><span v-else>—</span></td>
            <td>{{ def.reason }}</td>
            <td>{{ def.created_by || '—' }}</td>
            <td class="actions-cell">
              <Button label="Restore" size="small" text severity="secondary" @click="removeDeferral(def.id)" />
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Post-approval amendments -->
    <section v-if="assessment.amendments.length" class="plan-card">
      <h3>Post-approval amendments ({{ assessment.amendments.length }})</h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>When</th>
            <th>Action</th>
            <th>Target</th>
            <th>Reason</th>
            <th>By</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="am in assessment.amendments" :key="am.id">
            <td>{{ am.at }}</td>
            <td><Tag :value="am.action" severity="warn" /></td>
            <td>{{ am.target_title || am.target_id }}</td>
            <td>{{ am.reason }}</td>
            <td>{{ am.actor }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Add plan line dialog -->
    <Dialog v-model:visible="showAddLine" header="Add to plan" modal :style="{ width: '32rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Origin</span>
          <Select v-model="lineForm.origin" :options="ORIGIN_OPTIONS" option-label="label" option-value="value" />
        </label>
        <label class="field-label">
          <span>Engagement title</span>
          <InputText v-model="lineForm.title" placeholder="e.g. Outsourcing Review" />
        </label>
        <label class="field-label">
          <span>Line type</span>
          <Select v-model="lineForm.type" :options="lineTypeOptions" />
        </label>
        <label class="field-label">
          <span>{{ lineForm.origin === 'scoped_in' ? 'Units to scope in (required)' : 'Covered units (optional)' }}</span>
          <MultiSelect
            v-model="lineForm.unit_ids"
            :options="unitOptions"
            option-label="label"
            option-value="value"
            filter
            placeholder="Select units"
          />
        </label>
        <label class="field-label">
          <span>Reason</span>
          <Textarea v-model="lineForm.reason" rows="2" placeholder="Why is this engagement in the plan?" />
        </label>
        <div class="form-row">
          <label class="field-label">
            <span>Frequency</span>
            <Select v-model="lineForm.frequency" :options="FREQ_OPTIONS" option-label="label" option-value="value" />
          </label>
          <label v-if="lineForm.frequency === 'custom'" class="field-label">
            <span>Occurrences</span>
            <InputNumber v-model="lineForm.occurrence_count" :min="1" :max="52" />
          </label>
          <label v-if="lineForm.frequency !== 'one_off'" class="field-label">
            <span>Due days after period</span>
            <InputNumber v-model="lineForm.due_days_after_period" :min="0" :max="365" />
          </label>
          <label v-if="lineForm.frequency === 'one_off' && lineForm.unit_ids.length === 0" class="field-label">
            <span>Entities count</span>
            <InputNumber v-model="lineForm.entities" :min="1" />
          </label>
        </div>
        <label class="check-label">
          <Checkbox v-model="lineForm.recurring" binary />
          <span>Recurring (carry forward into next year)</span>
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showAddLine = false" />
        <Button label="Add line" icon="aw-icon aw-icon-plus" :loading="savingLine" @click="submitPlanLine" />
      </template>
    </Dialog>

    <!-- Start engagement dialog -->
    <Dialog v-model:visible="showStartDialog" header="Start engagement" modal :style="{ width: '28rem' }">
      <div class="dialog-form">
        <p class="dialog-hint">
          Creates a new audit workspace and files a read-only snapshot of the covered units, scores, and top-down drivers.
        </p>
        <label class="field-label">
          <span>Audit workspace name</span>
          <InputText v-model="startName" autofocus />
        </label>
        <label class="field-label">
          <span>Description (optional)</span>
          <Textarea v-model="startDesc" rows="2" placeholder="Leave blank to use default plan reference" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showStartDialog = false" />
        <Button
          label="Start engagement"
          icon="aw-icon aw-icon-play"
          :loading="startingEng"
          :disabled="!startName.trim()"
          @click="submitStartEngagement"
        />
      </template>
    </Dialog>

    <!-- Link existing engagement dialog -->
    <Dialog
      v-model:visible="showLinkDialog"
      :header="`Link existing engagement — ${linkTarget?.label || ''}`"
      modal
      :style="{ width: '28rem' }"
    >
      <div class="dialog-form">
        <p class="dialog-hint">
          Links an existing audit workspace to this plan item and files the read-only risk assessment extract in it.
        </p>
        <label class="field-label">
          <span>Audit workspace</span>
          <Select
            v-model="selectedEngId"
            :options="availableEngagements"
            option-label="name"
            option-value="id"
            filter
            :loading="loadingAvailable"
            placeholder="Select an audit workspace"
          />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showLinkDialog = false" />
        <Button
          label="Link"
          icon="aw-icon aw-icon-link"
          :loading="linkingEng"
          :disabled="!selectedEngId"
          @click="submitLinkEngagement"
        />
      </template>
    </Dialog>

    <!-- Complete outside app dialog -->
    <Dialog
      v-model:visible="showOutsideDialog"
      :header="`Mark completed outside app — ${outsideTarget?.label || ''}`"
      modal
      :style="{ width: '28rem' }"
    >
      <div class="dialog-form">
        <p class="dialog-hint">
          Records completion for an engagement performed outside this app and writes the opinion into each covered unit's audit history.
        </p>
        <label class="field-label">
          <span>Audit opinion</span>
          <Select v-model="outsideOpinion" :options="opinionOptions" />
        </label>
        <label class="field-label">
          <span>Reason / reference</span>
          <Textarea v-model="outsideReason" rows="3" placeholder="e.g. Co-sourced review report issued 2026-08-14" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showOutsideDialog = false" />
        <Button
          label="Record completion"
          icon="aw-icon aw-icon-check"
          :loading="savingOutside"
          :disabled="!outsideOpinion || !outsideReason.trim()"
          @click="submitCompleteOutside"
        />
      </template>
    </Dialog>

    <!-- Reason dialog (defer / cancel) -->
    <Dialog v-model:visible="showReasonDialog" :header="reasonDialogTitle" modal :style="{ width: '26rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Reason (required)</span>
          <Textarea v-model="reasonText" rows="3" placeholder="State the reason for the Audit Committee record" autofocus />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showReasonDialog = false" />
        <Button
          label="Confirm"
          :loading="runningAction"
          :disabled="!reasonText.trim()"
          @click="confirmReasonAction"
        />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.plan-lines-panel {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}
.summary-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.65rem;
}
.stat-box {
  background: var(--aw-surface-raised, #fff);
  border: 1px solid var(--aw-border);
  border-radius: 6px;
  padding: 0.45rem 0.75rem;
  display: flex;
  flex-direction: column;
  min-width: 5.5rem;
}
.stat-box span {
  font-size: 0.72rem;
  color: var(--aw-text-muted);
}
.stat-box strong {
  font-size: 1.05rem;
}
.stat-box--done {
  border-color: var(--p-green-300, #86efac);
}
.stat-box--overdue {
  border-color: var(--p-red-300, #fca5a5);
}
.stat-box--approved {
  border-color: var(--p-primary-300);
}
.spacer {
  flex: 1;
}
.breakdown-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(18rem, 1fr));
  gap: 0.85rem;
}
.plan-card {
  background: var(--aw-surface-raised, #fff);
  border: 1px solid var(--aw-border);
  border-radius: 8px;
  padding: 0.9rem 1rem;
}
.plan-card h3 {
  margin: 0 0 0.65rem;
  font-size: 0.95rem;
}
.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.65rem;
  margin-bottom: 0.65rem;
}
.card-head h3 {
  margin: 0;
}
.filter-bar,
.cov-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
}
.split-list {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
}
.split-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 0.5rem;
  font-size: 0.85rem;
  padding-bottom: 0.35rem;
  border-bottom: 1px solid var(--aw-border);
}
.split-row:last-child {
  border-bottom: none;
  padding-bottom: 0;
}
.type-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  padding-top: 0.25rem;
}
.scenario-row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.65rem;
}
.scenario-chip {
  text-align: left;
  background: var(--aw-surface, #f8fafc);
  border: 1px solid var(--aw-border);
  border-radius: 6px;
  padding: 0.55rem 0.75rem;
  cursor: pointer;
}
.scenario-chip--active {
  border-color: var(--p-primary-500);
}
.scenario-chip__head {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.scenario-chip__meta {
  font-size: 0.78rem;
  color: var(--aw-text-muted);
  margin-top: 0.2rem;
}
.plan-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.85rem;
}
.plan-table th,
.plan-table td {
  text-align: left;
  padding: 0.45rem 0.55rem;
  border-bottom: 1px solid var(--aw-border);
  vertical-align: top;
}
.plan-table th {
  font-size: 0.76rem;
  color: var(--aw-text-muted);
  font-weight: 600;
}
.row--cancelled {
  opacity: 0.55;
}
.origin-stack,
.status-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.2rem;
}
.rating-pill {
  font-size: 0.76rem;
  font-weight: 600;
}
.sub-note {
  font-size: 0.76rem;
  color: var(--aw-text-muted);
}
.sub-note--warn {
  color: var(--p-orange-700, #c2410c);
}
.muted {
  color: var(--aw-text-muted);
}
.actions-col,
.actions-cell {
  white-space: nowrap;
  text-align: right;
}
.occ-row td {
  background: var(--aw-surface, #f8fafc);
  padding: 0.55rem 0.75rem;
}
.occ-strip {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(13.5rem, 1fr));
  gap: 0.5rem;
}
.occ-chip {
  background: var(--aw-surface-raised, #fff);
  border: 1px solid var(--aw-border);
  border-radius: 6px;
  padding: 0.45rem 0.6rem;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.78rem;
}
.occ-chip--completed,
.occ-chip--completed_outside {
  border-left: 3px solid var(--p-green-500, #22c55e);
}
.occ-chip--planning,
.occ-chip--fieldwork,
.occ-chip--reporting {
  border-left: 3px solid var(--p-blue-500, #3b82f6);
}
.occ-chip--overdue {
  border-left: 3px solid var(--p-red-500, #ef4444);
}
.occ-chip--cancelled {
  opacity: 0.55;
}
.occ-chip__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.35rem;
}
.occ-chip__meta {
  color: var(--aw-text-muted);
  font-size: 0.73rem;
}
.occ-chip__actions {
  display: flex;
  align-items: center;
  gap: 0.2rem;
  margin-top: 0.15rem;
}
.empty {
  color: var(--aw-text-muted);
  font-size: 0.85rem;
  margin: 0.3rem 0;
}
.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}
.dialog-hint {
  margin: 0;
  font-size: 0.82rem;
  color: var(--aw-text-muted);
}
.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.82rem;
}
.form-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
  gap: 0.65rem;
}
.check-label {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 0.84rem;
}
</style>
