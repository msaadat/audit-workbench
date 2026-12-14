<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { DataTestDispositionState, DataTestExceptionDisposition, FramePayload } from '../../types'
import FrameTable from '../FrameTable.vue'
import { plural } from '../../format'
import { humanizeColumn } from './plainCondition'
import { recordDetailFrame, valueCounts, type CheckReading, type CheckReason, type CheckResult } from './checkResults'

const props = defineProps<{
  reading: CheckReading
  dispositions: DataTestExceptionDisposition[]
  busy?: boolean
}>()
const emit = defineEmits<{
  (event: 'rule', payload: { key: string; state: DataTestDispositionState; note: string }): void
  (event: 'rule-batch', payloads: Array<{ key: string; state: DataTestDispositionState; note: string }>): void
}>()

/**
 * The checks, each with what it was asked and what it found.
 *
 * Checks that need human attention open automatically so the auditor lands
 * directly on the evidence and rulings. AI-suggested rulings are visually
 * distinct from auditor rulings, with one-click acceptance.
 */

const view = defineModel<'check' | 'record'>('view', { default: 'check' })
const opened = ref<Set<string>>(new Set())
const codeShown = ref<Set<string>>(new Set())

const byKey = computed(() => new Map(props.dispositions.map(item => [item.key, item])))
function ruling(label: string): DataTestExceptionDisposition | null {
  return byKey.value.get(label) ?? null
}

/** Only an auditor's non-stale ruling counts as decided. */
function auditorState(label: string): DataTestDispositionState {
  const value = ruling(label)
  if (!value || value.stale || value.source !== 'auditor') return 'pending'
  return value.state
}

/** An AI-authored suggestion waiting on auditor confirmation. */
function agentSuggestion(label: string): DataTestExceptionDisposition | null {
  const value = ruling(label)
  if (!value || value.stale || value.source !== 'agent' || value.state === 'pending') return null
  return value
}

function isUnruled(label: string): boolean {
  return auditorState(label) === 'pending'
}

function unruledInCheck(check: CheckResult): number {
  return check.reasons.filter(reason => isUnruled(reason.label)).length
}

/** Auto-open checks needing attention when the test changes. */
function defaultOpenSet(reading: CheckReading): Set<string> {
  const checks = reading.checks
  if (!checks.length) return new Set()
  if (checks.length === 1) return new Set([checks[0].key])
  const firstUnruled = checks.find(check => unruledInCheck(check) > 0 && !check.doubted)
    ?? checks.find(check => unruledInCheck(check) > 0)
    ?? checks.find(check => check.status === 'bad' || check.status === 'error')
  return firstUnruled ? new Set([firstUnruled.key]) : new Set()
}

const lastReadingSignature = ref('')
watch(
  () => props.reading,
  next => {
    const signature = next.checks.map(check => `${check.key}:${check.label}`).join('|')
    if (signature !== lastReadingSignature.value) {
      lastReadingSignature.value = signature
      opened.value = defaultOpenSet(next)
      codeShown.value = new Set()
    }
  },
  { immediate: true },
)

function flipped(set: Set<string>, key: string) {
  const next = new Set(set)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  return next
}
function toggleCheck(key: string) { opened.value = flipped(opened.value, key) }
function toggleCode(key: string) { codeShown.value = flipped(codeShown.value, key) }

const allExpanded = computed(() =>
  props.reading.checks.length > 0 && props.reading.checks.every(check => opened.value.has(check.key)),
)
function toggleAllChecks() {
  opened.value = allExpanded.value
    ? new Set()
    : new Set(props.reading.checks.map(check => check.key))
}

const noun = computed(() => props.reading.noun)
function count(n: number) {
  return plural(n, props.reading.nounOne, props.reading.noun)
}

function resultMain(check: CheckResult): string {
  if (check.status === 'error') return 'Did not run'
  if (check.status === 'open') return 'Not run'
  if (check.status === 'ok') return 'No exceptions'
  const n = check.records.length
  if (!n) return plural(check.rowCount, 'row')
  if (check.doubted && props.reading.population) return `${n.toLocaleString()} of ${props.reading.population.toLocaleString()}`
  return count(n)
}

function resultSub(check: CheckResult): string {
  if (check.status !== 'bad') return check.warnings.length ? 'Check warning' : ''
  if (check.doubted) return 'Doubtful check'
  if (check.sameAs) return `Same as check ${check.sameAs}`
  const unruled = unruledInCheck(check)
  if (check.reasons.length) {
    return unruled > 0 ? `${unruled} to rule` : 'All ruled'
  }
  return check.warnings.length ? 'Check warning' : ''
}

function isRedundantReason(check: CheckResult, reason: CheckReason): boolean {
  if (check.reasons.length !== 1) return false
  return reason.words.trim().toLowerCase() === check.label.trim().toLowerCase()
}

/** Column headings in words. */
const columnLabels = computed(() => {
  const labels: Record<string, string> = {}
  for (const check of props.reading.checks) {
    for (const column of check.frame.columns) {
      if (labels[column]) continue
      const words = humanizeColumn(column)
      labels[column] = words.charAt(0).toUpperCase() + words.slice(1)
    }
  }
  if (props.reading.entityKey) {
    labels[props.reading.entityKey] = props.reading.nounOne.charAt(0).toUpperCase() + props.reading.nounOne.slice(1)
  }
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

/** All distinct reasons across checks, to power the bulk review strip. */
const distinctReasons = computed(() => {
  const seen = new Set<string>()
  const list: CheckReason[] = []
  for (const check of props.reading.checks) {
    for (const reason of check.reasons) {
      if (seen.has(reason.label)) continue
      seen.add(reason.label)
      list.push(reason)
    }
  }
  return list
})
const unruledReasons = computed(() => distinctReasons.value.filter(reason => isUnruled(reason.label)))
const aiSuggestedReasons = computed(() => unruledReasons.value.filter(reason => Boolean(agentSuggestion(reason.label))))

function acceptAllAi() {
  const batch = aiSuggestedReasons.value.map(reason => {
    const suggested = agentSuggestion(reason.label)!
    return { key: reason.label, state: suggested.state, note: '' }
  })
  if (batch.length) emit('rule-batch', batch)
}

function ruleAllException() {
  const batch = unruledReasons.value.map(reason => ({
    key: reason.label,
    state: 'exception' as DataTestDispositionState,
    note: '',
  }))
  if (batch.length) emit('rule-batch', batch)
}

const noting = ref<string | null>(null)
const note = ref('')
function begin(label: string, next: DataTestDispositionState) {
  if (auditorState(label) === next) {
    clear(label)
    return
  }
  if (next !== 'accepted') {
    noting.value = null
    emit('rule', { key: label, state: next, note: ruling(label)?.source === 'auditor' ? (ruling(label)?.note ?? '') : '' })
    return
  }
  noting.value = label
  note.value = ruling(label)?.source === 'auditor' ? (ruling(label)?.note ?? '') : ''
}
function acceptAiOne(label: string) {
  const suggestion = agentSuggestion(label)
  if (!suggestion) return
  emit('rule', { key: label, state: suggestion.state, note: '' })
}
function commitAccept() {
  if (!noting.value) return
  emit('rule', { key: noting.value, state: 'accepted', note: note.value.trim() })
  noting.value = null
  note.value = ''
}
function clear(label: string) {
  noting.value = null
  emit('rule', { key: label, state: 'pending', note: '' })
}

/* ---- By record ------------------------------------------------------------ */

const doubted = computed(() => props.reading.checks.filter(check => check.doubted))
const byRecordDetail = computed(() => recordDetailFrame(
  {
    ...props.reading,
    checks: props.reading.checks.filter(check => !check.doubted),
  },
  props.dispositions,
))
const recordLabels = computed(() => ({
  ...columnLabels.value,
  [byRecordDetail.value.visibleColumns[0]]: columnLabels.value[byRecordDetail.value.visibleColumns[0]] ?? 'Record',
}))
</script>

<template>
  <section class="checks-part" aria-label="Checks">
    <div v-if="view === 'check' && (unruledReasons.length > 0 || reading.checks.length > 1)" class="checks-toolbar">
      <div v-if="unruledReasons.length" class="bulk-strip">
        <span class="bulk-copy">
          <b>{{ unruledReasons.length }}</b> of {{ distinctReasons.length }}
          {{ distinctReasons.length === 1 ? 'reason needs' : 'reasons need' }} your ruling
        </span>
        <button
          v-if="aiSuggestedReasons.length"
          type="button"
          class="bulk-btn"
          :disabled="busy"
          @click="acceptAllAi"
        >
          <i class="aw-icon aw-icon-check" aria-hidden="true" />
          Confirm {{ aiSuggestedReasons.length === 1 ? 'AI suggestion' : `all ${aiSuggestedReasons.length} AI suggestions` }}
        </button>
        <button
          v-else-if="unruledReasons.length > 1"
          type="button"
          class="bulk-btn"
          :disabled="busy"
          @click="ruleAllException"
        >
          Mark all {{ unruledReasons.length }} as Exception
        </button>
      </div>
      <span v-else class="grow" />
      <button
        v-if="reading.checks.length > 1"
        type="button"
        class="link quiet"
        @click="toggleAllChecks"
      >
        {{ allExpanded ? 'Collapse all' : 'Expand all' }}
      </button>
    </div>

    <ol v-if="view === 'check'" class="checks">
      <li
        v-for="check in reading.checks"
        :key="check.key"
        class="check"
        :data-tone="check.status"
        :data-doubted="check.doubted"
        :data-open="opened.has(check.key) || undefined"
      >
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
            <small v-if="resultSub(check)" :data-unruled="unruledInCheck(check) > 0 || undefined">{{ resultSub(check) }}</small>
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
            <p class="judged-ask">If any value is valid, rule it explained or edit the code.</p>
          </div>

          <p v-if="check.error" class="step-error">{{ check.error }}</p>

          <article
            v-for="reason in check.reasons"
            :key="reason.label"
            class="reason"
            :data-state="auditorState(reason.label)"
          >
            <div class="reason-head">
              <span class="reason-text">
                <b :class="{ raw: !reason.readable }">
                  {{ isRedundantReason(check, reason) ? 'Flagged records' : reason.words }}
                </b>
                <span class="aw-figure count">{{ reason.records.length ? count(reason.records.length) : '' }}</span>
                <span v-if="reason.alsoIn.length" class="also">
                  · also in check {{ reason.alsoIn.join(', ') }}
                </span>
              </span>
              <span class="rulings" role="group" :aria-label="`Rule on ${reason.words}`">
                <button
                  v-for="option in RULINGS"
                  :key="option.value"
                  type="button"
                  :data-tone="option.tone"
                  :aria-pressed="auditorState(reason.label) === option.value"
                  :disabled="busy"
                  @click="begin(reason.label, option.value)"
                >{{ option.label }}</button>
              </span>
            </div>

            <!-- Distinct AI suggestion strip: shown when AI suggested a ruling
                 and no auditor has ruled yet. -->
            <div v-if="auditorState(reason.label) === 'pending' && agentSuggestion(reason.label)" class="ai-suggestion">
              <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
              <span>
                AI suggests <b>{{ RULING_LABELS[agentSuggestion(reason.label)!.state] }}</b> — awaiting your ruling
              </span>
              <button type="button" class="accept-ai" :disabled="busy" @click="acceptAiOne(reason.label)">
                Accept
              </button>
            </div>

            <p v-else-if="auditorState(reason.label) !== 'pending' || ruling(reason.label)?.stale" class="ruling-line">
              <template v-if="auditorState(reason.label) === 'pending'">
                Previous ruling is stale.
              </template>
              <template v-else>
                <b :data-state="auditorState(reason.label)">{{ RULING_LABELS[auditorState(reason.label)] }}</b>
                <span v-if="ruling(reason.label)?.note" class="quoted">“{{ ruling(reason.label)?.note }}”</span>
                <button type="button" class="link" :disabled="busy" @click="clear(reason.label)">Clear</button>
              </template>
            </p>

            <form v-if="noting === reason.label" class="accept" @submit.prevent="commitAccept">
              <label>
                Explanation <span class="optional">(optional)</span>
                <textarea v-model="note" rows="2" placeholder="Why these flagged rows are explained and not an exception." />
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
                scrollHeight="18rem"
              />
            </div>
          </article>

          <button v-if="check.code" type="button" class="link code-toggle" :aria-expanded="codeShown.has(check.key)" @click="toggleCode(check.key)">
            <i class="aw-icon aw-icon-code" aria-hidden="true" />
            {{ codeShown.has(check.key) ? 'Hide Polars code' : 'Show Polars code' }}
          </button>
          <pre v-if="codeShown.has(check.key)" class="code"><code>{{ check.code }}</code></pre>
        </div>
      </li>
    </ol>

    <div v-else class="by-record">
      <FrameTable
        :frame="byRecordDetail.frame"
        :visibleColumns="byRecordDetail.visibleColumns"
        :columnLabels="recordLabels"
        expandable
        scrollHeight="26rem"
      />
      <p v-if="doubted.length" class="note">
        {{ doubted.length === 1 ? 'Check' : 'Checks' }} {{ doubted.map(check => check.number).join(', ') }} excluded (flagged as doubtful).
      </p>
    </div>

    <p v-if="reading.truncated" class="note">
      Showing first rows only; counts may be partial.
    </p>
  </section>
</template>

<style scoped>
.checks-part { display: flex; flex-direction: column; gap: .625rem; min-width: 0; }

.checks-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .5rem; }
.grow { flex: 1; }
.bulk-strip {
  display: inline-flex; align-items: center; flex-wrap: wrap; gap: .5rem .75rem;
  padding: .4rem .75rem; border: 1px solid var(--aw-accent-line); border-radius: var(--aw-radius-control);
  background: var(--aw-accent-soft); font-size: var(--aw-text-xs); color: var(--aw-ink);
}
.bulk-copy b { color: var(--aw-ink-strong); }
.bulk-btn {
  display: inline-flex; align-items: center; gap: .3rem;
  padding: .2rem .6rem; border: 1px solid var(--aw-teal-line); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-teal-strong);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.bulk-btn:hover:not(:disabled) { background: var(--aw-teal-soft); }
.bulk-btn:disabled { opacity: .5; cursor: not-allowed; }
.bulk-btn .aw-icon { font-size: var(--aw-text-2xs); }

.checks { display: flex; flex-direction: column; margin: 0; padding: 0; list-style: none; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); overflow: hidden; }
.check + .check { border-top: 1px solid var(--aw-border); }
.check-head {
  display: grid; grid-template-columns: 1.5rem minmax(0, 1fr) minmax(7rem, auto) 1rem; align-items: center; gap: .75rem;
  width: 100%; padding: .75rem 1rem; border: 0; background: var(--aw-panel); color: inherit;
  font: inherit; text-align: left; cursor: pointer;
}
.check-head:hover { background: var(--aw-raised); }
.check-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.check-no { display: grid; place-items: center; width: 1.5rem; height: 1.5rem; border-radius: 6px; background: var(--aw-raised); color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 600; }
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
.check-result small { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.check-result small[data-unruled] { color: var(--aw-danger); font-weight: 600; }

.check-body {
  display: flex; flex-direction: column; gap: .75rem; min-width: 0;
  padding: .75rem 1rem 1rem;
  border-top: 1px solid var(--aw-border);
  background: var(--aw-canvas);
}
.instruction { margin: 0; max-width: var(--aw-measure); color: var(--aw-ink-soft); font-size: var(--aw-text-sm); line-height: 1.5; }
.check-warning {
  display: flex; gap: .5rem; margin: 0; padding: .5rem .75rem;
 border-radius: var(--aw-radius-control);
  background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-size: var(--aw-text-sm); line-height: 1.5;
}
.check-warning .aw-icon { flex: none; margin-top: .2rem; font-size: var(--aw-text-xs); }
.judged { display: flex; flex-direction: column; gap: .35rem; }
.judged p { display: flex; flex-wrap: wrap; align-items: center; gap: .375rem; margin: 0; color: var(--aw-ink); font-size: var(--aw-text-sm); }
.value-chip { display: inline-flex; align-items: baseline; gap: .375rem; padding: .15rem .5rem; border-radius: var(--aw-radius-control); background: var(--aw-panel); border: 1px solid var(--aw-border); font-size: var(--aw-text-xs); }
.value-chip b { font-weight: 600; }
.judged .judged-ask { color: var(--aw-ink-soft); }

.reason {
  display: flex; flex-direction: column; gap: .5rem; min-width: 0;
  padding: .75rem .875rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control); background: var(--aw-panel);
}
.reason-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .5rem 1rem; }
.reason-text { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: .4rem; min-width: 0; }
.reason-text b { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; overflow-wrap: anywhere; }
.reason-text b.raw { font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); font-weight: 500; }
.count { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.also { color: var(--aw-muted); font-size: var(--aw-text-xs); }

.ai-suggestion {
  display: inline-flex; align-items: center; flex-wrap: wrap; gap: .4rem; align-self: flex-start;
  padding: .25rem .6rem; border: 1px solid var(--aw-accent-line); border-radius: var(--aw-radius-control);
  background: var(--aw-accent-soft); color: var(--aw-ink); font-size: var(--aw-text-xs);
}
.ai-suggestion .aw-icon { color: var(--aw-accent); font-size: var(--aw-text-xs); }
.ai-suggestion b { color: var(--aw-accent); font-weight: 600; }
.accept-ai {
  padding: .1rem .5rem; border: 1px solid var(--aw-accent-line); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-accent); font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.accept-ai:hover:not(:disabled) { background: var(--aw-accent); color: var(--aw-on-accent); }
.accept-ai:disabled { opacity: .5; cursor: not-allowed; }

.rulings { display: inline-flex; flex: none; overflow: hidden; border: 1px solid var(--aw-border-strong); border-radius: var(--aw-radius-control); background: var(--aw-panel); }
.rulings button { padding: .28rem .65rem; border: 0; background: none; font: inherit; font-size: var(--aw-text-xs); font-weight: 600; white-space: nowrap; cursor: pointer; }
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

.ruling-line { display: flex; align-items: baseline; flex-wrap: wrap; gap: .35rem; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.45; }
.ruling-line b[data-state='accepted'] { color: var(--aw-ok); }
.ruling-line b[data-state='exception'] { color: var(--aw-danger); }
.ruling-line b[data-state='needs_review'] { color: var(--aw-warn-ink); }
.ruling-line .quoted { min-width: 0; overflow-wrap: anywhere; color: var(--aw-ink-soft); }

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

.link { padding: 0; border: 0; background: none; color: var(--aw-teal); font: inherit; font-size: var(--aw-text-sm); text-decoration: underline; cursor: pointer; text-align: left; }
.link.quiet { font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }
.link.quiet:hover { text-decoration: underline; }
.link[disabled] { color: var(--aw-muted); cursor: default; text-decoration: none; }
.code-toggle { display: inline-flex; align-items: center; gap: .35rem; align-self: flex-start; font-size: var(--aw-text-xs); font-weight: 600; text-decoration: none; }
.code-toggle:hover { text-decoration: underline; }
.code {
  margin: 0; padding: .625rem .75rem; max-height: 22rem; overflow: auto;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel);
  color: var(--aw-ink); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); line-height: 1.6; white-space: pre;
}
.step-error { margin: 0; color: var(--aw-danger); font-size: var(--aw-text-sm); overflow-wrap: anywhere; }
.by-record { display: flex; flex-direction: column; gap: .35rem; min-width: 0; }
.note { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.5; }

@container master-detail-content (max-width: 34rem) {
  .check-head { grid-template-columns: 1.5rem minmax(0, 1fr) 1rem; }
  .check-result { grid-column: 2; grid-row: 2; align-items: flex-start; text-align: left; }
  .check-body { padding: .625rem .75rem .75rem; }
}
</style>
