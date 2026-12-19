<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import Button from 'primevue/button'
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'

import { plural } from '../../format'

import type { BinderCreate } from '../../composables/useBinderCreate'
import { workspaceRoute } from '../../composables/useWorkspaceNavigation'
import type { AgentRun } from '../../types'
import { createOptions } from '../shell/binderCreate'
import type { CreatableHeading } from '../shell/binderCreate'
import type { RailLink } from '../shell/binderRail'
import { GROUP_TITLE, GROUP_UNIT } from '../review/reviewQueue'
import type { QueueKind } from '../review/reviewQueue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import { barSegments, nextRow, reviewGroupLink } from './overviewStatus'
import type { OverviewPayload, OverviewReviewItem, OverviewRow, OverviewSection } from './overviewStatus'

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
  activeRun?: AgentRun | null
  runControlBusy?: boolean
}>()

const emit = defineEmits<{
  'open-chat': []
  'open-run': []
  'pause-run': []
  'resume-run': []
  'stop-run': []
  'open-brief': []
  'open-runs': []
}>()

const runWorking = computed(() => Boolean(
  props.activeRun && ['queued', 'interpreting', 'executing', 'verifying'].includes(props.activeRun.status),
))
const runNeedsAttention = computed(() => Boolean(
  props.activeRun && ['awaiting_approval', 'awaiting_input'].includes(props.activeRun.status),
))
const runPaused = computed(() => props.activeRun?.status === 'paused')
const runStatusLabel = computed(() => {
  switch (props.activeRun?.status) {
    case 'queued': return 'Queued'
    case 'interpreting': return 'Planning'
    case 'executing': return 'Working'
    case 'verifying': return 'Verifying'
    case 'paused': return 'Paused'
    case 'awaiting_approval': return 'Needs approval'
    case 'awaiting_input': return 'Needs your input'
    default: return 'Active'
  }
})
const runTitle = computed(() => {
  const run = props.activeRun
  if (!run) return ''
  return (
    run.execution_plan?.summary?.trim()
    || run.command?.text?.trim()
    || run.goal?.objective?.trim()
    || 'Agent run underway'
  )
})
const runPlanSteps = computed(() => props.activeRun?.execution_plan?.steps ?? [])
const runStepTotal = computed(() => runPlanSteps.value.length)
const runStepSettled = computed(() =>
  runPlanSteps.value.filter(step => ['done', 'skipped'].includes(step.status)).length,
)
const runActivityText = computed(() => {
  const act = props.activeRun?.activity
  if (!act?.label) return ''
  if (act.total != null && act.total > 0 && act.current != null) {
    return `${act.label} (${act.current}/${act.total})`
  }
  return act.label
})
const runClock = ref(Date.now())
let runTimer: number | undefined
watch(runWorking, live => {
  window.clearInterval(runTimer)
  runTimer = undefined
  if (live) {
    runClock.value = Date.now()
    runTimer = window.setInterval(() => { runClock.value = Date.now() }, 1000)
  }
}, { immediate: true })
onBeforeUnmount(() => window.clearInterval(runTimer))

const runElapsed = computed(() => {
  const started = props.activeRun?.started ? Date.parse(props.activeRun.started) : NaN
  if (!Number.isFinite(started)) return ''
  const secs = Math.max(0, Math.round((runClock.value - started) / 1000))
  if (secs < 60) return `${secs}s`
  const mins = Math.floor(secs / 60)
  return secs % 60 ? `${mins}m ${secs % 60}s` : `${mins}m`
})
const runDetailParts = computed(() => {
  const parts: string[] = []
  if (runActivityText.value) parts.push(runActivityText.value)
  if (runStepTotal.value > 0) {
    const unit = props.activeRun?.execution_plan?.source === 'graph' ? 'stages' : 'steps'
    parts.push(`${runStepSettled.value}/${runStepTotal.value} ${unit} settled`)
  }
  if (runWorking.value && runElapsed.value) parts.push(runElapsed.value)
  return parts
})

const to = (link: RailLink) => workspaceRoute(props.workspaceId, link.destination, link.state ?? {})

/** What the person is asked to do, by the act the queue names. */
const ACT_VERB: Record<string, string> = {
  reviewed: 'Review',
  confirmed: 'Confirm for reporting',
  approved: 'Approve',
  signed_off: 'Sign off',
  accepted: 'Accept',
}

function reviewGroupTitle(item: OverviewReviewItem): string {
  return GROUP_TITLE[item.kind as QueueKind] ?? item.title
}

function reviewGroupSubtitle(item: OverviewReviewItem): string {
  if ((item.count ?? 1) !== 1) return ''
  const groupTitle = reviewGroupTitle(item)
  if (!item.title || item.title.toLowerCase() === groupTitle.toLowerCase()) return ''
  return item.title
}

/** The act as the verb of a button: "Confirm 29 findings". */
const ACT_BUTTON_VERB: Record<string, string> = {
  reviewed: 'Review',
  confirmed: 'Confirm',
  approved: 'Approve',
  signed_off: 'Sign off',
  accepted: 'Accept',
}

/** At most this many titles are named under a review group. */
const REVIEW_TITLES_SHOWN = 2

const metaParts = computed(() => [props.payload.entity, props.payload.period].filter(Boolean))
const queue = computed(() => props.payload.needs_a_person)

interface ReviewGroup {
  key: string
  kind: string
  act: string
  label: string
  count: number
  /** Whether `count` is the group's whole size, as the backend counted it. */
  counted: boolean
  titles: string[]
  changed: boolean
  link: RailLink
}

/**
 * The queue as one row per kind and act. The backend already sends groups;
 * an item per record (a projection stored before it did) folds the same way,
 * so four findings never read as four rows saying "Findings".
 */
const reviewGroups = computed<ReviewGroup[]>(() => {
  const groups = new Map<string, { items: OverviewReviewItem[]; count: number }>()
  for (const item of queue.value.items) {
    const key = `${item.kind}:${item.act}`
    const group = groups.get(key) ?? { items: [], count: 0 }
    group.items.push(item)
    group.count += item.count ?? 1
    groups.set(key, group)
  }
  return [...groups.entries()].map(([key, { items, count }]) => {
    const first = items[0]
    return {
      key,
      kind: first.kind,
      act: first.act,
      label: reviewGroupTitle(first),
      count,
      counted: items.every(item => item.count != null),
      titles: items.map(reviewGroupSubtitle).filter(Boolean),
      changed: items.some(item => item.state === 'changed_since'),
      link: reviewGroupLink(items.length === 1 ? first : { ...first, count }),
    }
  })
})

/** Owed sign-offs the payload counts but does not list. */
const reviewUnlisted = computed(() =>
  Math.max(0, queue.value.count - reviewGroups.value.reduce((sum, group) => sum + group.count, 0)),
)

/**
 * The screen's one filled button. A sign-off owed comes first — only a person
 * can give it, as the chat's suggestions order it — and the step the files
 * imply otherwise.
 */
const primaryReview = computed(() => {
  if (!queue.value.count) return null
  const groups = reviewGroups.value
  const only = groups.length === 1 && groups[0].counted && !reviewUnlisted.value ? groups[0] : null
  if (!only) return { label: `Review all ${queue.value.count}`, link: { destination: 'review' } as RailLink }
  const unit = GROUP_UNIT[only.kind as QueueKind]
  const noun = unit ? plural(only.count, unit[0], unit[1]) : String(only.count)
  return { label: `${ACT_BUTTON_VERB[only.act] ?? 'Review'} ${noun}`, link: only.link }
})

const nextStep = computed(() => {
  if (queue.value.count) return null
  const row = nextRow(props.sections)
  return row?.link ? row : null
})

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
const activeCriteria = computed(() => criteriaChildren.value
  .filter(row => !row.empty)
  .map(row => ({ ...row, segments: barSegments(row.bar, row.kind) })))
const emptyCriteria = computed(() => criteriaChildren.value.filter(row => row.empty))

const testingRow = computed(() => rowById.value.get('testing') ?? null)
const findingsRow = computed(() => rowById.value.get('findings') ?? null)
const reportRow = computed(() => rowById.value.get('report') ?? null)
const otherRow = computed(() => {
  const row = rowById.value.get('other')
  return row && !row.empty ? row : null
})

/** Structured Testing card summary: specified, run | exceptions, waiting, and data/doc pills. */
const testingStats = computed(() => {
  const row = testingRow.value
  if (!row) return null
  if (row.testing && row.testing.specified > 0) {
    return {
      specified: row.testing.specified,
      run: row.testing.run,
      exceptions: row.testing.exceptions,
      waitingEvidence: row.testing.waiting_evidence,
      concludedUnrun: row.testing.concluded_unrun,
      dataTests: row.testing.data_tests,
      docTests: row.testing.doc_tests,
      hasCounts: true,
    }
  }
  const figs = row.figures ?? []
  if (!figs.length) return null
  const primary = figs[0] ?? ''
  const runMatch = /^(\d+)\/(\d+)\s+run$/.exec(primary)
  const secondary = figs.slice(1).join(' · ')
  const excCount = Number.parseInt(secondary, 10) || 0
  return {
    specified: runMatch ? Number.parseInt(runMatch[2], 10) : 0,
    run: runMatch ? Number.parseInt(runMatch[1], 10) : 0,
    exceptions: excCount,
    waitingEvidence: 0,
    concludedUnrun: 0,
    dataTests: 0,
    docTests: 0,
    hasCounts: false,
  }
})

/** `29 · 0 confirmed · 29 draft` as numbers. */
const findingsStats = computed(() => {
  const figs = findingsRow.value?.figures ?? []
  if (!figs.length) return null
  const total = Number.parseInt(figs[0] ?? '', 10) || 0
  const confirmedFigure = figs.find(part => /^\d+\s+confirmed$/.test(part))
  const confirmed = confirmedFigure ? Number.parseInt(confirmedFigure, 10) : 0
  return { total, confirmed, unconfirmed: Math.max(0, total - confirmed) }
})

/** Why the report is locked, or what it is, in words beside its icon. */
const reportText = computed(() => {
  const row = reportRow.value
  if (!row) return ''
  if (row.state === 'done') return 'Drafted'
  if (row.state === 'next') return 'Ready to draft'
  if (row.state !== 'waiting') return ''
  const stats = findingsStats.value
  if (!stats?.total) return 'Waits on findings'
  return stats.confirmed ? '' : 'Needs a confirmed finding'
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
        <!-- With sign-offs owed, the review box below says so; the pill would say it twice. -->
        <RouterLink
          v-if="!queue.count"
          class="review-pill review-pill--ok"
          :to="to({ destination: 'review' })"
        >
          <UiStateIcon state="done" />
          <span>No pending reviews</span>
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

    <!-- Active agent run banner: shown whenever a run is underway or paused/waiting -->
    <section
      v-if="activeRun"
      class="run-banner"
      :class="runNeedsAttention || runPaused ? 'run-banner--warn' : 'run-banner--working'"
      aria-label="Active agent run"
    >
      <div class="run-banner__main">
        <span class="run-banner__badge">
          <i
            class="aw-icon"
            :class="runWorking ? 'aw-icon-spin aw-icon-loader-circle' : runNeedsAttention ? 'aw-icon-triangle-alert' : 'aw-icon-circle-pause'"
            aria-hidden="true"
          />
          <span>{{ runStatusLabel }}</span>
        </span>
        <div class="run-banner__copy">
          <strong class="run-banner__title" :title="runTitle">{{ runTitle }}</strong>
          <div v-if="runDetailParts.length" class="run-banner__detail aw-figure">
            <progress
              v-if="runStepTotal > 0"
              class="run-banner__progress"
              :value="runStepSettled"
              :max="runStepTotal"
              aria-label="Run progress"
            />
            <span>{{ runDetailParts.join(' · ') }}</span>
          </div>
        </div>
      </div>
      <div class="run-banner__actions">
        <button
          v-if="runWorking"
          type="button"
          class="run-banner__icon-btn"
          :disabled="runControlBusy"
          title="Pause run"
          aria-label="Pause run"
          @click="emit('pause-run')"
        ><i class="aw-icon aw-icon-pause" aria-hidden="true" /></button>
        <button
          v-else-if="runPaused"
          type="button"
          class="run-banner__icon-btn"
          :disabled="runControlBusy"
          title="Resume run"
          aria-label="Resume run"
          @click="emit('resume-run')"
        ><i class="aw-icon aw-icon-play" aria-hidden="true" /></button>
        <button
          type="button"
          class="run-banner__icon-btn run-banner__icon-btn--danger"
          :disabled="runControlBusy"
          title="Stop run"
          aria-label="Stop run"
          @click="emit('stop-run')"
        ><i class="aw-icon aw-icon-circle-stop" aria-hidden="true" /></button>
        <button type="button" class="run-banner__open" @click="emit('open-run')">
          <span>{{ runNeedsAttention ? 'Review now' : 'View run' }}</span>
          <i class="aw-icon aw-icon-arrow-right" aria-hidden="true" />
        </button>
      </div>
    </section>

    <!-- Needs a person: only rendered when items actually await sign-off -->
    <section v-if="queue.count" class="callout" aria-labelledby="needs-a-person">
      <div class="callout-head">
        <h2 id="needs-a-person" class="aw-label">
          <i class="aw-icon aw-icon-clipboard-check" aria-hidden="true" />
          Needs your review
          <span class="callout-head__count aw-figure">{{ queue.count }}</span>
        </h2>
        <Button
          v-if="primaryReview"
          :as="RouterLink"
          :to="to(primaryReview.link)"
          class="primary-action"
          :label="primaryReview.label"
          icon="aw-icon aw-icon-arrow-right"
          icon-pos="right"
        />
      </div>
      <ul class="callout-rows">
        <li v-for="group in reviewGroups" :key="group.key">
          <RouterLink class="callout-row" :to="to(group.link)">
            <span class="callout-row__title">
              <span class="callout-row__name">{{ group.label }}</span>
              <span v-if="group.counted" class="callout-row__count aw-figure">{{ group.count }}</span>
            </span>
            <span class="callout-row__meta">
              <strong v-if="group.changed">Changed · </strong>{{ ACT_VERB[group.act] ?? group.act }}
            </span>
            <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
            <span v-if="group.titles.length" class="callout-row__titles">
              <span
                v-for="title in group.titles.slice(0, REVIEW_TITLES_SHOWN)"
                :key="title"
                class="callout-row__sub"
                :title="title"
              >{{ title }}</span>
              <span v-if="group.titles.length > REVIEW_TITLES_SHOWN" class="callout-row__more">
                and {{ group.titles.length - REVIEW_TITLES_SHOWN }} more
              </span>
            </span>
          </RouterLink>
        </li>
        <li v-if="reviewUnlisted">
          <RouterLink class="callout-row callout-row--more" :to="to({ destination: 'review' })">
            <span class="callout-row__title">
              <span class="callout-row__more">{{ plural(reviewUnlisted, 'more item') }} on the review page</span>
            </span>
            <span />
            <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
          </RouterLink>
        </li>
      </ul>
    </section>

    <!-- Nothing owed a sign-off: the step the files imply is the one filled button. -->
    <section v-else-if="nextStep" class="next-step" aria-label="Next step">
      <UiStateIcon state="next" />
      <span class="next-step__copy">
        <span class="next-step__label">Next: {{ nextStep.label }}</span>
        <span v-if="nextStep.figures.length" class="next-step__meta">{{ nextStep.figures.join(' · ') }}</span>
      </span>
      <Button
        v-if="nextStep.link"
        :as="RouterLink"
        :to="to(nextStep.link)"
        class="primary-action"
        :label="`Open ${nextStep.label.toLowerCase()}`"
        icon="aw-icon aw-icon-arrow-right"
        icon-pos="right"
      />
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
            <strong :title="row.label">{{ row.label }}</strong>
            <span v-if="row.state === 'next'" class="next-tag">Next</span>
          </span>
          <span class="card-meta">
            {{ row.figures.join(' · ') }}
            <i v-if="row.link" class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
          </span>
        </div>

        <div v-if="row.segments.length" class="bar-wrap">
          <div
            class="bar"
            role="img"
            :aria-label="row.segments.map(s => `${s.count} ${s.word}`).join(', ')"
          >
            <span
              v-for="segment in row.segments"
              :key="segment.key"
              class="segment"
              v-tooltip.top="`${segment.count} ${segment.word}`"
              :data-result="segment.key"
              :data-tone="segment.tone"
              :style="{ flexGrow: segment.count }"
            />
          </div>
          <div class="legend">
            <span v-for="segment in row.segments" :key="segment.key" class="legend-item">
              <span class="dot" :data-result="segment.key" :data-tone="segment.tone" aria-hidden="true" />
              <strong class="aw-figure">{{ segment.count }}</strong>
              <span>{{ segment.word }}</span>
            </span>
          </div>
        </div>
      </component>
    </section>

    <section v-else-if="emptyCriteria.length" class="card empty-criteria" aria-label="Criteria">
      <div class="empty-criteria__copy">
        <strong>No criteria yet</strong>
        <span>Add a matrix or register to define what to assess.</span>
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
          <span class="card-eyebrow"><i class="aw-icon aw-icon-folder-open" aria-hidden="true" /> Sources &amp; prep</span>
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
              <span class="mini-row__label" :title="row.label">{{ row.label }}</span>
              <span v-if="rowText(row)" class="mini-row__meta">{{ rowText(row) }}</span>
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
      <div
        v-if="testingRow"
        class="card stat-card"
        :class="{ 'card--next': testingRow.state === 'next' }"
      >
        <div class="card-head">
          <span class="card-eyebrow">
            <UiStateIcon v-if="testingRow.state" :state="testingRow.state" />
            Testing
            <span v-if="testingRow.state === 'next'" class="next-tag">Next</span>
          </span>
          <button
            v-if="testingRow.create"
            type="button"
            class="add-btn"
            aria-label="Add to Testing"
            @click="offer(testingRow.create, $event)"
          ><i class="aw-icon aw-icon-plus" aria-hidden="true" /></button>
        </div>
        <div v-if="testingStats" class="stat-body">
          <div class="stat-hero">
            <strong class="aw-figure">{{ testingStats.specified }}</strong>
            <span>{{ testingStats.specified === 1 ? 'test specified' : 'tests specified' }}</span>
          </div>
          <div class="testing-metrics">
            <span class="testing-run aw-figure">{{ testingStats.run }} run</span>
            <span class="testing-sep" aria-hidden="true">|</span>
            <span
              class="testing-exc aw-figure"
              :class="{ 'testing-exc--warn': testingStats.exceptions > 0 }"
            >{{ testingStats.exceptions }} {{ testingStats.exceptions === 1 ? 'exception' : 'exceptions' }}</span>
          </div>
          <RouterLink
            v-if="testingStats.waitingEvidence > 0"
            class="stat-badge stat-badge--warn testing-note-link"
            :to="to({ destination: 'doc-tests' })"
          >
            <i class="aw-icon aw-icon-hourglass" aria-hidden="true" />
            <span>{{ testingStats.waitingEvidence }} waiting for evidence</span>
          </RouterLink>
          <RouterLink
            v-if="testingStats.concludedUnrun > 0"
            class="stat-badge testing-note-link"
            :to="to({ destination: 'doc-tests' })"
          >
            <span>{{ testingStats.concludedUnrun }} concluded without run</span>
          </RouterLink>
          <div class="testing-pills">
            <RouterLink
              v-if="!testingStats.hasCounts || testingStats.dataTests > 0"
              class="testing-pill"
              :to="to({ destination: 'data-tests' })"
            >
              <strong v-if="testingStats.hasCounts" class="aw-figure">{{ testingStats.dataTests }}</strong>
              <span>{{ testingStats.hasCounts && testingStats.dataTests === 1 ? 'data test' : 'data tests' }}</span>
              <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
            </RouterLink>
            <RouterLink
              v-if="!testingStats.hasCounts || testingStats.docTests > 0"
              class="testing-pill"
              :to="to({ destination: 'doc-tests' })"
            >
              <strong v-if="testingStats.hasCounts" class="aw-figure">{{ testingStats.docTests }}</strong>
              <span>{{ testingStats.hasCounts && testingStats.docTests === 1 ? 'doc test' : 'doc tests' }}</span>
              <i class="aw-icon aw-icon-arrow-right go" aria-hidden="true" />
            </RouterLink>
          </div>
        </div>
        <p v-else class="stat-empty">
          {{ testingRow.state === 'waiting' ? 'Waiting on criteria' : 'No tests yet' }}
        </p>
      </div>

      <!-- Card 3: Findings & report -->
      <div
        class="card outcomes-card"
        :class="{ 'card--next': findingsRow?.state === 'next' || reportRow?.state === 'next' }"
      >
        <div class="card-head">
          <span class="card-eyebrow"><i class="aw-icon aw-icon-flag" aria-hidden="true" /> Findings &amp; report</span>
        </div>

        <component
          :is="findingsRow?.link && !findingsRow?.create ? RouterLink : 'div'"
          v-if="findingsRow"
          class="outcome-block"
          :class="{ clickable: Boolean(findingsRow.link && !findingsRow.create) }"
          v-bind="findingsRow.link && !findingsRow.create ? { to: to(findingsRow.link) } : {}"
        >
          <div class="outcome-top">
            <div v-if="findingsStats" class="stat-hero">
              <strong class="aw-figure">{{ findingsStats.total }}</strong>
              <span>{{ findingsStats.total === 1 ? 'finding' : 'findings' }}</span>
            </div>
            <template v-else>
              <UiStateIcon v-if="findingsRow.state" :state="findingsRow.state" />
              <span class="mini-row__label muted">Findings</span>
            </template>
            <span v-if="findingsRow.state === 'next'" class="next-tag">Next</span>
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
          <div v-if="findingsStats?.total" class="confirm-progress">
            <div
              class="confirm-bar"
              role="img"
              :aria-label="`${findingsStats.confirmed} of ${findingsStats.total} confirmed`"
            >
              <span :style="{ width: `${(findingsStats.confirmed / findingsStats.total) * 100}%` }" />
            </div>
            <span class="outcome-sub">
              <strong>{{ findingsStats.confirmed }}</strong> of {{ findingsStats.total }} confirmed
            </span>
          </div>
        </component>

        <div class="outcome-divider" />

        <component
          :is="reportRow?.link && !reportRow?.create ? RouterLink : 'div'"
          v-if="reportRow"
          class="mini-row mini-row--stacked"
          :class="{ clickable: Boolean(reportRow.link && !reportRow.create), empty: reportRow.empty, next: reportRow.state === 'next' }"
          v-bind="reportRow.link && !reportRow.create ? { to: to(reportRow.link) } : {}"
        >
          <UiStateIcon v-if="reportRow.state" :state="reportRow.state" class="mini-row__icon" />
          <span class="mini-row__label">{{ reportRow.label }}</span>
          <span v-if="reportText" class="mini-row__meta">{{ reportText }}</span>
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
          <span class="mini-row__meta">{{ otherRow.figures.join(' · ') }}</span>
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
  gap: var(--aw-space-3);
  container-type: inline-size;
  font-variant-numeric: tabular-nums;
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
  flex: 1 1 12rem;
  min-width: 0;
  overflow-wrap: anywhere;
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
  margin: 0.2rem 0 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}
.head-actions {
  display: flex;
  flex-wrap: wrap;
  min-width: 0;
  align-items: center;
  gap: 0.5rem;
}
.head-btn, .chat-pill, .review-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  min-height: var(--aw-control-height);
  padding: 0.25rem 0.625rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink-soft);
  font: inherit;
  font-size: var(--aw-text-sm);
  font-weight: 500;
  text-decoration: none;
  cursor: pointer;
  transition: border-color 0.12s, background-color 0.12s, color 0.12s;
}
.head-btn:hover {
  border-color: var(--aw-border-strong);
  background: var(--aw-raised);
  color: var(--aw-ink-strong);
}
.review-pill {
  border-radius: var(--aw-radius-pill);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.review-pill:hover { border-color: currentColor; }
.review-pill--ok {
  background: var(--aw-ok-soft);
  border: 1px solid var(--aw-ok-line);
  color: var(--aw-ok);
}
.chat-pill {
  min-width: 0;
  max-width: min(14rem, 26cqi);
  color: var(--aw-ink);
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

/* --- Active run banner --------------------------------------------------- */
.run-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.65rem 1rem;
  padding: 0.65rem 1rem;
  border-radius: var(--aw-radius-surface);
  border: 1px solid var(--aw-teal-line);
  background: color-mix(in srgb, var(--aw-teal-soft) 55%, var(--aw-panel));
}
.run-banner--warn {
  border-color: var(--aw-warn-line);
  background: color-mix(in srgb, var(--aw-warn-soft) 55%, var(--aw-panel));
}
.run-banner__main {
  display: flex;
  align-items: center;
  gap: 0.65rem;
  flex: 1 1 16rem;
  min-width: 0;
}
.run-banner__badge {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.2rem 0.55rem;
  border-radius: var(--aw-radius-pill);
  border: 1px solid var(--aw-teal-line);
  background: var(--aw-panel);
  color: var(--aw-teal);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.run-banner--warn .run-banner__badge {
  border-color: var(--aw-warn-line);
  color: var(--aw-warn-ink);
}
.run-banner__copy {
  display: flex;
  flex-direction: column;
  gap: 0.15rem;
  min-width: 0;
}
.run-banner__title {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-sm);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.run-banner__detail {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-xs);
}
.run-banner__progress {
  width: 4.5rem;
  height: 0.38rem;
  accent-color: var(--aw-teal);
}
.run-banner--warn .run-banner__progress {
  accent-color: var(--aw-warn);
}
.run-banner__actions {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  flex: none;
}
.run-banner__icon-btn {
  display: grid;
  place-items: center;
  width: var(--aw-control-height-sm);
  height: var(--aw-control-height-sm);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink-soft);
  cursor: pointer;
  transition: border-color 0.12s, background-color 0.12s, color 0.12s;
}
.run-banner__icon-btn:hover:not(:disabled) {
  border-color: var(--aw-border-strong);
  background: var(--aw-raised);
  color: var(--aw-ink-strong);
}
.run-banner__icon-btn--danger:hover:not(:disabled) {
  border-color: var(--aw-danger);
  color: var(--aw-danger);
}
.run-banner__icon-btn:disabled {
  opacity: 0.45;
  cursor: default;
}
.run-banner__open {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  min-height: var(--aw-control-height-sm);
  padding: 0.2rem 0.65rem;
  border: 1px solid var(--aw-teal-line);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-teal);
  font: inherit;
  font-size: var(--aw-text-xs);
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.12s, background-color 0.12s;
}
.run-banner__open:hover {
  border-color: var(--aw-teal);
  background: var(--aw-teal-soft);
}
.run-banner--warn .run-banner__open {
  border-color: var(--aw-warn-line);
  color: var(--aw-warn-ink);
}
.run-banner--warn .run-banner__open:hover {
  border-color: var(--aw-warn);
  background: var(--aw-warn-soft);
}

/* --- Needs a person callout ---------------------------------------------- */
/* A card like the others, marked by its edge: owed, not alarming. */
.callout {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--aw-border);
  border-left: 3px solid var(--aw-warn);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  box-shadow: var(--aw-shadow-sm);
}
.callout-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem 0.75rem;
}
.callout-head h2 {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  margin: 0;
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-sm);
}
.callout-head h2 > .aw-icon { color: var(--aw-warn); }
.callout-head__count {
  color: var(--aw-muted);
  font-weight: 500;
}

/* The screen's one filled button: the next step. */
.primary-action {
  flex: none;
  text-decoration: none;
}

/* --- Next step (nothing owed a sign-off) --------------------------------- */
.next-step {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.75rem;
  padding: 0.625rem 1rem;
  border: 1px solid var(--aw-border);
  border-left: 3px solid var(--aw-teal);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  box-shadow: var(--aw-shadow-sm);
}
.next-step__copy {
  display: flex;
  flex: 1 1 12rem;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.15rem 0.6rem;
  min-width: 0;
}
.next-step__label {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-sm);
  font-weight: 600;
}
.next-step__meta {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}
.next-tag {
  display: inline-flex;
  align-items: center;
  padding: 0.05rem 0.45rem;
  border: 1px solid var(--aw-teal-line);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-teal-soft);
  color: var(--aw-teal-strong);
  font-size: var(--aw-text-2xs);
  font-weight: 600;
  line-height: 1.4;
}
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
  min-height: var(--aw-control-height-sm);
  padding: 0.2rem 0.4rem;
  margin-inline: -0.4rem;
  border-radius: var(--aw-radius-control);
  color: var(--aw-ink);
  font-size: var(--aw-text-sm);
  text-decoration: none;
}
.callout-row:hover { background: var(--aw-raised); }
.callout-row__titles {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  gap: 0.05rem;
  min-width: 0;
  padding-bottom: 0.15rem;
}
.callout-row__more {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 400;
}
.callout-row__title {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  min-width: 0;
  font-weight: 500;
}
.callout-row__name {
  flex: none;
  font-weight: 600;
}
.callout-row__count {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.35rem;
  padding: 0.05rem 0.4rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-warn-soft);
  color: var(--aw-warn-ink);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.callout-row__sub {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-xs);
  font-weight: 400;
}
.callout-row__meta { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.callout-row__meta strong { color: var(--aw-warn-ink); font-weight: 600; }

/* --- Shared cards -------------------------------------------------------- */
.card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 0.5rem;
  padding: 0.75rem 1rem;
  box-shadow: var(--aw-shadow-sm);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  color: inherit;
  text-decoration: none;
  transition: border-color 0.14s, background-color 0.14s;
}
.card.clickable:hover {
  border-color: var(--aw-teal-600);
  background: color-mix(in srgb, var(--aw-panel) 88%, var(--aw-teal-soft));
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
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-sm);
  font-weight: 600;
}
.card-eyebrow > i { color: var(--aw-muted); }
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
  grid-template-columns: minmax(0, 1fr);
  gap: 0.75rem;
}
.criteria-grid--multi {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 22rem), 1fr));
}
.bar-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.bar {
  display: flex;
  gap: 2px;
  height: 0.625rem;
  border-radius: var(--aw-radius-pill);
  overflow: hidden;
  background: var(--aw-raised);
}
.segment {
  min-width: 3px;
  transition: opacity 0.12s;
}
.bar:has(.segment:hover) .segment:not(:hover) { opacity: 0.65; }
.segment[data-tone='ok'], .dot[data-tone='ok'] { background: var(--aw-ok); }
.segment[data-tone='warn'], .dot[data-tone='warn'] { background: var(--aw-warn); }
.segment[data-tone='danger'], .dot[data-tone='danger'] { background: var(--aw-danger); }
.segment[data-tone='muted'], .dot[data-tone='muted'] { background: var(--aw-muted); }
.segment[data-tone='track'], .dot[data-tone='track'] { background: var(--aw-border-strong); }

/* A missing control and an ineffective one both need attention. */
.segment[data-result='no_control'], .dot[data-result='no_control'] {
  background-image: repeating-linear-gradient(120deg, transparent 0 3px, color-mix(in srgb, var(--aw-panel) 60%, transparent) 3px 5px);
}

.legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem 1rem;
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
  width: 0.5rem;
  height: 0.5rem;
  border-radius: var(--aw-radius-pill);
  flex: none;
}

.empty-criteria {
  flex-direction: row;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  border-style: dashed;
  border-color: var(--aw-border-strong);
  box-shadow: none;
  background: var(--aw-panel-wash);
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
  min-height: var(--aw-control-height);
  padding: 0.25rem 0.7rem;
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
  grid-template-columns: minmax(18rem, 1.45fr) minmax(0, 1fr) minmax(0, 1.15fr);
  gap: var(--aw-space-3);
}

.mini-rows {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0;
}
.mini-row {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  min-height: var(--aw-control-height-sm);
  padding: 0.2rem 0.4rem;
  margin-inline: -0.4rem;
  border-radius: var(--aw-radius-control);
  color: var(--aw-ink);
  font-size: var(--aw-text-sm);
  text-decoration: none;
}
.mini-row.clickable:hover, .outcome-block.clickable:hover { background: var(--aw-teal-soft); }
.clickable:hover .go, .callout-row:hover .go { color: var(--aw-teal); }
.mini-row.empty .mini-row__label { color: var(--aw-muted); }
.mini-row.next .mini-row__label { font-weight: 600; }
.mini-row__icon { flex: none; }
.mini-row__label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* The report's note is a reason, not a figure: it reads on its own line. */
.mini-row--stacked { flex-wrap: wrap; row-gap: 0; }
.mini-row--stacked .mini-row__meta {
  order: 1;
  flex-basis: 100%;
  padding-left: calc(var(--aw-text-sm) + 0.45rem);
  text-align: left;
}
.mini-row__meta {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  text-align: right;
}

/* --- Stat card (Testing) ------------------------------------------------- */
.stat-body {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.5rem;
  padding-top: 0.25rem;
}
.stat-hero {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.4rem;
  line-height: 1.1;
}
.stat-hero strong {
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-2xl);
  font-weight: var(--aw-weight-title);
  letter-spacing: -0.04em;
  overflow-wrap: anywhere;
}
.stat-hero span {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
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
.testing-metrics {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  font-size: var(--aw-text-xs);
  color: var(--aw-ink-soft);
}
.testing-run {
  color: var(--aw-ink-strong);
  font-weight: 600;
}
.testing-sep {
  color: var(--aw-border-strong);
}
.testing-exc {
  font-weight: 600;
  color: var(--aw-muted);
}
.testing-exc--warn {
  color: var(--aw-warn-ink);
}
.testing-note-link {
  gap: 0.3rem;
  text-decoration: none;
}
.testing-note-link:hover {
  filter: brightness(0.96);
}
.testing-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  margin-top: 0.15rem;
}
.testing-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.22rem 0.55rem;
  border: 1px solid var(--aw-border-strong);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-canvas);
  color: var(--aw-ink);
  font-size: var(--aw-text-xs);
  font-weight: 500;
  text-decoration: none;
}
.testing-pill strong {
  color: var(--aw-ink-strong);
  font-weight: 600;
}
.testing-pill .go {
  font-size: var(--aw-text-2xs);
  color: var(--aw-muted);
}
.testing-pill:hover {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
  color: var(--aw-teal-strong);
}
.testing-pill:hover strong,
.testing-pill:hover .go {
  color: var(--aw-teal-strong);
}
.stat-empty {
  margin: 0.25rem 0 0;
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
}

/* --- Outcomes card (Findings & Report) ----------------------------------- */
.outcomes-card { gap: 0.5rem; }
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
.outcome-top {
  display: flex;
  align-items: center;
  gap: 0.45rem;
}
.outcome-sub {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
}
.outcome-sub strong { color: var(--aw-ink); font-weight: 600; }
.confirm-progress {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  margin-top: 0.2rem;
}
.confirm-bar {
  height: 0.375rem;
  border-radius: var(--aw-radius-pill);
  background: var(--aw-raised);
  overflow: hidden;
}
.confirm-bar > span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--aw-ok);
}
.outcome-divider {
  height: 1px;
  background: var(--aw-border);
  margin-top: auto;
}

/* --- Shared micro controls ----------------------------------------------- */
.go {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  flex: none;
}
.muted { color: var(--aw-muted); }
.grow { flex: 1; }
.add-btn {
  display: inline-grid;
  place-items: center;
  width: var(--aw-control-height-sm);
  height: var(--aw-control-height-sm);
  padding: 0;
  border: 0;
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
  color: var(--aw-teal);
  cursor: pointer;
  flex: none;
}
.add-btn:hover {
  background: var(--aw-teal-soft);
  color: var(--aw-teal-strong);
}

@media (max-height: 50rem) {
  .card { padding-block: 0.625rem; }
  .callout { padding-block: 0.5rem; }
  .callout-row { min-height: 1.625rem; }
}

@container (max-width: 47rem) {
  .workstream-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .compact-card { grid-column: 1 / -1; }
  .mini-rows { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 1.5rem; }
  .chat-pill { max-width: 14rem; }
}
@container (max-width: 38rem) {
  .mini-rows { display: flex; }
  .callout-row { grid-template-columns: minmax(0, 1fr) auto; gap: 0.15rem 0.5rem; padding-block: 0.35rem; }
  .callout-row .go { grid-column: 2; grid-row: 1 / 3; }
  .callout-row__meta { grid-column: 1; }
  .callout-row__titles { grid-column: 1; }
  .primary-action { width: 100%; }
}
@container (max-width: 29rem) {
  .workstream-grid { grid-template-columns: minmax(0, 1fr); }
  .card, .callout { padding-inline: 0.75rem; }
  .criteria-card .card-head { flex-wrap: wrap; gap: 0.25rem; }
  .card-meta { white-space: normal; }
  .chat-pill { max-width: 100%; }
  .mini-row__meta { max-width: 48%; }
}
</style>
