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
 * Where the engagement stands (docs/ui-redesign.md §5): a compact, scannable
 * summary grid rather than a second vertical copy of the left rail.
 *
 * - Header: engagement identity + single review-status pill + shortcut to the
 *   active conversation (aligned to the same column, never stranded in a corner).
 * - Needs a person: shown only when items await sign-off.
 * - Criteria hero card(s): full-width (or 2-up when multiple) progress bars for
 *   each active RCM / requirement register, or a compact empty card with `+`.
 * - 3-column workstream strip: Sources & prep · Testing · Outcomes (Findings,
 *   Draft report, Working files).
 */

const props = defineProps<{
  workspaceId: string
  payload: OverviewPayload
  sections: OverviewSection[]
  create: BinderCreate | null
  recentChatTitle?: string
}>()

const emit = defineEmits<{
  'open-chat': []
  'open-brief': []
  'open-runs': []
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

const metaParts = computed(() => [props.payload.entity, props.payload.period].filter(Boolean))
const queue = computed(() => props.payload.needs_a_person)

const rowById = computed(() => {
  const map = new Map<string, OverviewRow>()
  const walk = (rows: OverviewRow[]) => {
    for (const row of rows) {
      map.set(row.id, row)
      if (row.children.length) walk(row.children)
    }
  }
  for (const section of props.sections) walk(section.rows)
  return map
})

const prepRows = computed(() =>
  ['documents', 'data', 'planning', 'analysis']
    .map(id => rowById.value.get(id))
    .filter((row): row is OverviewRow => Boolean(row)),
)

const criteriaChildren = computed(() => rowById.value.get('criteria')?.children ?? [])
const activeCriteria = computed(() => criteriaChildren.value.filter(row => !row.empty))
const emptyCriteria = computed(() => criteriaChildren.value.filter(row => row.empty))

const testingRow = computed(() => rowById.value.get('testing') ?? null)
const findingsRow = computed(() => rowById.value.get('findings') ?? null)
const reportRow = computed(() => rowById.value.get('report') ?? null)
const otherRow = computed(() => {
  const row = rowById.value.get('other')
  return row && !row.empty ? row : null
})

/** Parse `62/62 run` + `145 exceptions` into a crisp hero figure + sub-stat. */
const testingStats = computed(() => {
  const figs = testingRow.value?.figures ?? []
  if (!figs.length) return null
  const primary = figs[0] ?? ''
  const runMatch = /^(\d+)\/(\d+)\s+run$/.exec(primary)
  const secondary = figs.slice(1).join(' · ')
  const excCount = Number.parseInt(secondary, 10) || 0
  return {
    headline: runMatch ? `${runMatch[1]} / ${runMatch[2]}` : primary,
    unit: runMatch ? 'tests run' : '',
    secondary,
    hasExceptions: excCount > 0,
  }
})

/** Parse `18 · 18 confirmed · 0 draft` into a clean hero figure without `0 draft`. */
const findingsStats = computed(() => {
  const figs = findingsRow.value?.figures ?? []
  if (!figs.length) return null
  const total = figs[0] ?? ''
  const detail = figs
    .slice(1)
    .filter(part => !/^0\s+draft$/.test(part))
    .join(' · ')
  return { total, detail }
})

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

function rowText(row: OverviewRow): string {
  if (row.figures.length) return row.figures.join(' · ')
  if (row.state === 'done') return 'Ready'
  if (row.state === 'waiting') return 'Waiting'
  return ''
}
</script>

<template>
  <div class="overview-status">
    <!-- Header: identity on left, review status + conversation shortcut on right -->
    <header class="status-head">
      <div class="identity">
        <h1 class="title">{{ payload.name }}</h1>
        <p v-if="metaParts.length" class="subtitle">{{ metaParts.join(' · ') }}</p>
      </div>
      <div class="head-actions">
        <button type="button" class="head-btn" @click="emit('open-brief')">
          <i class="aw-icon aw-icon-file-text" aria-hidden="true" />
          <span>Brief</span>
        </button>
        <button type="button" class="head-btn" @click="emit('open-runs')">
          <i class="aw-icon aw-icon-history" aria-hidden="true" />
          <span>All runs</span>
        </button>
        <RouterLink
          class="review-pill"
          :class="queue.count ? 'review-pill--warn' : 'review-pill--ok'"
          :to="to({ destination: 'review' })"
        >
          <UiStateIcon :state="queue.count ? 'attention' : 'done'" />
          <span>{{ queue.count ? `${queue.count} awaiting review` : 'All reviewed' }}</span>
        </RouterLink>
        <button
          v-if="recentChatTitle"
          type="button"
          class="chat-pill"
          :title="`Continue: ${recentChatTitle}`"
          @click="emit('open-chat')"
        >
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
          <span class="chat-pill__title">{{ recentChatTitle }}</span>
          <i class="aw-icon aw-icon-arrow-right" aria-hidden="true" />
        </button>
      </div>
    </header>

    <!-- Needs a person: only rendered when items actually await sign-off -->
    <section v-if="queue.count" class="callout" aria-labelledby="needs-a-person">
      <div class="callout-head">
        <h2 id="needs-a-person" class="aw-label">
          Needs a person <span class="aw-type-mono">({{ queue.count }})</span>
        </h2>
        <RouterLink class="card-link" :to="to({ destination: 'review' })">
          Review all <i class="aw-icon aw-icon-arrow-right" aria-hidden="true" />
        </RouterLink>
      </div>
      <ul class="callout-rows">
        <li v-for="item in queue.items" :key="`${item.kind}:${item.id}`">
          <RouterLink class="callout-row" :to="to({ destination: 'review', state: { kind: item.kind } })">
            <span class="callout-row__title">{{ item.title }}</span>
            <span class="callout-row__meta">
              {{ ACT_VERB[item.act] ?? item.act }}{{ item.state === 'changed_since' ? ' · changed since' : '' }}
            </span>
            <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
          </RouterLink>
        </li>
      </ul>
    </section>

    <!-- Criteria hero card(s): RCMs and Requirement Registers -->
    <section
      v-if="activeCriteria.length"
      class="criteria-grid"
      :class="{ 'criteria-grid--multi': activeCriteria.length > 1 }"
      aria-label="Criteria"
    >
      <component
        :is="row.link ? RouterLink : 'div'"
        v-for="row in activeCriteria"
        :key="row.id"
        class="card criteria-card"
        :class="{ clickable: Boolean(row.link), 'card--next': row.state === 'next' }"
        v-bind="row.link ? { to: to(row.link) } : {}"
      >
        <div class="card-head">
          <span class="card-title">
            <UiStateIcon v-if="row.state" :state="row.state" />
            <strong>{{ row.label }}</strong>
          </span>
          <span class="card-meta aw-type-mono">
            {{ row.figures.join(' · ') }}
            <i v-if="row.link" class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
          </span>
        </div>

        <div v-if="barSegments(row.bar, row.kind).length" class="bar-wrap">
          <div
            class="bar"
            role="img"
            :aria-label="barSegments(row.bar, row.kind).map(s => `${s.count} ${s.word}`).join(', ')"
          >
            <span
              v-for="segment in barSegments(row.bar, row.kind)"
              :key="segment.key"
              class="segment"
              :data-tone="segment.tone"
              :style="{ flexGrow: segment.count }"
            />
          </div>
          <div class="legend">
            <span v-for="segment in barSegments(row.bar, row.kind)" :key="segment.key" class="legend-item">
              <span class="dot" :data-tone="segment.tone" aria-hidden="true" />
              <strong class="aw-type-mono">{{ segment.count }}</strong>
              <span>{{ segment.word }}</span>
            </span>
          </div>
        </div>
      </component>
    </section>

    <section v-else-if="emptyCriteria.length" class="card empty-criteria" aria-label="Criteria">
      <div class="empty-criteria__copy">
        <strong>No criteria yet</strong>
        <span>Add a risk &amp; control matrix or a requirement register to define what this engagement assesses.</span>
      </div>
      <div class="empty-criteria__actions">
        <button
          v-for="row in emptyCriteria"
          :key="row.id"
          type="button"
          class="add-chip"
          @click="row.create && offer(row.create, $event)"
        >
          <i class="aw-icon aw-icon-plus" aria-hidden="true" />
          <span>{{ row.label }}</span>
        </button>
      </div>
    </section>

    <!-- 3-column workstream strip: Sources & prep · Testing · Outcomes -->
    <section class="workstream-grid" aria-label="Engagement summary">
      <!-- Card 1: Sources & prep -->
      <div class="card compact-card">
        <div class="card-head">
          <span class="card-eyebrow">Sources &amp; prep</span>
        </div>
        <ul class="mini-rows">
          <li v-for="row in prepRows" :key="row.id">
            <component
              :is="row.link && !row.create ? RouterLink : 'div'"
              class="mini-row"
              :class="{ clickable: row.link && !row.create, empty: row.empty, next: row.state === 'next' }"
              v-bind="row.link && !row.create ? { to: to(row.link) } : {}"
            >
              <UiStateIcon v-if="row.state" :state="row.state" class="mini-row__icon" />
              <span class="mini-row__label">{{ row.label }}</span>
              <span v-if="rowText(row)" class="mini-row__meta aw-type-mono">{{ rowText(row) }}</span>
              <button
                v-if="row.create"
                type="button"
                class="add-btn"
                :aria-label="`Add to ${row.label}`"
                @click="offer(row.create, $event)"
              ><i class="aw-icon aw-icon-plus" aria-hidden="true" /></button>
              <i v-else-if="row.link" class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
            </component>
          </li>
        </ul>
      </div>

      <!-- Card 2: Testing -->
      <component
        :is="testingRow?.link && !testingRow?.create ? RouterLink : 'div'"
        v-if="testingRow"
        class="card stat-card"
        :class="{
          clickable: Boolean(testingRow.link && !testingRow.create),
          'card--next': testingRow.state === 'next',
        }"
        v-bind="testingRow.link && !testingRow.create ? { to: to(testingRow.link) } : {}"
      >
        <div class="card-head">
          <span class="card-eyebrow">
            <UiStateIcon v-if="testingRow.state" :state="testingRow.state" />
            Testing
          </span>
          <button
            v-if="testingRow.create"
            type="button"
            class="add-btn"
            aria-label="Add to Testing"
            @click="offer(testingRow.create, $event)"
          ><i class="aw-icon aw-icon-plus" aria-hidden="true" /></button>
          <i v-else-if="testingRow.link" class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
        </div>
        <div v-if="testingStats" class="stat-body">
          <div class="stat-hero">
            <strong class="aw-type-mono">{{ testingStats.headline }}</strong>
            <span v-if="testingStats.unit">{{ testingStats.unit }}</span>
          </div>
          <span
            v-if="testingStats.secondary"
            class="stat-badge"
            :class="{ 'stat-badge--warn': testingStats.hasExceptions }"
          >{{ testingStats.secondary }}</span>
        </div>
        <p v-else class="stat-empty">
          {{ testingRow.state === 'waiting' ? 'Waiting on criteria' : 'No tests yet' }}
        </p>
      </component>

      <!-- Card 3: Findings & report -->
      <div
        class="card outcomes-card"
        :class="{ 'card--next': findingsRow?.state === 'next' || reportRow?.state === 'next' }"
      >
        <div class="card-head">
          <span class="card-eyebrow">Findings &amp; report</span>
        </div>

        <component
          :is="findingsRow?.link && !findingsRow?.create ? RouterLink : 'div'"
          v-if="findingsRow"
          class="outcome-block"
          :class="{ clickable: Boolean(findingsRow.link && !findingsRow.create) }"
          v-bind="findingsRow.link && !findingsRow.create ? { to: to(findingsRow.link) } : {}"
        >
          <div class="outcome-top">
            <UiStateIcon v-if="findingsRow.state" :state="findingsRow.state" />
            <div v-if="findingsStats" class="stat-hero stat-hero--compact">
              <strong class="aw-type-mono">{{ findingsStats.total }}</strong>
              <span>{{ Number(findingsStats.total) === 1 ? 'finding' : 'findings' }}</span>
            </div>
            <span v-else class="mini-row__label muted">Findings</span>
            <span class="grow" />
            <button
              v-if="findingsRow.create"
              type="button"
              class="add-btn"
              aria-label="Add finding"
              @click="offer(findingsRow.create, $event)"
            ><i class="aw-icon aw-icon-plus" aria-hidden="true" /></button>
            <i v-else-if="findingsRow.link" class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
          </div>
          <span v-if="findingsStats?.detail" class="outcome-sub aw-type-mono">{{ findingsStats.detail }}</span>
        </component>

        <div class="outcome-divider" />

        <component
          :is="reportRow?.link && !reportRow?.create ? RouterLink : 'div'"
          v-if="reportRow"
          class="mini-row"
          :class="{ clickable: Boolean(reportRow.link && !reportRow.create), empty: reportRow.empty, next: reportRow.state === 'next' }"
          v-bind="reportRow.link && !reportRow.create ? { to: to(reportRow.link) } : {}"
        >
          <UiStateIcon v-if="reportRow.state" :state="reportRow.state" class="mini-row__icon" />
          <span class="mini-row__label">{{ reportRow.label }}</span>
          <span v-if="reportRow.state === 'done'" class="mini-row__meta">Drafted</span>
          <button
            v-if="reportRow.create"
            type="button"
            class="add-btn"
            aria-label="Draft report"
            @click="offer(reportRow.create, $event)"
          ><i class="aw-icon aw-icon-plus" aria-hidden="true" /></button>
          <i v-else-if="reportRow.link" class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
        </component>

        <RouterLink v-if="otherRow?.link" class="mini-row clickable" :to="to(otherRow.link)">
          <i class="aw-icon aw-icon-folder-tree mini-row__icon muted" aria-hidden="true" />
          <span class="mini-row__label">{{ otherRow.label }}</span>
          <span class="mini-row__meta aw-type-mono">{{ otherRow.figures.join(' · ') }}</span>
          <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
        </RouterLink>
      </div>
    </section>

    <Menu ref="addMenu" :model="addItems" popup />
  </div>
</template>

<style scoped>
.overview-status {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
}

/* --- Header --------------------------------------------------------------- */
.status-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem 1rem;
}
.identity {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 0.3rem 0.6rem;
  min-width: 0;
}
.title {
  margin: 0;
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-xl);
  font-weight: var(--aw-weight-title);
  letter-spacing: -0.02em;
  line-height: 1.2;
}
.subtitle {
  margin: 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}
.head-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.head-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.3rem 0.65rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel);
  color: var(--aw-ink-soft);
  font: inherit;
  font-size: var(--aw-text-xs);
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.12s, background-color 0.12s, color 0.12s;
}
.head-btn:hover {
  border-color: var(--aw-border-strong);
  background: var(--aw-raised);
  color: var(--aw-ink-strong);
}
.review-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  padding: 0.3rem 0.65rem;
  border-radius: var(--aw-radius-pill);
  font-size: var(--aw-text-xs);
  font-weight: 600;
  text-decoration: none;
  transition: filter 0.12s;
}
.review-pill:hover { filter: brightness(0.97); }
.review-pill--ok {
  background: var(--aw-ok-soft);
  border: 1px solid var(--aw-ok-line);
  color: var(--aw-ok);
}
.review-pill--warn {
  background: var(--aw-warn-soft);
  border: 1px solid var(--aw-warn-line);
  color: var(--aw-warn-ink);
}
.chat-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  max-width: 16rem;
  padding: 0.3rem 0.65rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.12s, background-color 0.12s;
}
.chat-pill:hover {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
  color: var(--aw-teal);
}
.chat-pill > .aw-icon-sparkles { color: var(--aw-teal); font-size: var(--aw-text-xs); }
.chat-pill > .aw-icon-arrow-right { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.chat-pill__title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* --- Needs a person callout ---------------------------------------------- */
.callout {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--aw-warn-line);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-warn-soft);
}
.callout-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.75rem;
}
.callout-head h2 { margin: 0; color: var(--aw-warn-ink); }
.callout-rows {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}
.callout-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto 1rem;
  align-items: center;
  gap: 0.5rem;
  padding: 0.3rem 0.4rem;
  margin-inline: -0.4rem;
  border-radius: var(--aw-radius-control);
  color: var(--aw-ink);
  font-size: var(--aw-text-sm);
  text-decoration: none;
}
.callout-row:hover { background: color-mix(in srgb, var(--aw-panel) 65%, transparent); }
.callout-row__title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
.callout-row__meta { color: var(--aw-warn-ink); font-size: var(--aw-text-xs); white-space: nowrap; }

/* --- Shared cards -------------------------------------------------------- */
.card {
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
  padding: 0.9rem 1.05rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  color: inherit;
  text-decoration: none;
  transition: border-color 0.14s, background-color 0.14s;
}
.card.clickable:hover {
  border-color: var(--aw-border-strong);
  background: color-mix(in srgb, var(--aw-panel) 92%, var(--aw-raised));
}
.card--next {
  border-color: var(--aw-teal-line);
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  min-height: 1.25rem;
}
.card-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.card-title {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
  font-size: var(--aw-text-base);
  color: var(--aw-ink-strong);
}
.card-title strong {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.card-meta {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  white-space: nowrap;
}
.card-link {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  color: var(--aw-teal);
  font-size: var(--aw-text-xs);
  font-weight: 600;
  text-decoration: none;
}
.card-link:hover { text-decoration: underline; }

/* --- Criteria hero ------------------------------------------------------- */
.criteria-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 0.75rem;
}
.criteria-grid--multi {
  grid-template-columns: repeat(auto-fit, minmax(22rem, 1fr));
}
.bar-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.bar {
  display: flex;
  gap: 2px;
  height: 0.4375rem;
  border-radius: var(--aw-radius-pill);
  overflow: hidden;
  background: var(--aw-raised);
}
.segment {
  min-width: 3px;
  border-radius: 2px;
}
.segment[data-tone='ok'], .dot[data-tone='ok'] { background: var(--aw-ok); }
.segment[data-tone='warn'], .dot[data-tone='warn'] { background: var(--aw-warn); }
.segment[data-tone='danger'], .dot[data-tone='danger'] { background: var(--aw-danger); }
.segment[data-tone='muted'], .dot[data-tone='muted'] { background: var(--aw-muted); }
.segment[data-tone='track'], .dot[data-tone='track'] { background: var(--aw-border-strong); }

.legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem 0.9rem;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
}
.legend-item strong {
  color: var(--aw-ink);
  font-weight: 600;
}
.dot {
  width: 0.45rem;
  height: 0.45rem;
  border-radius: var(--aw-radius-pill);
  flex: none;
}

.empty-criteria {
  flex-direction: row;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  border-style: dashed;
  background: transparent;
}
.empty-criteria__copy {
  display: flex;
  flex-direction: column;
  gap: 0.15rem;
}
.empty-criteria__copy strong { font-size: var(--aw-text-sm); color: var(--aw-ink); }
.empty-criteria__copy span { font-size: var(--aw-text-xs); color: var(--aw-muted); }
.empty-criteria__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.add-chip {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.35rem 0.7rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
  font-weight: 500;
  cursor: pointer;
}
.add-chip:hover {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
  color: var(--aw-teal);
}

/* --- 3-column workstream strip ------------------------------------------- */
.workstream-grid {
  display: grid;
  grid-template-columns: minmax(15rem, 1.35fr) minmax(11rem, 1fr) minmax(12rem, 1.1fr);
  gap: 0.75rem;
  align-items: stretch;
}
@media (max-width: 54rem) {
  .workstream-grid {
    grid-template-columns: 1fr;
  }
}

.mini-rows {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}
.mini-row {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  min-height: 1.75rem;
  padding: 0.2rem 0.4rem;
  margin-inline: -0.4rem;
  border-radius: var(--aw-radius-control);
  color: var(--aw-ink);
  font-size: var(--aw-text-sm);
  text-decoration: none;
}
.mini-row.clickable:hover { background: var(--aw-raised); }
.mini-row.empty .mini-row__label { color: var(--aw-muted); }
.mini-row.next .mini-row__label { font-weight: 600; }
.mini-row__icon { flex: none; font-size: var(--aw-text-xs); }
.mini-row__label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mini-row__meta {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  white-space: nowrap;
}

/* --- Stat card (Testing) ------------------------------------------------- */
.stat-card {
  justify-content: space-between;
}
.stat-body {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.45rem;
  margin-top: auto;
  padding-top: 0.25rem;
}
.stat-hero {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  line-height: 1.1;
}
.stat-hero strong {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-xl);
  font-weight: var(--aw-weight-title);
  letter-spacing: -0.02em;
}
.stat-hero span {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}
.stat-hero--compact strong {
  font-size: var(--aw-text-lg);
}
.stat-badge {
  display: inline-flex;
  align-items: center;
  padding: 0.2rem 0.5rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-raised);
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.stat-badge--warn {
  background: var(--aw-warn-soft);
  color: var(--aw-warn-ink);
}
.stat-empty {
  margin: auto 0 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

/* --- Outcomes card (Findings & Report) ----------------------------------- */
.outcomes-card {
  gap: 0.4rem;
}
.outcome-block {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  padding: 0.25rem 0.4rem;
  margin-inline: -0.4rem;
  border-radius: var(--aw-radius-control);
  color: inherit;
  text-decoration: none;
}
.outcome-block.clickable:hover { background: var(--aw-raised); }
.outcome-top {
  display: flex;
  align-items: center;
  gap: 0.45rem;
}
.outcome-sub {
  padding-left: 1.45rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}
.outcome-divider {
  height: 1px;
  background: var(--aw-border);
  margin: 0.1rem 0;
}

/* --- Shared micro controls ----------------------------------------------- */
.go {
  color: var(--aw-muted);
  font-size: var(--aw-text-2xs);
  flex: none;
}
.muted { color: var(--aw-muted); }
.grow { flex: 1; }
.add-btn {
  display: inline-grid;
  place-items: center;
  width: 1.5rem;
  height: 1.5rem;
  padding: 0;
  border: 0;
  border-radius: var(--aw-radius-control);
  background: transparent;
  color: var(--aw-muted);
  cursor: pointer;
  flex: none;
}
.add-btn:hover {
  background: var(--aw-raised);
  color: var(--aw-ink);
}
</style>
