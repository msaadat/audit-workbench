<script setup lang="ts">
import { computed } from 'vue'

import type { CycleShape, RcmRow } from '../../types'
import { plural } from '../../format'

/**
 * The cycle, once, as the way through the matrix.
 *
 * It was a horizontal strip of stage cards above the grid — seven of twelve
 * visible, the rest behind a sideways scroll — and the grid below grouped by
 * the same stages again. Now it is a list beside the grid: every stage in cycle
 * order, each with how its controls concluded, and the engagement's totals on
 * top. Choosing a stage narrows the matrix to it; "All stages" clears that.
 */

const props = defineProps<{
  cycle: CycleShape | null
  rows: RcmRow[]
  selectedProcess: string | null
}>()
const emit = defineEmits<{ select: [process: string | null] }>()

type Verdict = 'effective' | 'partial' | 'ineffective' | 'nocontrol' | 'open'

function verdictOf(row: RcmRow): Verdict {
  const conclusion = String(row.execution_rollup?.control_conclusion ?? '')
  if (conclusion === 'effective') return 'effective'
  if (conclusion === 'partially_effective') return 'partial'
  if (conclusion === 'ineffective') return 'ineffective'
  if (conclusion === 'no_control') return 'nocontrol'
  return 'open'
}

interface Tally { effective: number; partial: number; ineffective: number; nocontrol: number; open: number; total: number }

function tally(rows: RcmRow[]): Tally {
  const out: Tally = { effective: 0, partial: 0, ineffective: 0, nocontrol: 0, open: 0, total: rows.length }
  for (const row of rows) out[verdictOf(row)] += 1
  return out
}

/** Widths for the stacked bar, worst first so the eye lands on it. */
function segments(counts: Tally): Array<{ key: Verdict; width: string }> {
  if (!counts.total) return []
  return (['nocontrol', 'ineffective', 'partial', 'effective', 'open'] as const)
    .filter(key => counts[key] > 0)
    .map(key => ({ key, width: `${(counts[key] / counts.total) * 100}%` }))
}

/** What a stage amounts to, worst news first; an all-clear says so in words. */
function note(counts: Tally): string {
  if (!counts.total) return 'No risks'
  if (counts.effective === counts.total) return 'All effective'
  if (counts.open === counts.total) return 'Not concluded'
  return [
    counts.nocontrol ? `${counts.nocontrol} no control` : '',
    counts.ineffective ? `${counts.ineffective} ineffective` : '',
    counts.partial ? `${counts.partial} partially` : '',
    counts.effective ? `${counts.effective} effective` : '',
    counts.open ? `${counts.open} open` : '',
  ].filter(Boolean).join(' · ')
}

interface Stage {
  name: string
  index: number | null
  outside: boolean
  counts: Tally
}

const stages = computed<Stage[]>(() => {
  const byProcess = new Map<string, RcmRow[]>()
  for (const row of props.rows) {
    const key = String(row.process ?? '').trim() || 'Unassigned'
    const bucket = byProcess.get(key)
    if (bucket) bucket.push(row)
    else byProcess.set(key, [row])
  }

  const ordered: Array<{ name: string; index: number | null; outside: boolean }> = []
  const seen = new Set<string>()
  const hasSteps = Boolean(props.cycle?.steps?.length)
  props.cycle?.steps?.forEach((step, idx) => {
    const name = String(step.name ?? '').trim()
    if (!name || seen.has(name)) return
    seen.add(name)
    ordered.push({ name, index: idx + 1, outside: false })
  })
  const crossName = String(props.cycle?.cross_cutting?.name ?? '').trim()
  if (crossName && !seen.has(crossName) && byProcess.has(crossName)) {
    seen.add(crossName)
    ordered.push({ name: crossName, index: null, outside: true })
  }
  // Rows filed under a process the cycle does not name. Without a cycle
  // every process is a stage, numbered in the order the matrix stores them.
  for (const key of byProcess.keys()) {
    if (seen.has(key)) continue
    seen.add(key)
    ordered.push({ name: key, index: hasSteps ? null : ordered.length + 1, outside: hasSteps })
  }
  return ordered.map(entry => ({ ...entry, counts: tally(byProcess.get(entry.name) ?? []) }))
})

const steps = computed(() => stages.value.filter(stage => !stage.outside))
const outside = computed(() => stages.value.filter(stage => stage.outside))
const totals = computed(() => tally(props.rows))

const listTitle = computed(() => {
  const name = props.cycle?.name?.trim()
  return `${name || 'Process'} · ${plural(steps.value.length, 'stage')}`
})

function toggleStage(name: string) {
  emit('select', props.selectedProcess === name ? null : name)
}
</script>

<template>
  <nav v-if="stages.length" class="cycle-map" aria-label="Cycle stages">
    <div class="totals">
      <span class="aw-label">Control conclusions</span>
      <span class="bar big" role="img" :aria-label="note(totals)">
        <i v-for="part in segments(totals)" :key="part.key" :data-verdict="part.key" :style="{ width: part.width }" />
      </span>
      <span class="legend">
        <span v-if="totals.effective" data-verdict="effective"><b class="aw-figure">{{ totals.effective }}</b> effective</span>
        <span v-if="totals.partial" data-verdict="partial"><b class="aw-figure">{{ totals.partial }}</b> partially</span>
        <span v-if="totals.ineffective" data-verdict="ineffective"><b class="aw-figure">{{ totals.ineffective }}</b> ineffective</span>
        <span v-if="totals.nocontrol" data-verdict="nocontrol"><b class="aw-figure">{{ totals.nocontrol }}</b> no control</span>
        <span v-if="totals.open" data-verdict="open"><b class="aw-figure">{{ totals.open }}</b> open</span>
      </span>
    </div>

    <div class="stages">
      <button
        type="button"
        class="stage all clear-btn"
        :aria-pressed="!selectedProcess"
        @click="emit('select', null)"
      >
        <span />
        <span class="stage-name">All stages</span>
        <span class="stage-count aw-figure">{{ rows.length }}</span>
      </button>

      <p class="list-head">{{ listTitle }}</p>
      <button
        v-for="stage in steps"
        :key="stage.name"
        type="button"
        class="stage stage-card"
        :aria-pressed="selectedProcess === stage.name"
        :class="{ empty: !stage.counts.total }"
        @click="toggleStage(stage.name)"
      >
        <span class="stage-no aw-figure">{{ stage.index ?? '' }}</span>
        <span class="stage-copy">
          <span class="stage-name">{{ stage.name }}</span>
          <span class="stage-note">{{ note(stage.counts) }}</span>
        </span>
        <span class="stage-side">
          <span class="stage-count aw-figure">{{ stage.counts.total }}</span>
          <span class="bar" aria-hidden="true">
            <i v-for="part in segments(stage.counts)" :key="part.key" :data-verdict="part.key" :style="{ width: part.width }" />
          </span>
        </span>
      </button>

      <template v-if="outside.length">
        <p class="list-head">Outside the cycle steps</p>
        <button
          v-for="stage in outside"
          :key="stage.name"
          type="button"
          class="stage stage-card"
          :aria-pressed="selectedProcess === stage.name"
          @click="toggleStage(stage.name)"
        >
          <span />
          <span class="stage-copy">
            <span class="stage-name">{{ stage.name }}</span>
            <span class="stage-note">{{ note(stage.counts) }}</span>
          </span>
          <span class="stage-side">
            <span class="stage-count aw-figure">{{ stage.counts.total }}</span>
            <span class="bar" aria-hidden="true">
              <i v-for="part in segments(stage.counts)" :key="part.key" :data-verdict="part.key" :style="{ width: part.width }" />
            </span>
          </span>
        </button>
      </template>
    </div>
  </nav>
</template>

<style scoped>
.cycle-map {
  display: flex; flex-direction: column; min-width: 0;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel); overflow: hidden;
}
.totals { display: flex; flex-direction: column; gap: .5rem; padding: .875rem .875rem .75rem; border-bottom: 1px solid var(--aw-border); }
.legend { display: flex; flex-wrap: wrap; gap: .25rem .75rem; color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.legend b { font-weight: 600; }
.legend [data-verdict='effective'] b { color: var(--aw-ok); }
.legend [data-verdict='partial'] b { color: var(--aw-warn-ink); }
.legend [data-verdict='ineffective'] b,
.legend [data-verdict='nocontrol'] b { color: var(--aw-danger); }

.bar { display: flex; height: 6px; border-radius: 3px; overflow: hidden; background: var(--aw-raised); }
.bar.big { height: 10px; border-radius: 5px; }
.bar i[data-verdict='effective'] { background: var(--aw-ok); }
.bar i[data-verdict='partial'] { background: var(--aw-warn); }
.bar i[data-verdict='ineffective'] { background: var(--aw-danger); }
/* A risk with nothing controlling it: the danger colour, hatched, so it is
   not read as a control that was tested and failed. */
.bar i[data-verdict='nocontrol'] {
  background: repeating-linear-gradient(135deg, var(--aw-danger) 0 3px, transparent 3px 6px);
}
.bar i[data-verdict='open'] { background: var(--aw-border-strong); }

.stages { display: flex; flex-direction: column; gap: 1px; padding: .375rem .375rem .625rem; }
.list-head {
  margin: .5rem .5rem .125rem; color: var(--aw-muted);
  font-size: var(--aw-text-2xs); font-weight: 600; letter-spacing: .06em; text-transform: uppercase;
}
.stage {
  display: grid; grid-template-columns: 1.25rem minmax(0, 1fr) 3.5rem; align-items: center; gap: .5rem;
  width: 100%; padding: .4rem .5rem; border: 0; border-radius: var(--aw-radius-control);
  background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.stage:hover { background: var(--aw-raised); }
.stage:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.stage[aria-pressed='true'] { background: var(--aw-teal-soft); box-shadow: inset 0 0 0 1px var(--aw-teal-line); }
.stage.all .stage-name { font-weight: 600; }
.stage.all[aria-pressed='true'] .stage-name { color: var(--aw-teal-strong); }
.stage.empty { opacity: .6; }
.stage-no { color: var(--aw-muted); font-size: var(--aw-text-2xs); text-align: right; }
.stage-copy { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.stage-name { color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.3; }
.stage-note { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.stage-side { display: flex; flex-direction: column; align-items: flex-end; gap: .25rem; }
.stage-side .bar { width: 3.5rem; }
.stage-count { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
</style>
