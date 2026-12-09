<script setup lang="ts">
import { computed, ref } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type { PlanAssessment, PlanComputedUnit } from '../../planTypes'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
}>()

const toast = useToast()

const search = ref('')
const ratingFilter = ref<string>('ALL')
const coverageFilter = ref<string>('ALL')
const changedOnly = ref(false)

// Add/Edit unit dialog
const showUnitDialog = ref(false)
const editingUnitId = ref<string | null>(null)
const unitForm = ref({
  id: '',
  business_group: '',
  name: '',
  engagement: '',
  description: '',
  materiality_basis: '',
  in_scope: true,
})
const savingUnit = ref(false)

// Override & rationale dialog
const showOverrideDialog = ref(false)
const overrideTarget = ref<PlanComputedUnit | null>(null)
const overrideValue = ref<string | null>(null)
const overrideJustification = ref('')
const rationaleValue = ref('')
const savingOverride = ref(false)

// Audit history dialog
const showHistoryDialog = ref(false)
const historyTarget = ref<PlanComputedUnit | null>(null)
const histYear = ref<number>(props.assessment.year - 1)
const histOpinion = ref('')
const histEngagement = ref('')
const savingHistory = ref(false)

const factors = computed(() => props.assessment.methodology.factors || [])
const groups = computed(() => props.assessment.methodology.groups || [])
const ratings = computed(() => props.assessment.methodology.ratings || [])

const ratingOptions = computed(() => [
  { label: 'All ratings', value: 'ALL' },
  ...ratings.value.map(r => ({ label: `${r.id} – ${r.label}`, value: r.id })),
])

const coverageOptions = [
  { label: 'All coverage', value: 'ALL' },
  { label: 'Planned', value: 'planned' },
  { label: 'Covered last year', value: 'covered_last_year' },
  { label: 'Subsequent', value: 'subsequent' },
  { label: 'Out of scope', value: 'out_of_scope' },
]

const filteredUnits = computed(() => {
  const q = search.value.trim().toLowerCase()
  return props.assessment.units
    .filter(u => {
      if (ratingFilter.value !== 'ALL' && u.final_rating !== ratingFilter.value) return false
      if (coverageFilter.value !== 'ALL' && u.coverage !== coverageFilter.value) return false
      if (changedOnly.value && !(props.assessment.changed_cells[u.id]?.length)) return false
      if (!q) return true
      return (
        u.name.toLowerCase().includes(q)
        || u.business_group.toLowerCase().includes(q)
        || u.engagement.toLowerCase().includes(q)
        || u.id.toLowerCase().includes(q)
      )
    })
    .sort((a, b) =>
      a.business_group.localeCompare(b.business_group) || a.name.localeCompare(b.name),
    )
})

const targetHistoryEntries = computed(() => {
  if (!historyTarget.value) return []
  return props.assessment.history
    .filter(h => h.unit_id === historyTarget.value!.id)
    .sort((a, b) => b.year - a.year)
})

function ratingColour(ratingId: string | null): string | undefined {
  if (!ratingId) return undefined
  return ratings.value.find(r => r.id === ratingId)?.colour || undefined
}

function isCellChanged(unitId: string, field: string): boolean {
  return (props.assessment.changed_cells[unitId] || []).includes(field)
}

function openAddUnit() {
  editingUnitId.value = null
  unitForm.value = {
    id: '',
    business_group: '',
    name: '',
    engagement: '',
    description: '',
    materiality_basis: '',
    in_scope: true,
  }
  showUnitDialog.value = true
}

function openEditUnit(unit: PlanComputedUnit) {
  editingUnitId.value = unit.id
  unitForm.value = {
    id: unit.id,
    business_group: unit.business_group,
    name: unit.name,
    engagement: unit.engagement,
    description: unit.description,
    materiality_basis: unit.materiality_basis,
    in_scope: unit.in_scope,
  }
  showUnitDialog.value = true
}

async function saveUnit() {
  savingUnit.value = true
  try {
    const year = props.assessment.year
    const updated = editingUnitId.value
      ? await api.patch<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/units/${editingUnitId.value}`,
          unitForm.value,
        )
      : await api.post<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/units`,
          unitForm.value,
        )
    showUnitDialog.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Unit save failed', detail: String(error), life: 5000 })
  } finally {
    savingUnit.value = false
  }
}

async function deleteUnit(unit: PlanComputedUnit) {
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/units/${unit.id}`,
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Delete failed', detail: String(error), life: 5000 })
  }
}

async function onScoreInput(unit: PlanComputedUnit, factorId: string, event: Event) {
  if (props.assessment.locked) return
  const input = event.target as HTMLInputElement
  const raw = input.value.trim()
  const nextVal = raw === '' ? null : Number(raw)
  if (raw !== '' && Number.isNaN(nextVal)) {
    input.value = unit.factors[factorId] != null ? String(unit.factors[factorId]) : ''
    return
  }
  const prevVal = unit.factors[factorId] ?? null
  if (prevVal === nextVal) return
  try {
    const updated = await api.patch<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/scores`,
      {
        updates: [{ unit_id: unit.id, factors: { [factorId]: nextVal } }],
      },
    )
    emit('updated', updated)
  } catch (error) {
    input.value = prevVal != null ? String(prevVal) : ''
    toast.add({ severity: 'error', summary: 'Invalid score', detail: String(error), life: 5000 })
  }
}

function openOverrideDialog(unit: PlanComputedUnit) {
  overrideTarget.value = unit
  overrideValue.value = unit.override
  overrideJustification.value = unit.override_justification || ''
  rationaleValue.value = unit.rationale || ''
  showOverrideDialog.value = true
}

async function saveOverride() {
  if (!overrideTarget.value) return
  savingOverride.value = true
  try {
    const updated = await api.patch<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/scores`,
      {
        updates: [{
          unit_id: overrideTarget.value.id,
          rationale: rationaleValue.value,
          override: overrideValue.value,
          override_justification: overrideJustification.value,
        }],
      },
    )
    showOverrideDialog.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Save failed', detail: String(error), life: 5000 })
  } finally {
    savingOverride.value = false
  }
}

function openHistoryDialog(unit: PlanComputedUnit) {
  historyTarget.value = unit
  histYear.value = props.assessment.year - 1
  histOpinion.value = props.assessment.methodology.opinions[0] || ''
  histEngagement.value = unit.engagement
  showHistoryDialog.value = true
}

async function addHistory() {
  if (!historyTarget.value) return
  savingHistory.value = true
  try {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/history`,
      {
        unit_id: historyTarget.value.id,
        year: histYear.value,
        opinion: histOpinion.value,
        engagement: histEngagement.value,
      },
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not save history', detail: String(error), life: 5000 })
  } finally {
    savingHistory.value = false
  }
}

async function removeHistory(entryId: string) {
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/history/${entryId}`,
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not delete history', detail: String(error), life: 5000 })
  }
}
</script>

<template>
  <div class="grid-panel">
    <!-- Summary KPI strip -->
    <div class="kpi-strip">
      <div class="kpi-card">
        <span class="kpi-label">In-scope units</span>
        <strong>{{ assessment.summary.in_scope_units }}</strong>
      </div>
      <div v-for="r in ratings" :key="r.id" class="kpi-card">
        <span class="kpi-label">{{ r.label }} ({{ r.id }})</span>
        <strong>
          {{ assessment.summary.rating_counts[r.id] ?? 0 }}
          <small v-if="assessment.summary.override_counts[r.id]" class="kpi-note">
            ({{ assessment.summary.override_counts[r.id] }} ov)
          </small>
        </strong>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Planned / Last yr / Later</span>
        <strong>
          {{ assessment.summary.coverage_counts.planned ?? 0 }} /
          {{ assessment.summary.coverage_counts.covered_last_year ?? 0 }} /
          {{ assessment.summary.coverage_counts.subsequent ?? 0 }}
        </strong>
      </div>
    </div>

    <!-- Filter & action bar -->
    <div class="grid-controls">
      <InputText v-model="search" placeholder="Filter units, group, engagement…" class="search-box" />
      <Select v-model="ratingFilter" :options="ratingOptions" option-label="label" option-value="value" />
      <Select v-model="coverageFilter" :options="coverageOptions" option-label="label" option-value="value" />
      <label class="check-row">
        <Checkbox v-model="changedOnly" binary />
        <span>Changed</span>
      </label>
      <div class="spacer" />
      <Button
        label="Add unit"
        icon="aw-icon aw-icon-plus"
        size="small"
        :disabled="assessment.locked"
        @click="openAddUnit"
      />
    </div>

    <!-- Main editable grid -->
    <div class="grid-scroll">
      <table class="risk-grid">
        <thead>
          <tr>
            <th class="sticky-col">Unit / Group</th>
            <th v-for="f in factors" :key="f.id" :title="`${f.name} (${f.scale_min}–${f.scale_max})`">
              {{ f.id }}
            </th>
            <th v-for="g in groups" :key="g.id" class="computed-hdr">{{ g.id }}</th>
            <th v-if="assessment.methodology.score_formula" class="computed-hdr">Score</th>
            <th class="computed-hdr">Rating</th>
            <th class="computed-hdr">Override</th>
            <th class="computed-hdr">Final</th>
            <th class="computed-hdr">Last audit</th>
            <th class="computed-hdr">Due</th>
            <th class="computed-hdr">Coverage</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-if="!filteredUnits.length">
            <td :colspan="factors.length + groups.length + 9" class="empty-row">
              No units match. Click <strong>Add unit</strong> or import an Excel workbook.
            </td>
          </tr>
          <tr
            v-for="unit in filteredUnits"
            :key="unit.id"
            :class="{ 'row--out': !unit.in_scope }"
          >
            <td class="sticky-col unit-cell">
              <div class="unit-name">{{ unit.name }}</div>
              <div class="unit-meta">
                {{ unit.business_group || 'Unassigned' }}
                <span v-if="unit.engagement && unit.engagement !== unit.name"> · {{ unit.engagement }}</span>
              </div>
            </td>
            <td
              v-for="f in factors"
              :key="f.id"
              :class="{ 'cell--changed': isCellChanged(unit.id, `factor.${f.id}`) }"
            >
              <input
                type="number"
                class="score-input"
                :min="f.scale_min"
                :max="f.scale_max"
                :value="unit.factors[f.id] ?? ''"
                :disabled="assessment.locked"
                @change="onScoreInput(unit, f.id, $event)"
              />
            </td>
            <td v-for="g in groups" :key="g.id" class="num-cell">
              {{ unit.group_totals[g.id] ?? '—' }}
            </td>
            <td v-if="assessment.methodology.score_formula" class="num-cell strong-cell">
              {{ unit.score ?? '—' }}
            </td>
            <td class="center-cell">{{ unit.computed_rating ?? '—' }}</td>
            <td class="center-cell">
              <button
                type="button"
                class="inline-btn"
                :title="unit.override_justification || 'Edit override / rationale'"
                @click="openOverrideDialog(unit)"
              >
                {{ unit.override || '—' }}
              </button>
            </td>
            <td class="center-cell">
              <span
                v-if="unit.final_rating"
                class="rating-pill"
                :style="{ backgroundColor: ratingColour(unit.final_rating) || '#475569' }"
              >
                {{ unit.final_rating }}
              </span>
              <span v-else>—</span>
            </td>
            <td class="center-cell">
              <button type="button" class="inline-btn" @click="openHistoryDialog(unit)">
                {{ unit.last_audit_year ?? 'Never' }}
                <small v-if="unit.years_since != null">({{ unit.years_since }}y)</small>
              </button>
            </td>
            <td class="center-cell">
              <Tag :value="unit.due ? 'Yes' : 'No'" :severity="unit.due ? 'warn' : 'secondary'" />
            </td>
            <td class="center-cell">
              <Tag
                :value="unit.coverage.replace(/_/g, ' ')"
                :severity="unit.coverage === 'planned' ? 'info' : 'secondary'"
              />
            </td>
            <td class="actions-cell">
              <Button
                icon="aw-icon aw-icon-pencil"
                size="small"
                text
                severity="secondary"
                :disabled="assessment.locked"
                @click="openEditUnit(unit)"
              />
              <Button
                icon="aw-icon aw-icon-trash-2"
                size="small"
                text
                severity="danger"
                :disabled="assessment.locked"
                @click="deleteUnit(unit)"
              />
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Add/Edit Unit Dialog -->
    <Dialog
      v-model:visible="showUnitDialog"
      :header="editingUnitId ? 'Edit unit' : 'Add auditable unit'"
      modal
      :style="{ width: '30rem' }"
    >
      <div class="dialog-form">
        <label v-if="!editingUnitId" class="field-label">
          <span>Unit ID (optional — auto-generated if blank)</span>
          <InputText v-model="unitForm.id" placeholder="e.g. reg_reporting" />
        </label>
        <label class="field-label">
          <span>Business group</span>
          <InputText v-model="unitForm.business_group" placeholder="e.g. Finance Group" />
        </label>
        <label class="field-label">
          <span>Unit name</span>
          <InputText v-model="unitForm.name" placeholder="e.g. Regulatory Reporting" autofocus />
        </label>
        <label class="field-label">
          <span>Engagement grouping (units sharing a name club together when due)</span>
          <InputText v-model="unitForm.engagement" placeholder="e.g. Finance Audit" />
        </label>
        <label class="field-label">
          <span>Description</span>
          <Textarea v-model="unitForm.description" rows="2" />
        </label>
        <label class="field-label">
          <span>Materiality basis</span>
          <InputText v-model="unitForm.materiality_basis" placeholder="Volumes, staff strength, portfolio…" />
        </label>
        <label class="check-row">
          <Checkbox v-model="unitForm.in_scope" binary />
          <span>In scope</span>
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showUnitDialog = false" />
        <Button label="Save" :loading="savingUnit" :disabled="!unitForm.name.trim()" @click="saveUnit" />
      </template>
    </Dialog>

    <!-- Override & Rationale Dialog -->
    <Dialog
      v-model:visible="showOverrideDialog"
      :header="`Override & Rationale — ${overrideTarget?.name || ''}`"
      modal
      :style="{ width: '30rem' }"
    >
      <div class="dialog-form">
        <label class="field-label">
          <span>Scoring rationale / comments</span>
          <Textarea v-model="rationaleValue" rows="3" :disabled="assessment.locked" />
        </label>
        <label class="field-label">
          <span>Rating override (computed: {{ overrideTarget?.computed_rating ?? '—' }})</span>
          <Select
            v-model="overrideValue"
            :options="[{ label: 'No override', value: null }, ...ratings.map(r => ({ label: `${r.id} – ${r.label}`, value: r.id }))]"
            option-label="label"
            option-value="value"
            :disabled="assessment.locked || !assessment.methodology.override.allowed"
          />
        </label>
        <label v-if="overrideValue" class="field-label">
          <span>Override justification</span>
          <Textarea v-model="overrideJustification" rows="2" :disabled="assessment.locked" />
        </label>
      </div>
      <template #footer>
        <Button label="Close" severity="secondary" outlined @click="showOverrideDialog = false" />
        <Button v-if="!assessment.locked" label="Save" :loading="savingOverride" @click="saveOverride" />
      </template>
    </Dialog>

    <!-- Audit History Dialog -->
    <Dialog
      v-model:visible="showHistoryDialog"
      :header="`Audit history — ${historyTarget?.name || ''}`"
      modal
      :style="{ width: '32rem' }"
    >
      <div class="dialog-form">
        <table v-if="targetHistoryEntries.length" class="mini-table">
          <thead>
            <tr>
              <th>Year</th>
              <th>Opinion</th>
              <th>Engagement</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-for="h in targetHistoryEntries" :key="h.id">
              <td><strong>{{ h.year }}</strong></td>
              <td>{{ h.opinion || '—' }}</td>
              <td>{{ h.engagement || '—' }}</td>
              <td>
                <Button
                  v-if="!assessment.locked"
                  icon="aw-icon aw-icon-trash-2"
                  severity="danger"
                  text
                  size="small"
                  @click="removeHistory(h.id)"
                />
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">No prior audits recorded for this unit.</p>

        <div v-if="!assessment.locked" class="hist-add">
          <h4>Record prior audit</h4>
          <div class="hist-row">
            <InputNumber v-model="histYear" :use-grouping="false" :min="1900" :max="2200" class="w-sm" />
            <Select
              v-if="assessment.methodology.opinions.length"
              v-model="histOpinion"
              :options="[...assessment.methodology.opinions, 'N/A']"
              placeholder="Opinion"
            />
            <InputText v-else v-model="histOpinion" placeholder="Opinion" />
            <Button label="Add" size="small" :loading="savingHistory" @click="addHistory" />
          </div>
        </div>
      </div>
    </Dialog>
  </div>
</template>

<style scoped>
.grid-panel {
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
}

.kpi-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
}

.kpi-card {
  display: flex;
  flex-direction: column;
  min-width: 8.5rem;
  padding: 0.55rem 0.85rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}

.kpi-label {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.kpi-card strong {
  font-size: var(--aw-text-lg);
}

.kpi-note {
  font-size: var(--aw-text-xs);
  font-weight: 500;
  color: var(--aw-muted);
}

.grid-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}

.search-box {
  min-width: 15rem;
}

.spacer {
  flex: 1;
}

.check-row {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  font-size: var(--aw-text-sm);
}

.grid-scroll {
  overflow-x: auto;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.risk-grid {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-xs);
}

.risk-grid th,
.risk-grid td {
  padding: 0.35rem 0.45rem;
  border-bottom: 1px solid var(--aw-border);
  white-space: nowrap;
}

.risk-grid thead th {
  background: var(--aw-panel-alt, #f6f8fb);
  font-weight: 600;
  text-align: center;
  color: var(--aw-muted);
}

.risk-grid thead th.sticky-col {
  text-align: left;
}

.sticky-col {
  position: sticky;
  left: 0;
  z-index: 1;
  background: var(--aw-panel);
  border-right: 1px solid var(--aw-border);
}

.unit-cell {
  min-width: 13rem;
  max-width: 18rem;
  white-space: normal;
}

.unit-name {
  font-weight: 600;
  color: var(--aw-ink);
}

.unit-meta {
  font-size: 0.7rem;
  color: var(--aw-muted);
}

.score-input {
  width: 3rem;
  padding: 0.2rem 0.25rem;
  border: 1px solid var(--aw-border);
  border-radius: 4px;
  text-align: center;
  font: inherit;
  background: transparent;
  color: inherit;
}

.cell--changed {
  background: rgba(13, 148, 136, 0.1);
}

.num-cell {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.strong-cell {
  font-weight: 700;
}

.center-cell {
  text-align: center;
}

.computed-hdr {
  color: var(--aw-ink);
}

.rating-pill {
  display: inline-block;
  min-width: 1.7rem;
  padding: 0.12rem 0.45rem;
  border-radius: 999px;
  color: #fff;
  font-weight: 700;
  text-align: center;
}

.inline-btn {
  padding: 0.15rem 0.4rem;
  border: 1px dashed var(--aw-border);
  border-radius: 4px;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}

.inline-btn:hover {
  border-color: var(--aw-teal);
}

.row--out {
  opacity: 0.55;
}

.actions-cell {
  display: flex;
  gap: 0.1rem;
}

.empty-row {
  padding: 1.5rem;
  text-align: center;
  color: var(--aw-muted);
}

.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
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
  padding: 0.35rem 0.45rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
}

.hist-add {
  padding-top: 0.6rem;
  border-top: 1px solid var(--aw-border);
}

.hist-add h4 {
  margin: 0 0 0.5rem;
  font-size: var(--aw-text-sm);
}

.hist-row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
}

.w-sm { width: 6rem; }
.muted { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-sm); }
</style>
