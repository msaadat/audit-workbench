<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'

import type { BinderCreate } from '../../composables/useBinderCreate'
import { workspaceRoute } from '../../composables/useWorkspaceNavigation'
import { createOptions } from '../shell/binderCreate'
import type { CreatableHeading } from '../shell/binderCreate'
import type { RailLink } from '../shell/binderRail'
import UiStateIcon from '../ui/UiStateIcon.vue'
import { barSegments } from './overviewStatus'
import type { OverviewPayload, OverviewRow, OverviewSection } from './overviewStatus'

/**
 * Where the engagement stands (docs/ui-redesign.md §5.1): what needs a person,
 * then every heading of the binder in the rail's order, each a state, a few
 * figures and the page it opens — or, where it holds nothing, the `+` the
 * rail offers. Terse on purpose: the icon and the counts carry it.
 */

const props = defineProps<{
  workspaceId: string
  payload: OverviewPayload
  sections: OverviewSection[]
  create: BinderCreate | null
}>()

const to = (link: RailLink) => workspaceRoute(props.workspaceId, link.destination, link.state ?? {})

/** What the person is asked to do, by the act the queue names. */
const ACT_VERB: Record<string, string> = {
  reviewed: 'Review',
  confirmed: 'Confirm for reporting',
  approved: 'Approve',
  signed_off: 'Sign off',
  accepted: 'Accept',
}

const headline = computed(() => [props.payload.name, props.payload.entity, props.payload.period].filter(Boolean))
const queue = computed(() => props.payload.needs_a_person)

const addMenu = ref<InstanceType<typeof Menu> | null>(null)
const addItems = ref<MenuItem[]>([])
function offer(heading: CreatableHeading, event: MouseEvent) {
  if (!props.create) return
  const options = createOptions(heading, props.create.facts.value)
  if (options.length === 1 && !options[0].disabled) {
    props.create.run(options[0])
    return
  }
  addItems.value = options.map(option => ({
    label: option.label,
    icon: option.icon,
    disabled: Boolean(option.disabled),
    title: option.disabled,
    command: () => props.create?.run(option),
  }))
  addMenu.value?.toggle(event)
}

/** Each row, then its children one level in; the Criteria group's files sit under it. */
function flat(rows: OverviewRow[], depth = 0): Array<{ row: OverviewRow; depth: number }> {
  return rows.flatMap(row => [{ row, depth }, ...flat(row.children, depth + 1)])
}
</script>

<template>
  <div class="overview-status">
    <header class="status-head">
      <h1 class="aw-type-section">
        <template v-for="(part, index) in headline" :key="index">
          <span v-if="index" class="sep" aria-hidden="true">·</span>
          <span :class="{ muted: index > 0 }">{{ part }}</span>
        </template>
      </h1>
    </header>

    <section class="block" aria-labelledby="needs-a-person">
      <div v-if="queue.count" class="block-head">
        <h2 id="needs-a-person" class="aw-label">Needs a person <span class="aw-type-mono">({{ queue.count }})</span></h2>
        <RouterLink class="more" :to="to({ destination: 'review' })">Review all <i class="aw-icon aw-icon-arrow-right" /></RouterLink>
      </div>
      <p v-else id="needs-a-person" class="nothing"><UiStateIcon state="done" /> Nothing awaits a person</p>
      <ul v-if="queue.items.length" class="rows">
        <li v-for="item in queue.items" :key="`${item.kind}:${item.id}`">
          <RouterLink class="row link" :to="to({ destination: 'review', state: { kind: item.kind } })">
            <span class="state" />
            <span class="label">{{ item.title }}</span>
            <span class="figures">{{ ACT_VERB[item.act] ?? item.act }}{{ item.state === 'changed_since' ? ' · changed since' : '' }}</span>
            <i class="aw-icon aw-icon-arrow-right go" />
          </RouterLink>
        </li>
      </ul>
    </section>

    <section v-for="section in sections" :key="section.id" class="block" :aria-label="section.label">
      <h2 class="aw-label block-title">{{ section.label }}</h2>
      <ul class="rows">
        <li v-for="{ row, depth } in flat(section.rows)" :key="row.id" :style="{ '--depth': depth }">
          <div v-if="row.group" class="row group"><span class="state" /><span class="label">{{ row.label }}</span></div>
          <component
            :is="row.link && !row.create ? RouterLink : 'div'"
            v-else
            class="row"
            :class="{ link: row.link && !row.create, empty: row.empty, next: row.state === 'next' }"
            v-bind="row.link && !row.create ? { to: to(row.link) } : {}"
          >
            <span class="state"><UiStateIcon v-if="row.state" :state="row.state" /></span>
            <span class="label">{{ row.label }}</span>
            <span class="figures aw-type-mono">{{ row.figures.join(' · ') }}</span>
            <button
              v-if="row.create"
              type="button"
              class="add"
              :aria-label="`Add to ${row.label}`"
              @click="offer(row.create, $event)"
            ><i class="aw-icon aw-icon-plus" /></button>
            <i v-else-if="row.link" class="aw-icon aw-icon-arrow-right go" />
          </component>
          <div v-if="barSegments(row.bar, row.kind).length" class="bar-line">
            <span class="bar" role="img" :aria-label="barSegments(row.bar, row.kind).map(s => `${s.count} ${s.word}`).join(', ')">
              <span
                v-for="segment in barSegments(row.bar, row.kind)"
                :key="segment.key"
                class="segment"
                :data-tone="segment.tone"
                :style="{ flexGrow: segment.count }"
              />
            </span>
            <span class="figures aw-type-mono">{{ barSegments(row.bar, row.kind).map(s => `${s.count} ${s.word}`).join(' · ') }}</span>
          </div>
        </li>
      </ul>
    </section>

    <Menu ref="addMenu" :model="addItems" popup />
  </div>
</template>

<style scoped>
.overview-status { display: flex; flex-direction: column; gap: 1.25rem; }
.status-head h1 { margin: 0; display: flex; flex-wrap: wrap; gap: .4rem; align-items: baseline; }
.sep, .muted { color: var(--aw-muted); font-weight: 400; }
.block { display: flex; flex-direction: column; gap: .25rem; }
.block-head { display: flex; align-items: baseline; justify-content: space-between; gap: 1rem; }
.block-head h2, .block-title { margin: 0 0 .25rem; }
.more { color: var(--aw-teal); font-size: var(--aw-text-sm); text-decoration: none; display: inline-flex; align-items: center; gap: .25rem; }
.nothing { margin: 0; display: flex; align-items: center; gap: .5rem; color: var(--aw-muted); font-size: var(--aw-text-sm); }
.rows { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; }
.row {
  display: grid; grid-template-columns: 1.25rem minmax(10rem, 16rem) 1fr 1.75rem; align-items: center; gap: .5rem;
  min-height: 2rem; padding: .25rem .5rem .25rem calc(.5rem + var(--depth, 0) * 1.25rem);
  border-radius: var(--aw-radius-sm, 6px); color: inherit; text-decoration: none; font-size: var(--aw-text-sm);
}
.row.link:hover { background: var(--aw-hover, var(--aw-surface-2)); }
.row.empty .label { color: var(--aw-muted); }
.row.next .label { font-weight: 600; }
.row.group .label { color: var(--aw-muted); }
.state { display: inline-flex; justify-content: center; }
.label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.figures { color: var(--aw-muted); font-size: var(--aw-text-xs); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.go { color: var(--aw-muted); justify-self: end; font-size: var(--aw-text-xs); }
.add {
  justify-self: end; display: inline-grid; place-items: center; width: 1.5rem; height: 1.5rem; padding: 0;
  border: 0; border-radius: var(--aw-radius-sm, 6px); background: transparent; color: var(--aw-muted); cursor: pointer;
}
.add:hover { background: var(--aw-hover, var(--aw-surface-2)); color: var(--aw-text); }
.bar-line {
  display: grid; grid-template-columns: minmax(8rem, 18rem) 1fr; align-items: center; gap: .75rem;
  padding: 0 .5rem .35rem calc(2.25rem + var(--depth, 0) * 1.25rem);
}
.bar { display: flex; height: .375rem; border-radius: 999px; overflow: hidden; background: var(--aw-border); }
.segment { min-width: 2px; }
.segment[data-tone='ok'] { background: var(--aw-ok); }
.segment[data-tone='warn'] { background: var(--aw-warn); }
.segment[data-tone='danger'] { background: var(--aw-danger); }
.segment[data-tone='muted'] { background: var(--aw-muted); }
.segment[data-tone='track'] { background: transparent; }
</style>
