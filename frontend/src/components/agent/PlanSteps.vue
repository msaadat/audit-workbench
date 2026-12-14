<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { ExecutionPlan, ExecutionStep, ExecutionStepStatus, ExecutionStepUnit, WorkflowUnitStatus } from '../../types'
import { capabilityClause } from './capabilityLabels'
import { groupStageUnits, humanizeError, statusLabel } from './planSteps'
import { plural, verb } from '../../format'

/**
 * A run's `execution_plan` as rows: a workflow's stages or the agent's own
 * steps, each opening onto what it is made of (a stage's units, or the runs
 * and actions an agent step started). Drawn by the plan rail and by the
 * activity block of each chat turn, so the two cannot disagree.
 */
const props = defineProps<{
  plan: ExecutionPlan | null
  /** Hand-opened rows close when this changes: step ids repeat across runs. */
  resetKey?: string | null
}>()

const steps = computed<ExecutionStep[]>(() => props.plan?.steps ?? [])

type SpineState = 'done' | 'running' | 'gate' | 'failed' | 'queued'

const STATE_BY_STATUS: Record<ExecutionStepStatus, SpineState> = {
  done: 'done', skipped: 'done', running: 'running', blocked: 'gate', failed: 'failed', pending: 'queued',
}
const UNIT_BY_STEP: Record<ExecutionStepStatus, WorkflowUnitStatus> = {
  done: 'succeeded', skipped: 'skipped', running: 'running', blocked: 'blocked', failed: 'failed', pending: 'queued',
}

const UNIT_ICONS: Record<WorkflowUnitStatus, string> = {
  queued: 'aw-icon aw-icon-circle', running: 'aw-icon aw-icon-spin aw-icon-loader-circle', succeeded: 'aw-icon aw-icon-circle-check',
  failed: 'aw-icon aw-icon-circle-x', blocked: 'aw-icon aw-icon-lock', awaiting_input: 'aw-icon aw-icon-circle-pause',
  awaiting_confirmation: 'aw-icon aw-icon-user-pen', conflict: 'aw-icon aw-icon-triangle-alert',
  skipped: 'aw-icon aw-icon-circle-minus', cancelled: 'aw-icon aw-icon-ban',
}

/**
 * Why a stage that was already settled is being done again.
 *
 * Only for `parent_rescheduled` and `named`: readiness said `satisfied` and so
 * left no reason, yet the stage is in the plan — the run is rewriting something
 * it reads, or redrafting what the request pointed at. Every other cause
 * already speaks for itself, through the readiness reason (`missing`, `stale`)
 * or through the request (`forced`).
 */
function rescheduledBecause(step: ExecutionStep) {
  const refs = step.scheduled_because_refs ?? []
  if (!refs.length) return ''
  if (step.scheduled_because === 'named') {
    return `redrafting ${refs.map(ref => ref.split(':').pop()).join(', ')} as asked`
  }
  if (step.scheduled_because !== 'parent_rescheduled') return ''
  return `being redone because ${capabilityClause(refs)} ${verb(refs.length, 'is', 'are')} being rewritten in this run`
}

function elapsed(step: ExecutionStep) {
  const seconds = Math.round((step.duration_ms ?? 0) / 1000)
  if (seconds < 1) return ''
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

/** What a step is made of: a stage's units, or the work an agent step started. */
function parts(step: ExecutionStep): ExecutionStepUnit[] {
  if (step.units) return step.units
  const runs = (step.runs ?? []).flatMap(item => item.steps.length
    ? item.steps.map(inner => ({
      id: `${item.run_id}:${inner.id}`,
      title: inner.title,
      status: UNIT_BY_STEP[inner.status],
      error: inner.reason || null,
    }))
    : [{ id: item.run_id, title: item.title, status: 'queued' as WorkflowUnitStatus, error: null }])
  const actions = (step.actions ?? []).map(action => ({
    id: action.action_id,
    title: action.title,
    status: (action.status in UNIT_ICONS ? action.status : 'queued') as WorkflowUnitStatus,
    error: action.error ?? null,
  }))
  return [...runs, ...actions]
}

const isGraph = computed(() => props.plan?.source === 'graph')

const rows = computed(() => steps.value.map(step => {
  const units = parts(step)
  const attention = units.filter(unit =>
    ['failed', 'blocked', 'awaiting_input', 'awaiting_confirmation', 'conflict'].includes(unit.status)).length
  const state = STATE_BY_STATUS[step.status] ?? 'queued'
  const waitingOn = step.waiting_on ?? []
  const expandable = Boolean(units.length || (isGraph.value && state === 'queued'))
  const grouped = groupStageUnits(units)
  return {
    id: step.id,
    title: step.title,
    state,
    units,
    grouped,
    expandable,
    count: step.detail ?? '',
    attention,
    elapsed: elapsed(step),
    waitingOn: waitingOn.length ? capabilityClause(waitingOn) : '',
    reason: step.reason
      || (step.unplanned ? 'Started outside the plan.' : '')
      || (step.started_at ? '' : rescheduledBecause(step)),
  }
}))

type SpineRow = (typeof rows.value)[number]

// Only the stage currently in flight opens by default; settled stages (even
// with blocked or failed items) stay collapsed to their one-line summary until
// clicked, so a finished multi-stage run never dumps dozens of unit cards into
// the chat thread.
const overrides = ref<Record<string, boolean>>({})
const expandedGroups = ref<Record<string, boolean>>({})
// Stage ids are capability names, so they repeat across runs; carrying an
// override into a different run would open a stage nobody opened.
watch(() => props.resetKey, () => {
  overrides.value = {}
  expandedGroups.value = {}
})
function isOpen(row: SpineRow) {
  if (!row.expandable) return false
  return overrides.value[row.id] ?? (row.state === 'running')
}
function toggle(row: SpineRow) {
  if (!row.expandable) return
  overrides.value = { ...overrides.value, [row.id]: !isOpen(row) }
}
function isGroupOpen(rowId: string, groupKey: string) {
  return Boolean(expandedGroups.value[`${rowId}::${groupKey}`])
}
function toggleGroup(rowId: string, groupKey: string) {
  const id = `${rowId}::${groupKey}`
  expandedGroups.value = { ...expandedGroups.value, [id]: !expandedGroups.value[id] }
}
function settledSummary(units: ExecutionStepUnit[]) {
  const counts = new Map<WorkflowUnitStatus, number>()
  for (const unit of units) counts.set(unit.status, (counts.get(unit.status) ?? 0) + 1)
  return [...counts.entries()].map(([status, n]) => `${n} ${statusLabel(status)}`).join(' · ')
}

</script>

<template>
    <ol v-if="rows.length" class="spine">
      <li v-for="row in rows" :key="row.id" class="spine-row" :data-state="row.state" :class="{ open: isOpen(row) }">
        <button v-if="row.expandable" class="row-head" :aria-expanded="isOpen(row)" @click="toggle(row)">
          <i class="dot" aria-hidden="true" />
          <span class="cap" :title="row.title">{{ row.title }}</span>
          <span v-if="row.attention" class="attention" :title="`${plural(row.attention, 'item')} ${verb(row.attention)} attention`">{{ row.attention }}</span>
          <span v-else-if="row.count" class="n">{{ row.count }}</span>
          <i class="chevron" :class="isOpen(row) ? 'aw-icon aw-icon-chevron-up' : 'aw-icon aw-icon-chevron-down'" aria-hidden="true" />
        </button>
        <div v-else class="row-head static">
          <i class="dot" aria-hidden="true" />
          <span class="cap" :title="row.title">{{ row.title }}</span>
          <span v-if="row.count || row.elapsed" class="n">{{ row.count || row.elapsed }}</span>
        </div>
        <p v-if="row.waitingOn" class="detail">Waiting on {{ row.waitingOn }}.</p>
        <p v-else-if="row.reason" class="detail">{{ row.reason }}</p>

        <!-- Stage detail: identical failures/blocks are grouped into one compact
             row with an inline expand toggle, and settled items collapse cleanly. -->
        <div v-if="isOpen(row)" class="units">
          <template v-for="group in row.grouped.groups" :key="group.key">
            <div v-if="group.units.length === 1" class="unit" :class="group.status">
              <i :class="UNIT_ICONS[group.status] ?? 'aw-icon aw-icon-circle'" aria-hidden="true" />
              <span>
                <b>{{ group.units[0].title }}</b>
                <small>{{ statusLabel(group.status) }}<template v-if="group.units[0].attempts && group.units[0].attempts > 1"> · attempt {{ group.units[0].attempts }}</template></small>
                <small v-if="group.error" class="error">{{ group.error }}</small>
              </span>
            </div>
            <div v-else class="unit-group" :class="group.status">
              <div class="unit-group__head">
                <i :class="UNIT_ICONS[group.status] ?? 'aw-icon aw-icon-circle'" aria-hidden="true" />
                <span class="unit-group__copy">
                  <b>{{ plural(group.units.length, 'item') }} · {{ statusLabel(group.status) }}</b>
                  <small v-if="group.error" class="error">{{ group.error }}</small>
                </span>
                <button type="button" class="unit-group__toggle" @click="toggleGroup(row.id, group.key)">
                  {{ isGroupOpen(row.id, group.key) ? 'Hide' : `Show ${group.units.length}` }}
                </button>
              </div>
              <ul v-if="isGroupOpen(row.id, group.key)" class="unit-group__list">
                <li v-for="unit in group.units" :key="unit.id">{{ unit.title }}</li>
              </ul>
            </div>
          </template>

          <div v-for="unit in row.grouped.visibleSettled" :key="unit.id" class="unit" :class="unit.status">
            <i :class="UNIT_ICONS[unit.status] ?? 'aw-icon aw-icon-circle'" aria-hidden="true" />
            <span>
              <b>{{ unit.title }}</b>
              <small>{{ statusLabel(unit.status) }}<template v-if="unit.attempts && unit.attempts > 1"> · attempt {{ unit.attempts }}</template></small>
              <small v-if="unit.error" class="error">{{ humanizeError(unit.error) }}</small>
            </span>
          </div>

          <div v-if="row.grouped.collapsedSettled.length" class="unit-group settled">
            <div class="unit-group__head">
              <i class="aw-icon aw-icon-circle-check" aria-hidden="true" />
              <span class="unit-group__copy">
                <b>{{ settledSummary(row.grouped.collapsedSettled) }}</b>
              </span>
              <button type="button" class="unit-group__toggle" @click="toggleGroup(row.id, '__settled')">
                {{ isGroupOpen(row.id, '__settled') ? 'Hide' : 'Show' }}
              </button>
            </div>
            <ul v-if="isGroupOpen(row.id, '__settled')" class="unit-group__list">
              <li v-for="unit in row.grouped.collapsedSettled" :key="unit.id">{{ unit.title }}</li>
            </ul>
          </div>

          <p v-if="!row.units.length && isGraph && row.state === 'queued'" class="unit-note">Waiting on prerequisites.</p>
          <p v-if="row.elapsed" class="unit-meta">
            <span>{{ row.elapsed }}</span>
          </p>
        </div>
      </li>
    </ol>
</template>

<style scoped>
.spine { margin: 0; padding: 0; list-style: none; }
.spine-row {
  position: relative;
  display: grid;
  padding: 0.34rem 0.45rem 0.34rem 1.5rem;
  border-radius: var(--aw-radius-control);
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-sm);
}
/* One continuous rule behind the dots, broken at the ends. */
.spine-row::before {
  content: "";
  position: absolute;
  left: 0.6rem;
  top: 0;
  bottom: 0;
  width: 1px;
  background: var(--aw-border-strong);
}
.spine-row:first-child::before { top: 50%; }
.spine-row:last-child::before { bottom: 50%; }
.spine-row.open:last-child::before { bottom: auto; height: 0.9rem; }

.row-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 0 0.35rem;
  width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.row-head.static { cursor: default; }
.dot {
  position: absolute;
  left: 0.3rem;
  top: 0.55rem;
  width: 0.55rem;
  height: 0.55rem;
  border-radius: 50%;
  background: var(--aw-panel);
  box-shadow: inset 0 0 0 1.5px var(--aw-border-strong);
}
.cap { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.n { color: var(--aw-muted); font-size: var(--aw-text-xs); font-variant-numeric: tabular-nums; }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.attention {
  min-width: 1.15rem;
  padding: 0.02rem 0.3rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-warn-soft);
  color: var(--aw-warn);
  font-size: var(--aw-text-2xs);
  font-weight: 700;
  text-align: center;
}
.detail {
  margin: 0.1rem 0 0.15rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  line-height: 1.35;
}

.units { display: grid; gap: 0.15rem; margin: 0.3rem 0 0.15rem; }
.unit {
  display: grid;
  grid-template-columns: 0.85rem minmax(0, 1fr);
  align-items: start;
  gap: 0.35rem;
  padding: 0.25rem 0.3rem;
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}
.unit > i {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 0.884rem; /* matches .unit b line-height so the icon sits on the first text line */
  color: var(--aw-muted-strong);
  font-size: var(--aw-text-2xs);
}
.unit.succeeded > i { color: var(--aw-ok); }
.unit.running > i { color: var(--aw-teal); }
.unit.failed > i, .unit.conflict > i { color: var(--aw-danger); }
.unit.blocked > i, .unit.awaiting_input > i, .unit.awaiting_confirmation > i { color: var(--aw-warn); }
.unit.skipped, .unit.cancelled { opacity: 0.7; }
.unit span { display: grid; min-width: 0; gap: 0.05rem; }
.unit b { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 500; line-height: 1.3; overflow-wrap: anywhere; }
.unit small { color: var(--aw-muted); font-size: var(--aw-text-2xs); line-height: 1.3; }
.unit small.error { color: var(--aw-danger); overflow-wrap: anywhere; }
.unit.blocked small.error, .unit-group.blocked small.error { color: var(--aw-warn-ink); }
.unit-group {
  display: grid;
  gap: 0.25rem;
  padding: 0.3rem 0.4rem;
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}
.unit-group__head {
  display: grid;
  grid-template-columns: 0.85rem minmax(0, 1fr) auto;
  align-items: start;
  gap: 0.35rem;
}
.unit-group__head > i {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 0.884rem;
  color: var(--aw-muted-strong);
  font-size: var(--aw-text-2xs);
}
.unit-group.settled .unit-group__head > i { color: var(--aw-ok); }
.unit-group.failed .unit-group__head > i, .unit-group.conflict .unit-group__head > i { color: var(--aw-danger); }
.unit-group.blocked .unit-group__head > i, .unit-group.awaiting_input .unit-group__head > i, .unit-group.awaiting_confirmation .unit-group__head > i { color: var(--aw-warn); }
.unit-group__copy { display: grid; min-width: 0; gap: 0.05rem; }
.unit-group__copy b { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 500; line-height: 1.3; }
.unit-group__copy small.error { color: var(--aw-danger); font-size: var(--aw-text-2xs); line-height: 1.3; overflow-wrap: anywhere; }
.unit-group__toggle {
  padding: 0.05rem 0.35rem;
  border: 0;
  border-radius: var(--aw-radius-control);
  background: transparent;
  color: var(--aw-teal);
  font: inherit;
  font-size: var(--aw-text-2xs);
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.unit-group__toggle:hover { background: var(--aw-teal-soft); }
.unit-group__list {
  margin: 0;
  padding: 0.15rem 0 0.1rem 1.25rem;
  display: grid;
  gap: 0.15rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-2xs);
  line-height: 1.35;
}
.unit-note { margin: 0.1rem 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.unit-meta {
  display: flex;
  justify-content: space-between;
  gap: 0.4rem;
  margin: 0.15rem 0 0;
  color: var(--aw-muted-strong);
  font-size: var(--aw-text-2xs);
}
.unit-meta code { min-width: 0; font-family: var(--aw-font-mono); overflow-wrap: anywhere; }

.spine-row[data-state='done'] .dot { background: var(--aw-ok); box-shadow: inset 0 0 0 1.5px var(--aw-ok); }
.spine-row[data-state='running'] {
  background: var(--aw-panel);
  color: var(--aw-teal);
  font-weight: 600;
  box-shadow: var(--aw-shadow-sm);
}
.spine-row[data-state='running'] .dot { background: var(--aw-teal-600); box-shadow: 0 0 0 3px rgb(13 148 136 / 20%); }
.spine-row[data-state='gate'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); font-weight: 600; }
.spine-row[data-state='gate'] .dot { background: var(--aw-warn); box-shadow: 0 0 0 3px rgb(180 83 9 / 18%); }
.spine-row[data-state='failed'] { color: var(--aw-danger); }
.spine-row[data-state='failed'] .dot { background: var(--aw-danger); box-shadow: inset 0 0 0 1.5px var(--aw-danger); }
.spine-row[data-state='gate'] .detail,
.spine-row[data-state='running'] .detail { color: inherit; opacity: 0.85; }
</style>
