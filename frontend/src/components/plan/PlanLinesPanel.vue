<script setup lang="ts">
import { computed, ref } from 'vue'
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
  PlanAssessment,
  PlanLine,
  PlanOccurrence,
  PlanScenarioComparison,
} from '../../planTypes'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
  scenarios: PlanScenarioComparison[]
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
}>()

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

// Defer / Cancel / Cancel-occurrence reason dialog
const showReasonDialog = ref(false)
const reasonDialogTitle = ref('')
const reasonText = ref('')
const reasonAction = ref<(() => Promise<void>) | null>(null)
const runningAction = ref(false)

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

function deferDueLine(line: PlanLine) {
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

function cancelLine(line: PlanLine) {
  promptReason(`Cancel "${line.title}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${line.id}/cancel`,
      { reason },
    )
    emit('updated', updated)
  })
}

function cancelOccurrence(line: PlanLine, occ: PlanOccurrence) {
  if (occ.status === 'cancelled') return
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

function originSeverity(origin: string): 'info' | 'warn' | 'secondary' {
  if (origin === 'due') return 'info'
  if (origin === 'scoped_in') return 'warn'
  return 'secondary'
}
</script>

<template>
  <div class="plan-lines-panel">
    <!-- Headline summary -->
    <div class="summary-strip">
      <div class="stat-box">
        <span>Planned lines</span>
        <strong>{{ assessment.summary.planned_lines }}</strong>
      </div>
      <div class="stat-box">
        <span>Due (risk-based)</span>
        <strong>{{ assessment.summary.due_lines }}</strong>
      </div>
      <div class="stat-box">
        <span>Scoped in</span>
        <strong>{{ assessment.summary.scoped_in_lines }}</strong>
      </div>
      <div class="stat-box">
        <span>Other</span>
        <strong>{{ assessment.summary.other_lines }}</strong>
      </div>
      <div class="stat-box">
        <span>Deferred</span>
        <strong>{{ assessment.summary.deferred_count }}</strong>
      </div>
      <div v-if="assessment.approved_plan_snapshot" class="stat-box stat-box--approved">
        <span>Approved baseline</span>
        <strong>{{ assessment.approved_plan_snapshot.summary.planned_lines }} lines</strong>
      </div>
      <div class="spacer" />
      <Button label="Add to plan" icon="aw-icon aw-icon-plus" size="small" @click="openAddLine" />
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
          <strong>{{ sc.name }}</strong>
          <span>{{ sc.due_units }} due units · {{ sc.planned_lines }} planned lines</span>
        </button>
      </div>
    </section>

    <!-- Main plan lines table -->
    <section class="plan-card">
      <h3>Annual audit plan — {{ assessment.year }}</h3>
      <div class="table-wrap">
        <table class="plan-table">
          <thead>
            <tr>
              <th>Origin</th>
              <th>Engagement</th>
              <th>Type</th>
              <th>Rating</th>
              <th>Units / Entities</th>
              <th>Last audit</th>
              <th>Frequency / Occurrences</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-if="!assessment.plan_lines.length">
              <td colspan="9" class="empty-row">
                No plan lines yet. Score units in the Assessment grid or click <strong>Add to plan</strong>.
              </td>
            </tr>
            <tr
              v-for="line in assessment.plan_lines"
              :key="line.id"
              :class="{ 'row--cancelled': line.status === 'cancelled' }"
            >
              <td><Tag :value="line.origin.replace('_', ' ')" :severity="originSeverity(line.origin)" /></td>
              <td>
                <div class="line-title">{{ line.title }}</div>
                <div v-if="line.reason" class="line-reason">{{ line.reason }}</div>
              </td>
              <td>{{ line.type }}</td>
              <td><Tag v-if="line.rating" :value="line.rating" severity="secondary" /><span v-else>—</span></td>
              <td>
                <template v-if="line.unit_names.length">
                  <strong>{{ line.unit_count }}</strong>:
                  <span class="unit-list">{{ line.unit_names.join(', ') }}</span>
                </template>
                <template v-else>{{ line.entities }}</template>
              </td>
              <td>{{ line.last_audit_year ?? '—' }}</td>
              <td>
                <template v-if="line.occurrences.length">
                  <div class="occ-strip">
                    <button
                      v-for="occ in line.occurrences"
                      :key="occ.id"
                      type="button"
                      class="occ-pill"
                      :class="{ 'occ-pill--cancelled': occ.status === 'cancelled' }"
                      :title="occ.status === 'cancelled' ? `Cancelled: ${occ.cancel_reason || ''}` : `${occ.label}${occ.due_date ? ` (due ${occ.due_date})` : ''} — click to cancel`"
                      @click="cancelOccurrence(line, occ)"
                    >
                      {{ occ.label.split('–').pop()?.trim() || occ.id }}
                    </button>
                  </div>
                </template>
                <span v-else>One-off</span>
              </td>
              <td>
                <Tag
                  :value="line.status"
                  :severity="line.status === 'cancelled' ? 'danger' : 'success'"
                />
              </td>
              <td class="actions-cell">
                <Button
                  v-if="line.origin === 'due'"
                  label="Defer"
                  size="small"
                  severity="secondary"
                  outlined
                  @click="deferDueLine(line)"
                />
                <Button
                  v-else-if="line.status !== 'cancelled'"
                  label="Cancel"
                  size="small"
                  severity="danger"
                  text
                  @click="cancelLine(line)"
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Deferred lines -->
    <section v-if="assessment.deferrals.length" class="plan-card">
      <h3>Deferred from {{ assessment.year }}</h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Target</th>
            <th>Units</th>
            <th>Rating</th>
            <th>Reason</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="d in assessment.deferrals" :key="d.id">
            <td><strong>{{ d.engagement || d.unit_id }}</strong></td>
            <td>{{ d.unit_names.join(', ') || '—' }}</td>
            <td><Tag v-if="d.rating" :value="d.rating" severity="secondary" /><span v-else>—</span></td>
            <td>{{ d.reason }}</td>
            <td>
              <Button label="Restore" size="small" text @click="removeDeferral(d.id)" />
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
            <th>Who</th>
            <th>Action</th>
            <th>Target</th>
            <th>Reason</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="a in assessment.amendments" :key="a.id">
            <td>{{ a.at }}</td>
            <td>{{ a.actor }}</td>
            <td><Tag :value="a.action" severity="warn" /></td>
            <td>{{ a.target_title }}</td>
            <td>{{ a.reason }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Add plan line dialog -->
    <Dialog v-model:visible="showAddLine" header="Add to audit plan" modal :style="{ width: '34rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Origin</span>
          <Select v-model="lineForm.origin" :options="ORIGIN_OPTIONS" option-label="label" option-value="value" />
        </label>
        <label class="field-label">
          <span>Engagement title</span>
          <InputText v-model="lineForm.title" placeholder="e.g. Home Remittance Claims or Quality Assurance" />
        </label>
        <label class="field-label">
          <span>Type</span>
          <Select v-model="lineForm.type" :options="lineTypeOptions" />
        </label>
        <label class="field-label">
          <span>Units covered {{ lineForm.origin === 'scoped_in' ? '(required)' : '(optional)' }}</span>
          <MultiSelect
            v-model="lineForm.unit_ids"
            :options="unitOptions"
            option-label="label"
            option-value="value"
            placeholder="Select units to club together"
            display="chip"
          />
        </label>
        <label class="field-label">
          <span>Frequency</span>
          <Select v-model="lineForm.frequency" :options="FREQ_OPTIONS" option-label="label" option-value="value" />
        </label>
        <div v-if="lineForm.frequency !== 'one_off'" class="two-col">
          <label v-if="lineForm.frequency === 'custom'" class="field-label">
            <span>Occurrences</span>
            <InputNumber v-model="lineForm.occurrence_count" :min="1" :use-grouping="false" />
          </label>
          <label class="field-label">
            <span>Due days after period (optional)</span>
            <InputNumber v-model="lineForm.due_days_after_period" :min="0" :use-grouping="false" />
          </label>
        </div>
        <label class="field-label">
          <span>Reason</span>
          <Textarea v-model="lineForm.reason" rows="2" placeholder="Why this line is added" />
        </label>
        <label class="check-row">
          <Checkbox v-model="lineForm.recurring" binary />
          <span>Recurring (carry forward into next year)</span>
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showAddLine = false" />
        <Button label="Add line" :loading="savingLine" @click="submitPlanLine" />
      </template>
    </Dialog>

    <!-- Reason prompt dialog -->
    <Dialog v-model:visible="showReasonDialog" :header="reasonDialogTitle" modal :style="{ width: '26rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Reason (required)</span>
          <Textarea v-model="reasonText" rows="2" autofocus />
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
  gap: 0.6rem;
}

.stat-box {
  display: flex;
  flex-direction: column;
  min-width: 7.5rem;
  padding: 0.5rem 0.8rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}

.stat-box span {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.stat-box strong {
  font-size: var(--aw-text-lg);
}

.stat-box--approved {
  border-color: var(--aw-teal);
}

.spacer { flex: 1; }

.plan-card {
  padding: 1rem 1.1rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.plan-card h3 {
  margin: 0 0 0.7rem;
  font-size: var(--aw-text-md);
}

.scenario-row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
}

.scenario-chip {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.15rem;
  padding: 0.55rem 0.85rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: var(--aw-text-xs);
  cursor: pointer;
}

.scenario-chip--active {
  border-color: var(--aw-teal);
  background: var(--aw-teal-soft);
}

.table-wrap { overflow-x: auto; }

.plan-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-sm);
}

.plan-table th,
.plan-table td {
  padding: 0.45rem 0.55rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
  vertical-align: top;
}

.plan-table th {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  font-weight: 600;
}

.line-title { font-weight: 600; }
.line-reason { font-size: var(--aw-text-xs); color: var(--aw-muted); }
.unit-list { font-size: var(--aw-text-xs); color: var(--aw-muted); }

.occ-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
}

.occ-pill {
  padding: 0.12rem 0.4rem;
  border: 1px solid var(--aw-border);
  border-radius: 4px;
  background: var(--aw-panel-alt, #f6f8fb);
  color: inherit;
  font-size: 0.7rem;
  cursor: pointer;
}

.occ-pill--cancelled {
  text-decoration: line-through;
  opacity: 0.5;
}

.row--cancelled { opacity: 0.55; }
.empty-row { padding: 1.5rem; text-align: center; color: var(--aw-muted); }
.actions-cell { white-space: nowrap; }

.dialog-form { display: flex; flex-direction: column; gap: 0.75rem; }
.field-label { display: flex; flex-direction: column; gap: 0.25rem; font-size: var(--aw-text-sm); font-weight: 500; }
.two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 0.6rem; }
.check-row { display: inline-flex; align-items: center; gap: 0.4rem; font-size: var(--aw-text-sm); }
</style>
