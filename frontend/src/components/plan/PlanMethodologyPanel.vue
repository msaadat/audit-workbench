<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Select from 'primevue/select'

import { api } from '../../api'
import type {
  PlanEffectiveWeight,
  PlanMethodology,
  PlanMethodologyPayload,
} from '../../planTypes'
import { sentenceCase } from '../../format'
import PlanChipList from './PlanChipList.vue'
import { planDate } from './planFormat'
import { ratingTones, toneStyle } from './planTones'

const props = defineProps<{
  workspaceId: string
  payload: PlanMethodologyPayload
}>()

const emit = defineEmits<{
  saved: []
}>()

const toast = useToast()

// Stored values are identifiers; a reader is shown what each one does.
const AGG_OPTIONS = [
  { value: 'sum', label: 'Sum' },
  { value: 'mean', label: 'Average' },
  { value: 'max', label: 'Highest' },
  { value: 'weighted_sum', label: 'Weighted sum' },
  { value: 'weighted_mean', label: 'Weighted average' },
]
const RULE_OPTIONS = [
  { value: 'bands', label: 'Score bands' },
  { value: 'matrix', label: 'Matrix' },
]
const DIRECTION_OPTIONS = [
  { value: 'any', label: 'Up or down' },
  { value: 'up_only', label: 'Up only' },
]
const NEVER_AUDITED_OPTIONS = [
  { value: 'due', label: 'Treat as due' },
  { value: 'not_due', label: 'Treat as not due' },
]
const ENGAGEMENT_DUE_OPTIONS = [
  { value: 'any_unit_due', label: 'Due when any unit is due' },
  { value: 'all_units_due', label: 'Due when every unit is due' },
]
const ENGAGEMENT_RATING_LABELS: Record<string, string> = {
  highest: 'its highest unit rating',
}

function optionLabel(options: Array<{ value: string; label: string }>, value: string | null | undefined): string {
  return options.find(o => o.value === value)?.label ?? sentenceCase(value)
}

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
const weights = ref<PlanEffectiveWeight[]>([])
const validationErrors = ref<Array<{ field: string; message: string }>>([])
const validationOk = ref<boolean | null>(null)
const saving = ref(false)
const validating = ref(false)
const editing = ref(false)

const saved = computed(() => props.payload.methodology)
const nextVersion = computed(() => (saved.value?.version ?? 0) + 1)

function syncFromProps() {
  const src = props.payload.methodology
    ? JSON.parse(JSON.stringify(props.payload.methodology)) as PlanMethodology
    : blankMethodology()
  draft.value = src
  weights.value = props.payload.effective_weights || []
  validationErrors.value = []
  validationOk.value = null
}

watch(
  () => props.payload,
  () => {
    syncFromProps()
    // With nothing saved there is nothing to read: the editor is the page.
    editing.value = !props.payload.methodology
  },
  { immediate: true },
)

function startEdit() {
  syncFromProps()
  editing.value = true
}

function cancelEdit() {
  syncFromProps()
  editing.value = false
}

function loadStarter() {
  draft.value = weightedSumStarter()
  void runValidate()
}

function buildPayload(): PlanMethodology {
  return { ...draft.value }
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
      summary: `Saved methodology version ${res.methodology?.version ?? 1}`,
      life: 3000,
    })
    editing.value = false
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
    colour: '',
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

// --- Read view ---
const savedWeights = computed(() => props.payload.effective_weights || [])
const ratingPalette = computed(() => ratingTones(saved.value?.ratings ?? []))

function ratingStyle(id: string) {
  return toneStyle(ratingPalette.value[id])
}

function weightFor(groupId: string) {
  return savedWeights.value.find(w => w.group_id === groupId) ?? null
}

const factorsByGroup = computed(() => {
  const m = saved.value
  if (!m) return []
  return m.groups.map(g => ({ group: g, factors: m.factors.filter(f => f.group === g.id) }))
})

const anyWeights = computed(() => (saved.value?.factors ?? []).some(f => f.weight !== null && f.weight !== undefined))

const matrixGrid = computed(() => {
  const m = saved.value
  if (!m || m.rating_rule !== 'matrix' || !m.matrix_bands || !m.rating_matrix) return null
  const cell = (row: string, col: string) =>
    m.rating_matrix!.find(c => c.row_band === row && c.column_band === col)?.rating ?? ''
  return {
    rowGroup: m.matrix_row_group ?? '',
    columnGroup: m.matrix_column_group ?? '',
    rows: m.matrix_bands.row.map(r => r.band),
    columns: m.matrix_bands.column.map(c => c.band),
    cell,
  }
})

const overrideSentence = computed(() => {
  const o = saved.value?.override
  if (!o) return ''
  if (!o.allowed) return 'Not allowed: every unit keeps its computed rating.'
  const direction = o.direction === 'up_only' ? 'Allowed upward only' : 'Allowed up or down'
  return `${direction}${o.justification_required ? ', with a written justification' : ''}.`
})

const engagementSentence = computed(() => {
  const c = saved.value?.coverage
  if (!c) return ''
  const due = optionLabel(ENGAGEMENT_DUE_OPTIONS, c.engagement_due)
  const rating = ENGAGEMENT_RATING_LABELS[c.engagement_rating] ?? sentenceCase(c.engagement_rating).toLowerCase()
  return `${due}, and rated at ${rating}.`
})
</script>

<template>
  <div class="meth-panel">
    <!-- Read view: the methodology in force, said plainly -->
    <template v-if="!editing && saved">
      <div class="meth-toolbar">
        <div>
          <h2>{{ saved.name }}</h2>
          <p class="meth-sub">
            Version {{ saved.version }}
            <template v-if="saved.updated_at"> · saved {{ planDate(saved.updated_at) }}</template>
            <template v-if="saved.updated_by"> by {{ saved.updated_by }}</template>
          </p>
        </div>
        <Button
          label="Edit as new version"
          icon="aw-icon aw-icon-pencil"
          size="small"
          severity="secondary"
          outlined
          @click="startEdit"
        />
      </div>

      <section class="meth-section">
        <h3>Scoring</h3>
        <dl class="facts">
          <dt>Score</dt>
          <dd><code class="formula">{{ saved.score_formula }}</code></dd>
          <dt>Rating rule</dt>
          <dd>{{ optionLabel(RULE_OPTIONS, saved.rating_rule) }}</dd>
        </dl>
        <table class="edit-table read-table">
          <thead>
            <tr>
              <th>Group</th>
              <th>Combined as</th>
              <th class="num">Factors</th>
              <th class="num">Range</th>
              <th class="num">Share of score</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="g in saved.groups" :key="g.id">
              <td><span class="mono">{{ g.id }}</span> {{ g.name }}</td>
              <td>{{ optionLabel(AGG_OPTIONS, g.aggregation) }}</td>
              <td class="num mono">{{ weightFor(g.id)?.factor_count ?? '—' }}</td>
              <td class="num mono">
                <template v-if="weightFor(g.id)">{{ weightFor(g.id)!.min_group_value }}–{{ weightFor(g.id)!.max_group_value }}</template>
                <template v-else>—</template>
              </td>
              <td class="num mono">
                {{ weightFor(g.id)?.effective_share != null ? `${(weightFor(g.id)!.effective_share! * 100).toFixed(1)}%` : '—' }}
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="meth-section">
        <h3>Factors <span class="count-note">{{ saved.factors.length }}</span></h3>
        <table class="edit-table read-table">
          <thead>
            <tr>
              <th>Factor</th>
              <th class="num">Scale</th>
              <th v-if="anyWeights" class="num">Weight</th>
              <th>Guidance</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="block in factorsByGroup" :key="block.group.id">
              <tr class="group-row">
                <td :colspan="anyWeights ? 4 : 3">{{ block.group.name }}</td>
              </tr>
              <tr v-for="f in block.factors" :key="f.id">
                <td>{{ f.name }}</td>
                <td class="num mono">{{ f.scale_min }}–{{ f.scale_max }}</td>
                <td v-if="anyWeights" class="num mono">{{ f.weight ?? '—' }}</td>
                <td class="muted-cell">{{ f.guidance || '—' }}</td>
              </tr>
            </template>
          </tbody>
        </table>
      </section>

      <section class="meth-section">
        <h3>Rating scale</h3>
        <table class="edit-table read-table">
          <thead>
            <tr>
              <th>Rating</th>
              <th v-if="saved.rating_rule === 'bands'" class="num">From score</th>
              <th>Audit cycle</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in saved.ratings" :key="r.id">
              <td><span class="rating-pill" :style="ratingStyle(r.id)">{{ r.id }}</span> {{ r.label }}</td>
              <td v-if="saved.rating_rule === 'bands'" class="num mono">{{ r.min_score ?? '—' }}</td>
              <td>{{ r.cycle_years === 1 ? 'Every year' : `Every ${r.cycle_years} years` }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="matrixGrid" class="matrix">
          <h4>Rating matrix: {{ matrixGrid.rowGroup }} by {{ matrixGrid.columnGroup }}</h4>
          <table class="edit-table matrix-table">
            <thead>
              <tr>
                <th />
                <th v-for="c in matrixGrid.columns" :key="c">{{ c }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in matrixGrid.rows" :key="row">
                <th>{{ row }}</th>
                <td v-for="c in matrixGrid.columns" :key="c">
                  <span v-if="matrixGrid.cell(row, c)" class="rating-pill" :style="ratingStyle(matrixGrid.cell(row, c))">
                    {{ matrixGrid.cell(row, c) }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="meth-section">
        <h3>Coverage and overrides</h3>
        <dl class="facts">
          <dt>Never-audited units</dt>
          <dd>{{ optionLabel(NEVER_AUDITED_OPTIONS, saved.coverage.never_audited) }}</dd>
          <dt>Multi-unit engagements</dt>
          <dd>{{ engagementSentence }}</dd>
          <dt>Rating overrides</dt>
          <dd>{{ overrideSentence }}</dd>
        </dl>
        <template v-if="saved.coverage_scenarios.length">
          <h4>Coverage scenarios</h4>
          <table class="edit-table read-table">
            <thead>
              <tr>
                <th>Scenario</th>
                <th v-for="r in saved.ratings" :key="r.id" class="num">{{ r.label }}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              <tr v-for="sc in saved.coverage_scenarios" :key="sc.id">
                <td>{{ sc.name }}</td>
                <td v-for="r in saved.ratings" :key="r.id" class="num mono">{{ sc.cycle_years[r.id] ?? '—' }}</td>
                <td><span v-if="sc.active" class="active-note">Default</span></td>
              </tr>
            </tbody>
          </table>
          <p class="hint">Cycle lengths in years. The plan can switch between scenarios to compare coverage.</p>
        </template>
      </section>

      <section class="meth-section">
        <h3>Vocabulary</h3>
        <dl class="facts">
          <dt>Audit opinions</dt>
          <dd class="chips">
            <span v-for="o in saved.opinions" :key="o" class="chip">{{ o }}</span>
            <span class="chip chip--quiet" title="Always offered, for engagements that issue no rating">N/A</span>
          </dd>
          <dt>Plan line types</dt>
          <dd class="chips">
            <span v-for="t in saved.plan_line_types" :key="t" class="chip">{{ t }}</span>
          </dd>
        </dl>
      </section>
    </template>

    <!-- Editor: changes are saved as a new version, never over the one in force -->
    <template v-else>
      <div class="meth-toolbar">
        <div>
          <h2>{{ saved ? `Editing version ${nextVersion}` : 'Set up the methodology' }}</h2>
          <p class="meth-sub">
            {{ saved
              ? `Saving keeps version ${saved.version} in the history; assessments already scored stay on the version they used.`
              : 'Define how units are scored and rated. Nothing is scored until a version is saved.' }}
          </p>
        </div>
        <div class="meth-toolbar__actions">
          <Button v-if="saved" label="Cancel" size="small" severity="secondary" text @click="cancelEdit" />
          <Button
            label="Check"
            icon="aw-icon aw-icon-list-checks"
            size="small"
            severity="secondary"
            outlined
            :loading="validating"
            @click="runValidate"
          />
          <Button
            :label="`Save as version ${nextVersion}`"
            icon="aw-icon aw-icon-check"
            size="small"
            :loading="saving"
            @click="saveMethodology"
          />
        </div>
      </div>

      <div v-if="!saved" class="starter-box">
        <div>
          <strong>Start from a template</strong>
          <p>
            The form below holds a minimal two-group methodology. The weighted-sum starter fills in ten inherent-risk
            and two control-risk factors, a High/Medium/Low scale and two coverage scenarios, ready to adjust.
          </p>
        </div>
        <Button label="Use the weighted-sum starter" size="small" severity="secondary" outlined @click="loadStarter" />
      </div>

      <Message v-if="validationErrors.length" severity="error">
        <ul class="err-list">
          <li v-for="(err, idx) in validationErrors" :key="idx">
            <strong>{{ err.field }}:</strong> {{ err.message }}
          </li>
        </ul>
      </Message>
      <Message v-else-if="validationOk === true" severity="success">
        The methodology is valid.
      </Message>

      <section class="meth-section">
        <h3>General and scoring rules</h3>
        <div class="form-grid">
          <label class="field">
            <span>Name</span>
            <InputText v-model="draft.name" />
          </label>
          <label class="field">
            <span>Rating rule</span>
            <Select v-model="draft.rating_rule" :options="RULE_OPTIONS" option-label="label" option-value="value" />
          </label>
          <label class="field field--wide">
            <span>Score formula (group IDs with + − × ÷, round, min, max, abs)</span>
            <InputText v-model="draft.score_formula" class="mono" placeholder="round(IR * 0.8 + CR * 0.2)" />
          </label>
          <label class="field">
            <span>Never-audited units</span>
            <Select
              v-model="draft.coverage.never_audited"
              :options="NEVER_AUDITED_OPTIONS"
              option-label="label"
              option-value="value"
            />
          </label>
          <label class="field">
            <span>Multi-unit engagements</span>
            <Select
              v-model="draft.coverage.engagement_due"
              :options="ENGAGEMENT_DUE_OPTIONS"
              option-label="label"
              option-value="value"
            />
          </label>
          <label class="field">
            <span>Overrides may move a rating</span>
            <Select
              v-model="draft.override.direction"
              :options="DIRECTION_OPTIONS"
              option-label="label"
              option-value="value"
              :disabled="!draft.override.allowed"
            />
          </label>
          <div class="field-checks">
            <label class="check-row">
              <Checkbox v-model="draft.override.allowed" binary />
              <span>Allow rating overrides</span>
            </label>
            <label class="check-row">
              <Checkbox v-model="draft.override.justification_required" binary :disabled="!draft.override.allowed" />
              <span>Require a justification</span>
            </label>
          </div>
          <div class="field field--wide">
            <span>Audit opinions, best first (N/A is always offered)</span>
            <PlanChipList v-model="draft.opinions" label="Audit opinions" placeholder="Add an opinion" />
          </div>
          <div class="field field--wide">
            <span>Plan line types</span>
            <PlanChipList v-model="draft.plan_line_types" label="Plan line types" placeholder="Add a type" />
          </div>
        </div>
      </section>

      <section class="meth-section">
        <div class="section-top">
          <h3>Factor groups</h3>
          <Button label="Add group" icon="aw-icon aw-icon-plus" size="small" text severity="secondary" @click="addGroup" />
        </div>
        <table class="edit-table">
          <thead>
            <tr>
              <th>Group ID</th>
              <th>Name</th>
              <th>Combined as</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-for="(g, idx) in draft.groups" :key="idx">
              <td><InputText v-model="g.id" class="w-sm" /></td>
              <td><InputText v-model="g.name" class="w-full" /></td>
              <td><Select v-model="g.aggregation" :options="AGG_OPTIONS" option-label="label" option-value="value" /></td>
              <td>
                <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" :aria-label="`Remove ${g.name}`" @click="removeGroup(idx)" />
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
                <th class="num">Factors</th>
                <th class="num">Range</th>
                <th class="num">Most it adds</th>
                <th class="num">Share of score</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="w in weights" :key="w.group_id">
                <td><span class="mono">{{ w.group_id }}</span> {{ w.name }}</td>
                <td class="num mono">{{ w.factor_count }}</td>
                <td class="num mono">{{ w.min_group_value }}–{{ w.max_group_value }}</td>
                <td class="num mono">{{ w.max_contribution ?? '—' }}</td>
                <td class="num mono">{{ w.effective_share !== null ? `${(w.effective_share * 100).toFixed(1)}%` : '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="meth-section">
        <div class="section-top">
          <h3>Factors <span class="count-note">{{ draft.factors.length }}</span></h3>
          <Button label="Add factor" icon="aw-icon aw-icon-plus" size="small" text severity="secondary" @click="addFactor" />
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
                  <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" :aria-label="`Remove ${f.name}`" @click="removeFactor(idx)" />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="meth-section">
        <div class="section-top">
          <h3>Rating scale, highest risk first</h3>
          <Button label="Add rating" icon="aw-icon aw-icon-plus" size="small" text severity="secondary" @click="addRating" />
        </div>
        <table class="edit-table">
          <thead>
            <tr>
              <th>Rating ID</th>
              <th>Label</th>
              <th v-if="draft.rating_rule === 'bands'">From score</th>
              <th>Audit every (years)</th>
              <th>Colour in Excel export</th>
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
              <td><InputText v-model="r.colour" class="w-sm mono" placeholder="Optional hex" /></td>
              <td>
                <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" :aria-label="`Remove ${r.label}`" @click="removeRating(idx)" />
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="meth-section">
        <div class="section-top">
          <h3>Coverage scenarios</h3>
          <Button label="Add scenario" icon="aw-icon aw-icon-plus" size="small" text severity="secondary" @click="addScenario" />
        </div>
        <table v-if="draft.coverage_scenarios.length" class="edit-table">
          <thead>
            <tr>
              <th>Scenario ID</th>
              <th>Name</th>
              <th v-for="r in draft.ratings" :key="r.id">{{ r.label }} (years)</th>
              <th>Default</th>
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
                <Button icon="aw-icon aw-icon-trash-2" severity="danger" text size="small" :aria-label="`Remove ${sc.name}`" @click="removeScenario(idx)" />
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="hint">No alternative cycles yet, such as 1/2/3 years beside 1/3/5.</p>
      </section>
    </template>

    <!-- Version history -->
    <section v-if="payload.versions.length" class="meth-section">
      <h3>Version history</h3>
      <table class="edit-table read-table">
        <thead>
          <tr>
            <th>Version</th>
            <th>Name</th>
            <th>Rating rule</th>
            <th class="num">Factors</th>
            <th>Saved</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="v in payload.versions" :key="v.version">
            <td class="mono">{{ v.version }}</td>
            <td>{{ v.name }}</td>
            <td>{{ optionLabel(RULE_OPTIONS, v.rating_rule) }}</td>
            <td class="num mono">{{ v.factor_count }}</td>
            <td>{{ planDate(v.updated_at) }}<template v-if="v.updated_by"> · {{ v.updated_by }}</template></td>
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
  gap: var(--aw-space-4);
}

.meth-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: var(--aw-space-3);
}

.meth-toolbar h2 {
  margin: 0;
  font-size: var(--aw-text-lg);
  color: var(--aw-ink-strong);
}

.meth-sub {
  margin: 0.2rem 0 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
  max-width: var(--aw-measure);
}

.meth-toolbar__actions {
  display: flex;
  align-items: center;
  gap: var(--aw-space-2);
}

.meth-section {
  padding: var(--aw-space-4);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

.meth-section h3 {
  margin: 0 0 var(--aw-space-3);
  font-size: var(--aw-text-base);
  font-weight: 650;
  color: var(--aw-ink-strong);
}

.meth-section h4 {
  margin: var(--aw-space-4) 0 var(--aw-space-2);
  font-size: var(--aw-text-sm);
  font-weight: 600;
  color: var(--aw-ink-soft);
}

.count-note {
  margin-left: 0.25rem;
  color: var(--aw-muted);
  font-weight: 500;
}

.section-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--aw-space-2);
}

.section-top h3 {
  margin: 0;
}

.facts {
  display: grid;
  grid-template-columns: 12rem minmax(0, 1fr);
  gap: 0.55rem var(--aw-space-4);
  margin: 0 0 var(--aw-space-3);
  font-size: var(--aw-text-sm);
}

.facts:last-child {
  margin-bottom: 0;
}

.facts dt {
  color: var(--aw-muted);
  font-weight: 600;
}

.facts dd {
  margin: 0;
  color: var(--aw-ink);
}

.formula {
  font-family: var(--aw-font-mono);
  padding: 0.1rem 0.4rem;
  border-radius: 4px;
  background: var(--aw-raised);
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
}

.chip {
  padding: 0.1rem 0.55rem;
  border-radius: 999px;
  background: var(--aw-raised);
  font-size: var(--aw-text-sm);
}

.chip--quiet {
  color: var(--aw-muted);
  border: 1px dashed var(--aw-border-strong);
  background: transparent;
}

.rating-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.6rem;
  margin-right: 0.35rem;
  padding: 0.05rem 0.4rem;
  border: 1px solid;
  border-radius: 999px;
  font-size: var(--aw-text-xs);
  font-weight: 650;
}

.active-note {
  color: var(--aw-teal);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}

.group-row td {
  padding-top: var(--aw-space-3);
  color: var(--aw-ink-soft);
  font-weight: 600;
  font-size: var(--aw-text-xs);
}

.muted-cell {
  color: var(--aw-ink-soft);
}

.matrix-table {
  width: auto;
}

.matrix-table th,
.matrix-table td {
  text-align: center;
}

.starter-box {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--aw-space-3);
  padding: var(--aw-space-3) var(--aw-space-4);
  border: 1px dashed var(--aw-border-strong);
  border-radius: var(--aw-radius-surface);
  font-size: var(--aw-text-sm);
}

.starter-box p {
  margin: 0.2rem 0 0;
  color: var(--aw-ink-soft);
  max-width: var(--aw-measure);
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: var(--aw-space-3);
}

.field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  font-weight: 600;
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

.read-table td {
  padding: 0.5rem 0.5rem;
  vertical-align: top;
}

.edit-table th {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.02em;
}

.edit-table tbody tr:last-child > td {
  border-bottom: none;
}

.num {
  text-align: right !important;
}

.mono {
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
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

.hint {
  margin: var(--aw-space-2) 0 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}
</style>
