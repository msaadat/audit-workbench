<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { api } from '../../api'
import { TERMINAL_STATUSES, useAgentRun } from '../../composables/useAgentRun'
import type { AgentRun, AssistantRunProjection } from '../../types'
import { plural } from '../../format'
import MarkdownView from '../MarkdownView.vue'
import AgentContextCard from './AgentContextCard.vue'
import AgentThinking from './AgentThinking.vue'
import ChatRunCard from './ChatRunCard.vue'
import PlanSteps from './PlanSteps.vue'
import type { ChatTurn } from './chatTurns'

/**
 * Everything a turn did to produce its answer, in one block that changes in
 * place.
 *
 * While the turn works it is open: what it is doing now and for how long,
 * the plan with its steps flipping as they settle, and each run's controls.
 * Once it settles it folds to one line — the outcome, how many steps, how
 * long, what it read — and opens again on a click, so the account is a click
 * away and never in the way. It replaces the run card, the narration, the
 * context cards and the thinking line that each used to append to the
 * transcript and stay there, so a finished chat read as a log of
 * "now working on" sentences above its own result.
 */
const props = defineProps<{
  workspaceId: string
  turn: ChatTurn
  /** The run of this turn that is working now, if any. */
  working: AssistantRunProjection | null
  stream?: string | null
  progress?: Array<{ label: string; state: string }> | null
}>()
const emit = defineEmits<{ changed: []; command: [string] }>()
const agent = useAgentRun(props.workspaceId)

const childIds = computed(() => new Set(props.turn.runs.flatMap(run => run.children ?? [])))
/** The run the turn is about: the first that no other run of the turn started. */
const primary = computed(() => props.turn.runs.find(run => !childIds.value.has(run.run_id)) ?? props.turn.runs[0] ?? null)
const active = computed(() => props.turn.runs.some(run => !TERMINAL_STATUSES.includes(run.status) && !run.queued_command))
const failed = computed(() => props.turn.runs.some(run => ['failed', 'completed_with_failures'].includes(run.status)))
const attention = computed(() => props.turn.runs.some(run => run.pending_attention))

// Open while it works; one line once it settles, unless the reader opened it.
const opened = ref<boolean | null>(null)
watch(active, value => { if (!value) opened.value = null })
const open = computed(() => opened.value ?? (active.value || attention.value))

// The plan comes with the run record; the chat's projection does not carry
// it. A run the agent store is streaming is already live here.
const fetched = ref<AgentRun | null>(null)
const record = computed<AgentRun | null>(() => {
  const id = primary.value?.run_id
  if (!id) return null
  if (agent.state.run?.id === id) return agent.state.run
  return fetched.value?.id === id ? fetched.value : null
})
watch(
  () => {
    const run = primary.value
    if (!run || !open.value || agent.state.run?.id === run.run_id) return ''
    return [run.run_id, run.status, run.activity_revision ?? 0, run.task_counts.completed].join(':')
  },
  async key => {
    if (!key) return
    try { fetched.value = await api.get<AgentRun>(`/api/workspaces/${props.workspaceId}/agent/runs/${key.split(':')[0]}`) }
    catch { /* the next change retries */ }
  },
  { immediate: true },
)
const plan = computed(() => record.value?.execution_plan ?? null)
const stepCount = computed(() => plan.value?.steps.length ?? 0)

// A clock of its own, so the elapsed time moves without the run emitting.
const now = ref(Date.now())
let timer: number | undefined
watch(active, value => {
  window.clearInterval(timer)
  if (value) timer = window.setInterval(() => { now.value = Date.now() }, 1000)
}, { immediate: true })
onBeforeUnmount(() => window.clearInterval(timer))

function formatDuration(ms: number | null | undefined) {
  if (ms == null || !Number.isFinite(ms)) return ''
  const seconds = Math.max(0, Math.round(ms / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  return seconds % 60 ? `${minutes}m ${seconds % 60}s` : `${minutes}m`
}
const duration = computed(() => {
  const run = primary.value
  if (!run) return ''
  if (!active.value) return formatDuration(run.duration_ms)
  const started = run.started ? Date.parse(run.started) : NaN
  return Number.isFinite(started) ? formatDuration(now.value - started) : ''
})
const reads = computed(() => props.turn.activity.filter(item => item.type === 'context').length)

/** The folded line: how it ended, and what it took. */
const summary = computed(() => {
  const run = primary.value
  const parts = [run?.status_label || (run?.status ?? '').replaceAll('_', ' ') || 'Done']
  // From the projection alone: the plan is fetched only once the block is
  // open, and a line that changed as it opened would read as a different turn.
  const planned = run?.plan_steps
  if (planned?.count) parts.push(plural(planned.count, planned.source === 'agent' ? 'step' : 'stage'))
  else if (props.turn.runs.length > 1) parts.push(plural(props.turn.runs.length, 'run'))
  if (duration.value) parts.push(duration.value)
  if (reads.value) parts.push(`${plural(reads.value, 'source')} read`)
  return parts.join(' · ')
})
const icon = computed(() => active.value
  ? 'aw-icon aw-icon-spin aw-icon-loader-circle'
  : failed.value ? 'aw-icon aw-icon-circle-x'
    : attention.value ? 'aw-icon aw-icon-circle-pause' : 'aw-icon aw-icon-circle-check')
</script>

<template>
  <section class="turn-activity" :class="{ active, failed, attention, open }">
    <button type="button" class="bar" :aria-expanded="open" @click="opened = !open">
      <i :class="icon" aria-hidden="true" />
      <span class="title">{{ active ? (working?.current_activity || 'Working') : summary }}</span>
      <span v-if="active && duration" class="clock aw-figure">{{ duration }}</span>
      <i class="chevron aw-icon" :class="open ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
    </button>

    <div v-if="open" class="body">
      <!-- The bar already says what it is doing; this adds only what the bar
           cannot: the text streaming in, and progress through a batch. -->
      <AgentThinking
        v-if="working && (stream || progress?.length)"
        inline
        :label="working.current_activity"
        :startedAt="working.activity?.model_started_at ?? working.activity?.started_at ?? working.started"
        :stream="stream"
        :progress="progress"
      />
      <PlanSteps v-if="stepCount" :plan="plan" :resetKey="primary?.run_id" />
      <p v-if="plan?.reused_summary" class="quiet"><i class="aw-icon aw-icon-history" /> {{ plan.reused_summary }}.</p>

      <div v-for="run in turn.runs" :key="run.id" :class="{ 'loop-child': childIds.has(run.run_id) }">
        <ChatRunCard :workspaceId="workspaceId" :projection="run" :showAttention="run.foreign === true" @changed="emit('changed')" @command="emit('command', $event)" />
      </div>

      <template v-for="item in turn.activity" :key="item.id">
        <AgentContextCard v-if="item.type === 'context'" :context="item.context" />
        <p v-else-if="item.type === 'milestone'" class="quiet">{{ (item.milestone.headline.split('—')[0].trim() || item.milestone.capability) }}: nothing to report.</p>
        <MarkdownView v-else-if="item.type === 'message'" class="said" :markdown="item.content" linkRefs />
      </template>
    </div>
  </section>
</template>

<style scoped>
.turn-activity { display: grid; width: 100%; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); font-size: var(--aw-text-sm); }
.turn-activity.active { border-color: var(--aw-teal-line); }
.turn-activity.attention { border-color: var(--aw-warn-line); }
.bar { display: flex; align-items: center; gap: .45rem; width: 100%; padding: .45rem .65rem; border: 0; background: none; color: var(--aw-ink-soft); font: inherit; text-align: left; cursor: pointer; }
.bar > i:first-child { color: var(--aw-ok); font-size: var(--aw-text-xs); }
.active .bar > i:first-child { color: var(--aw-teal); }
.failed .bar > i:first-child { color: var(--aw-danger); }
.attention .bar > i:first-child { color: var(--aw-warn); }
.title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.active .title { color: var(--aw-ink); }
.clock { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.body { display: grid; gap: .5rem; padding: .1rem .65rem .65rem; border-top: 1px solid var(--aw-raised); }
.quiet { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.5; }
.said { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.loop-child { padding-left: .9rem; border-left: 2px solid var(--aw-border); }
</style>
