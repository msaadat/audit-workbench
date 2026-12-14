<script setup lang="ts">
import { computed, ref } from 'vue'

import type { FindingRollups, FindingSummary, RcmRow, TestRollup } from '../../types'
import { plural, sentenceCase } from '../../format'
import { owesFinding } from './rcmStatus'

/**
 * The matrix as a matrix: the risk, the control that answers it, the tests run
 * against it, what they concluded, and whether a finding was written.
 *
 * Risk and control are read at the same weight and in full — a matrix whose
 * control column was grey and cut at two lines had to be opened row by row to
 * be read at all. The rating is a dot rather than a word, because it orders the
 * reader's attention and is not itself the subject. Each test is its own chip
 * carrying its own result, so fifty-five exceptions read as fifty-two in one
 * test and three in another. A finding is a flag that goes to the finding, not
 * an identifier to copy.
 *
 * Reading and editing are different acts: this reads, and the drawer beside it
 * edits. Rows group by process because that is how an engagement is walked.
 */

const props = defineProps<{
  rows: RcmRow[]
  findingRollups?: FindingRollups
  /** The row the drawer beside the grid has open. */
  selectedId?: string | null
  /** Optional business-cycle step sequence; when given, groups follow cycle order. */
  cycleOrder?: string[]
}>()
const emit = defineEmits<{
  open: [RcmRow]
  test: [TestRollup]
  finding: [FindingSummary]
}>()

const CONCLUSIONS: Record<string, { label: string; tone: string; icon: string }> = {
  effective: { label: 'Effective', tone: 'ok', icon: 'aw-icon-circle-check' },
  partially_effective: { label: 'Partially effective', tone: 'warn', icon: 'aw-icon-contrast' },
  ineffective: { label: 'Ineffective', tone: 'bad', icon: 'aw-icon-circle-x' },
  no_control: { label: 'No control', tone: 'bad', icon: 'aw-icon-circle-alert' },
  not_applicable: { label: 'Not applicable', tone: 'neutral', icon: 'aw-icon-circle-minus' },
}
const SEVERITY_RANK: Record<string, number> = { critical: 4, high: 3, medium: 2, low: 1 }

const collapsed = ref<Set<string>>(new Set())
function toggle(process: string) {
  const next = new Set(collapsed.value)
  if (next.has(process)) next.delete(process)
  else next.add(process)
  collapsed.value = next
}

/**
 * Groups in first-seen order, so the grid keeps whatever order the matrix is
 * stored in rather than imposing an alphabet on a process sequence.
 */
const groups = computed(() => {
  const byProcess = new Map<string, RcmRow[]>()
  for (const row of props.rows) {
    const key = String(row.process ?? '').trim() || 'Unassigned'
    const bucket = byProcess.get(key)
    if (bucket) bucket.push(row)
    else byProcess.set(key, [row])
  }
  const entries = [...byProcess]
  if (props.cycleOrder?.length) {
    const order = new Map(props.cycleOrder.map((name, idx) => [name, idx]))
    entries.sort((a, b) => {
      const ia = order.has(a[0]) ? order.get(a[0])! : Number.MAX_SAFE_INTEGER
      const ib = order.has(b[0]) ? order.get(b[0])! : Number.MAX_SAFE_INTEGER
      return ia - ib
    })
  }
  return entries.map(([process, rows]) => {
    const tests = rows.reduce((sum, row) => sum + testCount(row), 0)
    const exceptions = rows.reduce((sum, row) => sum + (row.execution_rollup.exceptions ?? 0), 0)
    return {
      process,
      rows,
      // How much was tested and what it turned up; clauses that count
      // nothing are dropped rather than printed as zero.
      summary: [
        plural(rows.length, 'risk'),
        tests ? plural(tests, 'test') : '',
        exceptions ? plural(exceptions, 'exception') : '',
        countOf(rows, row => !controlOf(row), 'without a control'),
      ].filter(Boolean).join(' · '),
    }
  })
})

function countOf(rows: RcmRow[], predicate: (row: RcmRow) => boolean, suffix: string) {
  const total = rows.filter(predicate).length
  return total ? `${total} ${suffix}` : ''
}
function controlOf(row: RcmRow) { return String(row.control ?? '').trim() }
function testCount(row: RcmRow) { return row.execution_rollup.tests ?? row.test_refs.length }
function conclusion(row: RcmRow) {
  return String(row.execution_rollup.control_conclusion ?? '') || 'no_conclusion'
}
function conclusionMeta(row: RcmRow) {
  return CONCLUSIONS[conclusion(row)] ?? { label: 'No conclusion', tone: 'neutral', icon: 'aw-icon-circle-dashed' }
}
function findingsFor(row: RcmRow): FindingSummary[] {
  return props.findingRollups?.by_rcm[row.id] ?? []
}

/** Who answers for the control, and what kind it is, as one quiet line. */
function controlMeta(row: RcmRow): string {
  return [
    row.control_owner ? sentenceCase(String(row.control_owner)) : '',
    row.control_type ? String(row.control_type).toLowerCase() : '',
  ].filter(Boolean).join(' · ')
}

/**
 * Why a conclusion stopped short, in the words a reader acts on. The roll-up
 * states it as a sentence naming requirement keys; the row needs its gist.
 */
function limitNote(row: RcmRow): string {
  const ceiling = String(row.execution_rollup.evidence_ceiling ?? '').trim()
  if (!ceiling) return ''
  const untested = /subject of (\d+) control requirement/i.exec(ceiling)
  if (untested) {
    const count = Number(untested[1])
    return `${count} untested`
  }
  if (/documentation describes/i.test(ceiling)) return 'Design only'
  return 'Evidence limited'
}

interface Chip {
  key: string
  kind: 'datatest' | 'doctest'
  tone: 'ok' | 'bad' | 'warn' | 'open'
  label: string
  title: string
  rollup: TestRollup | null
}

/**
 * One chip per test: its kind, and its own result. A test the roll-up has not
 * reached yet is drawn from the row's references, as not run.
 */
function chips(row: RcmRow): Chip[] {
  const rollups = row.execution_rollup.test_rollups ?? []
  if (rollups.length) {
    return rollups.map(rollup => {
      const status = String(rollup.status ?? '')
      const exceptions = rollup.exception_count ?? 0
      let tone: Chip['tone'] = 'open'
      let label = '–'
      let said = 'not run'
      if (exceptions > 0) { tone = 'bad'; label = String(exceptions); said = plural(exceptions, 'exception') }
      else if (status.startsWith('completed')) { tone = 'ok'; label = '✓'; said = 'no exceptions' }
      else if (status === 'blocked') { tone = 'warn'; label = '!'; said = 'blocked' }
      else if (status === 'review_required') { tone = 'warn'; label = '?'; said = 'awaiting review' }
      return {
        key: rollup.test_id, kind: rollup.kind, tone, label,
        title: `${rollup.title} — ${said}`, rollup,
      }
    })
  }
  return (row.test_refs ?? []).map(ref => ({
    key: ref,
    kind: ref.startsWith('doctest:') ? 'doctest' : 'datatest',
    tone: 'open', label: '–', title: `${ref.replace(/^\w+:/, '')} — not run`, rollup: null,
  }))
}

/** The flag carries the most severe finding's colour; the tooltip names them all. */
function flagSeverity(findings: FindingSummary[]): string {
  return findings.reduce((worst, item) =>
    (SEVERITY_RANK[item.severity] ?? 0) > (SEVERITY_RANK[worst] ?? 0) ? item.severity : worst, 'low')
}
function flagTitle(findings: FindingSummary[]): string {
  return findings.map(item => `${sentenceCase(item.severity)}: ${item.title || item.id}`).join('\n')
}
function rowOwesFinding(row: RcmRow): boolean {
  return owesFinding(row, props.findingRollups) && !findingsFor(row).length
}
</script>

<template>
  <div class="rcm-grid">
    <div class="head" role="row">
      <span>Risk</span><span>Control</span><span>Tests</span>
      <span>Conclusion</span><span>Finding</span><span />
    </div>

    <template v-for="group in groups" :key="group.process">
      <button
        type="button"
        class="group"
        :aria-expanded="!collapsed.has(group.process)"
        @click="toggle(group.process)"
      >
        <i class="aw-icon" :class="collapsed.has(group.process) ? 'aw-icon-chevron-right' : 'aw-icon-chevron-down'" />
        <span class="group-name">{{ group.process }}</span>
        <span class="group-summary">{{ group.summary }}</span>
      </button>

      <template v-if="!collapsed.has(group.process)">
        <!-- A focusable div rather than a button, because the test chips and
             the finding flag are controls of their own and a button cannot
             contain one. Enter and Space open the row as a click does. -->
        <div
          v-for="row in group.rows"
          :key="row.id"
          role="button"
          tabindex="0"
          class="row"
          :class="{ selected: row.id === selectedId }"
          :aria-label="`${row.id}: ${row.risk}`"
          @click="emit('open', row)"
          @keydown.enter.self.prevent="emit('open', row)"
          @keydown.space.self.prevent="emit('open', row)"
        >
          <span class="risk-cell">
            <span
              class="rating-dot"
              :data-rating="row.risk_rating"
              role="img"
              :aria-label="`${sentenceCase(row.risk_rating)} risk`"
              :title="`${sentenceCase(row.risk_rating)} risk`"
            />
            <span class="statement">{{ row.risk }}</span>
          </span>

          <span class="control-cell">
            <template v-if="controlOf(row)">
              <span class="control">{{ controlOf(row) }}</span>
              <span v-if="controlMeta(row)" class="control-meta">{{ controlMeta(row) }}</span>
            </template>
            <span v-else class="no-control">
              <i class="aw-icon aw-icon-info" />No control
            </span>
          </span>

          <span class="tests">
            <button
              v-for="chip in chips(row)"
              :key="chip.key"
              type="button"
              class="test-chip"
              :data-tone="chip.tone"
              :title="chip.title"
              :aria-label="chip.title"
              :disabled="!chip.rollup"
              @click.stop="chip.rollup && emit('test', chip.rollup)"
            >
              <i class="aw-icon" :class="chip.kind === 'doctest' ? 'aw-icon-file-text' : 'aw-icon-table-2'" aria-hidden="true" />
              <span class="aw-figure">{{ chip.label }}</span>
            </button>
            <span v-if="!chips(row).length" class="no-tests">No test</span>
          </span>

          <span class="conclusion-cell">
            <span class="verdict" :data-tone="conclusionMeta(row).tone">
              <i class="aw-icon" :class="conclusionMeta(row).icon" aria-hidden="true" />{{ conclusionMeta(row).label }}
            </span>
            <span v-if="limitNote(row)" class="limit" :title="row.execution_rollup.evidence_ceiling ?? ''">{{ limitNote(row) }}</span>
            <!-- No per-row sign-off: the matrix is reviewed as a whole. -->
            <span v-if="row.review_status !== 'reviewed' && row.created_by === 'agent'" class="by" data-by="ai">
              <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />AI draft
            </span>
          </span>

          <span class="finding-cell">
            <button
              v-if="findingsFor(row).length"
              type="button"
              class="finding-flag"
              :data-severity="flagSeverity(findingsFor(row))"
              :title="flagTitle(findingsFor(row))"
              :aria-label="`Open ${plural(findingsFor(row).length, 'finding')}`"
              @click.stop="emit('finding', findingsFor(row)[0])"
            >
              <i class="aw-icon aw-icon-flag" aria-hidden="true" />
              {{ findingsFor(row).length === 1 ? 'Finding' : `${findingsFor(row).length} findings` }}
            </button>
            <span v-else-if="rowOwesFinding(row)" class="finding-owed" title="Adverse conclusion with no finding">
              Not drafted
            </span>
          </span>

          <i class="aw-icon aw-icon-chevron-right go" />
        </div>
      </template>
    </template>

    <p v-if="!rows.length" class="empty">No row matches this filter.</p>
  </div>
</template>

<style scoped>
.rcm-grid {
  display: flex; flex-direction: column; min-width: 0; overflow: clip;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}

/* One template, shared by the header and every row, so the columns line up
   without a table. Risk and control share the width equally. */
.head, .row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 9.5rem 9.5rem 6.5rem 1rem;
  gap: 0 1rem;
  align-items: start;
  min-width: 0;
}
.head {
  /* Follow the top of the scrolling panel, including its padding. */
  position: sticky; top: calc(-1 * var(--aw-space-4)); z-index: 1;
  box-shadow: 0 1px var(--aw-border-strong);
  padding: .5rem 1rem;
  background: var(--aw-raised);
  color: var(--aw-muted);
  font-size: var(--aw-text-xs); font-weight: 600; letter-spacing: .04em; text-transform: uppercase;
}
.head > :first-child { padding-left: 1.125rem; }

.group {
  display: flex; align-items: baseline; gap: .625rem;
  width: 100%; padding: .5rem 1rem;
  border: 0; border-top: 1px solid var(--aw-border);
  background: var(--aw-canvas); color: inherit; font: inherit;
  text-align: left; cursor: pointer;
}
.group:hover { background: var(--aw-raised); }
.group:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.group .aw-icon { flex: none; align-self: center; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.group-name { color: var(--aw-ink-strong); font-size: var(--aw-text-base); font-weight: 600; }
.group-summary { color: var(--aw-muted); font-size: var(--aw-text-xs); }

.row {
  width: 100%; padding: .75rem 1rem;
  border: 0; border-top: 1px solid var(--aw-border);
  background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.row:hover:not(.selected) { background: var(--aw-row-hover); }
.row:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.row.selected { background: var(--aw-teal-soft); box-shadow: inset 3px 0 var(--aw-teal); }
.row, .group { scroll-margin-top: var(--aw-row-height); transition: var(--aw-interaction); }

/* The rating orders attention, so it is a mark rather than a word. */
.risk-cell { display: flex; gap: .5rem; min-width: 0; }
.rating-dot { flex: none; width: 10px; height: 10px; margin-top: .3rem; border-radius: 50%; background: var(--aw-border-strong); }
.rating-dot[data-rating='critical'] { background: var(--aw-danger-ink); box-shadow: 0 0 0 2px var(--aw-danger-soft); }
.rating-dot[data-rating='high'] { background: var(--aw-danger); }
.rating-dot[data-rating='medium'] { background: var(--aw-warn); }
.rating-dot[data-rating='low'] { background: transparent; border: 1.5px solid var(--aw-muted); box-sizing: border-box; }

.statement, .control { color: var(--aw-ink); font-size: var(--aw-text-base); line-height: 1.45; }
.control-cell { display: flex; flex-direction: column; gap: .3rem; min-width: 0; }
.control-meta { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.no-control { display: inline-flex; align-items: center; gap: .375rem; color: var(--aw-warn-ink); font-size: var(--aw-text-base); font-style: italic; }
.no-control .aw-icon { font-size: var(--aw-text-xs); }

/* One chip per test: kind and result, and a way to the test. */
.tests { display: flex; flex-wrap: wrap; gap: .25rem; min-width: 0; }
.test-chip {
  display: inline-flex; align-items: center; gap: .25rem;
  height: 1.375rem; padding: 0 .4rem;
  border: 1px solid var(--aw-border); border-radius: 6px;
  background: var(--aw-panel); color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600; cursor: pointer;
}
.test-chip .aw-icon { font-size: var(--aw-text-2xs); }
.test-chip:hover:not(:disabled) { border-color: var(--aw-teal-line); }
.test-chip:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }
.test-chip:disabled { cursor: default; }
.test-chip[data-tone='ok'] { color: var(--aw-ok); }
.test-chip[data-tone='bad'] { border-color: var(--aw-danger-line); background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.test-chip[data-tone='warn'] { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.test-chip[data-tone='open'] { color: var(--aw-muted); border-style: dashed; }
.no-tests { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); font-style: italic; }

.conclusion-cell { display: flex; flex-direction: column; gap: .25rem; min-width: 0; }
.verdict { display: inline-flex; align-items: center; gap: .375rem; font-size: var(--aw-text-sm); font-weight: 600; color: var(--aw-muted); }
.verdict[data-tone='ok'] { color: var(--aw-ok); }
.verdict[data-tone='warn'] { color: var(--aw-warn-ink); }
.verdict[data-tone='bad'] { color: var(--aw-danger); }
.limit { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); }
.by { display: inline-flex; align-items: center; gap: .25rem; font-size: var(--aw-text-2xs); }
.by[data-by='ai'] { color: var(--aw-accent); }
.by[data-by='you'] { color: var(--aw-ok); font-weight: 600; }
.by .aw-icon { font-size: var(--aw-text-2xs); }

/* A finding is a place to go, so it is a flag that goes there. */
.finding-cell { display: flex; min-width: 0; }
.finding-flag {
  display: inline-flex; align-items: center; gap: .3rem;
  height: 1.5rem; padding: 0 .5rem;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-pill);
  background: var(--aw-panel); color: var(--aw-ink);
  font: inherit; font-size: var(--aw-text-xs); font-weight: 600; white-space: nowrap; cursor: pointer;
}
.finding-flag .aw-icon { font-size: var(--aw-text-xs); }
.finding-flag:hover { border-color: var(--aw-teal); color: var(--aw-teal-strong); }
.finding-flag:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: 1px; }
.finding-flag[data-severity='critical'] .aw-icon, .finding-flag[data-severity='high'] .aw-icon { color: var(--aw-danger); }
.finding-flag[data-severity='medium'] .aw-icon { color: var(--aw-warn); }
.finding-flag[data-severity='low'] .aw-icon { color: var(--aw-muted); }
.finding-owed { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); }

.go { align-self: center; color: var(--aw-border-strong); font-size: var(--aw-text-sm); }
.row.selected .go { color: var(--aw-teal); }

.empty { margin: 0; padding: 1.5rem 1rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }

/* Narrow: the control moves under the risk, so the verdict columns survive. */
@container workspace-panel (max-width: 66rem) {
  .head, .row { grid-template-columns: minmax(0, 1fr) 8.5rem 8.5rem 6rem 1rem; }
  .head > :nth-child(2) { display: none; }
  .row .control-cell { grid-column: 1; grid-row: 2; margin: .375rem 0 0 1.125rem; }
}
@container workspace-panel (max-width: 46rem) {
  .rcm-grid { overflow: auto; max-height: 70vh; }
  .head { top: 0; }
  .head, .group, .row { min-width: 46rem; flex-shrink: 0; }
}
</style>
