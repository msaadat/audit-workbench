<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Button from 'primevue/button'

import { TERMINAL_STATUSES, useAgentRun } from '../../composables/useAgentRun'
import type { AgentDecision, AssistantApprovalProjection, AssistantChat, AssistantChatMessage, AssistantInteractionProjection, AssistantMilestoneProjection, AssistantRunProjection, AssistantStep, AssistantSuggestion, AuditDocument, EvidenceRef } from '../../types'
import EvidenceAnchorDialog from '../EvidenceAnchorDialog.vue'
import MarkdownView from '../MarkdownView.vue'
import AgentApprovalCard from './AgentApprovalCard.vue'
import AgentInteractionCard from './AgentInteractionCard.vue'
import AgentMilestoneCard from './AgentMilestoneCard.vue'
import AgentThinking from './AgentThinking.vue'
import ChatArtifactCard from './ChatArtifactCard.vue'
import ChatAnswer from './ChatAnswer.vue'
import TurnActivity from './TurnActivity.vue'
import { groupTurns, receiptLine } from './chatTurns'
import type { ChatTurn } from './chatTurns'
import { isReplyTurn } from './replyTurn'
import { plural } from '../../format'

const props = defineProps<{ workspaceId: string; chat: AssistantChat; documents: AuditDocument[]; actionBusy?: boolean; busy?: boolean; needsSources?: boolean; hideNextSteps?: boolean }>()
const emit = defineEmits<{
  shortcut: [string, string]
  command: [string]
  suggestion: [AssistantSuggestion]
  retry: [AssistantChatMessage]
  changed: []
  import: []
  respond: [string, AssistantInteractionProjection['interaction'], Record<string, unknown>]
  decide: [string, AssistantApprovalProjection['approval'], AgentDecision[]]
  feedback: [string]
}>()
const agent = useAgentRun(props.workspaceId)
const scroller = ref<HTMLElement | null>(null)
const inner = ref<HTMLElement | null>(null)
const anchor = ref<EvidenceRef | null>(null)
const anchorOpen = ref(false)
// Transcript covers stored messages, run projections, and the optimistic
// pending message, so it is the single source of truth for emptiness.
// A foreign run is appended for visibility only; a chat with nothing of its own
// is still empty, and should still offer somewhere to start.
const empty = computed(() => props.chat.transcript.every(item => item.type === 'run' && item.foreign === true))

// "Stick to bottom" tracks the user's own scrolling: any content growth
// (new items, run cards updating in place, artifacts rendering) keeps the
// view pinned unless the user has scrolled up to read history.
const stick = ref(true)
let observer: ResizeObserver | null = null
function nearBottom() {
  const node = scroller.value
  return !node || node.scrollHeight - node.scrollTop - node.clientHeight < 100
}
function onScroll() { stick.value = nearBottom() }
function scrollBottom() { nextTick(() => { if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight }) }
onMounted(() => {
  scrollBottom()
  if (inner.value && 'ResizeObserver' in window) {
    observer = new ResizeObserver(() => { if (stick.value) scrollBottom() })
    observer.observe(inner.value)
  }
})
onBeforeUnmount(() => { observer?.disconnect(); observer = null })
watch(() => props.chat.id, () => { stick.value = true; scrollBottom() })
watch(() => props.chat.transcript.length, () => { if (stick.value) scrollBottom() })

type TranscriptItem = AssistantChat['transcript'][number]
function isRun(item: TranscriptItem): item is AssistantRunProjection { return item.type === 'run' }

/**
 * A milestone that found nothing is a sentence, not a card.
 *
 * `Fieldwork complete — Completed all 0 scheduled tests` appeared five times
 * across one chat's four runs, each as a headline, a metrics list and a link,
 * for a stage that did nothing. Every metric zero and no highlights means the
 * stage ran and had nothing to report, which is one line of prose.
 */
function isEmptyMilestone(item: AssistantMilestoneProjection): boolean {
  const milestone = item.milestone
  if (milestone.highlights?.length) return false
  if (milestone.status === 'completed_with_issues' || milestone.status === 'needs_review') return false
  const metrics = milestone.metrics ?? []
  if (!metrics.length) return true
  return metrics.every(metric => {
    const value = metric.value
    if (value === null || value === undefined || value === false) return true
    if (typeof value === 'number') return value === 0
    return String(value).trim() === '' || String(value).trim() === '0'
  })
}

/**
 * The transcript as turns (`chatTurns.ts`): the message, one activity block,
 * what is owed and delivered, and the answer.
 */
const turns = computed(() => groupTurns(props.chat.transcript, { isReply: asReply, isEmptyMilestone }))
function turnOf(run: AssistantRunProjection): ChatTurn | null {
  return turns.value.find(turn => turn.runs.some(item => item.run_id === run.run_id)) ?? null
}
/** The working run, where it belongs to this turn's block. */
function workingIn(turn: ChatTurn): AssistantRunProjection | null {
  const run = working.value
  return run && turn.runs.some(item => item.run_id === run.run_id) ? run : null
}
// Narrower than the card's notion of "active": a run that is paused, waiting on
// the auditor, or interrupted is not working, and animating a phase line for it
// claims progress that isn't happening.
const WORKING_RUN_STATUSES = new Set(['queued', 'interpreting', 'executing', 'verifying'])
function isRunWorking(item: AssistantRunProjection) { return WORKING_RUN_STATUSES.has(item.status) }
// What the agent is doing right now belongs after everything it has already
// said. Rendering it at the run's own anchor stranded a live, ticking phase
// line above a growing column of milestones, so the one part of the transcript
// still changing sat furthest from where the reader was looking.
const working = computed<AssistantRunProjection | null>(() => {
  for (let index = props.chat.transcript.length - 1; index >= 0; index -= 1) {
    const item = props.chat.transcript[index]
    if (isRun(item) && !item.foreign && isRunWorking(item)) return item
  }
  return null
})
// Live model text belongs to the run this transcript is showing (or a child
// run driven by the watched loop), and only while that run is the one working.
const liveStream = computed(() => {
  const stream = agent.state.stream
  if (!stream || !working.value) return null
  const activeRunId = working.value.run_id
  return (
    stream.runId === activeRunId
    || agent.state.run?.id === activeRunId
    || Boolean(agent.state.run?.children?.includes(activeRunId))
  ) ? stream.text : null
})
/**
 * A turn of the chat's own agent that has, so far, only read.
 *
 * It is a reply being written, not a job, so it is drawn as one: its steps
 * and its answer in an assistant bubble, with no run card. The card appears
 * the moment the turn starts a run or takes an action, and stays for one
 * that ends owing something (a question, an approval, a blocker).
 */
function asReply(item: AssistantRunProjection): boolean {
  return Boolean(item.reply_only || (isReplyTurn(item) && isRunWorking(item)))
}
// Any working turn of the chat's agent writes its answer into a reply bubble.
// One that has acted also has a card above, which carries its steps, so the
// bubble shows only the answer; one that has not is the reply alone.
const replyTurn = computed<AssistantRunProjection | null>(() => {
  const item = working.value
  return item && item.conversational ? item : null
})
const liveReply = computed(() => {
  const stream = agent.state.stream
  const turn = replyTurn.value
  if (!stream || !turn) return ''
  return stream.runId === turn.run_id || agent.state.run?.id === turn.run_id ? stream.reply : ''
})
// The stream is dropped when the run settles, a moment before the refresh that
// brings the saved reply lands; holding the last text keeps the bubble from
// blinking back to "Thinking" in between.
const heldReply = ref<{ runId: string; text: string } | null>(null)
watch(liveReply, (text) => {
  if (text && replyTurn.value) heldReply.value = { runId: replyTurn.value.run_id, text }
})
const replyText = computed(() => {
  const turn = replyTurn.value
  if (!turn) return ''
  return liveReply.value || (heldReply.value?.runId === turn.run_id ? heldReply.value.text : '')
})
// Same attribution rule as liveStream: a structured progress read belongs to
// the run this transcript is showing, and only while that run is the one
// working.
const liveProgress = computed(() => {
  const progress = agent.state.progress
  if (!progress || !working.value) return null
  const activeRunId = working.value.run_id
  return (
    progress.runId === activeRunId
    || agent.state.run?.id === activeRunId
    || Boolean(agent.state.run?.children?.includes(activeRunId))
  ) ? progress.items : null
})
// What this engagement still needs is already computed deterministically for
// the empty-chat starting state; the same facts are worth repeating once a
// command finishes and nothing is left waiting on the auditor — that is
// exactly when "what's next" is a real question again. A run still active, or
// one that settled with something still needing a decision (an approval, a
// blocker), answers that question on its own, so the nudge stays out of its way.
const canOfferNextStep = computed(() => {
  // With nothing imported, every suggestion would be for work that cannot run.
  if (props.hideNextSteps || empty.value || props.busy || props.needsSources) return false
  const unresolved = props.chat.runs.some(
    item => !TERMINAL_STATUSES.includes(item.status) || item.pending_attention,
  )
  if (unresolved) return false
  return (props.chat.suggestions?.length ?? 0) > 0 || (props.chat.guided_workflows?.length ?? 0) > 0
})
// The word pool follows what the user actually asked for; the trailing pending
// message is the request currently in flight.
const pendingIntent = computed(() => {
  for (let index = props.chat.transcript.length - 1; index >= 0; index -= 1) {
    const item = props.chat.transcript[index]
    if (item.type === 'message' && item.role === 'user') {
      return (item.requested_intent === 'ask' || item.requested_intent === 'act') ? item.requested_intent : 'auto'
    }
  }
  return 'auto'
})
function openCitation(value: NonNullable<AssistantChatMessage['citations']>[number]) { anchor.value = value; anchorOpen.value = true }
function documentTitle(id: string) {
  // The file as it arrived, not the slug intake derived from it.
  const found = props.documents.find(item => item.id === id)
  return found?.source || found?.title || 'Unavailable document'
}
function stepMeta(step: AssistantStep): string {
  const parts: string[] = []
  if (step.summary && step.summary !== 'Done') parts.push(step.summary)
  if (step.duration_ms != null) {
    parts.push(step.duration_ms < 1000 ? `${Math.round(step.duration_ms)}ms` : `${(step.duration_ms / 1000).toFixed(1)}s`)
  }
  return parts.join(' · ')
}
function messageTime(value: string) {
  const time = new Date(value)
  return Number.isNaN(time.getTime()) ? undefined : time.toLocaleString()
}
</script>

<template>
  <div ref="scroller" class="transcript" @scroll.passive="onScroll">
    <div ref="inner" class="transcript-inner">
    <!-- Nothing imported yet: every suggestion and workflow below would need
         source material to run, so the console offers the one step that has to
         come first. Same action, icon and framing the audit file's onboarding had
         onboarding card, so the two surfaces agree on what step one is. -->
    <div v-if="empty && needsSources" class="empty-state">
      <span class="empty-icon"><i class="aw-icon aw-icon-folder-open" /></span>
      <strong>Import engagement files</strong>
      <p>Drop files or choose a folder to import data tables and documents.</p>
      <Button label="Import files" icon="aw-icon aw-icon-upload" @click="emit('import')" />
    </div>

    <div v-else-if="empty" class="empty-state">
      <span class="empty-icon"><i class="aw-icon aw-icon-sparkles" /></span>
      <strong>What should we work on?</strong>
      <p>Ask a question or pick a next step.</p>
      <section class="empty-section">
        <div v-if="chat.suggestions?.length" class="suggestions">
          <button v-for="item in chat.suggestions" :key="item.capability || item.label" class="suggestion" :class="{ owed: item.source === 'review' }" @click="emit('suggestion', item)">
            <strong><i v-if="item.source === 'review'" class="aw-icon aw-icon-clipboard-check" aria-hidden="true" /> {{ item.label }}</strong>
            <small v-if="item.reason">{{ item.reason }}</small>
          </button>
        </div>
        <small v-else class="empty-section-note"> </small>
      </section>
      <section v-if="chat.guided_workflows.length" class="empty-section">
        <span class="empty-section-title">Guided workflows</span>
        <div class="shortcuts">
          <Button v-for="workflow in chat.guided_workflows" :key="workflow.command" :label="workflow.label" size="small" severity="secondary" outlined @click="emit('shortcut', workflow.label, workflow.command)" />
        </div>
      </section>
    </div>

    <section v-for="turn in turns" :key="turn.id" class="turn">
      <div v-if="turn.message" class="message user" :class="[turn.message.kind, turn.message.state]">
        <div class="bubble" :title="messageTime(turn.message.created_at)">
          <i v-if="turn.message.state === 'pending'" class="aw-icon aw-icon-spin aw-icon-loader-circle" />
          <p>{{ turn.message.content }}</p>
        </div>
        <Button v-if="turn.message.state === 'failed'" label="Retry" icon="aw-icon aw-icon-refresh-cw" text size="small" @click="emit('retry', turn.message)" />
      </div>

      <!-- What the turn did, in one block: live while it works, a line once
           it settles. A turn that only read has none: its steps ride on the
           reply. -->
      <TurnActivity
        v-if="turn.runs.length || turn.activity.length"
        :workspaceId="workspaceId"
        :turn="turn"
        :working="workingIn(turn)"
        :stream="workingIn(turn) && !(replyTurn && replyText && workingIn(turn)?.run_id === replyTurn.run_id) ? liveStream : null"
        :progress="workingIn(turn) ? liveProgress : null"
        @changed="emit('changed')"
        @command="emit('command', $event)"
      />

      <p v-for="item in turn.receipts" :key="item.id" class="receipt">
        <i class="aw-icon aw-icon-check" aria-hidden="true" /> {{ receiptLine(item) }}
      </p>
      <AgentMilestoneCard v-for="item in turn.milestones" :key="item.id" :milestone="item.milestone" />
      <template v-for="item in turn.attention" :key="item.id">
        <AgentInteractionCard v-if="item.type === 'interaction'" :interaction="item.interaction" :busy="actionBusy ?? false" :workspaceId="workspaceId" :runId="item.run_id" @respond="emit('respond', item.run_id, item.interaction, $event)" @feedback="emit('feedback', $event)" />
        <AgentApprovalCard v-else :approval="item.approval" :busy="actionBusy ?? false" :runId="item.run_id" @decide="emit('decide', item.run_id, item.approval, $event)" @feedback="emit('feedback', $event)" />
      </template>

      <div v-for="item in turn.answers" :key="item.id" class="message" :class="[item.role, item.kind, item.state]">
        <div class="bubble" :title="messageTime(item.created_at)">
          <i v-if="item.state === 'pending'" class="aw-icon aw-icon-spin aw-icon-loader-circle" />
          <i v-else-if="item.kind === 'error'" class="aw-icon aw-icon-triangle-alert" />
          <ChatAnswer
            v-if="item.role === 'assistant' && item.kind === 'text'"
            :workspaceId="workspaceId"
            :content="item.content"
            :artifactIds="item.artifact_ids ?? []"
            :artifacts="chat.artifacts"
            :documents="documents"
          />
          <p v-else>{{ item.content }}</p>
        </div>
        <Button v-if="item.state === 'failed' && item.role === 'user'" label="Retry" icon="aw-icon aw-icon-refresh-cw" text size="small" @click="emit('retry', item)" />
        <details v-if="item.tool_trace?.length" class="trace">
          <summary>{{ plural(item.tool_trace.length, 'step') }}</summary>
          <div v-for="(step,index) in item.tool_trace" :key="index" class="trace-row" :class="{ failed: !step.ok }">
            <i :class="step.ok ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-x'" />
            <span class="trace-label">{{ step.label || step.tool }}</span>
            <small v-if="stepMeta(step)" class="trace-meta aw-figure">{{ stepMeta(step) }}</small>
          </div>
        </details>
        <div v-if="item.document_manifest?.trimmed" class="warning"><i class="aw-icon aw-icon-triangle-alert" /> Attached document text was trimmed to fit.</div>
        <div v-if="item.citations?.length" class="citations">
          <Button v-for="citation in item.citations" :key="citation.id" :label="`${documentTitle(citation.source_id)} · p. ${citation.page}`" icon="aw-icon aw-icon-link" size="small" severity="secondary" outlined :disabled="citation.available === false || !documents.some(doc => doc.id === citation.source_id)" @click="openCitation(citation)" />
        </div>
        <template v-if="item.role !== 'assistant' || item.kind !== 'text'">
          <template v-for="artifactId in item.artifact_ids" :key="artifactId">
            <ChatArtifactCard v-if="chat.artifacts[artifactId]" :workspaceId="workspaceId" :artifact="chat.artifacts[artifactId]" />
          </template>
        </template>
      </div>
    </section>

    <!-- Timed from the model call when there is one, so a long provider round
         trip is what the counter actually reflects. Once TurnActivity owns the
         turn (acted or planned), this bubble appears only for the streaming
         answer itself so steps and spinners are never drawn twice. -->
    <div v-if="replyTurn && (asReply(replyTurn) || replyText)" class="message assistant">
      <div class="bubble typing live-turn">
        <div v-if="asReply(replyTurn) && replyTurn.tool_trace?.length" class="live-steps">
          <div v-for="(step, index) in replyTurn.tool_trace" :key="index" class="trace-row" :class="{ failed: !step.ok }">
            <i :class="step.ok ? 'aw-icon aw-icon-check' : 'aw-icon aw-icon-x'" />
            <span class="trace-label">{{ step.label || step.tool }}</span>
            <small v-if="stepMeta(step)" class="trace-meta aw-figure">{{ stepMeta(step) }}</small>
          </div>
        </div>
        <MarkdownView v-if="replyText" class="bubble-markdown" :markdown="replyText" linkRefs :documents="documents" />
        <AgentThinking
          v-else-if="asReply(replyTurn)"
          :label="replyTurn.current_activity"
          :startedAt="replyTurn.activity?.model_started_at ?? replyTurn.activity?.started_at ?? replyTurn.started"
        />
      </div>
    </div>
    <div v-else-if="working && !turnOf(working)" class="run-log">
      <AgentThinking
        :label="working.current_activity"
        :startedAt="working.activity?.model_started_at ?? working.activity?.started_at ?? working.started"
        :stream="liveStream"
        :progress="liveProgress"
      />
    </div>
    <!-- Sending: the turn has not started yet. -->
    <div v-else-if="busy" class="message assistant">
      <div class="bubble typing">
        <AgentThinking :intent="pendingIntent" />
      </div>
    </div>
    <div v-else-if="canOfferNextStep" class="next-steps">
      <span class="next-steps-label">What's next?</span>
      <div v-if="chat.suggestions?.length" class="suggestions">
        <button v-for="item in chat.suggestions" :key="item.capability || item.label" class="suggestion" :class="{ owed: item.source === 'review' }" @click="emit('suggestion', item)">
          <strong><i v-if="item.source === 'review'" class="aw-icon aw-icon-clipboard-check" aria-hidden="true" /> {{ item.label }}</strong>
          <small v-if="item.reason">{{ item.reason }}</small>
        </button>
      </div>
      <div v-if="chat.guided_workflows.length" class="shortcuts">
        <Button v-for="workflow in chat.guided_workflows" :key="workflow.command" :label="workflow.label" size="small" severity="secondary" outlined @click="emit('shortcut', workflow.label, workflow.command)" />
      </div>
    </div>
    </div>
  </div>
  <EvidenceAnchorDialog v-model="anchorOpen" :anchor="anchor" :documents="documents" />
</template>

<style scoped>
/* A stage that ran and found nothing, at the size that fact deserves. */
.quiet-line { margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); line-height: 1.5; }
/* One turn: the message and everything it brought about. */
.turn { display: flex; flex-direction: column; gap: .65rem; }
/* A decision already made, at the size of the fact. */
.receipt { display: flex; gap: .35rem; align-items: baseline; margin: 0; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.receipt i { color: var(--aw-ok); font-size: var(--aw-text-2xs); }

.transcript{flex:1;min-height:0;overflow:auto;container:thread / inline-size}.transcript-inner{display:flex;flex-direction:column;gap:.65rem;min-height:100%;width:100%;max-width:var(--aw-thread-width,46rem);margin-inline:auto;padding:.8rem .9rem}.empty-state{display:grid;justify-items:center;gap:.55rem;margin:auto;padding:1.5rem;text-align:center}.empty-icon{display:grid;place-items:center;width:3rem;height:3rem;border-radius:var(--aw-radius-surface);background:var(--aw-teal-soft);color:var(--aw-teal);font-size:var(--aw-text-xl)}.empty-state p{margin:0;color:var(--aw-muted);font-size:var(--aw-text-sm)}.empty-section{display:grid;justify-items:center;gap:.35rem;width:100%}.empty-section-title{font-size:var(--aw-text-xs);font-weight:700;color:var(--aw-muted)}.empty-section-note{font-size:var(--aw-text-xs);color:var(--aw-muted)}.shortcuts{display:flex;justify-content:center;flex-wrap:wrap;gap:.4rem}.suggestions{display:grid;gap:.35rem;width:100%;max-width:20rem}.suggestion{display:grid;gap:.1rem;padding:.5rem .6rem;border:1px solid var(--aw-border);border-radius:var(--aw-radius-control);background:var(--aw-panel);text-align:left;cursor:pointer;color:inherit}.suggestion:hover{border-color:var(--aw-teal);background:var(--aw-teal-soft)}.suggestion strong{font-size:var(--aw-text-sm);font-weight:500}.suggestion small{font-size:var(--aw-text-xs);color:var(--aw-muted)}.message{max-width:92%}.message.user{align-self:flex-end}.message.assistant{align-self:flex-start}.bubble{position:relative;display:flex;align-items:center;gap:.4rem;padding:.55rem .7rem;border-radius:var(--aw-radius-surface);font-size:var(--aw-text-sm);line-height:1.4}.message.user .bubble{background:var(--aw-teal);color:white;border-bottom-right-radius:3px}.message.assistant .bubble{padding:0;background:transparent;border-radius:0}.message.user.clarification .bubble{background:var(--aw-warn-soft);border:1px solid var(--aw-warn-line);color:inherit}.message.user.error .bubble,.message.user.failed .bubble{background:var(--aw-danger-soft);color:var(--aw-danger)}.bubble p{margin:0;white-space:pre-wrap}.bubble-markdown{min-width:0;font-size:var(--aw-text-sm)}.bubble-markdown :deep(> :first-child){margin-top:0}.bubble-markdown :deep(> :last-child){margin-bottom:0}.bubble-markdown :deep(h1){font-size:var(--aw-text-md);margin:.5rem 0 .3rem}.bubble-markdown :deep(h2){font-size:var(--aw-text-base);margin:.5rem 0 .25rem}.bubble-markdown :deep(h3),.bubble-markdown :deep(h4){font-size:var(--aw-text-sm);margin:.45rem 0 .2rem}.bubble-markdown :deep(table){font-size:var(--aw-text-xs);margin:.45rem 0}.bubble-markdown :deep(th),.bubble-markdown :deep(td){padding:.3rem .4rem}.bubble.typing{padding:.5rem .7rem;background:transparent}
.empty-state p{max-width:30rem}
.empty-followup{color:var(--aw-muted-strong);font-size:var(--aw-text-xs)}
.run-log{display:grid;gap:.3rem;max-width:92%;align-self:flex-start;padding:.1rem 0}
.next-steps{display:grid;gap:.4rem;max-width:92%;align-self:flex-start;padding:.3rem 0}
.next-steps-label{font-size:var(--aw-text-xs);font-weight:700;color:var(--aw-muted)}
.next-steps .suggestions{max-width:100%}
/* Owed to a person: opens the review page rather than asking the agent. */
.suggestion.owed strong{display:flex;align-items:center;gap:.35rem}
.suggestion.owed i{color:var(--aw-warn);font-size:var(--aw-text-xs)}
.next-steps .shortcuts{justify-content:flex-start}
/* A run the loop drove for itself, shown as part of the request above it. */
.loop-child{padding-left:.9rem;border-left:2px solid var(--aw-border)}
.intent{align-self:flex-end;opacity:.65;font-size:var(--aw-text-2xs)}.trace{margin:.3rem 0;font-size:var(--aw-text-xs);color:var(--aw-muted)}.trace summary{cursor:pointer}.trace-row{display:flex;align-items:baseline;gap:.35rem;padding:.12rem .3rem;font-size:var(--aw-text-xs);color:var(--aw-muted)}.trace-row.running{color:var(--aw-ink)}.trace-row.running>i{color:var(--aw-teal)}.trace-row.failed>i{color:var(--aw-danger)}.trace-label{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.trace-meta{flex:none;color:var(--aw-muted);font-size:var(--aw-text-2xs)}.live-turn{display:grid;gap:.4rem;padding:.25rem 0;width:100%}.live-steps{display:grid;gap:.15rem;padding-left:.5rem;border-left:2px solid var(--aw-border)}.citations{display:flex;flex-wrap:wrap;gap:.3rem;margin-top:.4rem}.warning{margin-top:.35rem;padding:.4rem;border-radius:var(--aw-radius-control);background:var(--aw-warn-soft);color:var(--aw-warn-ink);font-size:var(--aw-text-xs)}

/* Wide — docked on Overview, or the drawer expanded over a page. The drawer's
   proportions were for 440px: every card a different width (the briefing
   capped at 42rem, narration at 92%, run cards the full column) and the type
   a size down to fit. Wide, the thread is one reading column: every card
   spans it, the agent's prose is at reading size, and only the auditor's own
   messages sit to one side. */
@container thread (min-width: 44rem) {
  .transcript-inner { gap: .9rem; padding: 1.25rem 1.5rem 1.5rem; }
  .message.assistant, .run-log, .next-steps { max-width: 100%; width: 100%; }
  .message.user { max-width: 70%; }
  .bubble, .bubble-markdown { font-size: var(--aw-text-base); line-height: 1.55; }
  .bubble-markdown :deep(table) { font-size: var(--aw-text-sm); }
  .quiet-line, .trace, .trace-row, .warning { font-size: var(--aw-text-sm); }
  .trace-meta { font-size: var(--aw-text-xs); }
  .next-steps .suggestions { grid-template-columns: repeat(auto-fill, minmax(16rem, 1fr)); }
  .empty-state .suggestions { max-width: 28rem; }
}
</style>
