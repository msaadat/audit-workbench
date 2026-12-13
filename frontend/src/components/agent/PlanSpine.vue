<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { api } from '../../api'
import { useAgentRun } from '../../composables/useAgentRun'
import { useAssistantChat } from '../../composables/useAssistantChat'
import type { AgentRun, ExecutionPlan, ExecutionStep } from '../../types'
import AgentActionList from './AgentActionList.vue'
import AgentTaskList from './AgentTaskList.vue'
import PlanSteps from './PlanSteps.vue'
import { capabilityClause } from './capabilityLabels'
import { isReplyTurn } from './replyTurn'
import { plural } from '../../format'

/**
 * The run's capability graph, at the pace it is being worked.
 *
 * This is the real plan, not a progress bar. It draws the run's
 * `execution_plan`, one shape with two producers: a workflow's stages, which
 * the runtime materialized from the dependency closure, or the agent's own
 * checklist (`update_plan`), where every step that started work shows the
 * ledger's status and the stages of the runs it started.
 *
 * The plan shown is the one the open conversation asked for. The agent store
 * holds a single workspace-wide run, so reading the rail from it meant every
 * chat showed whichever run happened to be newest — switching chats left the
 * previous chat's plan standing next to the wrong transcript. The run is
 * resolved from the active chat instead, and the live record is used whenever
 * that is the run the agent store is streaming, so liveness costs nothing.
 *
 * The rail is also the only place the stage-by-stage detail lives. The
 * transcript used to carry a second, expandable copy of the same graph, which
 * meant the plan was stated twice on one screen and the reading order of the
 * conversation was broken by a control that unfolded a wall of unit rows.
 *
 * Not every run has a graph. Action and intake runs, and a workflow run whose
 * route is still being decided, get a plain statement of what is happening
 * instead of an empty timeline — followed by whatever list of work that engine
 * does keep.
 */

const props = defineProps<{
  workspaceId: string
  overlay?: boolean
  /**
   * Drawn as one of the panel's rail cards rather than as a rail of its own:
   * no heading of its own, and the padding of the column it sits in.
   */
  card?: boolean
}>()
const agent = useAgentRun(props.workspaceId)
const chats = useAssistantChat(props.workspaceId)

const ACTIVE_STATUSES = new Set([
  'queued', 'interpreting', 'executing', 'awaiting_approval',
  'awaiting_input', 'verifying', 'paused', 'interrupted',
])

// The chat's own runs, newest first. A run still working outranks a newer one
// that has already ended: that is the one the auditor is watching.
// A reply turn of the chat's agent has no plan, and showing one for it put a
// "Choosing next steps" card beside a question that was only being answered.
const target = computed(() => {
  const runs = (chats.state.chat?.runs ?? []).filter(item => !isReplyTurn(item))
  return runs.find(item => ACTIVE_STATUSES.has(item.status)) ?? runs[0] ?? null
})

// A run the agent store is not streaming has to be fetched, and refetched when
// the chat projection says it moved on. Chat refreshes are already driven by
// the run's own events, so this stays in step without a second subscription.
const fetched = ref<AgentRun | null>(null)
watch(
  () => {
    const item = target.value
    if (!item || agent.state.run?.id === item.run_id) return ''
    return [item.run_id, item.status, item.activity_revision ?? 0,
      item.task_counts.completed, item.task_counts.failed].join(':')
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
    catch { /* transient — the next chat refresh retries */ }
  },
  { immediate: true },
)

const run = computed<AgentRun | null>(() => {
  const runId = target.value?.run_id
  if (!runId) return null
  if (agent.state.run?.id === runId) return agent.state.run
  return fetched.value?.id === runId ? fetched.value : null
})
const workflow = computed(() => run.value?.workflow ?? null)
// One shape for both producers: a workflow's stages, or the agent's own
// checklist with the ledger deciding every step that started work.
const plan = computed<ExecutionPlan | null>(() => run.value?.execution_plan ?? null)
const steps = computed<ExecutionStep[]>(() => plan.value?.steps ?? [])

const warnings = computed(() => run.value?.warnings ?? [])

// Runs without a capability graph still have work worth listing: the action
// engine keeps typed actions, and older/plan-based runs keep staged tasks.
const actions = computed(() => run.value?.actions ?? [])
const planStages = computed(() => (run.value?.plan?.stages ?? []).filter(stage => stage.tasks.length))

const reused = computed(() => {
  const ids = plan.value?.reused ?? []
  return ids.length ? capabilityClause(ids) : ''
})

/**
 * What to say when there is no capability graph to draw. Every branch names
 * something true about the run rather than falling through to a blank rail.
 */
const note = computed(() => {
  const value = run.value
  if (!value) {
    return target.value
      ? { title: 'Loading the plan', detail: 'Fetching the run this chat started.' }
      : { title: 'No run yet', detail: 'Ask the agent to start, and its plan appears here.' }
  }
  if (value.engine === 'intake') {
    return { title: 'Importing files', detail: 'Staging and importing files.' }
  }
  // The agent has no stages of its own: what it did is the actions listed
  // below and the runs it started, each with its own card in the chat. A line
  // about "selecting the next stage" described a stage graph it does not have,
  // and stood unchanged after the turn had finished.
  if (value.engine === 'agent') {
    const started = value.children?.length ?? 0
    return started
      ? { title: `Started ${plural(started, 'run')}`, detail: 'Each run’s stages are on its card in the chat.' }
      : null
  }
  if (workflow.value && !steps.value.length) {
    return { title: 'Up to date', detail: 'Nothing needs to run.' }
  }
  return { title: 'No plan yet', detail: 'Waiting for plan.' }
})
</script>

<template>
  <!-- As a rail card, nothing to plan is no card: "No plan yet" beside a chat
       that only asked questions read as a job that had not started. -->
  <aside v-if="!card || target" class="plan-spine" :class="{ overlay, card }">
    <!-- As a rail card it names the run it is the plan for, and how many
         stages that run has — the count is here because this is what holds
         the stages. -->
    <header v-if="card">
      <h3 class="aw-label">Plan<template v-if="target?.title"> · {{ target.title }}</template></h3>
      <span v-if="steps.length" class="count aw-figure">{{ plural(steps.length, plan?.source === 'agent' ? 'step' : 'stage') }}</span>
    </header>
    <p v-else class="rail-label">Plan</p>

    <PlanSteps v-if="steps.length" :plan="plan" :resetKey="run?.id" />

    <template v-else>
      <div v-if="note" class="spine-note">
        <strong>{{ note.title }}</strong>
        <p>{{ note.detail }}</p>
      </div>
      <!-- A run with no graph still has to say what it did, and this rail is now
           the only place that detail lives. -->
      <div v-if="actions.length || planStages.length" class="fallback-list">
        <AgentActionList v-if="actions.length" :actions="actions" :runStatus="run?.status" />
        <AgentTaskList v-else :stages="planStages" :runStatus="run?.status" :runError="run?.error" />
      </div>
    </template>

    <details v-if="warnings.length" class="warnings">
      <summary>{{ plural(warnings.length, 'warning') }}</summary>
      <ul><li v-for="warning in warnings" :key="warning">{{ warning }}</li></ul>
    </details>

    <!-- Why the agent skipped work is as much a part of the plan as what it ran. -->
    <p v-if="reused" class="reused"><i class="aw-icon aw-icon-history" /> Reused {{ reused }}.</p>
  </aside>
</template>

<style scoped>
.plan-spine.card { padding: .5rem .625rem; border: 0; background: none; }
.plan-spine {
  display: flex;
  flex-direction: column;
  margin-top: 0.9rem;
  padding-top: 0.9rem;
  border-top: 1px solid var(--aw-border);
}
.rail-label {
  margin: 0 0.15rem 0.6rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 700;
}

.spine-note {
  padding: 0.6rem 0.65rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
}
.spine-note strong { display: block; font-size: var(--aw-text-sm); }
.spine-note p { margin: 0.2rem 0 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.4; }
.fallback-list { margin-top: 0.6rem; font-size: var(--aw-text-xs); }

.warnings { margin: 0.7rem 0.15rem 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.warnings summary { cursor: pointer; }
.warnings ul { margin: 0.25rem 0 0; padding-left: 1rem; line-height: 1.4; }

.reused {
  display: flex;
  gap: 0.35rem;
  margin: 0.7rem 0.15rem 0;
  padding-top: 0.6rem;
  border-top: 1px solid var(--aw-border);
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  line-height: 1.4;
}
.reused i { padding-top: 0.15rem; font-size: var(--aw-text-2xs); }

.plan-spine.overlay{width:100%;min-height:auto;max-height:70vh;margin-top:0;padding-top:0;border-top:0}
</style>
