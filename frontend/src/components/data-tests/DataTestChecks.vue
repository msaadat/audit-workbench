<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { DataTestDispositionState, DataTestExceptionDisposition, FramePayload } from '../../types'
import FrameTable from '../FrameTable.vue'
import { plural } from '../../format'
import { humanizeColumn } from './plainCondition'
import { recordFrame, valueCounts, type CheckReading, type CheckReason, type CheckResult } from './checkResults'

const props = defineProps<{
  reading: CheckReading
  dispositions: DataTestExceptionDisposition[]
  busy?: boolean
}>()
const emit = defineEmits<{
  (event: 'rule', payload: { key: string; state: DataTestDispositionState; note: string }): void
}>()

/**
 * The checks, each with what it was asked and what it found.
 *
 * A check reads as its description on the left and its result on the right;
 * opening it shows why its records failed in words, the ruling on each reason,
 * the records themselves, and the code. The reasons are ruled where they were
 * found, so there is no second list regrouping the same rows by condition.
 */

const view = ref<'check' | 'record'>('check')
const opened = ref<Set<string>>(new Set())
const codeShown = ref<Set<string>>(new Set())
watch(() => props.reading, () => { opened.value = new Set(); codeShown.value = new Set() })

function flipped(set: Set<string>, key: string) {
  const next = new Set(set)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  return next
}
function toggleCheck(key: string) { opened.value = flipped(opened.value, key) }
function toggleCode(key: string) { codeShown.value = flipped(codeShown.value, key) }

const noun = computed(() => props.reading.noun)
function count(n: number) {
  return plural(n, props.reading.nounOne, props.reading.noun)
}

function resultMain(check: CheckResult): string {
  if (check.status === 'error') return 'Did not run'
  if (check.status === 'open') return 'Not run'
  if (check.status === 'ok') return 'Nothing found'
  const n = check.records.length
  if (!n) return plural(check.rowCount, 'row')
  if (check.doubted && props.reading.population) return `${n.toLocaleString()} of ${props.reading.population.toLocaleString()}`
  return count(n)
}
function resultSub(check: CheckResult): string {
  if (check.status !== 'bad') return check.warnings.length ? 'the run has a note on it' : ''
  if (check.doubted) return 'the run doubts this check'
  if (check.sameAs) return `the same ${check.records.length} as check ${check.sameAs}`
  if (check.reasons.length > 1) return `for ${check.reasons.length} reasons`
  return check.warnings.length ? 'the run has a note on it' : ''
}

/** Column headings in words. */
const columnLabels = computed(() => {
  const labels: Record<string, string> = {}
  for (const column of props.reading.checks[0]?.frame.columns ?? []) {
    const words = humanizeColumn(column)
    labels[column] = words.charAt(0).toUpperCase() + words.slice(1)
  }
  if (props.reading.entityKey) labels[props.reading.entityKey] = props.reading.nounOne.charAt(0).toUpperCase() + props.reading.nounOne.slice(1)
  return labels
})

/** One reason's rows, with the columns that are empty for all of them left out. */
function reasonTable(check: CheckResult, reason: CheckReason): { frame: FramePayload; columns: string[] } {
  const reasonAt = check.frame.columns.indexOf('_reason')
  const rows = reasonAt < 0 ? check.frame.rows : check.frame.rows.filter(row => String(row[reasonAt]) === reason.label)
  const columns = check.columns.filter(column => {
    if (column === props.reading.entityKey || reason.columns.includes(column)) return true
    if (check.read.includes(column)) return false
    const index = check.frame.columns.indexOf(column)
    return rows.some(row => row[index] !== null && row[index] !== '')
  })
  return { frame: { ...check.frame, rows }, columns }
}

/** What a doubted check saw in the fields it judged: the question it raises. */
function judged(check: CheckResult) {
  return check.read
    .map(column => ({ column, values: valueCounts(check, column) }))
    .filter(item => item.values.length > 0 && item.values.length <= 8)
}

/* ---- Rulings ------------------------------------------------------------- */

const byKey = computed(() => new Map(props.dispositions.map(item => [item.key, item])))
function ruling(label: string): DataTestExceptionDisposition | null {
  return byKey.value.get(label) ?? null
}
/** A stale ruling reads as undecided, because that is how it now counts. */
function state(label: string): DataTestDispositionState {
  const value = ruling(label)
  return !value || value.stale ? 'pending' : value.state
}
const RULING_LABELS: Record<DataTestDispositionState, string> = {
  pending: 'Open',
  accepted: 'Explained',
  exception: 'Exception',
  needs_review: 'Needs evidence',
}
const RULINGS: Array<{ value: DataTestDispositionState; label: string; tone: string }> = [
  { value: 'exception', label: 'Exception', tone: 'bad' },
  { value: 'accepted', label: 'Explained', tone: 'ok' },
  { value: 'needs_review', label: 'Needs evidence', tone: 'warn' },
]

// Ruling records explained is what retires exceptions, so it asks why.
const noting = ref<string | null>(null)
const note = ref('')
function begin(label: string, next: DataTestDispositionState) {
  if (next !== 'accepted') {
    noting.value = null
    emit('rule', { key: label, state: next, note: ruling(label)?.note ?? '' })
    return
  }
  noting.value = label
  note.value = ruling(label)?.note ?? ''
}
function commitAccept() {
  if (!noting.value) return
  emit('rule', { key: noting.value, state: 'accepted', note: note.value.trim() })
  noting.value = null
  note.value = ''
}
function clear(label: string) {
  noting.value = null
  emit('rule', { key: label, state: 'pending', note: ruling(label)?.note ?? '' })
}

/* ---- By record ------------------------------------------------------------ */

const doubted = computed(() => props.reading.checks.filter(check => check.doubted))
const byRecord = computed(() => recordFrame({
  ...props.reading,
  checks: props.reading.checks.filter(check => !check.doubted),
}))
const recordLabels = computed(() => ({
  [byRecord.value.columns[0]]: columnLabels.value[byRecord.value.columns[0]] ?? 'Record',
}))
const hasRecords = computed(() => props.reading.checks.some(check => check.records.length))
</script>

<template>
  <section class="checks-part" aria-label="Checks">
    <div class="checks-bar">
      <p class="part-label">Checks</p>
      <span v-if="hasRecords" class="switch" role="group" aria-label="Show results">
        <button type="button" :aria-pressed="view === 'check'" @click="view = 'check'">By check</button>
        <button type="button" :aria-pressed="view === 'record'" @click="view = 'record'">By {{ reading.nounOne }}</button>
      </span>
    </div>

    <ol v-if="view === 'check'" class="checks">
      <li v-for="check in reading.checks" :key="check.key" class="check" :data-tone="check.status" :data-doubted="check.doubted">
        <button
          type="button"
          class="check-head"
          :aria-expanded="opened.has(check.key)"
          @click="toggleCheck(check.key)"
        >
          <span class="check-no aw-figure">{{ check.number }}</span>
          <span class="check-text">
            <span class="check-label">{{ check.label }}</span>
            <span v-if="check.description" class="check-desc">{{ check.description }}</span>
          </span>
          <span class="check-result">
            <b :data-tone="check.doubted ? 'warn' : check.status">
              <i v-if="check.warnings.length" class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
              {{ resultMain(check) }}
            </b>
            <small v-if="resultSub(check)">{{ resultSub(check) }}</small>
          </span>
          <i class="aw-icon chevron" :class="opened.has(check.key) ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
        </button>

        <div v-if="opened.has(check.key)" class="check-body">
          <p v-if="check.instruction" class="instruction">{{ check.instruction }}</p>

          <p v-for="warning in check.warnings" :key="warning" class="check-warning">
            <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" />
            <span>{{ warning }}</span>
          </p>

          <div v-if="check.doubted && judged(check).length" class="judged">
            <p v-for="item in judged(check)" :key="item.column">
              {{ columnLabels[item.column] ?? item.column }} on the flagged {{ noun }}:
              <span v-for="value in item.values" :key="value.value" class="value-chip">
                {{ value.value }} <b class="aw-figure">{{ value.count }}</b>
              </span>
            </p>
            <p class="judged-ask">If one of these meets the requirement, the check is wrong, not the {{ noun }}: rule it explained and say why, or edit the code.</p>
          </div>

          <p v-if="check.error" class="step-error">{{ check.error }}</p>

          <article
            v-for="reason in check.reasons"
            :key="reason.label"
            class="reason"
            :data-state="state(reason.label)"
          >
            <div class="reason-head">
              <span class="reason-text">
                <b :class="{ raw: !reason.readable }">{{ reason.words }}</b>
                <span class="aw-figure count">{{ reason.records.length ? count(reason.records.length) : '' }}</span>
                <span v-if="reason.alsoIn.length" class="also">
                  · also flagged by check {{ reason.alsoIn.join(', ') }}; one ruling covers both
                </span>
              </span>
              <span class="rulings" role="group" :aria-label="`Rule on ${reason.words}`">
                <button
                  v-for="option in RULINGS"
                  :key="option.value"
                  type="button"
                  :data-tone="option.tone"
                  :aria-pressed="state(reason.label) === option.value"
                  :disabled="busy"
                  @click="begin(reason.label, option.value)"
                >{{ option.label }}</button>
              </span>
            </div>
            <p v-if="state(reason.label) !== 'pending' || ruling(reason.label)?.stale" class="ruling-line">
              <template v-if="state(reason.label) === 'pending'">
                An earlier ruling was made against evidence that has since changed.
              </template>
              <template v-else>
                <b :data-state="state(reason.label)">{{ RULING_LABELS[state(reason.label)] }}</b>
                <span v-if="ruling(reason.label)?.source === 'agent'" class="by-agent">
                  <i class="aw-icon aw-icon-sparkles" aria-hidden="true" /> suggested by the AI; not yet ruled by you.
                </span>
                <span v-else-if="ruling(reason.label)?.note" class="quoted">“{{ ruling(reason.label)?.note }}”</span>
                <button type="button" class="link" :disabled="busy" @click="clear(reason.label)">Clear</button>
              </template>
            </p>
            <form v-if="noting === reason.label" class="accept" @submit.prevent="commitAccept">
              <label>
                Why these {{ noun }} are explained, not a control failure <span class="optional">(optional)</span>
                <textarea v-model="note" rows="2" />
              </label>
              <span class="accept-actions">
                <button type="submit" class="link" :disabled="busy">Rule explained</button>
                <button type="button" class="link" @click="noting = null">Cancel</button>
              </span>
            </form>
            <div class="rows">
              <FrameTable
                :frame="reasonTable(check, reason).frame"
                :visibleColumns="reasonTable(check, reason).columns"
                :columnLabels="columnLabels"
                :hiddenColumns="['_step_id', '_step_label', '_reason']"
                expandable
                scrollHeight="16rem"
              />
            </div>
          </article>

          <p v-if="check.status === 'ok'" class="nothing">Every {{ reading.nounOne }} passed this check.</p>

          <button v-if="check.code" type="button" class="link code-toggle" :aria-expanded="codeShown.has(check.key)" @click="toggleCode(check.key)">
            {{ codeShown.has(check.key) ? 'Hide the code' : 'Show the code' }}
          </button>
          <pre v-if="codeShown.has(check.key)" class="code"><code>{{ check.code }}</code></pre>
        </div>
      </li>
    </ol>

    <div v-else class="by-record">
      <FrameTable :frame="byRecord" :columnLabels="recordLabels" scrollHeight="24rem" />
      <p v-if="doubted.length" class="note">
        {{ doubted.length === 1 ? 'Check' : 'Checks' }} {{ doubted.map(check => check.number).join(', ') }}
        {{ doubted.length === 1 ? 'is' : 'are' }} left out: {{ doubted.length === 1 ? 'it flags' : 'they flag' }}
        nearly every {{ reading.nounOne }} and the run doubts {{ doubted.length === 1 ? 'it' : 'them' }}.
      </p>
    </div>

    <p v-if="reading.truncated" class="note">
      The stored result keeps only the first rows, so these counts may be short of the run's own.
    </p>
  </section>
</template>

<style scoped>
.checks-part { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
.checks-bar { display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
.part-label { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.switch { display: inline-flex; padding: 2px; gap: 2px; border-radius: var(--aw-radius-control); background: var(--aw-raised); }
.switch button {
  padding: .2rem .6rem; border: 0; border-radius: 6px; background: none;
  color: var(--aw-ink-soft); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.switch button[aria-pressed='true'] { background: var(--aw-panel); color: var(--aw-ink-strong); box-shadow: 0 0 0 1px var(--aw-border); }
.switch button:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }

.checks { display: flex; flex-direction: column; margin: 0; padding: 0; list-style: none; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); overflow: hidden; }
.check + .check { border-top: 1px solid var(--aw-border); }
.check-head {
  display: grid; grid-template-columns: 1.375rem minmax(0, 1fr) minmax(7rem, auto) 1rem; align-items: center; gap: .875rem;
  width: 100%; padding: .75rem .875rem; border: 0; background: none; color: inherit;
  font: inherit; text-align: left; cursor: pointer;
}
.check-head:hover { background: var(--aw-raised); }
.check-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.check-no { display: grid; place-items: center; width: 1.375rem; height: 1.375rem; border-radius: 6px; background: var(--aw-raised); color: var(--aw-ink-soft); font-size: var(--aw-text-2xs); }
.check-text { display: flex; flex-direction: column; gap: .15rem; min-width: 0; }
.check-label { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; line-height: 1.35; }
.check-desc { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); line-height: 1.45; }
.check-result { display: flex; flex-direction: column; align-items: flex-end; gap: .1rem; text-align: right; }
.check-result b { display: inline-flex; align-items: center; gap: .3rem; font-size: var(--aw-text-sm); font-weight: 600; white-space: nowrap; color: var(--aw-ink); }
.check-result b[data-tone='bad'] { color: var(--aw-danger); }
.check-result b[data-tone='ok'] { color: var(--aw-ok); }
.check-result b[data-tone='warn'], .check-result b[data-tone='error'] { color: var(--aw-warn-ink); }
.check-result b[data-tone='open'] { color: var(--aw-muted); }
.check-result b .aw-icon { color: var(--aw-warn); font-size: var(--aw-text-xs); }
.check-result small { color: var(--aw-muted); font-size: var(--aw-text-2xs); }

.check-body { display: flex; flex-direction: column; gap: .625rem; padding: 0 .875rem .875rem 3.125rem; min-width: 0; }
.instruction { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.5; }
.check-warning {
  display: flex; gap: .5rem; margin: 0; padding: .5rem .75rem;
  border-left: 3px solid var(--aw-warn); border-radius: 0 var(--aw-radius-control) var(--aw-radius-control) 0;
  background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); line-height: 1.5;
}
.check-warning .aw-icon { flex: none; margin-top: .2rem; font-size: var(--aw-text-xs); }
.judged { display: flex; flex-direction: column; gap: .35rem; }
.judged p { display: flex; flex-wrap: wrap; align-items: center; gap: .375rem; margin: 0; color: var(--aw-ink); font-size: var(--aw-text-sm); }
.value-chip { display: inline-flex; align-items: baseline; gap: .375rem; padding: .15rem .5rem; border-radius: var(--aw-radius-control); background: var(--aw-raised); font-size: var(--aw-text-xs); }
.value-chip b { font-weight: 600; }
.judged .judged-ask { color: var(--aw-ink-soft); }

.reason { display: flex; flex-direction: column; gap: .4rem; min-width: 0; padding: .625rem .75rem; border: 1px solid var(--aw-border); border-left: 3px solid var(--aw-border-strong); border-radius: var(--aw-radius-control); }
.reason[data-state='accepted'] { border-left-color: var(--aw-ok); }
.reason[data-state='exception'] { border-left-color: var(--aw-danger); }
.reason[data-state='needs_review'] { border-left-color: var(--aw-warn); }
.reason-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .5rem 1rem; }
.reason-text { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: .4rem; min-width: 0; }
.reason-text b { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; overflow-wrap: anywhere; }
.reason-text b.raw { font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); font-weight: 500; }
.count { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.also { color: var(--aw-muted); font-size: var(--aw-text-xs); }

.rulings { display: inline-flex; flex: none; overflow: hidden; border: 1px solid var(--aw-border-strong); border-radius: var(--aw-radius-control); background: var(--aw-panel); }
.rulings button { padding: .25rem .6rem; border: 0; background: none; font: inherit; font-size: var(--aw-text-xs); font-weight: 600; white-space: nowrap; cursor: pointer; }
.rulings button + button { border-left: 1px solid var(--aw-border-strong); }
.rulings button[data-tone='ok'] { color: var(--aw-ok); }
.rulings button[data-tone='bad'] { color: var(--aw-danger); }
.rulings button[data-tone='warn'] { color: var(--aw-warn-ink); }
.rulings button:hover:not(:disabled) { background: var(--aw-raised); }
.rulings button:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.rulings button:disabled { opacity: .5; cursor: not-allowed; }
.rulings button[aria-pressed='true'][data-tone='ok'] { background: var(--aw-ok-soft); }
.rulings button[aria-pressed='true'][data-tone='bad'] { background: var(--aw-danger-soft); }
.rulings button[aria-pressed='true'][data-tone='warn'] { background: var(--aw-warn-soft); }

.ruling-line { display: flex; align-items: baseline; flex-wrap: wrap; gap: .3rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.45; }
.ruling-line b[data-state='accepted'] { color: var(--aw-ok); }
.ruling-line b[data-state='exception'] { color: var(--aw-danger); }
.ruling-line b[data-state='needs_review'] { color: var(--aw-warn-ink); }
.ruling-line .by-agent { color: var(--aw-accent); }
.ruling-line .quoted { min-width: 0; overflow-wrap: anywhere; }

.accept { display: flex; flex-direction: column; gap: .4rem; }
.accept label { display: flex; flex-direction: column; gap: .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 700; }
.accept textarea {
  width: 100%; padding: .4rem .5rem;
  border: 1px solid var(--aw-border-strong); border-radius: var(--aw-radius-control);
  background: var(--aw-panel); color: inherit; font: inherit; font-size: var(--aw-text-sm); resize: vertical;
}
.optional { color: var(--aw-muted); font-weight: 400; }
.accept-actions { display: flex; gap: .7rem; }
.accept-actions .link { font-size: var(--aw-text-xs); font-weight: 700; }

.rows { min-width: 0; }
.rows :deep(th), .by-record :deep(th) { font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .06em; text-transform: uppercase; }

.nothing { margin: 0; color: var(--aw-ok); font-size: var(--aw-text-sm); }
.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); text-decoration: underline; cursor: pointer; text-align: left; }
.link[disabled] { color: var(--aw-muted); cursor: default; text-decoration: none; }
.code-toggle { align-self: flex-start; font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }
.code {
  margin: 0; padding: .625rem .75rem; max-height: 22rem; overflow: auto;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas);
  color: var(--aw-ink); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); line-height: 1.6; white-space: pre;
}
.step-error { margin: 0; color: var(--aw-danger); font-size: var(--aw-text-sm); overflow-wrap: anywhere; }
.by-record { display: flex; flex-direction: column; gap: .35rem; min-width: 0; }
.note { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.5; }

@container master-detail-content (max-width: 34rem) {
  .check-head { grid-template-columns: 1.375rem minmax(0, 1fr) 1rem; }
  .check-result { grid-column: 2; grid-row: 2; align-items: flex-start; text-align: left; }
  .check-body { padding-left: .875rem; }
}
</style>
