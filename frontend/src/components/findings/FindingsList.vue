<script setup lang="ts">
import { computed, ref } from 'vue'

import { sentenceCase } from '../../format'
import type { AuditFinding } from '../../types'
import { SEVERITY_ORDER, openItems } from './findingsStatus'

/**
 * The register in severity order: the list the test pages draw, with
 * severity as the group.
 *
 * A row is its title, on two lines like a test's, and at most one fact. The
 * id is gone — the detail does not show it either — and so is anything every
 * finding shares: on a register where all eighteen still owe a response,
 * `cause pending` on every row told none of them apart. What is left is
 * what this finding owes that its neighbours do not, whether it is still a
 * draft, or what it was absorbed into.
 */

const props = defineProps<{
  findings: AuditFinding[]
  selectedId: string | null
}>()
defineEmits<{ select: [finding: AuditFinding]; reset: [] }>()

/** Collapsed groups, by severity. Everything starts open. */
const collapsed = ref<Set<string>>(new Set())
function toggle(severity: string) {
  const next = new Set(collapsed.value)
  if (!next.delete(severity)) next.add(severity)
  collapsed.value = next
}

const groups = computed(() => SEVERITY_ORDER
  .map(severity => ({
    severity,
    items: props.findings.filter(item => item.severity === severity),
  }))
  .filter(group => group.items.length))

/** What every finding in view owes: true of all of them, so said of none. */
const shared = computed(() => {
  if (props.findings.length < 2) return new Set<string>()
  const [first, ...rest] = props.findings.map(item => new Set(openItems(item).map(owed => owed.key)))
  return new Set([...first].filter(key => rest.every(keys => keys.has(key))))
})

function note(item: AuditFinding): { text: string; tone?: string } | null {
  if (item.consolidation?.role === 'absorbed') return { text: `Absorbed into ${item.consolidation.into}` }
  if (!item.auditor_confirmed) return { text: 'Draft' }
  const owed = openItems(item).find(entry => !shared.value.has(entry.key))
  return owed ? { text: sentenceCase(owed.short), tone: owed.tone } : null
}
function ready(item: AuditFinding): boolean {
  return item.auditor_confirmed && item.consolidation?.role !== 'absorbed' && !openItems(item).length
}
function merged(item: AuditFinding): number {
  if (item.consolidation?.role !== 'lead') return 0
  return (item.consolidation.members?.length ?? 0) + (item.consolidation.observations?.length ?? 0)
}
</script>

<template>
  <div class="list">
    <section v-for="group in groups" :key="group.severity" class="group">
      <button
        type="button"
        class="group-head"
        :aria-expanded="!collapsed.has(group.severity)"
        @click="toggle(group.severity)"
      >
        <i class="aw-icon" :class="collapsed.has(group.severity) ? 'aw-icon-chevron-right' : 'aw-icon-chevron-down'" aria-hidden="true" />
        <span class="group-name">
          <span class="dot" :data-tone="group.severity" aria-hidden="true" />
          <span class="severity">{{ sentenceCase(group.severity) }}</span>
          <span class="count aw-figure">{{ group.items.length }}</span>
        </span>
      </button>
      <template v-if="!collapsed.has(group.severity)">
        <button
          v-for="item in group.items"
          :key="item.id"
          type="button"
          class="row"
          :class="{ active: item.id === selectedId }"
          :aria-current="item.id === selectedId ? 'true' : undefined"
          :title="item.title"
          @click="$emit('select', item)"
        >
          <span class="copy">
            <span class="title">{{ item.title }}</span>
            <span v-if="note(item)" class="meta" :data-tone="note(item)!.tone">{{ note(item)!.text }}</span>
          </span>
          <span class="marks">
            <span v-if="merged(item)" class="mark" :title="`Consolidates ${merged(item)}`">
              <i class="aw-icon aw-icon-columns-3" aria-hidden="true" />{{ merged(item) }}
            </span>
            <i v-if="ready(item)" class="aw-icon aw-icon-circle-check done" title="In the report" role="img" aria-label="In the report" />
          </span>
        </button>
      </template>
    </section>
    <div v-if="!findings.length" class="empty">
      <span role="status">No matching findings.</span>
      <button type="button" @click="$emit('reset')">Clear search and filters</button>
    </div>
  </div>
</template>

<style scoped>
.list { display: flex; flex-direction: column; min-width: 0; padding: 0 .375rem .75rem; }
.group + .group { border-top: 1px solid var(--aw-border); margin-top: .375rem; }
.group-head {
  position: sticky; top: 0; z-index: 1;
  display: grid; grid-template-columns: .875rem minmax(0, 1fr); align-items: center; column-gap: .375rem;
  width: 100%; margin: 0; padding: .5rem .625rem;
  border: 0; background: var(--aw-panel); color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.group-head:hover { background: var(--aw-canvas); }
.group-head .aw-icon { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.group-head:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; border-radius: var(--aw-radius-control); }
.group-name { display: inline-flex; align-items: center; gap: .4rem; color: var(--aw-ink-strong); font-size: var(--aw-text-sm); font-weight: 600; }
.count { margin-left: auto; min-width: 1.4rem; padding: .1rem .35rem; text-align: center; border-radius: var(--aw-radius-pill); background: var(--aw-raised); color: var(--aw-ink-soft); font-size: var(--aw-text-xs); font-weight: 600; }
.dot { width: 8px; height: 8px; flex: none; border-radius: 50%; background: var(--aw-border-strong); }
.dot[data-tone='critical'] { background: var(--aw-danger-ink); }
.dot[data-tone='high'] { background: var(--aw-danger); }
.dot[data-tone='medium'] { background: var(--aw-warn); }
.dot[data-tone='low'] { background: var(--aw-low); }
.dot[data-tone='info'] { background: var(--aw-info); }

.row {
  display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: .5rem;
  width: 100%; min-width: 0; padding: .5rem .625rem .5rem 1rem;
  scroll-margin-top: 2.5rem; transition: background-color .12s;
  border: 0; border-radius: var(--aw-radius-control);
  background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.row:hover:not(.active) { background: var(--aw-raised); }
.row:focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
.row.active { background: var(--aw-teal-soft); box-shadow: inset 3px 0 var(--aw-teal); }
.copy { display: flex; flex-direction: column; gap: .2rem; min-width: 0; overflow-wrap: anywhere; }
.title {
  display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2;
  color: var(--aw-ink); font-size: var(--aw-text-sm); line-height: 1.35;
}
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }
.meta { overflow: hidden; color: var(--aw-muted); font-size: var(--aw-text-xs); text-overflow: ellipsis; white-space: nowrap; }
.meta[data-tone='bad'] { color: var(--aw-danger); }
.meta[data-tone='warn'] { color: var(--aw-warn-ink); }
.marks { display: inline-flex; align-items: center; gap: .3rem; }
.marks:empty { display: none; }
.mark { display: inline-flex; align-items: center; gap: .2rem; padding: .05rem .35rem; border-radius: var(--aw-radius-control); color: var(--aw-muted); font-size: var(--aw-text-xs); font-weight: 600; }
.mark .aw-icon { font-size: var(--aw-text-2xs); }
.done { color: var(--aw-ok); font-size: var(--aw-text-sm); }

.empty { padding: 1rem .75rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }
.empty button { display: block; margin: .5rem auto 0; padding: .25rem; border: 0; background: none; color: var(--aw-teal); font-weight: 600; cursor: pointer; }
.empty button:hover { text-decoration: underline; }
</style>
