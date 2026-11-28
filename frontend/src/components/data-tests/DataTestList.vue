<script setup lang="ts">
import { computed, ref } from 'vue'

import type { DataTest, RcmRow } from '../../types'
import { plural } from '../../format'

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
 * The RCM is walked stage by stage — requisition, order, receipt, invoice,
 * payment — and a test belongs to the risk it was written for, so the list
 * keeps the same groups in the same order. Inside a stage the tests are in the
 * order a reviewer works them: exceptions to rule, clean results the run
 * doubts, what has not run, clean results, and what is already concluded. The
 * mark on each row says which of those it is.
 */

const UNLINKED = 'Not linked to a risk'
const UNASSIGNED = 'Unassigned'

type Need = 'rule' | 'doubt' | 'unrun' | 'clean' | 'done'
const NEED_ORDER: Need[] = ['rule', 'doubt', 'unrun', 'clean', 'done']

function hasWarning(test: DataTest) {
  return test.semantic_warnings.length > 0 || test.last_run?.semantic_valid === false
}

function needOf(test: DataTest): Need {
  if (test.control_conclusion_source === 'auditor' && test.control_conclusion !== 'no_conclusion') return 'done'
  if (!test.last_run) return 'unrun'
  if (test.evaluation.exception_count > 0) return 'rule'
  return hasWarning(test) ? 'doubt' : 'clean'
}

function openCount(test: DataTest) {
  return test.open_exception_count || test.evaluation.exception_count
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
  // Cycle order where there is one, then first-seen; unlinked tests last.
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
          plural(items.length, 'test'),
          toRule ? `${toRule} to rule` : '',
          done ? `${done} concluded` : '',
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

/** The one mark a row carries: what it needs from a person. */
function mark(test: DataTest): { text: string; tone: string; title: string } {
  const need = needOf(test)
  if (need === 'done') return { text: '', tone: 'done', title: 'Concluded by you' }
  if (need === 'unrun') return { text: '–', tone: 'open', title: 'Not run' }
  if (need === 'rule') {
    const count = openCount(test)
    return { text: String(count), tone: 'bad', title: `${count} exception ${count === 1 ? 'row' : 'rows'} to rule` }
  }
  return { text: '✓', tone: 'ok', title: 'No exceptions' }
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
          <span class="marks">
            <i
              v-if="hasWarning(test) && needOf(test) !== 'done'"
              class="aw-icon aw-icon-triangle-alert warn"
              role="img"
              aria-label="The run flagged a problem with this test"
              title="The run flagged a problem with this test"
            />
            <i
              v-if="mark(test).tone === 'done'"
              class="aw-icon aw-icon-circle-check done"
              role="img"
              :aria-label="mark(test).title"
              :title="mark(test).title"
            />
            <span v-else class="mark aw-figure" :data-tone="mark(test).tone" :title="mark(test).title">{{ mark(test).text }}</span>
          </span>
        </button>
      </template>
    </section>
    <p v-if="!tests.length" class="empty">No data test matches this filter.</p>
  </div>
</template>

<style scoped>
.list { display: flex; flex-direction: column; min-width: 0; padding: 0 .375rem .75rem; }
.group + .group { margin-top: .25rem; }
.group-head {
  display: grid; grid-template-columns: .875rem minmax(0, 1fr); align-items: center; column-gap: .375rem;
  width: 100%; margin: 0; padding: .75rem .5rem .3rem;
  border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.group-head .aw-icon { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.group-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; border-radius: var(--aw-radius-control); }
.group-name { color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; }
.group-summary { grid-column: 2; color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.row {
  display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: .5rem;
  width: 100%; min-width: 0; padding: .5rem .625rem .5rem 1.375rem;
  border: 0; border-radius: var(--aw-radius-control);
  background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.row:hover:not(.active) { background: var(--aw-raised); }
.row:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.row.active { background: var(--aw-teal-soft); box-shadow: inset 0 0 0 1px var(--aw-teal-line); }
/* Two lines, not one: a title cut at thirty characters told the rows apart by
   the half of the sentence they shared. */
.title {
  display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2;
  color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.35;
}
.row[data-need='done'] .title { color: var(--aw-ink-soft); }
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }
.marks { display: inline-flex; align-items: center; gap: .3rem; }
.warn { color: var(--aw-warn); font-size: var(--aw-text-xs); }
.done { color: var(--aw-ok); font-size: var(--aw-text-sm); }
.mark { min-width: 1.5rem; padding: .05rem .35rem; border-radius: 6px; font-size: var(--aw-text-xs); font-weight: 600; text-align: center; color: var(--aw-muted); }
.mark[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.mark[data-tone='ok'] { color: var(--aw-ok); }

.empty { padding: 1rem .75rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }
</style>
