<script setup lang="ts">
import { computed, ref } from 'vue'

import type { DataTest, RcmRow } from '../../types'

const props = defineProps<{
  tests: DataTest[]
  selectedId: string | null
  /** The matrix, to place each test under its risk's cycle step. */
  rcm?: RcmRow[]
  /** The cycle's step names in order, as the RCM groups by them. */
  cycleOrder?: string[]
}>()
defineEmits<{ select: [test: DataTest] }>()

/**
 * The tests, grouped by the stage of the cycle they test.
 *
 * Inside a stage, tests are ordered by what needs human attention first:
 * exceptions to rule, results the run doubts, unrun tests, AI-drafted
 * conclusions, clean results, and auditor-concluded tests.
 */

const UNLINKED = 'Not linked to a risk'
const UNASSIGNED = 'Unassigned'

type Need = 'rule' | 'doubt' | 'unrun' | 'ai' | 'clean' | 'done'
const NEED_ORDER: Need[] = ['rule', 'doubt', 'unrun', 'ai', 'clean', 'done']

function hasWarning(test: DataTest) {
  return test.semantic_warnings.length > 0 || test.last_run?.semantic_valid === false
}

function isStale(test: DataTest) {
  return Boolean(test.result_stale || test.control_conclusion_stale)
}

function needOf(test: DataTest): Need {
  if (
    test.control_conclusion_source === 'auditor'
    && test.control_conclusion !== 'no_conclusion'
    && !test.control_conclusion_stale
  ) {
    return 'done'
  }
  if (!test.last_run) return 'unrun'
  if (test.evaluation.exception_count > 0) return 'rule'
  if (hasWarning(test)) return 'doubt'
  if (test.control_conclusion_source === 'agent' && test.control_conclusion !== 'no_conclusion') {
    return 'ai'
  }
  return 'clean'
}

function openCount(test: DataTest) {
  return test.open_exception_count || test.evaluation.exception_count
}

function engineLabel(test: DataTest): string {
  return test.engine === 'polars' ? 'Polars' : 'Library'
}

const processOf = computed(() => new Map((props.rcm ?? []).map(row => [row.id, String(row.process ?? '').trim() || UNASSIGNED])))
function stageOf(test: DataTest): string {
  const rcmId = test.rcm_id
  return (rcmId && processOf.value.get(rcmId)) || UNLINKED
}

const groups = computed(() => {
  const byStage = new Map<string, DataTest[]>()
  for (const test of props.tests) {
    const stage = stageOf(test)
    const bucket = byStage.get(stage)
    if (bucket) bucket.push(test)
    else byStage.set(stage, [test])
  }
  const order = new Map((props.cycleOrder ?? []).map((name, index) => [name, index]))
  const rank = (stage: string) => (stage === UNLINKED ? Number.MAX_SAFE_INTEGER : order.get(stage) ?? Number.MAX_SAFE_INTEGER - 1)
  return [...byStage.entries()]
    .sort((a, b) => rank(a[0]) - rank(b[0]))
    .map(([stage, items]) => {
      const sorted = [...items].sort((a, b) =>
        NEED_ORDER.indexOf(needOf(a)) - NEED_ORDER.indexOf(needOf(b))
        || (needOf(a) === 'rule' ? openCount(b) - openCount(a) : 0))
      const toRule = items.filter(test => needOf(test) === 'rule').length
      const done = items.filter(test => needOf(test) === 'done').length
      return {
        stage,
        items: sorted,
        summary: [
          `${items.length}`,
          toRule ? `${toRule} to rule` : '',
          done ? `${done} done` : '',
        ].filter(Boolean).join(' · '),
      }
    })
})

const collapsed = ref<Set<string>>(new Set())
function toggle(stage: string) {
  const next = new Set(collapsed.value)
  if (next.has(stage)) next.delete(stage)
  else next.add(stage)
  collapsed.value = next
}

/** Explicit, readable status pill on each row. */
function statusPill(test: DataTest): { text: string; tone: string; title: string; icon?: string } {
  const need = needOf(test)
  if (need === 'done') return { text: 'Done', tone: 'done', title: 'Concluded by you', icon: 'aw-icon-circle-check' }
  if (need === 'unrun') return { text: 'Not run', tone: 'open', title: 'Not run yet' }
  if (need === 'rule') {
    const count = openCount(test)
    return { text: `${count} exc.`, tone: 'bad', title: `${count} exception ${count === 1 ? 'row' : 'rows'} to rule` }
  }
  if (need === 'doubt') return { text: 'Warning', tone: 'warn', title: 'Run warning — review before concluding' }
  if (need === 'ai') return { text: 'AI draft', tone: 'ai', title: 'Concluded by AI, awaiting auditor review', icon: 'aw-icon-sparkles' }
  return { text: 'Clean', tone: 'ok', title: 'No exceptions found' }
}
</script>

<template>
  <div class="list">
    <section v-for="group in groups" :key="group.stage" class="group" :aria-label="group.stage">
      <button
        type="button"
        class="group-head"
        :aria-expanded="!collapsed.has(group.stage)"
        @click="toggle(group.stage)"
      >
        <i class="aw-icon" :class="collapsed.has(group.stage) ? 'aw-icon-chevron-right' : 'aw-icon-chevron-down'" aria-hidden="true" />
        <span class="group-name">{{ group.stage }}</span>
        <span class="group-summary">{{ group.summary }}</span>
      </button>
      <template v-if="!collapsed.has(group.stage)">
        <button
          v-for="test in group.items"
          :key="test.id"
          type="button"
          class="row"
          :class="{ active: test.id === selectedId }"
          :data-need="needOf(test)"
          @click="$emit('select', test)"
        >
          <span class="title">{{ test.title }}</span>
          <span class="row-foot">
            <span class="row-meta">
              <span v-if="test.rcm_id" class="rcm-id aw-figure">{{ test.rcm_id }}</span>
              <span v-else class="kind">Exploratory</span>
              <span class="kind">{{ engineLabel(test) }}</span>
              <span v-if="isStale(test)" class="flag-tag" data-tone="warn" title="Out of date since definition or data changed">Stale</span>
              <i
                v-if="hasWarning(test) && needOf(test) !== 'done' && needOf(test) !== 'doubt'"
                class="aw-icon aw-icon-triangle-alert warn"
                role="img"
                aria-label="Run warning"
                title="Run warning"
              />
            </span>
            <span
              class="mark"
              :data-tone="statusPill(test).tone"
              :title="statusPill(test).title"
            >
              <i v-if="statusPill(test).icon" class="aw-icon" :class="statusPill(test).icon" aria-hidden="true" />
              {{ statusPill(test).text }}
            </span>
          </span>
        </button>
      </template>
    </section>
    <p v-if="!tests.length" class="empty">No matching tests.</p>
  </div>
</template>

<style scoped>
.list { display: flex; flex-direction: column; min-width: 0; padding: 0 .375rem .75rem; }
.group + .group { margin-top: .375rem; }
.group-head {
  display: grid; grid-template-columns: .875rem minmax(0, 1fr); align-items: center; column-gap: .375rem;
  width: 100%; margin: 0; padding: .75rem .5rem .35rem;
  border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.group-head .aw-icon { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.group-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; border-radius: var(--aw-radius-control); }
.group-name { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; }
.group-summary { grid-column: 2; color: var(--aw-muted); font-size: var(--aw-text-2xs); }

.row {
  display: flex; flex-direction: column; gap: .3rem;
  width: 100%; min-width: 0; padding: .55rem .625rem .55rem .875rem;
  border: 0; border-left: 2px solid transparent; border-radius: var(--aw-radius-control);
  background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.row + .row { margin-top: 2px; }
.row:hover:not(.active) { background: var(--aw-raised); }
.row:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.row.active {
  border-left-color: var(--aw-teal);
  background: var(--aw-teal-soft);
}
.title {
  display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2;
  color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.35;
}
.row[data-need='done'] .title { color: var(--aw-ink-soft); }
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }

.row-foot { display: flex; align-items: center; justify-content: space-between; gap: .4rem; min-width: 0; }
.row-meta { display: inline-flex; align-items: center; flex-wrap: wrap; gap: .35rem; min-width: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.rcm-id { color: var(--aw-ink-soft); font-weight: 600; }
.kind { color: var(--aw-muted); }
.flag-tag {
  padding: 0 .35rem; border-radius: 4px; font-size: var(--aw-text-2xs); font-weight: 600;
  background: var(--aw-warn-soft); color: var(--aw-warn-ink);
}
.warn { color: var(--aw-warn); font-size: var(--aw-text-xs); }

.mark {
  display: inline-flex; align-items: center; gap: .25rem; flex: none;
  padding: .05rem .45rem; border-radius: var(--aw-radius-pill);
  font-size: var(--aw-text-2xs); font-weight: 600; white-space: nowrap;
  color: var(--aw-muted); background: var(--aw-raised);
}
.mark .aw-icon { font-size: var(--aw-text-2xs); }
.mark[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.mark[data-tone='warn'] { background: var(--aw-warn-soft); color: var(--aw-warn-ink); }
.mark[data-tone='ai'] { background: var(--aw-accent-soft); color: var(--aw-accent); }
.mark[data-tone='ok'] { background: var(--aw-ok-soft); color: var(--aw-ok); }
.mark[data-tone='done'] { background: transparent; color: var(--aw-ok); padding-right: .1rem; }

.empty { padding: 1rem .75rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }
</style>
