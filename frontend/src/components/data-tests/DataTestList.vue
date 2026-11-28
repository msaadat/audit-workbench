<script setup lang="ts">
import { computed } from 'vue'

import type { DataTest } from '../../types'

const props = defineProps<{ tests: DataTest[]; selectedId: string | null }>()
defineEmits<{ select: [test: DataTest] }>()

/**
 * The tests, grouped by what each one needs from a person.
 *
 * It was one flat list of fifty-seven, every row with the same AI sparkle and
 * a title cut at thirty characters, in no order a reviewer works in. Now the
 * groups are the work: exceptions to rule first, then clean results the run
 * itself doubts, then what has not run, then clean results awaiting a
 * conclusion, and last what a person has already concluded. Every test is
 * AI-written or not as its own page says; the list no longer repeats it.
 */

type GroupKey = 'rule' | 'doubt' | 'unrun' | 'clean' | 'done'

const GROUPS: Array<{ key: GroupKey; label: string }> = [
  { key: 'rule', label: 'Exceptions to rule' },
  { key: 'doubt', label: 'No exceptions, but check the test' },
  { key: 'unrun', label: 'Not run' },
  { key: 'clean', label: 'No exceptions' },
  { key: 'done', label: 'Concluded by you' },
]

function hasWarning(test: DataTest) {
  return test.semantic_warnings.length > 0 || test.last_run?.semantic_valid === false
}

function groupOf(test: DataTest): GroupKey {
  if (test.control_conclusion_source === 'auditor' && test.control_conclusion !== 'no_conclusion') return 'done'
  if (!test.last_run) return 'unrun'
  if (test.evaluation.exception_count > 0) return 'rule'
  return hasWarning(test) ? 'doubt' : 'clean'
}

const groups = computed(() => GROUPS
  .map(group => ({
    ...group,
    items: props.tests
      .filter(test => groupOf(test) === group.key)
      // The largest open counts first: that is where a ruling moves most.
      .sort((a, b) => group.key === 'rule'
        ? (b.open_exception_count || b.evaluation.exception_count) - (a.open_exception_count || a.evaluation.exception_count)
        : 0),
  }))
  .filter(group => group.items.length))

/** The one figure a row carries: its open exceptions, or a tick. */
function mark(test: DataTest): { text: string; tone: string; title: string } {
  if (!test.last_run) return { text: '–', tone: 'open', title: 'Not run' }
  const count = test.open_exception_count || test.evaluation.exception_count
  if (count) {
    return { text: String(count), tone: 'bad', title: `${count} exception ${count === 1 ? 'row' : 'rows'}` }
  }
  return { text: '✓', tone: 'ok', title: 'No exceptions' }
}
</script>

<template>
  <div class="list">
    <section v-for="group in groups" :key="group.key" class="group" :aria-label="group.label">
      <p class="group-head">{{ group.label }} <span class="aw-figure">{{ group.items.length }}</span></p>
      <button
        v-for="test in group.items"
        :key="test.id"
        type="button"
        class="row"
        :class="{ active: test.id === selectedId }"
        @click="$emit('select', test)"
      >
        <span class="title">{{ test.title }}</span>
        <span class="marks">
          <i
            v-if="hasWarning(test)"
            class="aw-icon aw-icon-triangle-alert warn"
            role="img"
            aria-label="The run flagged a problem with this test"
            title="The run flagged a problem with this test"
          />
          <span class="mark aw-figure" :data-tone="mark(test).tone" :title="mark(test).title">{{ mark(test).text }}</span>
        </span>
      </button>
    </section>
    <p v-if="!tests.length" class="empty">No data test matches this filter.</p>
  </div>
</template>

<style scoped>
.list { display: flex; flex-direction: column; min-width: 0; padding: 0 .375rem .75rem; }
.group-head {
  margin: 0; padding: .875rem .5rem .25rem;
  color: var(--aw-muted); font-size: var(--aw-text-2xs); font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
}
.group-head .aw-figure { font-weight: 500; }
.row {
  display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: .5rem;
  width: 100%; min-width: 0; padding: .5rem .625rem;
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
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }
.marks { display: inline-flex; align-items: center; gap: .3rem; }
.warn { color: var(--aw-warn); font-size: var(--aw-text-xs); }
.mark { min-width: 1.5rem; padding: .05rem .35rem; border-radius: 6px; font-size: var(--aw-text-xs); font-weight: 600; text-align: center; color: var(--aw-muted); }
.mark[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.mark[data-tone='ok'] { color: var(--aw-ok); }

.empty { padding: 1rem .75rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }
</style>
