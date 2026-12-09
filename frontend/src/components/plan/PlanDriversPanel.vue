<script setup lang="ts">
import { computed, ref } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import MultiSelect from 'primevue/multiselect'
import Select from 'primevue/select'
import Tag from 'primevue/tag'
import Textarea from 'primevue/textarea'

import { api } from '../../api'
import type {
  PlanAssessment,
  PlanDriver,
  PlanDriverImpact,
  PlanDriverIndicator,
} from '../../planTypes'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
  documents: Array<{ id: string; title: string }>
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
}>()

const toast = useToast()

const showDialog = ref(false)
const editingId = ref<string | null>(null)
const saving = ref(false)

const form = ref<{
  area: string
  risk_factors: string
  assessment: string
  indicators: PlanDriverIndicator[]
  impacted_units: PlanDriverImpact[]
  sources: string[]
}>({
  area: '',
  risk_factors: '',
  assessment: '',
  indicators: [],
  impacted_units: [],
  sources: [],
})

const unitNameById = computed(() => {
  const map: Record<string, string> = {}
  for (const u of props.assessment.units) map[u.id] = u.name
  return map
})

const docTitleById = computed(() => {
  const map: Record<string, string> = {}
  for (const d of props.documents) map[d.id] = d.title
  return map
})

const unitOptions = computed(() =>
  props.assessment.units.map(u => ({
    label: `${u.name} (${u.business_group || 'Unassigned'})`,
    value: u.id,
  })),
)

const docOptions = computed(() =>
  props.documents.map(d => ({ label: d.title, value: d.id })),
)

function openAdd() {
  editingId.value = null
  form.value = {
    area: '',
    risk_factors: '',
    assessment: '',
    indicators: [],
    impacted_units: [],
    sources: [],
  }
  showDialog.value = true
}

function openEdit(drv: PlanDriver) {
  editingId.value = drv.id
  form.value = {
    area: drv.area || '',
    risk_factors: drv.risk_factors || '',
    assessment: drv.assessment || '',
    indicators: (drv.indicators || []).map(i => ({ ...i })),
    impacted_units: (drv.impacted_units || []).map(u => ({ ...u })),
    sources: [...(drv.sources || [])],
  }
  showDialog.value = true
}

function addIndicator() {
  form.value.indicators.push({ metric: '', prior: '', current: '', note: '' })
}
function removeIndicator(idx: number) {
  form.value.indicators.splice(idx, 1)
}
function addImpact() {
  const firstUnit = props.assessment.units[0]?.id || ''
  form.value.impacted_units.push({ unit_id: firstUnit, impact: '' })
}
function removeImpact(idx: number) {
  form.value.impacted_units.splice(idx, 1)
}

async function saveDriver() {
  if (!form.value.area.trim()) return
  saving.value = true
  try {
    const year = props.assessment.year
    const updated = editingId.value
      ? await api.patch<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/drivers/${editingId.value}`,
          form.value,
        )
      : await api.post<PlanAssessment>(
          `/api/plan/${props.workspaceId}/assessments/${year}/drivers`,
          form.value,
        )
    showDialog.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not save driver', detail: String(error), life: 5000 })
  } finally {
    saving.value = false
  }
}

async function deleteDriver(drv: PlanDriver) {
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/drivers/${drv.id}`,
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not delete driver', detail: String(error), life: 5000 })
  }
}
</script>

<template>
  <div class="drivers-panel">
    <div class="drivers-bar">
      <div>
        <h2>Top-down risk drivers</h2>
        <p class="sub">External, regulatory, and strategic themes shaping the {{ assessment.year }} assessment.</p>
      </div>
      <Button
        label="Add driver"
        icon="aw-icon aw-icon-plus"
        size="small"
        outlined
        severity="secondary"
        :disabled="assessment.locked"
        @click="openAdd"
      />
    </div>

    <div v-if="!assessment.drivers.length" class="empty-box">
      No top-down drivers recorded for {{ assessment.year }} yet. Describe what changed this year in the box above
      and the proposal can add drivers alongside score changes, or add one by hand with Add driver.
    </div>

    <div v-else class="drivers-list">
      <article v-for="drv in assessment.drivers" :key="drv.id" class="driver-card">
        <div class="driver-head">
          <div>
            <h3>{{ drv.area }}</h3>
            <span class="driver-id">{{ drv.id }}</span>
          </div>
          <div class="driver-actions">
            <Button
              icon="aw-icon aw-icon-pencil"
              size="small"
              text
              severity="secondary"
              :disabled="assessment.locked"
              @click="openEdit(drv)"
            />
            <Button
              icon="aw-icon aw-icon-trash-2"
              size="small"
              text
              severity="danger"
              :disabled="assessment.locked"
              @click="deleteDriver(drv)"
            />
          </div>
        </div>

        <div class="driver-grid">
          <div v-if="drv.risk_factors">
            <div class="section-label">Risk factors</div>
            <p class="prose">{{ drv.risk_factors }}</p>
          </div>
          <div v-if="drv.assessment">
            <div class="section-label">Internal audit assessment</div>
            <p class="prose">{{ drv.assessment }}</p>
          </div>
        </div>

        <div v-if="drv.indicators?.length" class="driver-block">
          <div class="section-label">Indicators</div>
          <table class="mini-table">
            <thead>
              <tr>
                <th>Metric</th>
                <th>Prior</th>
                <th>Current</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(ind, idx) in drv.indicators" :key="idx">
                <td><strong>{{ ind.metric }}</strong></td>
                <td>{{ ind.prior || '—' }}</td>
                <td>{{ ind.current || '—' }}</td>
                <td>{{ ind.note || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="drv.impacted_units?.length" class="driver-block">
          <div class="section-label">Impacted units ({{ drv.impacted_units.length }})</div>
          <ul class="impact-list">
            <li v-for="imp in drv.impacted_units" :key="imp.unit_id">
              <strong>{{ unitNameById[imp.unit_id] || imp.unit_id }}</strong>
              <span v-if="imp.impact"> — {{ imp.impact }}</span>
            </li>
          </ul>
        </div>

        <div v-if="drv.sources?.length" class="driver-sources">
          <Tag
            v-for="docId in drv.sources"
            :key="docId"
            :value="docTitleById[docId] || docId"
            severity="secondary"
          />
        </div>
      </article>
    </div>

    <Dialog
      v-model:visible="showDialog"
      :header="editingId ? 'Edit top-down driver' : 'Add top-down driver'"
      modal
      :style="{ width: '38rem' }"
    >
      <div class="dialog-form">
        <label class="field-label">
          <span>Area (e.g. Bank strategy, Regulatory environment, External environment)</span>
          <InputText v-model="form.area" autofocus />
        </label>
        <label class="field-label">
          <span>Risk factors</span>
          <Textarea v-model="form.risk_factors" rows="2" placeholder="What is happening externally or strategically" />
        </label>
        <label class="field-label">
          <span>Internal audit assessment</span>
          <Textarea v-model="form.assessment" rows="2" placeholder="How internal audit responds" />
        </label>

        <div class="sub-section">
          <div class="sub-head">
            <span>Indicators</span>
            <Button label="Add indicator" icon="aw-icon aw-icon-plus" size="small" text @click="addIndicator" />
          </div>
          <div v-for="(ind, idx) in form.indicators" :key="idx" class="inline-row">
            <InputText v-model="ind.metric" placeholder="Metric" />
            <InputText v-model="ind.prior" placeholder="Prior" class="w-sm" />
            <InputText v-model="ind.current" placeholder="Current" class="w-sm" />
            <InputText v-model="ind.note" placeholder="Note" class="w-sm" />
            <Button icon="aw-icon aw-icon-trash-2" size="small" text severity="danger" @click="removeIndicator(idx)" />
          </div>
        </div>

        <div class="sub-section">
          <div class="sub-head">
            <span>Impacted units</span>
            <Button
              label="Add unit"
              icon="aw-icon aw-icon-plus"
              size="small"
              text
              :disabled="!assessment.units.length"
              @click="addImpact"
            />
          </div>
          <div v-for="(imp, idx) in form.impacted_units" :key="idx" class="inline-row">
            <Select
              v-model="imp.unit_id"
              :options="unitOptions"
              option-label="label"
              option-value="value"
              placeholder="Unit"
              class="w-md"
            />
            <InputText v-model="imp.impact" placeholder="Impact in words" class="flex-1" />
            <Button icon="aw-icon aw-icon-trash-2" size="small" text severity="danger" @click="removeImpact(idx)" />
          </div>
        </div>

        <label v-if="docOptions.length" class="field-label">
          <span>Source documents</span>
          <MultiSelect
            v-model="form.sources"
            :options="docOptions"
            option-label="label"
            option-value="value"
            placeholder="Link supporting documents"
            display="chip"
          />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showDialog = false" />
        <Button label="Save" :loading="saving" :disabled="!form.area.trim()" @click="saveDriver" />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.drivers-panel {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
}

.drivers-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
}

.drivers-bar h2 {
  margin: 0;
  font-size: var(--aw-text-lg);
}

.sub {
  margin: 0.15rem 0 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

.empty-box {
  padding: 1.5rem;
  border: 1px dashed var(--aw-border);
  border-radius: var(--aw-radius-surface);
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

.drivers-list {
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
}

.driver-card {
  padding: 1rem 1.15rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
}

.driver-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 0.5rem;
}

.driver-head h3 {
  margin: 0;
  font-size: var(--aw-text-md);
}

.driver-id {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.driver-actions {
  display: flex;
  gap: 0.15rem;
}

.driver-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 0.85rem;
}

.section-label {
  font-size: var(--aw-text-xs);
  font-weight: 600;
  color: var(--aw-muted);
  margin-bottom: 0.25rem;
}

.prose {
  margin: 0;
  font-size: var(--aw-text-sm);
  line-height: 1.45;
  white-space: pre-wrap;
}

.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-xs);
}

.mini-table th,
.mini-table td {
  padding: 0.3rem 0.45rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
}

.impact-list {
  margin: 0;
  padding-left: 1.1rem;
  font-size: var(--aw-text-sm);
}

.driver-sources {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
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

.sub-section {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
}

.sub-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: var(--aw-text-sm);
  font-weight: 500;
}

.inline-row {
  display: flex;
  gap: 0.35rem;
  align-items: center;
}

.w-sm { width: 6rem; }
.w-md { width: 12rem; }
.flex-1 { flex: 1; }
</style>
