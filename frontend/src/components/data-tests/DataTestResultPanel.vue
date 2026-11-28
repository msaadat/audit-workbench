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
/* ---- What was tested ---------------------------------------------------- */

/**
 * The tables the code reads, with their size. A generated test names its
 * tables inside its step code rather than in `table_refs`, so they are found
 * there: a table counts when its name appears in a step as a whole word.
 */
const tablesRead = computed(() => {
  const code = (props.test.steps ?? []).map(step => step.code).join('\n')
  const named = new Set(props.test.table_refs ?? [])
  return (props.tables ?? []).filter(table => named.has(table.name)
    || new RegExp(`\\b${table.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`).test(code))
})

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
 * Who wrote the checks and where they ran, in one sentence. It is the one
 * place on the page the AI's part is stated, and it is only stated where true.
 */
const howLine = computed(() => {
  const count = reading.value.checks.length
  const wrote = props.test.created_by === 'agent' ? 'The AI wrote' : 'Written as'
  if (props.test.engine !== 'polars') {
    return `A library test${libraryTest.value ? ` (${libraryTest.value})` : ''}, run on this machine over every row.`
  }
  const what = `${count} ${count === 1 ? 'check' : 'checks'}`
  return props.test.created_by === 'agent'
    ? `${wrote} ${what} as code. ${count === 1 ? 'It' : 'They'} ran on this machine, over every row; no rows went to the AI.`
    : `${what}, written as code, run on this machine over every row.`
})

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
  const what = doubted.length ? 'failed a check' : 'failed'
  return {
    tone: 'bad',
    text: population
      ? `${failed.toLocaleString()} of ${population.toLocaleString()} ${unit} ${what}`
      : `${plural(failed, r.nounOne, r.noun)} ${what}`,
  }
})

/** The checks left out of the headline, said in one sentence. */
const doubtedNote = computed(() => {
  const r = reading.value
  const doubted = r.checks.filter(check => check.doubted)
  if (!doubted.length || r.truncated) return ''
  const names = doubted.map(check => `check ${check.number}`).join(' and ')
  const flagged = Math.max(...doubted.map(check => check.records.length))
  const all = r.population && flagged >= r.population ? `all ${r.population.toLocaleString()}` : flagged.toLocaleString()
  return `${names.charAt(0).toUpperCase()}${names.slice(1)} also ${doubted.length === 1 ? 'flags' : 'flag'} ${all} ${r.noun}, and the run doubts ${doubted.length === 1 ? 'it' : 'them'}. That is a question about the test before it is a failure: open the check below.`
})

function lowerFirst(text: string) {
  return text ? text.charAt(0).toLowerCase() + text.slice(1) : text
}
/** One line per problem: the records, what was wrong with them, which checks saw it. */
const findingLines = computed(() => {
  const r = reading.value
  if (r.truncated) return []
  return r.findings.map(finding => ({
    count: plural(finding.records.length, r.nounOne, r.noun),
    why: finding.reasons.map((reason, index) => (index ? lowerFirst(reason) : reason)).join('; '),
    checks: `${finding.checks.length === 1 ? 'check' : 'checks'} ${finding.checks.join(', ')}`,
  }))
})

/**
 * The machinery that is still worth a link: the summary frame a library test
 * computes, and the record of who wrote the definition and from what.
 */
const open = ref<Record<string, boolean>>({})
function toggle(key: string) { open.value[key] = !open.value[key] }
const disclosures = computed(() => [
  { key: 'summary', label: 'Summary output', shown: Boolean(props.result?.summary_frame) },
  { key: 'provenance', label: 'What the test was written from', shown: Boolean(props.workspaceId) },
].filter(item => item.shown))
</script>

<template>
  <section class="result">
    <!-- 1. What was tested -->
    <section class="part" aria-label="What was tested">
      <p class="part-label">What was tested</p>
      <p v-if="test.objective" class="objective">{{ test.objective }}</p>
      <p v-if="tablesRead.length" class="tables">
        <span v-for="table in tablesRead" :key="table.name" class="table-chip">
          {{ table.name }}<b v-if="table.rows != null" class="aw-figure">{{ table.rows.toLocaleString() }}</b>
        </span>
        <span v-if="test.engine === 'polars'" class="every">Every row, not a sample.</span>
      </p>
    </section>

    <!-- 2. How: who wrote the checks and where they ran -->
    <section class="part" aria-label="How">
      <p class="part-label">How</p>
      <p class="how-line">
        <i v-if="test.created_by === 'agent'" class="aw-icon aw-icon-sparkles" aria-hidden="true" />
        {{ howLine }}
        <button v-if="test.engine === 'polars'" type="button" class="link edit-code" @click="emit('edit-code')">Edit the code</button>
      </p>
    </section>

    <!-- 3. What it found, in records, before the checks that found it -->
    <section class="part" aria-label="What it found">
      <p class="part-label">What it found</p>
      <p class="headline" :data-tone="headline.tone">{{ headline.text }}</p>
      <ul v-if="findingLines.length" class="findings">
        <li v-for="line in findingLines" :key="line.why">
          <b>{{ line.count }}</b>
          <span>{{ line.why }} <small>· {{ line.checks }}</small></span>
        </li>
      </ul>
      <p v-if="doubtedNote" class="doubted">
        <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
        <span>{{ doubtedNote }}</span>
      </p>
    </section>

    <!-- What the runner could not vouch for, where it names no one check. The
         warnings about a check sit on that check. -->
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

    <div v-if="hasFollowUp" class="follow-up">
      <p class="aw-label">Follow-up</p>
      <dl>
        <template v-if="test.next_action">
          <dt>Next action</dt><dd>{{ test.next_action }}</dd>
        </template>
        <template v-if="test.scope_limitations">
          <dt>Limitation</dt><dd>{{ test.scope_limitations }}</dd>
        </template>
      </dl>
    </div>

    <div v-if="disclosures.length" class="disclosures">
      <p class="disclosure-links">
        <button
          v-for="item in disclosures"
          :key="item.key"
          type="button"
          class="disclosure-link"
          :aria-expanded="Boolean(open[item.key])"
          @click="toggle(item.key)"
        >
          <i class="aw-icon" :class="open[item.key] ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" />{{ item.label }}
        </button>
      </p>

      <FrameTable v-if="open.summary && result?.summary_frame" :frame="result.summary_frame" scrollHeight="22rem" />
      <ProvenanceRail
        v-if="open.provenance && workspaceId"
        :key="test.id"
        :workspaceId="workspaceId"
        :artifactRef="`datatest:${test.id}`"
      />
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
.tables { display: flex; flex-wrap: wrap; align-items: center; gap: .375rem; margin: 0; }
.table-chip {
  display: inline-flex; align-items: baseline; gap: .375rem;
  padding: .2rem .55rem; border-radius: var(--aw-radius-control);
  background: var(--aw-raised); color: var(--aw-ink); font-size: var(--aw-text-xs);
}
.table-chip b { font-weight: 600; }
.every { margin-left: .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }

.how-line { display: flex; align-items: center; gap: .4rem; margin: 0; color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.how-line .aw-icon { flex: none; color: var(--aw-accent); font-size: var(--aw-text-sm); }
.edit-code { margin-left: .25rem; font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }

.findings { display: flex; flex-direction: column; gap: .3rem; margin: .125rem 0 0; padding: 0; list-style: none; }
.findings li { display: grid; grid-template-columns: 6.5rem minmax(0, 1fr); align-items: baseline; gap: .5rem; max-width: var(--aw-measure); font-size: var(--aw-text-sm); line-height: 1.5; color: var(--aw-ink); }
.findings b { color: var(--aw-danger); font-weight: 600; white-space: nowrap; }
.findings small { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.doubted { display: flex; gap: .5rem; margin: 0; max-width: var(--aw-measure); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); line-height: 1.5; }
.doubted .aw-icon { flex: none; margin-top: .2rem; color: var(--aw-warn); font-size: var(--aw-text-xs); }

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
.follow-up dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: .25rem .7rem; margin: .35rem 0 0; font-size: var(--aw-text-sm); }
.follow-up dt { color: var(--aw-muted); font-weight: 600; }
.follow-up dd { margin: 0; }

/* One row of three, so the machinery reads as one thing put away rather than
   as three sections nobody opened. */
.disclosures { display: flex; flex-direction: column; gap: .6rem; min-width: 0; }
.disclosure-links { display: flex; flex-wrap: wrap; gap: .5rem 1.25rem; margin: 0; }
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
  .follow-up dl { grid-template-columns: minmax(0, 1fr); }
}
</style>
