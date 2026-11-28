<script setup lang="ts">
import { computed, ref } from 'vue'

import type { DataTest, DataTestDispositionState, DataTestResult, TableInfo } from '../../types'
import DataTestChecks from './DataTestChecks.vue'
import ExceptionExplorer from './ExceptionExplorer.vue'
import { readChecks } from './checkResults'
import FrameTable from '../FrameTable.vue'
import ProvenanceRail from '../agent/ProvenanceRail.vue'
import { plural } from '../../format'

const props = defineProps<{
  test: DataTest
  result: DataTestResult | null
  busy?: boolean
  /** Optional so the panel stays mountable in a bare test harness. */
  workspaceId?: string
  /** The workspace's tables, to say which ones the code reads and how large. */
  tables?: TableInfo[]
}>()
const emit = defineEmits<{
  (event: 'rule', payload: { key: string; state: DataTestDispositionState; note: string }): void
  (event: 'review-semantics', note: string): void
  (event: 'edit-code'): void
}>()

/**
 * A test, read as three answers: what was tested, how, and what it found.
 *
 * The page used to lead with a verdict band, then three cards restating it
 * (AI authored · Local Polars · Sign-off required), then the reasons, with the
 * checks that produced them folded at the bottom and the code itself only in
 * an edit drawer. The code is the strongest thing this product can show — the
 * AI wrote a test, and this machine ran it over every row — so the checks and
 * their code are the middle of the page, each with its own result.
 */

/**
 * The record-level reading of the exceptions, and the groups an auditor rules
 * on.
 *
 * The rulable set is always `evaluation.reasons` — the backend refuses a ruling
 * on any label it does not hold, so offering one from anywhere else is an
 * action that cannot succeed. The stored result's profile is richer (it knows
 * the entity key, the population, and which columns each condition reads), so
 * it is used to enrich those groups, never to define them.
 */
const profile = computed(() => {
  const reasons = props.test.evaluation.reasons
  if (!reasons.length) return null
  const stored = props.result?.exception_profile ?? null
  const columnsFor = new Map(
    (stored?.reasons ?? []).map(reason => [reason.label, reason.columns]),
  )
  const fallbackColumns = (props.result?.exception_frame?.columns ?? []).filter(
    column => !column.startsWith('_'),
  )
  return {
    entity_key: stored?.entity_key ?? null,
    record_count: stored?.record_count ?? props.test.evaluation.exception_count,
    row_count: stored?.row_count ?? props.test.evaluation.exception_count,
    population: stored?.population ?? null,
    population_table: stored?.population_table ?? null,
    reason_source: stored?.reason_source ?? ('step' as const),
    reasons: reasons.map(reason => ({
      ...reason,
      columns: columnsFor.get(reason.label) ?? fallbackColumns,
    })),
  }
})

// The runner often repeats the failure as verdict_text and again as a semantic
// issue. The verdict bar says it once; these are the sentences it does not
// carry.
const issues = computed(() => {
  const shown = new Set([props.result?.error ?? '', props.result?.verdict_text ?? ''])
  return (props.result?.semantic_issues ?? []).filter(issue => !shown.has(issue))
})
const warnings = computed(() => {
  const shown = new Set(issues.value)
  return (props.test.semantic_warnings ?? []).filter(warning => !shown.has(warning))
})
const hasFollowUp = computed(() => Boolean(props.test.next_action || props.test.scope_limitations))

// A run that produced no usable evidence is what holds a test back — not the
// warnings beside it, which qualify a result rather than withhold one.
// Recording that somebody read the failure is what releases the test; the note
// explaining why is welcome but not the price of releasing it.
const needsSemanticReview = computed(
  () => props.test.evaluation.state === 'inconclusive' && !props.test.semantic_review,
)
const reviewing = ref(false)
const reviewNote = ref('')
function commitReview() {
  emit('review-semantics', reviewNote.value.trim())
  reviewing.value = false
  reviewNote.value = ''
}

/**
 * The machinery, behind three chevrons on one line.
 *
 * Each of these answers a question somebody asks once per engagement — which
 * checks ran, what the summary frame held, who wrote the definition — so they
 * are one row of links rather than three permanent blocks. Open state is local
 * because it is a reading posture, not a property of the test.
 */
/* ---- How ----------------------------------------------------------------- */

/** Every check put back with the rows it flagged, the reasons and warnings on it. */
const reading = computed(() => readChecks(props.test, props.result))
const byCheck = computed(() => reading.value.checks.length > 0)
const generalWarnings = computed(() => (byCheck.value ? reading.value.general : [...issues.value, ...warnings.value]))

/** What the analytics library engine ran, where there are no written checks. */
const libraryTest = computed(() => {
  const raw = String((props.test.spec as { test?: string } | undefined)?.test ?? '').replace(/_/g, ' ').trim()
  return raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : ''
})

/**
 * Where the result came from, in one sentence specific to this test: how many
 * checks, who wrote them, and how many records they ran over. The AI's part is
 * stated only where true.
 */
const sourceLine = computed(() => {
  const r = reading.value
  const over = r.population ? `all ${r.population.toLocaleString()} ${r.noun}` : 'every row'
  if (props.test.engine !== 'polars') {
    return `A library test${libraryTest.value ? ` (${libraryTest.value})` : ''}, run on this machine over ${over}.`
  }
  const count = r.checks.length
  const what = `${count} ${count === 1 ? 'check' : 'checks'}`
  return props.test.created_by === 'agent'
    ? `${what} written by the AI as code, run on this machine over ${over}. No rows went to the AI.`
    : `${what} written as code, run on this machine over ${over}.`
})

const view = ref<'check' | 'record'>('check')
const hasRecords = computed(() => reading.value.checks.some(check => check.records.length))

/* ---- Results ------------------------------------------------------------- */

/**
 * The outcome in records, out of the population where the result knows it.
 *
 * A check the run doubts — one flagging nearly every record — is left out of
 * the count and said separately: "52 of 52 failed" was driven by a check whose
 * own warning said its condition was probably wrong, over five real problems.
 */
const headline = computed(() => {
  const t = props.test
  if (props.result?.error) return { tone: 'warn', text: 'The test did not run to completion.' }
  if (t.evaluation.state === 'not_run' && !t.last_run) return { tone: 'open', text: 'Not run yet.' }
  const r = reading.value
  const counted = byCheck.value && r.entityKey && !r.truncated && r.checks.some(check => check.records.length)
  const failed = counted ? r.failing.length : (profile.value?.record_count ?? t.evaluation.exception_count)
  const population = r.population ?? profile.value?.population ?? null
  const unit = counted || r.entityKey ? r.noun : (profile.value?.population_table || 'records')
  const doubted = counted ? r.checks.filter(check => check.doubted) : []
  if (!failed) {
    if (doubted.length) {
      return { tone: 'warn', text: `No ${unit} failed the other checks` }
    }
    return { tone: 'ok', text: population ? `No exceptions in ${population.toLocaleString()} ${unit}` : 'No exceptions' }
  }
  const what = 'failed'
  return {
    tone: 'bad',
    text: population
      ? `${failed.toLocaleString()} of ${population.toLocaleString()} ${unit} ${what}`
      : `${plural(failed, r.nounOne, r.noun)} ${what}`,
  }
})

/** The checks left out of the headline, said beside it. */
const doubtedNote = computed(() => {
  const r = reading.value
  const doubted = r.checks.filter(check => check.doubted)
  if (!doubted.length || r.truncated) return ''
  const names = doubted.map(check => check.number).join(' and ')
  return `not counting check ${names}, which the run doubts`
})

const moreOpen = ref(false)
const hasMore = computed(() => hasFollowUp.value || Boolean(props.result?.summary_frame) || Boolean(props.workspaceId))
</script>

<template>
  <section class="result">
    <!-- 1. What was tested -->
    <section v-if="test.objective" class="part" aria-label="What was tested">
      <p class="part-label">What was tested</p>
      <p class="objective">{{ test.objective }}</p>
    </section>

    <!-- 2. Checks: how it was tested and what each check found, as one list.
         The header carries the two things the list cannot say by itself: how
         many records failed once overlaps and doubted checks are counted, and
         where the result came from. -->
    <section class="part checks-section" aria-label="Checks">
      <div class="checks-bar">
        <p class="part-label">Checks</p>
        <span v-if="byCheck && hasRecords" class="switch" role="group" aria-label="Show results">
          <button type="button" :aria-pressed="view === 'check'" @click="view = 'check'">By check</button>
          <button type="button" :aria-pressed="view === 'record'" @click="view = 'record'">By {{ reading.nounOne }}</button>
        </span>
      </div>
      <p class="headline" :data-tone="headline.tone">
        {{ headline.text }}<span v-if="doubtedNote" class="headline-aside">{{ doubtedNote }}</span>
      </p>
      <p class="source-line">
        <i v-if="test.created_by === 'agent'" class="aw-icon aw-icon-sparkles" aria-hidden="true" />
        <span>{{ sourceLine }}</span>
        <button v-if="test.engine === 'polars'" type="button" class="link edit-code" @click="emit('edit-code')">Edit the code</button>
      </p>

      <!-- What the runner could not vouch for, where it names no one check.
           The warnings about a check sit on that check. -->
      <div v-if="generalWarnings.length || test.semantic_review" class="warnings">
        <template v-if="generalWarnings.length">
          <p class="aw-label">Before relying on this result</p>
          <ul>
            <li v-for="issue in generalWarnings" :key="issue">{{ issue }}</li>
          </ul>
        </template>
        <p v-if="test.semantic_review" class="reviewed">
          Reviewed {{ new Date(test.semantic_review.at).toLocaleDateString() }}:
          “{{ test.semantic_review.note }}”
        </p>
      </div>

    <!-- The run itself produced nothing to read, so there is nothing to
         conclude over. Without this the test is stranded: it cannot be released
         and nobody could say why the failure does not matter. -->
    <div v-if="needsSemanticReview" class="warnings" data-blocking="true">
      <p class="aw-label">This run produced no usable evidence</p>
      <p class="warn-body">
        Run it again once the definition or the data is fixed, or record that you
        have read what went wrong and it does not stand against the control.
      </p>
      <button v-if="!reviewing" type="button" class="link" @click="reviewing = true">
        I have reviewed this and it does not invalidate the result
      </button>
      <form v-else class="review" @submit.prevent="commitReview">
        <label>
          Why this does not invalidate the result <span class="optional">(optional)</span>
          <textarea v-model="reviewNote" rows="2" />
        </label>
        <span class="review-actions">
          <button type="submit" class="link" :disabled="busy">Record review</button>
          <button type="button" class="link" @click="reviewing = false">Cancel</button>
        </span>
      </form>
    </div>

    <DataTestChecks
      v-if="byCheck"
      v-model:view="view"
      :reading="reading"
      :dispositions="test.exception_dispositions"
      :busy="busy"
      @rule="emit('rule', $event)"
    />
    <ExceptionExplorer
      v-else-if="profile && result?.exception_frame"
      :profile="profile"
      :frame="result.exception_frame"
      :dispositions="test.exception_dispositions"
      :busy="busy"
      @rule="emit('rule', $event)"
    />

    <!-- Where there is no exception profile the engine's own figures are all
         there is to show. With one, the explorer states the outcome in records
         and these would only repeat it in a larger typeface. -->
    <div v-if="result?.statistics.length && !profile" class="stats">
      <span v-for="stat in result.statistics" :key="stat.label">
        <small>{{ stat.label }}</small>
        <strong>{{ stat.value }}</strong>
      </span>
    </div>
    <details v-if="!profile && result?.exception_frame" class="raw" open>
      <summary>Exception rows ({{ result.exception_count }})</summary>
      <FrameTable :frame="result.exception_frame" scrollHeight="24rem" />
    </details>

    </section>

    <!-- The rest, put away: asked about once per engagement, never on the way
         to a conclusion. -->
    <div v-if="hasMore" class="more">
      <button type="button" class="disclosure-link" :aria-expanded="moreOpen" @click="moreOpen = !moreOpen">
        <i class="aw-icon" :class="moreOpen ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" />More about this test
      </button>
      <template v-if="moreOpen">
        <dl v-if="hasFollowUp" class="follow-up">
          <template v-if="test.next_action">
            <dt>Next action</dt><dd>{{ test.next_action }}</dd>
          </template>
          <template v-if="test.scope_limitations">
            <dt>Limitation</dt><dd>{{ test.scope_limitations }}</dd>
          </template>
        </dl>
        <template v-if="result?.summary_frame">
          <p class="aw-label">Summary output</p>
          <FrameTable :frame="result.summary_frame" scrollHeight="22rem" />
        </template>
        <template v-if="workspaceId">
          <p class="aw-label">What the test was written from</p>
          <ProvenanceRail :key="test.id" :workspaceId="workspaceId" :artifactRef="`datatest:${test.id}`" />
        </template>
      </template>
    </div>
  </section>
</template>

<style scoped>
.result { display: flex; flex-direction: column; gap: 1rem; min-width: 0; }

/* The three answers. A label each, at the same small size, so the page reads
   as one argument rather than as a stack of differently styled panels. */
.part { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
.part + .part, .part + .part-label { margin-top: .375rem; }
.part-label { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.objective { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink); font-size: var(--aw-text-base); line-height: 1.55; }
.checks-section { gap: .625rem; }
.checks-bar { display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
.switch { display: inline-flex; padding: 2px; gap: 2px; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.switch button {
  padding: .2rem .6rem; border: 0; border-radius: 6px; background: none;
  color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.switch button[aria-pressed='true'] { background: var(--aw-panel); color: var(--aw-ink-strong); box-shadow: 0 0 0 1px var(--aw-border); }
.switch button:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }
.headline-aside { margin-left: .625rem; color: var(--aw-muted); font-size: var(--aw-text-sm); font-weight: 500; }
.source-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: .25rem .4rem; margin: -.25rem 0 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.source-line .aw-icon { align-self: center; flex: none; color: var(--aw-accent); font-size: var(--aw-text-sm); }
.more { display: flex; flex-direction: column; gap: .6rem; min-width: 0; }
.more .aw-label { margin: .25rem 0 0; }
.edit-code { margin-left: .25rem; font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }

.headline { margin: -.25rem 0 0; font-size: var(--aw-text-xl); font-weight: 600; line-height: 1.25; color: var(--aw-ink-strong); }
.headline[data-tone='bad'] { color: var(--aw-danger); }
.headline[data-tone='ok'] { color: var(--aw-ok); }
.headline[data-tone='warn'] { color: var(--aw-warn-ink); }

/* Tinted rather than bordered: it is a qualification on the block below it,
   not a panel of its own. */
.warnings { display: flex; flex-direction: column; gap: .35rem; padding: .625rem .875rem; border-left: 3px solid var(--aw-warn); border-radius: 0 var(--aw-radius-control) var(--aw-radius-control) 0; background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.warnings[data-blocking='true'] { border-left-color: var(--aw-danger); }
.warnings ul { margin: 0; padding-left: 1.1rem; font-size: var(--aw-text-sm); line-height: 1.5; }
.warn-body { margin: 0; font-size: var(--aw-text-sm); line-height: 1.5; }
.reviewed { margin: 0; font-size: var(--aw-text-xs); line-height: 1.5; }

.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); text-decoration: underline; cursor: pointer; text-align: left; }
.link[disabled] { color: var(--aw-muted); cursor: default; text-decoration: none; }
.review { display: flex; flex-direction: column; gap: .4rem; margin-top: .25rem; }
.review label { display: flex; flex-direction: column; gap: .25rem; font-size: var(--aw-text-xs); font-weight: 700; }
.review textarea {
  width: 100%;
  padding: .4rem .5rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: inherit;
  font: inherit;
  font-size: var(--aw-text-sm);
  resize: vertical;
}
.optional { font-weight: 400; }
.review-actions { display: flex; gap: .7rem; }

.stats { display: flex; flex-wrap: wrap; gap: .5rem; min-width: 0; }
.stats span { display: flex; flex: 1 1 7rem; flex-direction: column; min-width: 0; padding: .5rem .6rem; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.stats small { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.stats strong { font-size: var(--aw-text-lg); }

.raw { min-width: 0; max-width: 100%; overflow-x: auto; padding: .6rem; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.raw summary { margin-bottom: .5rem; font-size: var(--aw-text-sm); font-weight: 700; cursor: pointer; }

.follow-up { min-width: 0; }
.follow-up { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: .25rem .7rem; margin: .35rem 0 0; font-size: var(--aw-text-sm); }
.follow-up dt { color: var(--aw-muted); font-weight: 600; }
.follow-up dd { margin: 0; }

/* One row of three, so the machinery reads as one thing put away rather than
   as three sections nobody opened. */
.disclosure-link {
  display: inline-flex; align-items: center; gap: .375rem;
  padding: 0; border: 0; background: none; color: var(--aw-muted);
  font: inherit; font-size: var(--aw-text-sm); font-weight: 600; cursor: pointer;
}
.disclosure-link:hover { color: var(--aw-teal); }
.disclosure-link:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 2px; }
.disclosure-link .aw-icon { font-size: var(--aw-text-2xs); }

.step-error { margin: 0; color: var(--aw-danger); font-size: var(--aw-text-sm); overflow-wrap: anywhere; }

@container master-detail-content (max-width: 34rem) {
  .follow-up { grid-template-columns: minmax(0, 1fr); }
}
</style>
