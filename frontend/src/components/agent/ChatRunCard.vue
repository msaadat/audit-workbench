<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Tag from 'primevue/tag'

import { api } from '../../api'
import { useAgentRun } from '../../composables/useAgentRun'
import type { AgentDecision, AgentInteraction, AgentRun, AssistantRunProjection } from '../../types'
import AgentApprovalCard from './AgentApprovalCard.vue'
import AgentBlockerCard from './AgentBlockerCard.vue'
import AgentInteractionCard from './AgentInteractionCard.vue'
import AgentNarration from './AgentNarration.vue'

// showAttention: pending interactions/approvals normally render as their own
// transcript items; only a foreign run card (another chat's active run, not
// projected into this transcript) shows them inline.
const props = defineProps<{
  workspaceId: string
  projection: AssistantRunProjection
  showAttention?: boolean
  /** Suppresses AgentNarration when PlanSteps already shows the same stages. */
  hideNarration?: boolean
  /** Suppresses the header action controls when TurnActivity owns them on its bar. */
  hideControls?: boolean
}>()
const emit = defineEmits<{ changed: []; command: [string] }>()
const agent = useAgentRun(props.workspaceId)
// The plan — stages, units, the error each one stopped on — belongs to the left
// rail, which shows it without a click. What is left here is the receipt: one
// strip of identity and status plus the blockers that still need answering.
const run = ref<AgentRun | null>(null)
const busy = ref(false)
const clock = ref(Date.now())
let clockTimer: number | undefined
// A request waiting on another run. The projection fills the card from the run
// it waits behind, so judged by status alone it drew that run's spinner, live
// border and Pause/Stop buttons — up to five sets of them for one paused run —
// and read as a request already underway.
const queued = computed(() => props.projection.queued_command ?? null)
const waitingOnPausedRun = computed(
  () => queued.value?.state === 'queued' && queued.value.waiting_on_status === 'paused',
)
const canResend = computed(() => queued.value?.state === 'not_run' && Boolean(queued.value.resend_text))
const active = computed(() => !queued.value && ['queued','interpreting','executing','awaiting_approval','awaiting_input','verifying','paused','interrupted'].includes(props.projection.status))
const working = computed(() => !queued.value && ['queued','interpreting','executing','verifying'].includes(props.projection.status))
function duration(value: number | null | undefined) {
  if (value == null) return ''
  const seconds = Math.max(0, Math.floor(value / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  const remainder = seconds % 60
  return remainder ? `${minutes}m ${remainder}s` : `${minutes}m`
}
const runElapsedMs = computed(() => {
  if (props.projection.duration_ms != null && !active.value) return props.projection.duration_ms
  const started = props.projection.started ? Date.parse(props.projection.started) : NaN
  return Number.isFinite(started) ? clock.value - started : null
})
// Status, counts and elapsed on one line. While the run is working the phase
// and its timer are stated directly above the card, so repeating them here just
// gave the same wait two labels and two clocks.
const hasStatusTag = computed(
  () => props.projection.status === 'failed' || props.projection.status === 'completed_with_failures',
)
const subline = computed(() => {
  const label = props.projection.status_label || props.projection.status.replaceAll('_', ' ')
  const parts = hasStatusTag.value ? [] : [label]
  const activity = (props.projection.current_activity || '').trim()
  if (!working.value && activity && activity !== props.projection.status.replaceAll('_', ' ')) {
    parts.push(activity)
  }
  const counts = props.projection.task_counts
  // The status label already carries the verb, so the counts are just counts.
  if (counts.total) parts.push(`${counts.completed}/${counts.total}`)
  if (counts.failed) parts.push(`${counts.failed} failed`)
  if (!working.value && runElapsedMs.value != null) parts.push(duration(runElapsedMs.value))
  return parts.filter(Boolean).join(' · ')
})
// A blocker is already stated in full on the run's closing message; the card
// repeats only the ones the auditor can still act on.
const blockers = computed(() => props.projection.blockers ?? [])
const openBlockers = computed(() => blockers.value.filter(item => item.severity !== 'review'))

// Any finished run that named remaining outcomes can be continued, and both
// failure statuses can be retried. `completed_with_failures` means the run
// committed real work and some units did not settle, so continuing it picks up
// only the remainder.
const canContinue = computed(
  () => !active.value && (props.projection.next_outcomes?.length ?? 0) > 0,
)
const canRetry = computed(
  () => ['failed', 'completed_with_failures'].includes(props.projection.status),
)

function syncClock() {
  if (active.value && !clockTimer) {
    clockTimer = window.setInterval(() => { clock.value = Date.now() }, 1000)
  } else if (!active.value && clockTimer) {
    window.clearInterval(clockTimer)
    clockTimer = undefined
  }
}
onMounted(syncClock)
watch(active, syncClock)
onUnmounted(() => { if (clockTimer) window.clearInterval(clockTimer) })

// The full record is fetched only for a run owned by another chat, whose
// attention items are not projected here.
const needsDetail = computed(() => props.showAttention === true)
async function load() {
  run.value = await api.get<AgentRun>(`/api/workspaces/${props.workspaceId}/agent/runs/${props.projection.run_id}`)
}
// The projection updates with every chat refresh; keep the detail in step so
// attention items remain current.
watch(
  () => [needsDetail.value, props.projection.status, props.projection.activity_revision ?? 0, props.projection.task_counts.completed, props.projection.task_counts.failed, props.projection.pending_attention].join(':'),
  () => { if (needsDetail.value) void load().catch(() => undefined) },
  { immediate: true },
)
function resend() {
  if (queued.value?.resend_text) emit('command', queued.value.resend_text)
}
async function control(action: 'pause'|'resume'|'cancel') {
  busy.value = true
  try { await api.post(`/api/workspaces/${props.workspaceId}/agent/runs/${props.projection.run_id}/${action}`); await load(); emit('changed') }
  finally { busy.value = false }
}
// A retry with nothing new to say repeats the ask that already failed. The
// field is where the auditor says what should be different — "every template
// section must contain text" — which reaches the worker as a declared source
// rather than as a prompt patched in on the side.
const retryPromptOpen = ref(false)
const retryInstruction = ref('')
function openRetryPrompt() {
  retryInstruction.value = ''
  retryPromptOpen.value = true
}
async function retryRun() {
  busy.value = true
  try {
    const instruction = retryInstruction.value.trim()
    const retried = await api.post<AgentRun>(
      `/api/workspaces/${props.workspaceId}/agent/runs/${props.projection.run_id}/retry`,
      instruction ? { instruction } : {},
    )
    retryPromptOpen.value = false
    retryInstruction.value = ''
    await agent.openRun(retried.id)
    emit('changed')
  } finally { busy.value = false }
}
async function continueAudit() {
  busy.value = true
  try {
    const next = await api.post<AgentRun>(`/api/workspaces/${props.workspaceId}/agent/runs/${props.projection.run_id}/continue`)
    await agent.openRun(next.id)
    emit('changed')
  } finally { busy.value = false }
}
async function decide(approvalId: string, decisions: AgentDecision[]) {
  busy.value = true
  try { await api.post(`/api/workspaces/${props.workspaceId}/agent/runs/${props.projection.run_id}/approvals/${approvalId}`, { decisions }); await load(); emit('changed') }
  finally { busy.value = false }
}
async function respond(interaction: AgentInteraction, response: Record<string, unknown>) {
  busy.value = true
  try { await api.post(`/api/workspaces/${props.workspaceId}/agent/runs/${props.projection.run_id}/interactions/${interaction.id}/respond`, response); await load(); emit('changed') }
  finally { busy.value = false }
}
</script>

<template>
  <article class="run-card" :class="{ attention: projection.pending_attention, live: active }">
    <!-- One row: identity, one status line, icon controls. Everything else the
         card used to restate is already in the narration above it. -->
    <div class="head-row">
      <span class="run-head">
        <span class="icon" :class="{ waiting: queued }"><i :class="queued ? (queued.state === 'not_run' ? 'aw-icon aw-icon-ban' : 'aw-icon aw-icon-clock') : active ? 'aw-icon aw-icon-spin aw-icon-loader-circle' : 'aw-icon aw-icon-sparkles'" /></span>
        <span class="identity">
          <strong>{{ projection.title }}</strong>
          <small>{{ subline }}</small>
        </span>
      </span>
      <Tag v-if="projection.status === 'failed'" :value="projection.status_label" severity="danger" />
      <Tag v-else-if="projection.status === 'completed_with_failures'" :value="projection.status_label" severity="warn" />
      <Tag v-else-if="projection.pending_attention" value="Needs you" severity="warn" />
      <template v-if="!hideControls">
        <!-- A queued request owns no run, so its only controls are the two that
             change its own fate: resume the paused run it waits behind, or send
             it again once it can no longer run. -->
        <button v-if="waitingOnPausedRun" type="button" class="retry-go" :disabled="busy" @click="control('resume')">Resume that run</button>
        <button v-else-if="canResend" type="button" class="retry-go" :disabled="busy" @click="resend">Send again</button>
        <template v-else-if="active">
          <button v-if="!['paused','interrupted'].includes(projection.status)" class="control" :disabled="busy" title="Pause" aria-label="Pause the run" @click="control('pause')"><i class="aw-icon aw-icon-pause" /></button>
          <button v-else class="control" :disabled="busy" title="Resume" aria-label="Resume the run" @click="control('resume')"><i class="aw-icon aw-icon-play" /></button>
          <button class="control danger" :disabled="busy" title="Stop" aria-label="Stop the run" @click="control('cancel')"><i class="aw-icon aw-icon-circle-stop" /></button>
        </template>
        <!-- Continue is offered first wherever the run named what is left: it
             resumes only the remainder, where retry replays the whole command. -->
        <button v-else-if="canContinue" class="control" :disabled="busy" title="Continue" aria-label="Continue the audit" @click="continueAudit"><i class="aw-icon aw-icon-arrow-right" /></button>
        <button v-else-if="canRetry" class="control" :disabled="busy" title="Retry" aria-label="Retry the run" @click="openRetryPrompt"><i class="aw-icon aw-icon-refresh-cw" /></button>
      </template>
    </div>

    <!-- Optional, and skippable in one click: most retries have nothing to add,
         and the ones that do are the ones a person already knows the fix for. -->
    <form v-if="retryPromptOpen" class="retry-prompt" @submit.prevent="retryRun">
      <label :for="`retry-${projection.run_id}`">Retry instruction (optional)</label>
      <input
        :id="`retry-${projection.run_id}`"
        v-model="retryInstruction"
        type="text"
        maxlength="2000"
        placeholder="What to change on retry…"
        :disabled="busy"
      >
      <span class="retry-actions">
        <button type="submit" class="retry-go" :disabled="busy">Retry</button>
        <button type="button" class="retry-cancel" :disabled="busy" @click="retryPromptOpen = false">Cancel</button>
      </span>
    </form>

    <!-- The steps, kept. The live activity strip and the streaming checklist
         both replace themselves as a stage settles, so without this the only
         durable record of a run was its opening and closing lines. -->
    <AgentNarration
      v-if="!showAttention && !hideNarration && projection.narration?.length"
      :entries="projection.narration"
      :active="active"
    />

    <details v-if="!showAttention && projection.tool_trace?.length" class="run-trace">
      <summary>{{ projection.tool_trace.length }} step{{ projection.tool_trace.length === 1 ? '' : 's' }}</summary>
      <div v-for="(step, index) in projection.tool_trace" :key="index" class="run-trace-row" :class="{ failed: !step.ok }">
        <i :class="step.ok ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-x'" />
        <span>{{ step.label || step.tool }}</span>
        <small v-if="step.duration_ms != null" class="aw-figure">{{ step.duration_ms < 1000 ? `${Math.round(step.duration_ms)}ms` : `${(step.duration_ms / 1000).toFixed(1)}s` }}</small>
      </div>
    </details>

    <!-- A run owned by another chat has neither its narration nor its closing
         message projected here, so its card carries the one-line result. -->
    <p v-if="showAttention && projection.summary_line" class="summary-line">{{ projection.summary_line }}</p>

    <div v-if="openBlockers.length" class="blockers">
      <AgentBlockerCard v-for="item in openBlockers" :key="item.unit_id" :blocker="item" :busy="busy" @command="emit('command', $event)" />
    </div>

    <div v-if="needsDetail && run" class="run-detail">
      <template v-if="showAttention">
        <AgentApprovalCard v-for="approval in run.approvals.filter(item => item.status === 'pending')" :key="approval.id" :approval="approval" :busy="busy" @decide="decide(approval.id, $event)" />
        <AgentInteractionCard v-for="interaction in (run.interactions ?? []).filter(item => item.status === 'pending')" :key="interaction.id" :interaction="interaction" :busy="busy" :workspaceId="workspaceId" :runId="run.id" @respond="respond(interaction, $event)" />
      </template>
    </div>
  </article>
</template>

<style scoped>
.run-card{border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-canvas);overflow:hidden}
.run-card.attention{border-color:var(--aw-warn)}
.run-card.live{border-color:var(--aw-teal)}
.head-row{display:flex;align-items:center;gap:.3rem;padding:.35rem .45rem}
.run-head{display:flex;align-items:center;gap:.45rem;flex:1;min-width:0;padding:.1rem;text-align:left;color:inherit}
.icon{display:grid;place-items:center;width:1.4rem;height:1.4rem;flex:0 0 auto;border-radius:var(--aw-radius-control);background:var(--aw-teal-soft);color:var(--aw-teal);font-size:var(--aw-text-2xs)}
.icon.waiting{background:var(--aw-raised);color:var(--aw-muted)}
.identity{display:grid;gap:.05rem;min-width:0;flex:1}
.identity strong,.identity small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.identity strong{font-size:var(--aw-text-xs);font-weight:500}
.identity small,.summary-line{font-size:var(--aw-text-2xs);color:var(--aw-muted)}
.summary-line{margin:0;padding:0 .55rem .45rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.run-detail{padding:.6rem;border-top:1px solid var(--aw-border);background:var(--aw-panel)}
.blockers{display:grid;gap:.4rem;padding:0 .55rem .5rem}
.retry-prompt{display:grid;gap:.35rem;padding:0 .55rem .55rem}
.retry-prompt label{font-size:var(--aw-text-2xs);color:var(--aw-muted)}
.retry-prompt input{width:100%;padding:.3rem .4rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-panel);color:inherit;font:inherit;font-size:var(--aw-text-xs)}
.retry-actions{display:flex;gap:.35rem}
.retry-go,.retry-cancel{padding:.25rem .6rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:transparent;color:inherit;font-size:var(--aw-text-2xs);cursor:pointer}
.retry-go{border-color:var(--aw-teal);color:var(--aw-teal)}
.retry-go:disabled,.retry-cancel:disabled{opacity:.4;cursor:default}
.control{display:grid;place-items:center;width:1.5rem;height:1.5rem;flex:0 0 auto;border:0;border-radius:var(--aw-radius-control);background:transparent;color:var(--aw-muted);cursor:pointer}
.control:hover:not(:disabled){background:var(--aw-raised);color:inherit}
.control:disabled{opacity:.4;cursor:default}
.control.danger:hover:not(:disabled){color:var(--aw-danger)}
.control i{font-size:var(--aw-text-xs)}
.head-row :deep(.p-tag){flex:0 0 auto;padding:.1rem .35rem;font-size:var(--aw-text-2xs)}
.run-trace{padding:0 .55rem .45rem;font-size:var(--aw-text-xs);color:var(--aw-muted)}
.run-trace summary{cursor:pointer}
.run-trace-row{display:flex;align-items:baseline;gap:.35rem;padding:.1rem .25rem}
.run-trace-row.failed>i{color:var(--aw-danger)}
.run-trace-row span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.run-trace-row small{flex:none;color:var(--aw-muted);font-size:var(--aw-text-2xs)}

/* Wide: the card is a row of the thread, not a strip in a sidecar. */
@container thread (min-width: 44rem) {
  .head-row { gap: .5rem; padding: .55rem .75rem; }
  .icon { width: 1.75rem; height: 1.75rem; font-size: var(--aw-text-xs); }
  .identity strong { font-size: var(--aw-text-sm); }
  .identity small, .summary-line { font-size: var(--aw-text-xs); }
  .summary-line { padding: 0 .75rem .55rem; }
  .run-detail { padding: .9rem 1rem; }
  .blockers, .retry-prompt { padding-inline: .75rem; }
  .run-trace { padding: 0 .75rem .55rem; font-size: var(--aw-text-sm); }
  .run-trace-row small { font-size: var(--aw-text-xs); }
  .retry-go, .retry-cancel { font-size: var(--aw-text-xs); }
}
</style>
