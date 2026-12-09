<script setup lang="ts">
import { ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Select from 'primevue/select'
import Tag from 'primevue/tag'

import { api } from '../../api'
import type {
  PlanEffectiveWeight,
  PlanMethodology,
  PlanMethodologyPayload,
} from '../../planTypes'

const props = defineProps<{
  workspaceId: string
  payload: PlanMethodologyPayload
}>()

const emit = defineEmits<{
  saved: []
}>()

const toast = useToast()

const AGG_OPTIONS = ['sum', 'mean', 'max', 'weighted_sum', 'weighted_mean']
const RULE_OPTIONS = ['bands', 'matrix']
const DIRECTION_OPTIONS = ['any', 'up_only']
const NEVER_AUDITED_OPTIONS = ['due', 'not_due']
const ENGAGEMENT_DUE_OPTIONS = ['any_unit_due', 'all_units_due']

function blankMethodology(): PlanMethodology {
  return {
    name: 'Annual Risk Assessment Methodology',
    groups: [
      { id: 'IR', name: 'Inherent risk', aggregation: 'sum' },
      { id: 'CR', name: 'Control risk', aggregation: 'sum' },
    ],
    factors: [
      { id: 'materiality', group: 'IR', name: 'Materiality / Criticality', scale_min: 1, scale_max: 10, weight: null, guidance: '' },
      { id: 'control_environment', group: 'CR', name: 'Control Environment', scale_min: 1, scale_max: 10, weight: null, guidance: '' },
    ],
    score_formula: 'round(IR * 0.8 + CR * 0.2)',
    rating_rule: 'bands',
    ratings: [
      { id: 'H', label: 'High', min_score: 58, cycle_years: 1, colour: '#DC2626' },
      { id: 'M', label: 'Medium', min_score: 34, cycle_years: 3, colour: '#D97706' },
      { id: 'L', label: 'Low', min_score: 0, cycle_years: 5, colour: '#16A34A' },
    ],
    override: { allowed: true, justification_required: true, direction: 'any' },
    coverage: { never_audited: 'due', engagement_rating: 'highest', engagement_due: 'any_unit_due' },
    opinions: ['Satisfactory', 'Fair', 'Marginal', 'Unsatisfactory'],
    plan_line_types: ['Risk-based', 'Regulatory', 'Special', 'Ad hoc', 'Management request'],
    coverage_scenarios: [],
  }
}

function weightedSumStarter(): PlanMethodology {
  const ir: Array<[string, string]> = [
    ['materiality', 'Materiality / Criticality'],
    ['change_people', 'Change / People'],
    ['strategic_governance', 'Strategic / Governance'],
    ['financial', 'Financial Risks'],
    ['operational', 'Operational'],
    ['technology_is', 'Technology & IS'],
    ['regulatory', 'Regulatory'],
    ['financial_reporting', 'Financial Reporting'],
    ['fraud', 'Fraud'],
    ['conduct_reputational_legal', 'Conduct / Reputational & Legal'],
  ]
  const cr: Array<[string, string]> = [
    ['control_environment', 'Control Environment & Systems'],
    ['prior_ia_results', 'Prior IA / Inspection Results'],
  ]
  return {
    name: 'Weighted-Sum Risk Assessment (10 IR + 2 CR)',
    groups: [
      { id: 'IR', name: 'Inherent risk', aggregation: 'sum' },
      { id: 'CR', name: 'Control risk', aggregation: 'sum' },
    ],
    factors: [
      ...ir.map(([id, name]) => ({ id, group: 'IR', name, scale_min: 1, scale_max: 10, weight: null, guidance: '7–10 high, 4–6 medium, 1–3 low' })),
      ...cr.map(([id, name]) => ({ id, group: 'CR', name, scale_min: 1, scale_max: 10, weight: null, guidance: '7–10 weak, 4–6 fair, 1–3 strong' })),
    ],
    score_formula: 'round(IR * 0.8 + CR * 0.2)',
    rating_rule: 'bands',
    ratings: [
      { id: 'H', label: 'High', min_score: 58, cycle_years: 1, colour: '#DC2626' },
      { id: 'M', label: 'Medium', min_score: 34, cycle_years: 3, colour: '#D97706' },
      { id: 'L', label: 'Low', min_score: 0, cycle_years: 5, colour: '#16A34A' },
    ],
    override: { allowed: true, justification_required: true, direction: 'any' },
    coverage: { never_audited: 'due', engagement_rating: 'highest', engagement_due: 'any_unit_due' },
    opinions: ['Satisfactory', 'Fair', 'Marginal', 'Unsatisfactory'],
    plan_line_types: ['Risk-based', 'Regulatory', 'Special', 'Ad hoc', 'Management request'],
    coverage_scenarios: [
      { id: 'cycle_135', name: '1/3/5 cycle', cycle_years: { H: 1, M: 3, L: 5 }, active: true },
      { id: 'cycle_123', name: '1/2/3 cycle', cycle_years: { H: 1, M: 2, L: 3 }, active: false },
    ],
  }
}

const draft = ref<PlanMethodology>(blankMethodology())
const opinionsText = ref('')
const lineTypesText = ref('')
const weights = ref<PlanEffectiveWeight[]>([])
const validationErrors = ref<Array<{ field: string; message: string }>>([])
const validationOk = ref<boolean | null>(null)
const saving = ref(false)
const validating = ref(false)

function syncFromProps() {
  const src = props.payload.methodology
    ? JSON.parse(JSON.stringify(props.payload.methodology)) as PlanMethodology
    : blankMethodology()
  draft.value = src
  opinionsText.value = (src.opinions || []).join(', ')
  lineTypesText.value = (src.plan_line_types || []).join(', ')
  weights.value = props.payload.effective_weights || []
  validationErrors.value = []
  validationOk.value = null
}

watch(() => props.payload, syncFromProps, { immediate: true })

function loadStarter() {
  const s = weightedSumStarter()
  draft.value = s
  opinionsText.value = s.opinions.join(', ')
  lineTypesText.value = s.plan_line_types.join(', ')
  void runValidate()
}

function buildPayload(): PlanMethodology {
  return {
    ...draft.value,
    opinions: opinionsText.value.split(',').map(s => s.trim()).filter(Boolean),
    plan_line_types: lineTypesText.value.split(',').map(s => s.trim()).filter(Boolean),
  }
}

async function runValidate() {
  validating.value = true
  try {
    const res = await api.post<{
      ok: boolean
      errors: Array<{ field: string; message: string }>
      effective_weights: PlanEffectiveWeight[]
    }>(`/api/plan/${props.workspaceId}/methodology/validate`, buildPayload())
    validationOk.value = res.ok
    validationErrors.value = res.errors
    weights.value = res.effective_weights
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Validation failed', detail: String(error), life: 5000 })
  } finally {
    validating.value = false
  }
}

async function saveMethodology() {
  saving.value = true
  try {
    const res = await api.put<PlanMethodologyPayload>(
      `/api/plan/${props.workspaceId}/methodology`,
      buildPayload(),
    )
    weights.value = res.effective_weights
    validationErrors.value = []
    validationOk.value = true
    toast.add({
      severity: 'success',
      summary: `Saved methodology v${res.methodology?.version ?? 1}`,
      life: 3000,
    })
    emit('saved')
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not save methodology', detail: String(error), life: 5000 })
  } finally {
    saving.value = false
  }
}

function addGroup() {
  draft.value.groups.push({ id: `G${draft.value.groups.length + 1}`, name: 'New group', aggregation: 'sum' })
}
function removeGroup(idx: number) {
  draft.value.groups.splice(idx, 1)
}
function addFactor() {
  const firstGroup = draft.value.groups[0]?.id || 'IR'
  draft.value.factors.push({
    id: `factor_${draft.value.factors.length + 1}`,
    group: firstGroup,
    name: 'New factor',
    scale_min: 1,
    scale_max: 10,
    weight: null,
    guidance: '',
  })
}
function removeFactor(idx: number) {
  draft.value.factors.splice(idx, 1)
}
function addRating() {
  draft.value.ratings.push({
    id: `R${draft.value.ratings.length + 1}`,
    label: 'Level',
    min_score: 0,
    cycle_years: 3,
    colour: '#64748B',
  })
}
function removeRating(idx: number) {
  draft.value.ratings.splice(idx, 1)
}
function addScenario() {
  const cycles: Record<string, number> = {}
  for (const r of draft.value.ratings) cycles[r.id] = r.cycle_years
  draft.value.coverage_scenarios.push({
    id: `scenario_${draft.value.coverage_scenarios.length + 1}`,
    name: 'Alternative cycle',
    cycle_years: cycles,
    active: false,
  })
}
function removeScenario(idx: number) {
  draft.value.coverage_scenarios.splice(idx, 1)
}
</script>

<template>
  <div class="meth-panel">
    <div class="meth-toolbar">
      <div class="meth-toolbar__left">
        <h2>Methodology</h2>
        <Tag
          v-if="payload.methodology?.version"
          :value="`Version ${payload.methodology.version}`"
          severity="info"
        />
        <Tag v-else value="Unsaved" severity="warn" />
      </div>
      <div class="meth-toolbar__actions">
        <Button
          label="Load weighted-sum starter"
          size="small"
          severity="secondary"
          outlined
          @click="loadStarter"
        />
        <Button
          label="Validate"
          size="small"
          severity="secondary"
          outlined
          :loading="validating"
          @click="runValidate"
        />
        <Button
          label="Save version"
          icon="aw-icon aw-icon-check"
          size="small"
          :loading="saving"
          @click="saveMethodology"
        />
      </div>
    </div>

    <Message v-if="validationErrors.length" severity="error">
      <ul class="err-list">
        <li v-for="(err, idx) in validationErrors" :key="idx">
          <strong>{{ err.field }}:</strong> {{ err.message }}
        </li>
      </ul>
    </Message>
    <Message v-else-if="validationOk === true" severity="success">
      Methodology is valid.
    </Message>

    <!-- Core settings -->
    <section class="meth-section">
      <h3>General &amp; Scoring Rules</h3>
      <div class="form-grid">
        <label class="field">
          <span>Name</span>
          <InputText v-model="draft.name" />
        </label>
        <label class="field">
          <span>Rating rule</span>
          <Select v-model="draft.rating_rule" :options="RULE_OPTIONS" />
        </label>
        <label class="field field--wide">
          <span>Score formula (uses group IDs, +, -, *, /, round, min, max, abs)</span>
          <InputText v-model="draft.score_formula" placeholder="round(IR * 0.8 + CR * 0.2)" />
        </label>
        <label class="field">
          <span>Never-audited units</span>
          <Select v-model="draft.coverage.never_audited" :options="NEVER_AUDITED_OPTIONS" />
        </label>
        <label class="field">
          <span>Engagement due rule</span>
          <Select v-model="draft.coverage.engagement_due" :options="ENGAGEMENT_DUE_OPTIONS" />
        </label>
        <label class="field">
          <span>Override direction</span>
          <Select v-model="draft.override.direction" :options="DIRECTION_OPTIONS" />
        </label>
        <div class="field-checks">
          <label class="check-row">
            <Checkbox v-model="draft.override.allowed" binary />
            <span>Allow overrides</span>
          </label>
          <label class="check-row">
            <Checkbox v-model="draft.override.justification_required" binary />
            <span>Require override justification</span>
          </label>
        </div>
        <label class="field">
          <span>Audit opinions (comma-separated, best first; N/A is always available)</span>
          <InputText v-model="opinionsText" />
        </label>
        <label class="field">
          <span>Plan line types (comma-separated)</span>
          <InputText v-model="lineTypesText" />
        </label>
      </div>
    </section>

    <!-- Factor groups + Effective weights -->
    <section class="meth-section">
      <div class="section-top">
        <h3>Factor Groups</h3>
        <Button label="Add group" icon="aw-icon aw-icon-plus" size="small" text @click="addGroup" />
      </div>
      <table class="edit-table">
        <thead>
          <tr>
            <th>Group ID</th>
            <th>Name</th>
            <th>Aggregation</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="(g, idx) in draft.groups" :key="idx">
            <td><InputText v-model="g.id" class="w-sm" /></td>
            <td><InputText v-model="g.name" class="w-full" /></td>
            <td><Select v-model="g.aggregation" :options="AGG_OPTIONS" /></td>
            <td>
              <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" @click="removeGroup(idx)" />
            </td>
          </tr>
        </tbody>
      </table>

      <div v-if="weights.length" class="effective-weights">
        <h4>Effective group weights</h4>
        <table class="edit-table">
          <thead>
            <tr>
              <th>Group</th>
              <th>Factors</th>
              <th>Min → Max</th>
              <th>Max score contribution</th>
              <th>Effective share</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="w in weights" :key="w.group_id">
              <td><strong>{{ w.group_id }}</strong> ({{ w.name }})</td>
              <td>{{ w.factor_count }}</td>
              <td>{{ w.min_group_value }} → {{ w.max_group_value }}</td>
              <td>{{ w.max_contribution ?? '—' }}</td>
              <td>{{ w.effective_share !== null ? `${(w.effective_share * 100).toFixed(1)}%` : '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Factors -->
    <section class="meth-section">
      <div class="section-top">
        <h3>Factors ({{ draft.factors.length }})</h3>
        <Button label="Add factor" icon="aw-icon aw-icon-plus" size="small" text @click="addFactor" />
      </div>
      <div class="table-wrap">
        <table class="edit-table">
          <thead>
            <tr>
              <th>Factor ID</th>
              <th>Group</th>
              <th>Name</th>
              <th>Min</th>
              <th>Max</th>
              <th>Weight</th>
              <th>Guidance</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-for="(f, idx) in draft.factors" :key="idx">
              <td><InputText v-model="f.id" class="w-md" /></td>
              <td>
                <Select
                  v-model="f.group"
                  :options="draft.groups.map(g => g.id)"
                  class="w-sm"
                />
              </td>
              <td><InputText v-model="f.name" class="w-lg" /></td>
              <td><InputNumber v-model="f.scale_min" class="w-xs" :use-grouping="false" /></td>
              <td><InputNumber v-model="f.scale_max" class="w-xs" :use-grouping="false" /></td>
              <td><InputNumber v-model="f.weight" class="w-xs" :min-fraction-digits="0" :max-fraction-digits="2" /></td>
              <td><InputText v-model="f.guidance" class="w-lg" /></td>
              <td>
                <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" @click="removeFactor(idx)" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Ratings -->
    <section class="meth-section">
      <div class="section-top">
        <h3>Rating Scale (highest risk first)</h3>
        <Button label="Add rating" icon="aw-icon aw-icon-plus" size="small" text @click="addRating" />
      </div>
      <table class="edit-table">
        <thead>
          <tr>
            <th>Rating ID</th>
            <th>Label</th>
            <th v-if="draft.rating_rule === 'bands'">Min score</th>
            <th>Cycle years</th>
            <th>Colour</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="(r, idx) in draft.ratings" :key="idx">
            <td><InputText v-model="r.id" class="w-xs" /></td>
            <td><InputText v-model="r.label" class="w-md" /></td>
            <td v-if="draft.rating_rule === 'bands'">
              <InputNumber v-model="r.min_score" class="w-xs" :use-grouping="false" />
            </td>
            <td><InputNumber v-model="r.cycle_years" class="w-xs" :min="1" :use-grouping="false" /></td>
            <td><InputText v-model="r.colour" class="w-sm" placeholder="#DC2626" /></td>
            <td>
              <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" @click="removeRating(idx)" />
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Coverage scenarios -->
    <section class="meth-section">
      <div class="section-top">
        <h3>Named Coverage Scenarios</h3>
        <Button label="Add scenario" icon="aw-icon aw-icon-plus" size="small" text @click="addScenario" />
      </div>
      <table v-if="draft.coverage_scenarios.length" class="edit-table">
        <thead>
          <tr>
            <th>Scenario ID</th>
            <th>Name</th>
            <th v-for="r in draft.ratings" :key="r.id">{{ r.id }} cycle</th>
            <th>Default active</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="(sc, idx) in draft.coverage_scenarios" :key="idx">
            <td><InputText v-model="sc.id" class="w-md" /></td>
            <td><InputText v-model="sc.name" class="w-md" /></td>
            <td v-for="r in draft.ratings" :key="r.id">
              <InputNumber v-model="sc.cycle_years[r.id]" class="w-xs" :min="1" :use-grouping="false" />
            </td>
            <td><Checkbox v-model="sc.active" binary /></td>
            <td>
              <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" @click="removeScenario(idx)" />
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="muted">No alternative cycle scenarios configured (e.g. 1/2/3 vs 1/3/5).</p>
    </section>

    <!-- Version history -->
    <section v-if="payload.versions.length" class="meth-section">
      <h3>Version History</h3>
      <table class="edit-table">
        <thead>
          <tr>
            <th>Version</th>
            <th>Name</th>
            <th>Rule</th>
            <th>Factors</th>
            <th>Saved</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="v in payload.versions" :key="v.version">
            <td><strong>v{{ v.version }}</strong></td>
            <td>{{ v.name }}</td>
            <td>{{ v.rating_rule }}</td>
            <td>{{ v.factor_count }}</td>
            <td>{{ v.updated_at || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>

<style scoped>
.meth-panel {
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
}

.meth-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.75rem;
}

.meth-toolbar__left,
.meth-toolbar__actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.meth-toolbar h2 {
  margin: 0;
  font-size: var(--aw-text-lg);
}

.meth-section {
  padding: 1rem 1.1rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.meth-section h3 {
  margin: 0 0 0.75rem;
  font-size: var(--aw-text-md);
}

.meth-section h4 {
  margin: 0.9rem 0 0.45rem;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}

.section-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 0.5rem;
}

.section-top h3 {
  margin: 0;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 0.75rem;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}

.field--wide {
  grid-column: span 2;
}

.field-checks {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 0.4rem;
}

.check-row {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  font-size: var(--aw-text-sm);
}

.table-wrap {
  overflow-x: auto;
}

.edit-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-sm);
}

.edit-table th,
.edit-table td {
  padding: 0.35rem 0.4rem;
  border-bottom: 1px solid var(--aw-border);
  text-align: left;
  vertical-align: middle;
}

.edit-table th {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  font-weight: 600;
}

.w-xs { width: 4.5rem; }
.w-sm { width: 7rem; }
.w-md { width: 10rem; }
.w-lg { width: 14rem; }
.w-full { width: 100%; }

.err-list {
  margin: 0;
  padding-left: 1.1rem;
  font-size: var(--aw-text-sm);
}

.muted {
  margin: 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}
</style>
