<script setup lang="ts">
import { ref } from 'vue'

import type { StageGroup, TestRow } from './docTestReading'

defineProps<{ groups: StageGroup[]; selectedId: string | null }>()
defineEmits<{ select: [testId: string] }>()

/**
 * Document tests, grouped by the stage of the cycle they test.
 *
 * The list used to be a worklist of items — a test with two questions was two
 * rows, a cross-document test one — each with a kind chip and a status line in
 * grey small print ("awaiting evidence · call not recorded"). It is now one row
 * per test under the RCM's stages, as the data tests are, with one mark saying
 * what the test needs from a person.
 */

const collapsed = ref<Set<string>>(new Set())
function toggle(stage: string) {
  const next = new Set(collapsed.value)
  if (next.has(stage)) next.delete(stage)
  else next.add(stage)
  collapsed.value = next
}

const TITLES: Record<TestRow['need'], string> = {
  rule: 'Answers to rule',
  waiting: 'Waiting for evidence',
  unrun: 'Not run',
  ai: 'Concluded by the AI, not yet by you',
  clean: 'Nothing found',
  done: 'Concluded by you',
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
          v-for="row in group.rows"
          :key="row.id"
          type="button"
          class="row"
          :class="{ active: row.id === selectedId }"
          :data-need="row.need"
          @click="$emit('select', row.id)"
        >
          <span class="title">{{ row.title }}</span>
          <span class="marks" :title="TITLES[row.need]">
            <span v-if="row.need === 'rule'" class="mark aw-figure" data-tone="bad" :aria-label="`${row.open} to rule`">{{ row.open }}</span>
            <i v-else-if="row.need === 'waiting'" class="aw-icon aw-icon-hourglass waiting" role="img" :aria-label="TITLES.waiting" />
            <i v-else-if="row.need === 'ai'" class="aw-icon aw-icon-sparkles ai" role="img" :aria-label="TITLES.ai" />
            <i v-else-if="row.need === 'done'" class="aw-icon aw-icon-circle-check done" role="img" :aria-label="TITLES.done" />
            <span v-else-if="row.need === 'clean'" class="mark aw-figure" data-tone="ok" :aria-label="TITLES.clean">✓</span>
            <span v-else class="mark aw-figure" :aria-label="TITLES.unrun">–</span>
          </span>
        </button>
      </template>
    </section>
    <p v-if="!groups.length" class="empty">No document test matches this filter.</p>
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
.title {
  display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2;
  color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.35;
}
.row[data-need='done'] .title, .row[data-need='waiting'] .title { color: var(--aw-ink-soft); }
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }
.marks { display: inline-flex; align-items: center; gap: .3rem; }
.waiting { color: var(--aw-warn); font-size: var(--aw-text-sm); }
.ai { color: var(--aw-accent); font-size: var(--aw-text-sm); }
.done { color: var(--aw-ok); font-size: var(--aw-text-sm); }
.mark { min-width: 1.5rem; padding: .05rem .35rem; border-radius: 6px; font-size: var(--aw-text-xs); font-weight: 600; text-align: center; color: var(--aw-muted); }
.mark[data-tone='bad'] { background: var(--aw-danger-soft); color: var(--aw-danger-ink); }
.mark[data-tone='ok'] { color: var(--aw-ok); }
.empty { padding: 1rem .75rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }
</style>
