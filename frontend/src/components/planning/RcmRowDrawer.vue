<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import Menu from 'primevue/menu'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'
import ToggleSwitch from 'primevue/toggleswitch'

import { plural, sentenceCase } from '../../format'
import type { FindingSummary, RcmMatrix, RcmRow, TestRollup } from '../../types'

/**
 * One row, quickly — read and sign off first, edit on click.
 *
 * Opening a row during a review or walkthrough presents the risk, control,
 * policy grounding (`criteria_refs`), linked Data/Document tests, and a direct
 * auditor sign-off control instead of dropping the reader straight into four
 * editable textboxes. Clicking "Edit" switches inline to the editable form over
 * a copy of the row.
 */

const props = defineProps<{
  row: RcmRow
  findings: FindingSummary[]
  saving?: boolean
  /** Where the row sits in the matrix as drawn, for previous and next. */
  position?: { at: number; of: number } | null
  /** The engagement's matrices; with more than one the row can be moved. */
  matrices?: RcmMatrix[]
}>()
const emit = defineEmits<{
  save: [changes: Partial<RcmRow>]
  approve: []
  close: []
  remove: []
  move: [matrix: string]
  paper: []
  openRow: [tab?: string]
  openTest: [rollup: TestRollup]
  openFinding: [finding: FindingSummary]
  addTest: [kind: 'data' | 'document' | 'link' | 'generate']
  previous: []
  next: []
}>()

const ratings = ['low', 'medium', 'high', 'critical']
const CONCLUSIONS: Record<string, { label: string; tone: string; icon: string }> = {
  effective: { label: 'Effective', tone: 'ok', icon: 'aw-icon-circle-check' },
  partially_effective: { label: 'Partially effective', tone: 'warn', icon: 'aw-icon-contrast' },
  ineffective: { label: 'Ineffective', tone: 'bad', icon: 'aw-icon-circle-x' },
  not_applicable: { label: 'Not applicable', tone: 'neutral', icon: 'aw-icon-circle-minus' },
}
const EVIDENCE_KIND_LABELS: Record<string, string> = {
  tabular_population: 'Full population',
  transaction_cycle: 'Transaction cycle',
  document_content: 'Document',
  manual_inspection: 'Manual',
}

const editing = ref(false)
const draft = ref(snapshot())
function snapshot() {
  return {
    process: props.row.process,
    risk_rating: props.row.risk_rating,
    risk: props.row.risk,
    control: props.row.control,
    review_status: props.row.review_status,
  }
}
watch(() => props.row.id, () => {
  draft.value = snapshot()
  editing.value = false
})
// A background refresh must not overwrite an edit in progress. Saving does
// not leave edit mode here either: the parent closes the drawer once the save
// lands, and a failed save leaves the auditor's edit where it was.
watch(() => props.row.updated, () => {
  if (!editing.value) draft.value = snapshot()
})

const reviewed = computed({
  get: () => draft.value.review_status === 'reviewed',
  set: value => { draft.value.review_status = value ? 'reviewed' : 'draft' },
})
const conclusion = computed(() => {
  const key = String(props.row.execution_rollup.control_conclusion ?? '') || 'no_conclusion'
  return CONCLUSIONS[key] ?? { label: 'No conclusion', tone: 'neutral', icon: 'aw-icon-circle-dashed' }
})
/** What the tests turned up, said once under the verdict. */
const testsLine = computed(() => {
  const all = tests.value
  if (!all.length) return 'No test has run against this control.'
  const exceptions = props.row.execution_rollup.exceptions ?? 0
  const failing = all.filter(item => (item.exception_count ?? 0) > 0).length
  return exceptions
    ? `${plural(exceptions, 'exception')} in ${failing} of ${plural(all.length, 'test')}`
    : `${plural(all.length, 'test')} · no exceptions`
})
const ceiling = computed(() => String(props.row.execution_rollup.evidence_ceiling ?? '').trim())
const controlMeta = computed(() => [
  props.row.control_owner ? sentenceCase(String(props.row.control_owner)) : '',
  props.row.control_type ? String(props.row.control_type).toLowerCase() : '',
].filter(Boolean).join(' · '))
function testResult(rollup: TestRollup): { tone: string; figure: string; word: string } {
  const exceptions = rollup.exception_count ?? 0
  if (exceptions) return { tone: 'bad', figure: String(exceptions), word: exceptions === 1 ? 'exception' : 'exceptions' }
  const status = String(rollup.status ?? '')
  if (status.startsWith('completed')) return { tone: 'ok', figure: '✓', word: 'clean' }
  if (status === 'blocked') return { tone: 'warn', figure: '!', word: 'blocked' }
  if (status === 'review_required') return { tone: 'warn', figure: '?', word: 'to review' }
  return { tone: 'open', figure: '–', word: 'not run' }
}
const tests = computed<TestRollup[]>(() => props.row.execution_rollup.test_rollups ?? [])
const agentSet = computed(() => props.row.created_by === 'agent' && props.row.review_status !== 'reviewed')
const criteriaRefs = computed(() => props.row.criteria_refs ?? [])

const addMenu = ref<InstanceType<typeof Menu> | null>(null)
const addOptions = [
  { label: 'Data test', icon: 'aw-icon aw-icon-chart-column', command: () => emit('addTest', 'data') },
  { label: 'Document test', icon: 'aw-icon aw-icon-file-check', command: () => emit('addTest', 'document') },
  { separator: true },
  { label: 'Link an existing test', icon: 'aw-icon aw-icon-link', command: () => emit('addTest', 'link') },
  { label: 'Generate with assistant', icon: 'aw-icon aw-icon-sparkles', command: () => emit('addTest', 'generate') },
]

function evidenceKindLabel(kind?: string): string {
  if (!kind) return ''
  return EVIDENCE_KIND_LABELS[kind] ?? sentenceCase(kind.replace(/_/g, ' '))
}

function cancelEdit() {
  draft.value = snapshot()
  editing.value = false
}

function saveEdit() {
  emit('save', { ...draft.value })
}
</script>

<template>
  <section class="drawer" aria-label="RCM row">
    <header class="drawer-head">
      <span
        class="rating-dot"
        :data-rating="row.risk_rating"
        role="img"
        :aria-label="`${sentenceCase(row.risk_rating)} risk`"
        :title="`${sentenceCase(row.risk_rating)} risk`"
      />
      <span class="where">
        <span class="process">{{ row.process || 'Unassigned' }}</span>
        <button type="button" class="row-id" @click="emit('openRow')">
          <span class="id">{{ row.id }}</span> · {{ sentenceCase(row.risk_rating) }} risk<i class="aw-icon aw-icon-arrow-up-right" />
        </button>
      </span>
      <select
        v-if="(matrices?.length ?? 0) > 1"
        class="matrix-select"
        aria-label="Matrix"
        :value="row.file_id || 'default'"
        @change="emit('move', ($event.target as HTMLSelectElement).value)"
      >
        <option v-for="entry in matrices" :key="entry.id" :value="entry.id">{{ entry.title }}</option>
      </select>
      <button type="button" class="link" @click="emit('paper')">Working paper</button>
      <button type="button" class="close" aria-label="Close" @click="emit('close')">
        <i class="aw-icon aw-icon-x" />
      </button>
    </header>

    <div class="drawer-body">
      <!-- 1. The answer first: what the tests concluded, who set it, and the
           findings written from it. It used to sit under the policy quote,
           the attributes and the tests, one scroll down. -->
      <section class="conclusion" :data-tone="conclusion.tone" aria-label="Conclusion">
        <div class="conclusion-head">
          <i class="aw-icon" :class="conclusion.icon" aria-hidden="true" />
          <strong>{{ conclusion.label }}</strong>
          <span class="grow" />
          <button type="button" class="link" @click="emit('openRow', 'tests')">Change</button>
        </div>
        <p class="tests-line">{{ testsLine }}</p>
        <p v-if="ceiling" class="ceiling">{{ ceiling }}</p>
        <p v-if="agentSet" class="by-agent">
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />Set by AI · not yet read by you
        </p>
        <div v-if="findings.length" class="findings">
          <button
            v-for="finding in findings"
            :key="finding.id"
            type="button"
            class="finding"
            :data-severity="finding.severity"
            @click="emit('openFinding', finding)"
          >
            <i class="aw-icon aw-icon-flag" aria-hidden="true" />
            <span class="finding-title">{{ finding.title || 'Finding' }}</span>
            <span class="finding-severity">{{ sentenceCase(finding.severity) }}</span>
            <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
          </button>
        </div>
      </section>

      <!-- 2. Risk and control, read at the same weight. -->
      <div v-if="!editing" class="pair-read">
        <div class="prose-block">
          <span class="aw-label">Risk</span>
          <p class="prose-text">{{ row.risk }}</p>
        </div>
        <div class="prose-block">
          <span class="aw-label">Control</span>
          <template v-if="row.control?.trim()">
            <p class="prose-text">{{ row.control }}</p>
            <p v-if="controlMeta" class="control-meta">{{ controlMeta }}</p>
          </template>
          <p v-else class="no-control">
            <i class="aw-icon aw-icon-info" aria-hidden="true" />No control identified
          </p>
        </div>
      </div>
      <template v-else>
        <div class="pair">
          <label>Process<InputText v-model="draft.process" size="small" /></label>
          <label>Rating<Select v-model="draft.risk_rating" :options="ratings" size="small" /></label>
        </div>
        <label>Risk<Textarea v-model="draft.risk" rows="3" autoResize /></label>
        <label>Control<Textarea v-model="draft.control" rows="3" autoResize placeholder="No control identified" /></label>
      </template>

      <!-- 3. The tests, each with its own result and a way to it. -->
      <section class="group">
        <div class="group-head">
          <p class="aw-label">Tests · {{ tests.length }}</p>
          <span class="grow" />
          <button type="button" class="link" aria-haspopup="true" @click="addMenu?.toggle($event)">
            Add test<i class="aw-icon aw-icon-chevron-down" />
          </button>
          <Menu ref="addMenu" :model="addOptions" popup />
        </div>
        <button
          v-for="rollup in tests"
          :key="rollup.test_id"
          type="button"
          class="test"
          :data-tone="testResult(rollup).tone"
          @click="emit('openTest', rollup)"
        >
          <i class="aw-icon kind" :class="rollup.kind === 'doctest' ? 'aw-icon-file-text' : 'aw-icon-table-2'" aria-hidden="true" />
          <span class="test-copy">
            <span class="test-title">{{ rollup.title }}</span>
            <span class="test-kind">{{ rollup.kind === 'doctest' ? 'Document test' : 'Data test' }}</span>
          </span>
          <span class="test-result">
            <b class="aw-figure">{{ testResult(rollup).figure }}</b>
            <span>{{ testResult(rollup).word }}</span>
          </span>
        </button>
        <p v-if="!tests.length" class="muted">This risk has no linked test and cannot pass coverage.</p>
      </section>

      <!-- 4. What the control must show, which is what the tests answer. -->
      <section class="group">
        <div class="group-head">
          <p class="aw-label">What the control must show · {{ row.control_attributes.length }}</p>
          <span class="grow" />
          <button type="button" class="link" @click="emit('openRow', 'attributes')">Add</button>
        </div>
        <ul v-if="row.control_attributes.length" class="attributes">
          <li v-for="attribute in row.control_attributes" :key="attribute.key">
            <span class="requirement">{{ attribute.requirement }}</span>
            <span class="attr-tags">
              {{ sentenceCase(attribute.assertion) }}<template v-if="attribute.evidence_kind"> · {{ evidenceKindLabel(attribute.evidence_kind).toLowerCase() }}</template>
            </span>
          </li>
        </ul>
        <p v-else class="muted">No attribute is recorded against this control.</p>
      </section>

      <!-- 5. Why the row exists, folded: it grounds the risk, it is not what
           the row found. -->
      <details v-if="!editing && (row.criteria?.trim() || criteriaRefs.length)" class="basis">
        <summary>
          Policy basis<template v-if="criteriaRefs.length"> · {{ plural(criteriaRefs.length, 'passage') }}</template>
        </summary>
        <p v-if="row.criteria?.trim()" class="criteria-text">{{ row.criteria }}</p>
        <blockquote v-for="refItem in criteriaRefs" :key="refItem.id" class="policy-quote">
          <span class="quote-meta">
            <i class="aw-icon aw-icon-book-open" aria-hidden="true" />
            <span v-if="refItem.page" class="page-chip">p.{{ refItem.page }}</span>
            <span v-if="refItem.citation_id" class="cite-id">{{ refItem.citation_id }}</span>
          </span>
          <p class="quote-body">“{{ refItem.excerpt }}”</p>
        </blockquote>
      </details>
    </div>

    <footer class="drawer-foot">
      <p v-if="!editing && row.review_status !== 'reviewed'" class="handover">
        <i class="aw-icon" :class="row.created_by === 'agent' ? 'aw-icon-sparkles' : 'aw-icon-user-pen'" aria-hidden="true" />
        {{ row.created_by === 'agent' ? 'Drafted by AI from policies and data' : 'Drafted by an auditor' }} ·
        <b>waiting for your sign-off</b>
      </p>
      <div class="foot-row">
        <template v-if="editing">
          <label class="toggle">
            <ToggleSwitch v-model="reviewed" />
            <span>Mark reviewed</span>
          </label>
          <span class="grow" />
          <Button
            v-tooltip.top="'Remove row'"
            icon="aw-icon aw-icon-trash-2"
            aria-label="Remove row"
            size="small"
            outlined
            severity="danger"
            :disabled="saving"
            @click="emit('remove')"
          />
          <Button label="Cancel" size="small" outlined severity="secondary" @click="cancelEdit" />
          <Button label="Save row" size="small" :loading="saving" @click="saveEdit" />
        </template>
        <template v-else>
          <span v-if="position" class="step">
            <Button
              icon="aw-icon aw-icon-chevron-left"
              size="small"
              text
              severity="secondary"
              aria-label="Previous risk"
              :disabled="position.at <= 1"
              @click="emit('previous')"
            />
            <span class="aw-figure">{{ position.at }} of {{ position.of }}</span>
            <Button
              icon="aw-icon aw-icon-chevron-right"
              size="small"
              text
              severity="secondary"
              aria-label="Next risk"
              :disabled="position.at >= position.of"
              @click="emit('next')"
            />
          </span>
          <Button
            label="Edit"
            icon="aw-icon aw-icon-pencil"
            size="small"
            outlined
            severity="secondary"
            :disabled="saving"
            @click="editing = true"
          />
          <Button
            v-tooltip.top="'Remove row'"
            icon="aw-icon aw-icon-trash-2"
            aria-label="Remove row"
            size="small"
            outlined
            severity="danger"
            :disabled="saving"
            @click="emit('remove')"
          />
          <span class="grow" />
          <Button
            v-if="row.review_status !== 'reviewed'"
            :label="position && position.at < position.of ? 'Sign off and next' : 'Sign off'"
            icon="aw-icon aw-icon-check"
            size="small"
            :loading="saving"
            @click="emit('approve')"
          />
          <span v-else class="signed-chip">
            <i class="aw-icon aw-icon-circle-check" aria-hidden="true" />Signed off
          </span>
        </template>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.drawer { display: flex; flex-direction: column; min-width: 0; height: 100%; }
.grow { flex: 1; }

.drawer-head { display: flex; align-items: flex-start; gap: .625rem; padding: .875rem 1rem .75rem; border-bottom: 1px solid var(--aw-border); }
.rating-dot { flex: none; width: 10px; height: 10px; margin-top: .3rem; border-radius: 50%; background: var(--aw-border-strong); }
.rating-dot[data-rating='critical'] { background: var(--aw-danger-ink); box-shadow: 0 0 0 2px var(--aw-danger-soft); }
.rating-dot[data-rating='high'] { background: var(--aw-danger); }
.rating-dot[data-rating='medium'] { background: var(--aw-warn); }
.rating-dot[data-rating='low'] { background: transparent; border: 1.5px solid var(--aw-muted); box-sizing: border-box; }
.where { display: flex; flex-direction: column; gap: .125rem; flex: 1; min-width: 0; }
.process { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.35; }
.row-id {
  display: inline-flex; align-items: center; gap: .3rem; align-self: flex-start;
  padding: 0; border: 0; background: none; color: var(--aw-muted);
  font: inherit; font-size: var(--aw-text-xs); cursor: pointer;
}
.row-id .id { font-family: var(--aw-font-mono); font-size: var(--aw-text-2xs); }
.row-id:hover { color: var(--aw-teal); }
.row-id .aw-icon { font-size: var(--aw-text-2xs); }
.close { display: grid; place-items: center; width: 1.75rem; height: 1.75rem; padding: 0; border: 0; border-radius: var(--aw-radius-control); background: none; color: var(--aw-muted); cursor: pointer; }
.close:hover { background: var(--aw-raised); color: var(--aw-ink); }

.drawer-body { display: flex; flex-direction: column; gap: 1.125rem; flex: 1; min-height: 0; overflow-y: auto; padding: .875rem 1rem 1rem; }

/* 1. The conclusion. */
.conclusion { display: flex; flex-direction: column; gap: .375rem; padding: .75rem .875rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); }
.conclusion[data-tone='ok'] { border-color: var(--aw-ok-line); background: color-mix(in srgb, var(--aw-ok-soft) 60%, var(--aw-panel)); }
.conclusion[data-tone='warn'] { border-color: var(--aw-warn-line); background: color-mix(in srgb, var(--aw-warn-soft) 60%, var(--aw-panel)); }
.conclusion[data-tone='bad'] { border-color: var(--aw-danger-line); background: color-mix(in srgb, var(--aw-danger-soft) 60%, var(--aw-panel)); }
.conclusion-head { display: flex; align-items: center; gap: .45rem; }
.conclusion-head .aw-icon { font-size: var(--aw-text-lg); }
.conclusion-head strong { font-size: var(--aw-text-lg); font-weight: 600; }
.conclusion[data-tone='bad'] .conclusion-head { color: var(--aw-danger); }
.conclusion[data-tone='warn'] .conclusion-head { color: var(--aw-warn-ink); }
.conclusion[data-tone='ok'] .conclusion-head { color: var(--aw-ok); }
.tests-line { margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.ceiling { margin: 0; color: var(--aw-warn-ink); font-size: var(--aw-text-xs); line-height: 1.45; }
.by-agent { display: flex; align-items: center; gap: .3rem; margin: 0; color: var(--aw-accent); font-size: var(--aw-text-xs); }
.by-agent .aw-icon { font-size: var(--aw-text-2xs); }
.findings { display: flex; flex-direction: column; gap: .25rem; margin-top: .25rem; padding-top: .5rem; border-top: 1px solid var(--aw-border); }
.finding {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto auto; align-items: center; gap: .5rem;
  width: 100%; padding: .375rem .5rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel); color: var(--aw-ink); font: inherit; text-align: left; cursor: pointer;
}
.finding:hover { border-color: var(--aw-teal); }
.finding:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }
.finding .aw-icon { font-size: var(--aw-text-xs); }
.finding[data-severity='critical'] > .aw-icon:first-child, .finding[data-severity='high'] > .aw-icon:first-child { color: var(--aw-danger); }
.finding[data-severity='medium'] > .aw-icon:first-child { color: var(--aw-warn); }
.finding-title { overflow: hidden; font-size: var(--aw-text-sm); text-overflow: ellipsis; white-space: nowrap; }
.finding-severity { color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
.finding .go { color: var(--aw-muted); }

/* 2. Risk and control at one weight. */
.pair-read { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .875rem; }
.prose-block { display: flex; flex-direction: column; gap: .25rem; min-width: 0; }
.prose-text { margin: 0; color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.5; }
.control-meta { margin: .125rem 0 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.no-control { display: inline-flex; align-items: center; gap: .35rem; margin: 0; color: var(--aw-warn-ink); font-size: var(--aw-text-sm); font-style: italic; }

.pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .625rem; }
label { display: flex; flex-direction: column; gap: .25rem; min-width: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
label :deep(.p-inputtext), label :deep(.p-textarea), label :deep(.p-select) { width: 100%; min-width: 0; font-size: var(--aw-text-base); font-weight: 400; letter-spacing: 0; text-transform: none; color: var(--aw-ink); }

.group { display: flex; flex-direction: column; gap: .375rem; min-width: 0; }
.group-head { display: flex; align-items: center; gap: .5rem; }
.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; white-space: nowrap; cursor: pointer; }
.link:hover { text-decoration: underline; }
.matrix-select {
  max-width: 11rem;
  height: 1.75rem;
  padding: 0 .375rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
}
.link .aw-icon { margin-left: .25rem; font-size: var(--aw-text-2xs); }
.muted { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-sm); }

/* 3. Tests as cards, each with its own result. */
.test {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: start; gap: .625rem; width: 100%;
  padding: .55rem .7rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control);
  background: var(--aw-panel); color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.test:hover { border-color: var(--aw-teal-line); background: var(--aw-raised); }
.test:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }
.test .kind { margin-top: .15rem; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.test-copy { display: flex; flex-direction: column; gap: .125rem; min-width: 0; }
.test-title { color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.4; }
.test-kind { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.test-result { display: flex; flex-direction: column; align-items: flex-end; min-width: 3rem; }
.test-result b { font-size: var(--aw-text-lg); line-height: 1.1; font-weight: 600; }
.test-result span { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.test[data-tone='bad'] .test-result b { color: var(--aw-danger); }
.test[data-tone='bad'] .test-result span { color: var(--aw-danger-ink); }
.test[data-tone='ok'] .test-result b { color: var(--aw-ok); }
.test[data-tone='warn'] .test-result b { color: var(--aw-warn-ink); }
.test[data-tone='open'] .test-result b { color: var(--aw-muted); }

/* 4. What the control must show. */
.attributes { display: flex; flex-direction: column; gap: .5rem; margin: 0; padding: 0; list-style: none; }
.attributes li { display: flex; flex-direction: column; gap: .125rem; padding-left: .75rem; border-left: 2px solid var(--aw-border); }
.requirement { color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.45; }
.attr-tags { color: var(--aw-muted); font-size: var(--aw-text-xs); }

/* 5. The basis, folded. */
.basis { border-top: 1px solid var(--aw-border); padding-top: .625rem; }
.basis summary { color: var(--aw-ink-soft); font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer; }
.basis[open] summary { margin-bottom: .5rem; }
.criteria-text { margin: 0 0 .5rem; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.45; }
.policy-quote {
  display: flex; flex-direction: column; gap: .25rem;
  margin: 0 0 .375rem;
  padding: .5rem .65rem;
  border-left: 3px solid var(--aw-teal);
  border-radius: 0 var(--aw-radius-control) var(--aw-radius-control) 0;
  background: var(--aw-teal-soft);
}
.quote-meta { display: inline-flex; align-items: center; gap: .35rem; color: var(--aw-teal-strong); font-size: var(--aw-text-2xs); font-weight: 700; }
.quote-meta .aw-icon { font-size: var(--aw-text-xs); }
.page-chip { padding: .02rem .35rem; border-radius: var(--aw-radius-pill); background: var(--aw-panel); border: 1px solid var(--aw-teal-line); font-family: var(--aw-font-mono); }
.cite-id { color: var(--aw-muted); font-family: var(--aw-font-mono); }
.quote-body { margin: 0; color: var(--aw-ink); font-size: var(--aw-text-xs); line-height: 1.45; font-style: italic; }

/* The hand-over. */
.drawer-foot { display: flex; flex-direction: column; gap: .5rem; padding: .625rem 1rem .75rem; border-top: 1px solid var(--aw-border); background: var(--aw-canvas); }
.handover { display: flex; align-items: center; gap: .35rem; flex-wrap: wrap; margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.handover .aw-icon { color: var(--aw-accent); font-size: var(--aw-text-2xs); }
.handover b { color: var(--aw-ink-strong); font-weight: 600; }
.foot-row { display: flex; align-items: center; gap: .5rem; }
.step { display: inline-flex; align-items: center; gap: .1rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.step :deep(.p-button) { width: 1.75rem; height: 1.75rem; }
.toggle { flex-direction: row; align-items: center; gap: .5rem; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); font-weight: 500; letter-spacing: 0; text-transform: none; }
.signed-chip {
  display: inline-flex; align-items: center; gap: .3rem;
  padding: .25rem .6rem;
  border: 1px solid var(--aw-ok-line);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-ok-soft);
  color: var(--aw-ok);
  font-size: var(--aw-text-xs); font-weight: 700;
}
</style>
