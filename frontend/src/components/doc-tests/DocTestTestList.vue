<script setup lang="ts">
import { ref } from 'vue'

import type { StageGroup, TestRow } from './docTestReading'

defineProps<{ groups: StageGroup[]; selectedId: string | null }>()
defineEmits<{ select: [testId: string] }>()

/**
 * Document tests, grouped by the stage of the cycle they test.
 * Matches DataTestList's 2-line scannable layout with explicit status pills,
 * test kind, RCM ID, and stale tags.
 */

const collapsed = ref<Set<string>>(new Set())
function toggle(stage: string) {
  const next = new Set(collapsed.value)
  if (next.has(stage)) next.delete(stage)
  else next.add(stage)
  collapsed.value = next
}

function statusPill(row: TestRow): { text: string; tone: string; title: string; icon?: string } {
  if (row.need === 'rule') {
    return {
      text: `${row.open} to rule`,
      tone: 'bad',
      title: `${row.open} ${row.open === 1 ? 'item' : 'items'} to rule`,
    }
  }
  if (row.need === 'waiting') {
    return { text: 'Waiting', tone: 'warn', title: 'Waiting for evidence', icon: 'aw-icon-hourglass' }
  }
  if (row.need === 'ai') {
    return { text: 'AI draft', tone: 'ai', title: 'Concluded by AI, awaiting auditor review', icon: 'aw-icon-sparkles' }
  }
  if (row.need === 'done') {
    return { text: 'Done', tone: 'done', title: 'Concluded by you', icon: 'aw-icon-circle-check' }
  }
  if (row.need === 'clean') {
    return { text: 'Clean', tone: 'ok', title: 'Nothing found' }
  }
  return { text: 'Not run', tone: 'open', title: 'Not run yet' }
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
          <span class="row-foot">
            <span class="row-meta">
              <span v-if="row.rcmId" class="rcm-id aw-figure">{{ row.rcmId }}</span>
              <span class="kind">{{ row.kindLabel }}</span>
              <span v-if="row.stale" class="flag-tag" title="Out of date since evidence or rules changed">Stale</span>
            </span>
            <span
              class="mark"
              :data-tone="statusPill(row).tone"
              :title="statusPill(row).title"
            >
              <i v-if="statusPill(row).icon" class="aw-icon" :class="statusPill(row).icon" aria-hidden="true" />
              {{ statusPill(row).text }}
            </span>
          </span>
        </button>
      </template>
    </section>
    <p v-if="!groups.length" class="empty">No document test matches this filter.</p>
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
.row[data-need='done'] .title, .row[data-need='waiting'] .title { color: var(--aw-ink-soft); }
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }

.row-foot { display: flex; align-items: center; justify-content: space-between; gap: .4rem; min-width: 0; }
.row-meta { display: inline-flex; align-items: center; flex-wrap: wrap; gap: .35rem; min-width: 0; color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.rcm-id { color: var(--aw-ink-soft); font-weight: 600; }
.kind { color: var(--aw-muted); }
.flag-tag {
  padding: 0 .35rem; border-radius: 4px; font-size: var(--aw-text-2xs); font-weight: 600;
  background: var(--aw-warn-soft); color: var(--aw-warn-ink);
}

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
