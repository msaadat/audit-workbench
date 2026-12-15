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

// Collapsed by default — including while a run is active — so the compact bar
// and progress line stay out of the way until the user clicks to inspect
// stages. Pending approvals and questions render outside TurnActivity
// (`turn.attention`), except for a foreign run whose attention cards live
// inside the body.
const opened = ref<boolean | null>(null)
watch(active, value => { if (!value) opened.value = null })
const defaultOpen = computed(() => Boolean(primary.value?.foreign && attention.value))
const open = computed(() => opened.value ?? defaultOpen.value)

function shouldRenderRunCard(run: AssistantRunProjection) {
  if (run.run_id !== primary.value?.run_id) return true
  if (run.foreign || run.queued_command || active.value) return true
  if (stepCount.value === 0 || !barOwnsControls.value) return true
  if (run.tool_trace?.length) return true
  return (run.blockers ?? []).some(item => item.severity !== 'review')
}

// Quick controls for the primary run live directly on the TurnActivity bar so
// Pause, Stop, Continue, and Retry stay one click away even when folded.
const controlBusy = ref(false)
const controlError = ref('')
const workingNow = computed(() => Boolean((props.working || primary.value?.foreign) && active.value && !attention.value
  && !['paused', 'interrupted', 'awaiting_input', 'awaiting_approval'].includes(primary.value?.status ?? '')))
// Subscribe only in the live turn. A child workflow can stream progress
// through its parent, but its raw draft must never become the chat reply.
const stream = computed(() => {
  if (!workingNow.value) return null
  if (props.stream !== undefined) return props.stream
  const value = agent.state.stream
  if (!value || !props.turn.runs.some(r => r.run_id === value.runId || r.children?.includes(value.runId))) return null
  if (props.working?.conversational && value.runId === props.working.run_id) return null
  return value.text
})
const progress = computed(() => {
  if (!workingNow.value) return null
  if (props.progress !== undefined) return props.progress
  const value = agent.state.progress
  return value && props.turn.runs.some(r => r.run_id === value.runId || r.children?.includes(value.runId)) ? value.items : null
})
const retryPromptOpen = ref(false)
const retryInstruction = ref('')
const barOwnsControls = computed(() => Boolean(
  primary.value && !primary.value.queued_command && primary.value.foreign !== true,
))
const primaryActive = computed(() => Boolean(
  barOwnsControls.value && primary.value && !TERMINAL_STATUSES.includes(primary.value.status),
))
const primaryCanContinue = computed(() => Boolean(
  barOwnsControls.value && !primaryActive.value && (primary.value?.next_outcomes?.length ?? 0) > 0,
))
const primaryCanRetry = computed(() => Boolean(
  barOwnsControls.value && !primaryActive.value
  && ['failed', 'completed_with_failures'].includes(primary.value?.status ?? ''),
))
async function controlPrimary(action: 'pause' | 'resume' | 'cancel') {
  if (!primary.value || controlBusy.value) return
  controlError.value = ''
  controlBusy.value = true
  try {
    const id = primary.value.run_id
    await api.post(`/api/workspaces/${props.workspaceId}/agent/runs/${id}/${action}`)
    if (action === 'resume') await agent.openRun(id)
    emit('changed')
  } catch (error) {
    controlError.value = error instanceof Error ? error.message : String(error)
  } finally { controlBusy.value = false }
}
async function continuePrimary() {
  if (!primary.value || controlBusy.value) return
  controlError.value = ''
  controlBusy.value = true
  try {
    const next = await api.post<AgentRun>(`/api/workspaces/${props.workspaceId}/agent/runs/${primary.value.run_id}/continue`)
    await agent.openRun(next.id)
    emit('changed')
  } catch (error) {
    controlError.value = error instanceof Error ? error.message : String(error)
  } finally { controlBusy.value = false }
}
function openRetryPrompt() {
  retryInstruction.value = ''
  retryPromptOpen.value = true
}
async function retryPrimary() {
  if (!primary.value || controlBusy.value) return
  controlError.value = ''
  controlBusy.value = true
  try {
    const instruction = retryInstruction.value.trim()
    const retried = await api.post<AgentRun>(
      `/api/workspaces/${props.workspaceId}/agent/runs/${primary.value.run_id}/retry`,
      instruction ? { instruction } : {},
    )
    retryPromptOpen.value = false
    retryInstruction.value = ''
    await agent.openRun(retried.id)
    emit('changed')
  } catch (error) {
    controlError.value = error instanceof Error ? error.message : String(error)
  } finally { controlBusy.value = false }
}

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
    if (!run || (!open.value && !workingNow.value) || agent.state.run?.id === run.run_id) return ''
    return [run.run_id, run.status, run.activity_revision ?? 0, run.task_counts.completed].join(':')
  },
  async (key, _, cleanup) => {
    if (!key) return
    let stale = false
    cleanup(() => { stale = true })
    const runId = key.split(':')[0]
    try {
      const result = typeof agent.fetchRun === 'function'
        ? await agent.fetchRun(runId, key)
        : await api.get<AgentRun>(`/api/workspaces/${props.workspaceId}/agent/runs/${runId}`)
      if (!stale) fetched.value = result
    }
    catch { /* the next change retries */ }
  },
  { immediate: true },
)
const plan = computed(() => record.value?.execution_plan ?? null)
const stepCount = computed(() => plan.value?.steps.length ?? 0)
const calls = computed(() => props.turn.runs.reduce((n, r) => n + (r.tool_trace?.length ?? 0), 0))
const settledCount = computed(() => (plan.value?.steps ?? []).filter(step => ['done', 'skipped'].includes(step.status)).length)

// A clock of its own, so the elapsed time moves without the run emitting.
const now = ref(Date.now())
let timer: number | undefined
watch(workingNow, value => {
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
const reads = computed(() => {
  const docs = new Set<string>()
  const artifacts = new Set<string>()
  let contextCards = 0
  for (const item of props.turn.activity) {
    if (item.type !== 'context') continue
    contextCards += 1
    for (const doc of item.context.documents ?? []) docs.add(doc.document_id || doc.name)
    for (const art of item.context.artifacts ?? []) artifacts.add(art.ref || art.name)
  }
  return docs.size + artifacts.size || contextCards
})

/** The folded line: how it ended, and what it took. */
const summary = computed(() => {
  const run = primary.value
  const parts = [run?.status_label || (run?.status ?? '').replaceAll('_', ' ') || 'Done']
  // From the projection alone: the plan is fetched only once the block is
  // open, and a line that changed as it opened would read as a different turn.
  const planned = run?.plan_steps
  if (planned?.count) parts.push(plural(planned.count, planned.source === 'agent' ? 'step' : 'stage'))
  else if (props.turn.runs.length > 1) parts.push(plural(props.turn.runs.length, 'run'))
  if (!active.value && duration.value) parts.push(duration.value)
  if (calls.value) parts.push(plural(calls.value, 'tool call') + (calls.value >= 30 ? ' shown' : ''))
  if (reads.value) parts.push(`${plural(reads.value, 'source')} read`)
  return parts.join(' · ')
})
const liveActivityLabel = computed(() => {
  const act = record.value?.activity
  if (!act?.label) return ''
  const parts = [act.label]
  if (act.total != null && act.total > 0 && act.current != null) parts.push(`(${act.current}/${act.total})`)
  return parts.join(' ')
})
const activity = computed(() => {
  if (!workingNow.value) return summary.value
  return liveActivityLabel.value || props.working?.current_activity || primary.value?.current_activity || 'Working'
})
const icon = computed(() => workingNow.value
  ? 'aw-icon aw-icon-spin aw-icon-loader-circle'
  : failed.value ? 'aw-icon aw-icon-circle-x'
    : attention.value || active.value ? 'aw-icon aw-icon-circle-pause'
      : primary.value?.status === 'cancelled' ? 'aw-icon aw-icon-circle-stop' : 'aw-icon aw-icon-circle-check')
</script>

<template>
  <section class="turn-activity" :class="{ active, failed, attention, open }">
    <div class="bar-row">
      <button type="button" class="bar" :aria-expanded="open" @click="opened = !open">
        <i :class="icon" aria-hidden="true" />
        <span class="title" :title="activity">{{ activity }}</span>
        <span v-if="workingNow && duration" class="clock aw-figure">{{ duration }}</span>
        <i class="chevron aw-icon" :class="open ? 'aw-icon-chevron-up' : 'aw-icon-chevron-down'" aria-hidden="true" />
      </button>
      <div v-if="barOwnsControls && (primaryActive || primaryCanContinue || primaryCanRetry)" class="bar-controls">
        <template v-if="primaryActive">
          <button
            v-if="!['paused','interrupted','awaiting_input','awaiting_approval'].includes(primary?.status ?? '')"
            type="button" class="bar-control" :disabled="controlBusy" title="Pause" aria-label="Pause the run"
            @click="controlPrimary('pause')"
          ><i class="aw-icon aw-icon-pause" /></button>
          <button
            v-else-if="['paused','interrupted'].includes(primary?.status ?? '')"
            type="button" class="bar-control" :disabled="controlBusy" title="Resume" aria-label="Resume the run"
            @click="controlPrimary('resume')"
          ><i class="aw-icon aw-icon-play" /></button>
          <button
            type="button" class="bar-control danger" :disabled="controlBusy" title="Stop" aria-label="Stop the run"
            @click="controlPrimary('cancel')"
          ><i class="aw-icon aw-icon-circle-stop" /></button>
        </template>
        <button
          v-else-if="primaryCanContinue"
          type="button" class="bar-control" :disabled="controlBusy" title="Continue" aria-label="Continue the audit"
          @click="continuePrimary"
        ><i class="aw-icon aw-icon-arrow-right" /></button>
        <button
          v-else-if="primaryCanRetry"
          type="button" class="bar-control" :disabled="controlBusy" title="Retry" aria-label="Retry the run"
          @click="openRetryPrompt"
        ><i class="aw-icon aw-icon-refresh-cw" /></button>
      </div>
    </div>

    <div v-if="workingNow && (stepCount || calls || reads)" class="progress-line aw-figure">
      <template v-if="stepCount">
        <progress :value="settledCount" :max="stepCount" aria-label="Plan progress" />
        <span>{{ settledCount }}/{{ stepCount }} {{ plan?.source === 'graph' ? 'stages' : 'steps' }} settled</span>
      </template>
      <span v-if="calls">{{ plural(calls, 'tool call') }}{{ calls >= 30 ? ' shown' : '' }}</span>
      <span v-if="reads">{{ plural(reads, 'source') }} read</span>
    </div>
    <p v-if="controlError" class="control-error" role="alert">{{ controlError }}</p>
    <form v-if="retryPromptOpen" class="retry-prompt" @submit.prevent="retryPrimary">
      <label :for="`turn-retry-${primary?.run_id}`">Retry instruction (optional)</label>
      <input
        :id="`turn-retry-${primary?.run_id}`"
        v-model="retryInstruction"
        type="text"
        maxlength="2000"
        placeholder="What to change on retry…"
        :disabled="controlBusy"
      >
      <span class="retry-actions">
        <button type="submit" class="retry-go" :disabled="controlBusy">Retry</button>
        <button type="button" class="retry-cancel" :disabled="controlBusy" @click="retryPromptOpen = false">Cancel</button>
      </span>
    </form>

    <div v-if="open" class="body">
      <!-- The bar already says what it is doing; this adds only what the bar
           cannot: the text streaming in, and progress through a batch. -->
      <AgentThinking
        v-if="workingNow && working && (stream || progress?.length)"
        inline
        :label="working.current_activity"
        :startedAt="working.activity?.model_started_at ?? working.activity?.started_at ?? working.started"
        :stream="stream"
        :progress="progress"
      />
      <PlanSteps v-if="stepCount" :plan="plan" :resetKey="primary?.run_id" />
      <p v-if="plan?.reused_summary" class="quiet"><i class="aw-icon aw-icon-history" /> {{ plan.reused_summary }}.</p>

      <div v-for="run in turn.runs.filter(shouldRenderRunCard)" :key="run.id" :class="{ 'loop-child': childIds.has(run.run_id) }">
        <ChatRunCard
          :workspaceId="workspaceId"
          :projection="run"
          :showAttention="run.foreign === true"
          :hideNarration="run.run_id === primary?.run_id && stepCount > 0"
          :hideControls="run.run_id === primary?.run_id && barOwnsControls"
          @changed="emit('changed')"
          @command="emit('command', $event)"
        />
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
.progress-line { display:flex; flex-wrap:wrap; align-items:center; gap:.25rem .65rem; padding:0 .75rem .55rem; color:var(--aw-muted); font-size:var(--aw-text-xs); }
.progress-line progress { width:4rem; height:.38rem; accent-color:var(--aw-teal); }
.progress-line span { white-space:nowrap; }
.control-error { margin: .5rem .7rem; color: var(--aw-danger); }
.turn-activity { grid-template-columns: minmax(0,1fr); transition: border-color .18s; }
.turn-activity .body { min-width: 0; }
@media (prefers-reduced-motion: no-preference) {
  .body { animation: reveal .16s ease-out; }
  @keyframes reveal { from { opacity: 0; transform: translateY(-3px); } }
}
.turn-activity { display: grid; width: 100%; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-panel); font-size: var(--aw-text-sm); }
.turn-activity.active { border-color: var(--aw-teal-line); }
.turn-activity.attention { border-color: var(--aw-warn-line); }
.bar-row { display: flex; align-items: center; min-width: 0; }
.bar { display: flex; align-items: center; gap: .45rem; flex: 1; min-width: 0; padding: .45rem .65rem; border: 0; background: none; color: var(--aw-ink-soft); font: inherit; text-align: left; cursor: pointer; }
.bar > i:first-child { color: var(--aw-ok); font-size: var(--aw-text-xs); }
.active .bar > i:first-child { color: var(--aw-teal); }
.failed .bar > i:first-child { color: var(--aw-danger); }
.attention .bar > i:first-child { color: var(--aw-warn); }
.title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.active .title { color: var(--aw-ink); }
.clock { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.chevron { color: var(--aw-muted); font-size: var(--aw-text-2xs); }
.bar-controls { display: flex; align-items: center; gap: .15rem; padding-right: .4rem; flex: 0 0 auto; }
.bar-control { display: grid; place-items: center; width: 1.5rem; height: 1.5rem; border: 0; border-radius: var(--aw-radius-control); background: transparent; color: var(--aw-muted); cursor: pointer; }
.bar-control:hover:not(:disabled) { background: var(--aw-raised); color: inherit; }
.bar-control:disabled { opacity: .4; cursor: default; }
.bar-control.danger:hover:not(:disabled) { color: var(--aw-danger); }
.bar-control i { font-size: var(--aw-text-xs); }
.retry-prompt { display: grid; gap: .35rem; padding: .45rem .65rem .55rem; border-top: 1px solid var(--aw-raised); }
.retry-prompt label { font-size: var(--aw-text-2xs); color: var(--aw-muted); }
.retry-prompt input { width: 100%; padding: .3rem .4rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: var(--aw-canvas); color: inherit; font: inherit; font-size: var(--aw-text-xs); }
.retry-actions { display: flex; gap: .35rem; }
.retry-go, .retry-cancel { padding: .25rem .6rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); background: transparent; color: inherit; font-size: var(--aw-text-2xs); cursor: pointer; }
.retry-go { border-color: var(--aw-teal); color: var(--aw-teal); }
.retry-go:disabled, .retry-cancel:disabled { opacity: .4; cursor: default; }
.body { display: grid; gap: .5rem; padding: .1rem .65rem .65rem; border-top: 1px solid var(--aw-raised); }
.quiet { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.5; }
.said { color: var(--aw-ink-soft); font-size: var(--aw-text-xs); }
.loop-child { padding-left: .9rem; border-left: 2px solid var(--aw-border); }
</style>
