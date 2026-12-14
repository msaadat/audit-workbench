<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { RouteLocationRaw } from 'vue-router'

import type { RailEntry, RailLink } from './binderRail'

/**
 * One row of the binder rail, and the rows under it.
 *
 * A row is a link to its page, a count beside it when it has one, and a `+`
 * when the heading can hold another file. An empty heading is the same row,
 * muted. A row with rows under it has a disclosure; the parent decides which
 * are open, so the rail can open the path to the page in view.
 */

const props = defineProps<{
  entry: RailEntry
  depth: number
  expanded: Set<string>
  activeId: string | null
  routeFor: (link: RailLink) => RouteLocationRaw
}>()
const emit = defineEmits<{ toggle: [id: string]; create: [entry: RailEntry, event: MouseEvent] }>()

const open = computed(() => props.expanded.has(props.entry.id))
const hasChildren = computed(() => Boolean(props.entry.children?.length))
const active = computed(() => props.activeId === props.entry.id)
</script>

<template>
  <li class="rail-entry" :style="{ '--depth': depth }">
    <div class="rail-entry__row" :class="{ 'rail-entry__row--active': active, 'rail-entry__row--empty': entry.empty }">
      <button
        v-if="hasChildren"
        type="button"
        class="rail-entry__toggle"
        :aria-expanded="open"
        :aria-label="open ? `Collapse ${entry.label}` : `Expand ${entry.label}`"
        @click="emit('toggle', entry.id)"
      ><i class="aw-icon" :class="open ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'" aria-hidden="true" /></button>
      <span v-else class="rail-entry__toggle rail-entry__toggle--none" aria-hidden="true" />

      <RouterLink
        v-if="entry.link"
        :to="routeFor(entry.link)"
        class="rail-entry__link"
        :aria-current="active ? 'page' : undefined"
      >
        <i :class="entry.icon" aria-hidden="true" />
        <span class="rail-entry__label" :title="entry.label">{{ entry.label }}</span>
        <span v-if="entry.awaiting" class="rail-entry__dot" title="Awaits sign-off" aria-label="Awaits sign-off" />
        <span v-if="entry.count" class="rail-entry__count">{{ entry.count }}</span>
      </RouterLink>
      <button
        v-else
        type="button"
        class="rail-entry__link"
        :class="{ 'rail-entry__link--group': entry.group }"
        :aria-expanded="hasChildren ? open : undefined"
        @click="hasChildren && emit('toggle', entry.id)"
      >
        <i :class="entry.icon" aria-hidden="true" />
        <span class="rail-entry__label" :title="entry.label">{{ entry.label }}</span>
        <span v-if="entry.count" class="rail-entry__count">{{ entry.count }}</span>
      </button>

      <button
        v-if="entry.create && (entry.empty || entry.multi)"
        type="button"
        class="rail-entry__add"
        aria-haspopup="menu"
        :aria-label="`Add to ${entry.label}`"
        :title="`Add to ${entry.label}`"
        @click="event => emit('create', entry, event)"
      ><i class="aw-icon aw-icon-plus" aria-hidden="true" /></button>
    </div>

    <ul v-if="hasChildren && open" class="rail-entry__children">
      <BinderRailEntry
        v-for="child in entry.children"
        :key="child.id"
        :entry="child"
        :depth="depth + 1"
        :expanded="expanded"
        :activeId="activeId"
        :routeFor="routeFor"
        @toggle="id => emit('toggle', id)"
        @create="(child, event) => emit('create', child, event)"
      />
    </ul>
  </li>
</template>

<style scoped>
.rail-entry { list-style: none; }
.rail-entry__children { margin: 0; padding: 0; position: relative; }
.rail-entry__children::before {
  content: ''; position: absolute; inset-block: .25rem; pointer-events: none;
  left: calc(.625rem + var(--depth) * .875rem); border-left: 1px solid var(--aw-border-strong);
}

.rail-entry__row {
  display: flex;
  align-items: center;
  min-height: 1.875rem;
  padding-left: calc(var(--depth) * 0.875rem);
  border-radius: var(--aw-radius-control);
  transition: var(--aw-interaction);
}
.rail-entry__row:hover { background: var(--aw-raised); }
.rail-entry__row--active,
.rail-entry__row--active:hover { background: var(--aw-teal-soft); box-shadow: inset 3px 0 var(--aw-teal); }

.rail-entry__toggle {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 1.25rem;
  height: 1.5rem;
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-muted);
  cursor: pointer;
}
.rail-entry__toggle--none { cursor: default; }
.rail-entry__toggle .aw-icon { font-size: var(--aw-text-xs); }

.rail-entry__link {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.25rem 0.375rem 0.25rem 0.125rem;
  border: 0;
  background: none;
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
  text-align: left;
  text-decoration: none;
  cursor: pointer;
}
.rail-entry__link > .aw-icon { flex: none; color: var(--aw-muted); font-size: var(--aw-text-sm); }
.rail-entry__link--group { color: var(--aw-ink-strong); font-weight: 600; }
.rail-entry__row--empty .rail-entry__link,
.rail-entry__row--empty .rail-entry__link > .aw-icon { color: var(--aw-muted); }
.rail-entry__row--active .rail-entry__link { color: var(--aw-teal-strong); font-weight: 600; }
.rail-entry__row--active .rail-entry__link > .aw-icon,
.rail-entry__row--active .rail-entry__count { color: var(--aw-teal); }

.rail-entry__label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rail-entry__count {
  flex: none;
  min-width: 1.25rem;
  text-align: right;
  font-variant-numeric: tabular-nums;
  color: var(--aw-muted);
  font-family: var(--aw-font-mono);
  font-size: var(--aw-text-xs);
}
/* Keep totals on one axis when the neighbouring row has an Add control. */
.rail-entry__link:last-child .rail-entry__count { margin-right: 1.625rem; }
.rail-entry__dot {
  flex: none;
  width: 0.4rem;
  height: 0.4rem;
  border-radius: 50%;
  background: var(--aw-accent);
}

.rail-entry__add {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 1.5rem;
  height: 1.5rem;
  margin-right: 0.125rem;
  padding: 0;
  border: 0;
  border-radius: var(--aw-radius-control);
  background: none;
  color: var(--aw-muted);
  cursor: pointer;
}
.rail-entry__add .aw-icon { font-size: var(--aw-text-xs); }
.rail-entry__add:hover { background: var(--aw-panel); color: var(--aw-teal); box-shadow: var(--aw-shadow-sm); }

.rail-entry :where(a, button):focus-visible { outline: 2px solid var(--aw-teal); outline-offset: -2px; }
</style>
