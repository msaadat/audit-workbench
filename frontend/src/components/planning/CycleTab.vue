<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import Button from 'primevue/button'
import { useToast } from 'primevue/usetoast'

import { api, ApiError } from '../../api'
import { useSession } from '../../composables/useSession'
import type {
  CycleEdge, CycleGraph, CycleShape, PlanningPayload, RcmMatrix, WorkspaceSummary,
} from '../../types'
import CycleRulesetReview from '../doc-tests/CycleRulesetReview.vue'
import CycleRulesPanel from './CycleRulesPanel.vue'
import CycleStrip from './CycleStrip.vue'
import CycleStepsEditor from './CycleStepsEditor.vue'
import UiEmptyState from '../ui/UiEmptyState.vue'
import { plural } from '../../format'

/**
 * The cycle: the steps of the process, what records each one holds, and how
 * they relate.
 *
 * One artifact in two layers, and one page for both. The *shape* — steps,
 * document roles, populations — is authored after the memorandum from nothing
 * extracted, so this page has something to draw from the moment planning
 * finishes. The *bindings* — which fields join and which must agree — are
 * authored after the schemas by the cycle-rules stage, and fill in on the same
 * strip when they exist.
 *
 * Skeleton-first drawing: by default the strip draws only the structural flow
 * (join keys, anchor, table joins) so dense rulesets stay readable and render
 * immediately. Assertions are listed beside the strip grouped by role pair and
 * drawn on the strip when the auditor focuses a node, step, role pair, rule,
 * or cycle vouch test's `assertion_scope`.
 *
 * Each matrix has its own cycle (framework 4f): the default's is the
 * engagement's, another's is in its record, with rules of its own. Once a
 * second matrix has one, a switcher picks whose cycle is drawn, edited and
 * reviewed.
 */

type AssertionFocus =
  | { kind: 'skeleton' }
  | { kind: 'all' }
  | { kind: 'node'; node: string }
  | { kind: 'step'; step: string }
  | { kind: 'pair'; pairKey: string; label: string }
  | { kind: 'rule'; ruleId: string; label: string }
  | { kind: 'test'; testId: string; title: string; scope: string[] }

interface ScopedCycleTest {
  id: string
  title: string
  rcm_id: string | null
  assertion_scope: string[]
}

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const toast = useToast()
const session = useSession()

const graph = ref<CycleGraph | null>(null)
const shape = ref<CycleShape | null>(null)
const cycleTests = ref<ScopedCycleTest[]>([])
const loading = ref(true)
const editing = ref(false)
const reviewOpen = ref(false)
const showAllFields = ref(false)
const focus = ref<AssertionFocus>({ kind: 'skeleton' })
const matrices = ref<RcmMatrix[]>([])
const matrix = ref('default')

const base = computed(() => `/api/workspaces/${props.workspace.id}`)
/** The matrices with a cycle to show: the default, and any drafted or given steps. */
const cycled = computed(() => matrices.value.filter(entry => entry.default || entry.drafted || entry.cycle))
const matrixQuery = computed(() => (matrix.value === 'default' ? '' : `?matrix=${encodeURIComponent(matrix.value)}`))
const approverId = computed(() => session.user.value?.email ?? '')

const hasCycle = computed(() => (graph.value?.steps.length ?? 0) > 0)

const allAssertions = computed(() =>
  (graph.value?.edges ?? []).filter(edge => edge.kind === 'assert'),
)

const hasRules = computed(() => {
  const g = graph.value
  if (!g) return false
  return g.edges.length > 0 || g.steps.some(step => step.stated.length > 0)
})

const title = computed(() => {
  const name = graph.value?.name?.trim()
  if (!name) return 'Cycle'
  return /cycle$/i.test(name) ? name : `${name} cycle`
})

/** What the header says the strip contains, counted from what is drawn. */
const counts = computed(() => {
  const steps = graph.value?.steps ?? []
  const types = new Set(
    steps.flatMap(step => step.documents.map(document => document.document_type)),
  )
  const populations = new Set(
    steps.flatMap(step => step.populations.map(population => population.table)),
  )
  return [
    plural(steps.length, 'step'),
    plural(types.size, 'document type'),
    plural(populations.size, 'population'),
  ].join(' · ')
})

const rulesStatus = computed(() => {
  const ruleset = graph.value?.ruleset
  if (!ruleset) return 'no cycle rules yet'
  if (ruleset.status === 'approved') return 'rules approved'
  if (ruleset.status === 'proposed') return 'rules proposed, awaiting approval'
  return `rules ${ruleset.status}`
})

/** Canonical order of roles in the cycle so role-pair keys match CycleRulesPanel. */
const roleOrder = computed(() => {
  const order = new Map<string, number>()
  let idx = 0
  for (const step of graph.value?.steps ?? []) {
    for (const doc of step.documents) {
      if (!order.has(doc.node)) order.set(doc.node, idx++)
    }
  }
  return order
})

function canonicalPairKey(edge: CycleEdge): string {
  const a = edge.from.node
  const b = edge.to.node
  if (a === b) return `${a}::${a}`
  const ai = roleOrder.value.get(a) ?? Number.MAX_SAFE_INTEGER
  const bi = roleOrder.value.get(b) ?? Number.MAX_SAFE_INTEGER
  return ai <= bi ? `${a}::${b}` : `${b}::${a}`
}

/**
 * Assertions currently drawn on the strip.
 *
 * Empty set in skeleton mode (joins, anchor and table joins only), `null` when
 * showing every assertion, or the scoped subset for the active selection.
 */
const visibleAssertions = computed<ReadonlySet<string> | null>(() => {
  const current = focus.value
  if (current.kind === 'all') return null
  if (current.kind === 'skeleton') return new Set()
  if (current.kind === 'rule') return new Set([current.ruleId])
  if (current.kind === 'test') return new Set(current.scope)
  if (current.kind === 'node') {
    return new Set(
      allAssertions.value
        .filter(edge => edge.from.node === current.node || edge.to.node === current.node)
        .map(edge => edge.rule_id),
    )
  }
  if (current.kind === 'step') {
    return new Set(
      allAssertions.value
        .filter(edge => edge.from.step === current.step || edge.to.step === current.step)
        .map(edge => edge.rule_id),
    )
  }
  return new Set(
    allAssertions.value
      .filter(edge => canonicalPairKey(edge) === current.pairKey)
      .map(edge => edge.rule_id),
  )
})

const drawnAssertionCount = computed(() => {
  const visible = visibleAssertions.value
  if (visible === null) return allAssertions.value.length
  return allAssertions.value.filter(edge => visible.has(edge.rule_id)).length
})

const selectedNode = computed(() =>
  focus.value.kind === 'node' ? focus.value.node : null,
)
const selectedStep = computed(() =>
  focus.value.kind === 'step' ? focus.value.step : null,
)
const activePairKey = computed(() =>
  focus.value.kind === 'pair' ? focus.value.pairKey : null,
)
const selectedRuleId = computed(() =>
  focus.value.kind === 'rule' ? focus.value.ruleId : null,
)
const selectedTestId = computed(() =>
  focus.value.kind === 'test' ? focus.value.testId : '',
)
const testScopeSet = computed<ReadonlySet<string> | null>(() =>
  focus.value.kind === 'test' ? new Set(focus.value.scope) : null,
)

const focusSummary = computed(() => {
  const current = focus.value
  const total = allAssertions.value.length
  if (!total) return 'Skeleton view'
  if (current.kind === 'skeleton') {
    return `Skeleton view · ${plural(total, 'assertion')} hidden (click a node, step, or rule)`
  }
  if (current.kind === 'all') {
    return `All ${plural(total, 'assertion')} drawn`
  }
  if (current.kind === 'node') {
    return `Document ${current.node} · ${plural(drawnAssertionCount.value, 'assertion')}`
  }
  if (current.kind === 'step') {
    return `Step ${current.step} · ${plural(drawnAssertionCount.value, 'assertion')}`
  }
  if (current.kind === 'pair') {
    return `${current.label} · ${plural(drawnAssertionCount.value, 'assertion')}`
  }
  if (current.kind === 'rule') {
    return `Rule ${current.label}`
  }
  return `Test ${current.title} · ${plural(drawnAssertionCount.value, 'assertion')} in scope`
})

const LEGEND = [
  { kind: 'join', label: 'links, identifier = identifier' },
  { kind: 'assert', label: 'must agree' },
  { kind: 'anchor', label: 'population row to its document' },
  { kind: 'table_join', label: 'table join' },
] as const

function onSelectNode(nodeId: string | null) {
  focus.value = nodeId ? { kind: 'node', node: nodeId } : { kind: 'skeleton' }
}

function onSelectStep(stepName: string | null) {
  focus.value = stepName ? { kind: 'step', step: stepName } : { kind: 'skeleton' }
}

function onSelectPair(pairKey: string | null, label: string) {
  focus.value = pairKey ? { kind: 'pair', pairKey, label } : { kind: 'skeleton' }
}

function onSelectRule(ruleId: string | null, label: string) {
  focus.value = ruleId ? { kind: 'rule', ruleId, label } : { kind: 'skeleton' }
}

function onSelectEdge(ruleId: string) {
  const edge = allAssertions.value.find(item => item.rule_id === ruleId)
  if (!edge) return
  if (focus.value.kind === 'rule' && focus.value.ruleId === ruleId) {
    focus.value = { kind: 'skeleton' }
    return
  }
  focus.value = {
    kind: 'rule',
    ruleId,
    label: `${edge.from.node}.${edge.from.field} ↔ ${edge.to.node}.${edge.to.field}`,
  }
}

function onSelectTest(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  if (!value) {
    focus.value = { kind: 'skeleton' }
    return
  }
  const found = cycleTests.value.find(item => item.id === value)
  if (!found) {
    focus.value = { kind: 'skeleton' }
    return
  }
  focus.value = {
    kind: 'test',
    testId: found.id,
    title: found.title,
    scope: found.assertion_scope,
  }
}

function toggleAllAssertions() {
  focus.value = focus.value.kind === 'all' ? { kind: 'skeleton' } : { kind: 'all' }
}

function fail(summary: string, error: unknown) {
  toast.add({
    severity: 'error', life: 6000, summary,
    detail: error instanceof ApiError ? error.message : String(error),
  })
}

async function load() {
  loading.value = true
  try {
    const [drawn, planning, testsPayload, files] = await Promise.all([
      api.get<CycleGraph>(`${base.value}/planning/cycle/graph${matrixQuery.value}`),
      api.get<PlanningPayload>(`${base.value}/planning`),
      api.get<{ items?: Array<Record<string, unknown>> }>(`${base.value}/doc-tests`).catch(() => ({ items: [] })),
      api.get<{ items?: RcmMatrix[] }>(`${base.value}/rcm/files`).catch(() => ({ items: [] as RcmMatrix[] })),
    ])
    graph.value = drawn
    matrices.value = files?.items ?? []
    shape.value = matrix.value === 'default'
      ? planning.planning.cycle
      : matrices.value.find(entry => entry.id === matrix.value)?.cycle ?? null
    const rawTests = Array.isArray(testsPayload?.items) ? testsPayload.items : []
    cycleTests.value = rawTests
      .filter(
        item =>
          item.kind === 'cycle_vouch' &&
          Array.isArray(item.assertion_scope) &&
          item.assertion_scope.length > 0,
      )
      .map(item => ({
        id: String(item.id ?? ''),
        title: String(item.title ?? item.id ?? ''),
        rcm_id: item.rcm_id ? String(item.rcm_id) : null,
        assertion_scope: (item.assertion_scope as unknown[]).map(String),
      }))
      .filter(item => item.id !== '')
  } catch (error) {
    fail('Could not load the cycle', error)
  } finally {
    loading.value = false
  }
}

async function showMatrix(id: string) {
  if (id === matrix.value) return
  matrix.value = id
  focus.value = { kind: 'skeleton' }
  await load()
}

async function save(edited: CycleShape) {
  try {
    if (matrix.value === 'default') {
      await api.patch(`${base.value}/planning`, { cycle: edited })
    } else {
      await api.put(`${base.value}/rcm/files/${encodeURIComponent(matrix.value)}/cycle`, edited)
    }
    editing.value = false
    await load()
    emit('changed')
  } catch (error) {
    fail('Could not save the cycle', error)
  }
}

async function onRulesApproved() {
  reviewOpen.value = false
  await load()
  emit('changed')
}

onMounted(load)
</script>

<template>
  <section class="cycle-tab">
    <header class="page-head">
      <div class="cycle-tab__copy">
        <h1>{{ title }}</h1>
        <span v-if="hasCycle" class="cycle-tab__counts" data-testid="cycle-counts">
          {{ counts }} · {{ rulesStatus }}
        </span>
      </div>
      <span class="grow" />
      <div class="cycle-tab__actions">
        <Button
          v-if="hasCycle"
          label="Edit steps"
          size="small"
          outlined
          severity="secondary"
          icon="aw-icon aw-icon-pencil"
          @click="editing = true"
        />
        <Button
          v-if="hasCycle"
          label="Review rules"
          size="small"
          icon="aw-icon aw-icon-list-checks"
          @click="reviewOpen = true"
        />
      </div>
    </header>

    <div v-if="cycled.length > 1" class="aw-segmented cycle-tab__matrices" role="group" aria-label="Matrix">
      <button
        v-for="entry in cycled"
        :key="entry.id"
        type="button"
        :class="{ on: entry.id === matrix }"
        :aria-pressed="entry.id === matrix"
        :data-matrix="entry.id"
        @click="showMatrix(entry.id)"
      >{{ entry.title }}</button>
    </div>

    <UiEmptyState
      v-if="!loading && !hasCycle"
      icon="aw-icon aw-icon-network"
      title="No cycle has been designed"
      description="The cycle is read from the audit planning memorandum's process flow. Ask the agent to design it, or add the steps by hand."
    >
      <Button label="Add the steps" size="small" @click="editing = true" />
    </UiEmptyState>

    <div v-else-if="hasCycle" class="cycle-tab__body">
      <div class="cycle-tab__card">
        <div v-if="allAssertions.length || cycleTests.length" class="cycle-tab__bar">
          <span class="cycle-tab__focus" data-testid="cycle-focus-summary">
            {{ focusSummary }}
          </span>
          <span class="grow" />
          <label v-if="cycleTests.length" class="cycle-tab__test-picker">
            <span>Test scope</span>
            <select
              :value="selectedTestId"
              data-testid="cycle-test-scope"
              aria-label="Focus cycle vouch test assertion scope"
              @change="onSelectTest"
            >
              <option value="">None (skeleton)</option>
              <option v-for="test in cycleTests" :key="test.id" :value="test.id">
                {{ test.id }} — {{ test.title }} ({{ test.assertion_scope.length }})
              </option>
            </select>
          </label>
          <button
            v-if="focus.kind !== 'skeleton'"
            type="button"
            class="cycle-tab__toggle"
            data-testid="cycle-clear-focus"
            @click="focus = { kind: 'skeleton' }"
          >
            Skeleton only
          </button>
          <button
            v-if="allAssertions.length"
            type="button"
            class="cycle-tab__toggle"
            data-testid="cycle-toggle-all-assertions"
            @click="toggleAllAssertions"
          >
            {{ focus.kind === 'all' ? 'Hide assertions' : `Show all ${allAssertions.length}` }}
          </button>
        </div>

        <div class="cycle-tab__scroller">
          <CycleStrip
            :graph="graph!"
            :show-all-fields="showAllFields"
            :visible-assertions="visibleAssertions"
            :selected-node="selectedNode"
            :selected-step="selectedStep"
            :highlighted-rule-id="selectedRuleId"
            @select-node="onSelectNode"
            @select-step="onSelectStep"
            @select-edge="onSelectEdge"
          />
        </div>

        <footer class="cycle-tab__legend">
          <span
            v-for="entry in LEGEND"
            :key="entry.kind"
            :class="['cycle-legend', `cycle-legend--${entry.kind}`]"
          >{{ entry.label }}</span>
          <span class="cycle-tab__note">
            <template v-if="showAllFields">Every induced field is shown.</template>
            <template v-else>Only fields in visible relationships are shown.</template>
            <button type="button" class="cycle-tab__toggle" @click="showAllFields = !showAllFields">
              {{ showAllFields ? 'Show rule fields only' : 'Show all fields' }}
            </button>
          </span>
        </footer>
      </div>

      <CycleRulesPanel
        v-if="hasRules"
        :graph="graph!"
        :active-pair-key="activePairKey"
        :selected-rule-id="selectedRuleId"
        :scoped-assertion-ids="testScopeSet"
        @select-pair="onSelectPair"
        @select-rule="onSelectRule"
      />
    </div>

    <CycleStepsEditor
      v-model="editing"
      :shape="shape"
      :workspace-id="props.workspace.id"
      @save="save"
      @error="(summary, error) => fail(summary, error)"
    />

    <CycleRulesetReview
      v-model="reviewOpen"
      :workspace-id="props.workspace.id"
      :approver-id="approverId"
      :matrix="matrix"
      @approved="onRulesApproved"
      @error="(summary, error) => fail(summary, error)"
    />
  </section>
</template>

<style scoped>
.cycle-tab { display: flex; flex-direction: column; gap: var(--aw-space-3); min-height: 0; }
.grow { flex: 1; }
.cycle-tab__copy { display: flex; align-items: baseline; gap: var(--aw-space-3); flex-wrap: wrap; min-width: 0; }
.cycle-tab__matrices { align-self: flex-start; }
.cycle-tab__actions { display: flex; align-items: center; gap: var(--aw-space-2); flex-wrap: wrap; }
.cycle-tab__counts {
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
  font-variant-numeric: tabular-nums;
}

.cycle-tab__body {
  display: flex;
  align-items: flex-start;
  gap: var(--aw-space-3);
  min-width: 0;
}

.cycle-tab__card {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  overflow: hidden;
}

.cycle-tab__bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.75rem;
  padding: 0.5rem 1rem;
  border-bottom: 1px solid var(--aw-border);
  background: var(--aw-canvas);
  font-size: var(--aw-text-xs);
}

.cycle-tab__focus {
  color: var(--aw-ink-soft);
  font-weight: 500;
}

.cycle-tab__test-picker {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  color: var(--aw-muted);
}

.cycle-tab__test-picker select {
  max-width: 18rem;
  padding: 0.2rem 0.45rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
}

.cycle-tab__scroller {
  overflow-x: auto;
  overflow-y: hidden;
}
.cycle-tab__legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 1rem;
  padding: 0.5rem 1.25rem;
  border-top: 1px solid var(--aw-border);
  background: var(--aw-canvas);
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}
.cycle-legend { display: inline-flex; align-items: center; gap: 0.375rem; white-space: nowrap; }
.cycle-legend::before {
  content: '';
  width: 1.25rem;
  height: 0;
  border-top-width: 2px;
  border-top-style: solid;
}
.cycle-legend--join::before { border-top-color: var(--aw-teal); }
.cycle-legend--assert::before { border-top-color: var(--aw-accent); border-top-style: dashed; }
.cycle-legend--anchor::before { border-top-color: var(--aw-ink-strong); border-top-width: 3px; }
.cycle-legend--table_join::before {
  border-top-color: color-mix(in srgb, var(--aw-muted) 70%, var(--aw-panel));
}
.cycle-tab__note {
  margin-left: auto;
  display: inline-flex;
  align-items: baseline;
  gap: 0.5rem;
  font-style: italic;
  white-space: nowrap;
}
.cycle-tab__toggle {
  border: 0;
  padding: 0;
  background: none;
  color: var(--aw-teal);
  font: inherit;
  font-style: normal;
  font-weight: 600;
  cursor: pointer;
}
.cycle-tab__toggle:hover { text-decoration: underline; }

@media (max-width: 1100px) {
  .cycle-tab__body {
    flex-direction: column;
  }
}
</style>
