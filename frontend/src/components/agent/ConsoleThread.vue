<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Tag from 'primevue/tag'

import { api, ApiError } from '../../api'
import { sentenceCase } from '../../format'
import { useAgentRun } from '../../composables/useAgentRun'
import { chatView, ChatNotSentError, useAssistantChat } from '../../composables/useAssistantChat'
import type { AgentApproval, AgentDecision, AgentInteraction, AssistantChat, AssistantMention, AssistantMessageIntent, AssistantSuggestion, AssistantUiContext, AuditDocument, WorkspaceSummary } from '../../types'
import ChatComposer from './ChatComposer.vue'
import ChatTranscript from './ChatTranscript.vue'
import DocumentContextPicker from './DocumentContextPicker.vue'
import { workspaceContextKey } from '../../composables/useWorkspaceContext'
import { workspaceRoute } from '../../composables/useWorkspaceNavigation'

/**
 * The assistant thread, independent of the frame around it. `AssistantPanel`
 * renders it docked beside a page and expanded over one; the frame owns the
 * chat list, the plan and the width, and hands them in through `head-actions`.
 */

const props = defineProps<{
  workspace: WorkspaceSummary
  /** Overview landing mode docks only the composer until the auditor chats. */
  hideTranscript?: boolean
  /** Overview renders its own suggested strip above the composer. */
  hideNextSteps?: boolean
  /** Shown in the composer when no page-specific active view context applies. */
  defaultScope?: string
}>()
const route = useRoute()
const toast = useToast()
const confirm = useConfirm()
const agent = useAgentRun(props.workspace.id)
const chats = useAssistantChat(props.workspace.id)
const composerRef = ref<InstanceType<typeof ChatComposer> | null>(null)
const pickerOpen = ref(false)
const actionBusy = ref(false)
const renameOpen = ref(false)
const renameTitle = ref('')
const documents = ref<AuditDocument[]>([])
const baseMentions = ref<AssistantMention[]>([])
const mentions = ref<AssistantMention[]>([])
let mentionQueryTimer: number | undefined
let mentionSearchSeq = 0
const contextBusy = ref(false)
const syncError = ref('')
const view = computed(() => activeChat.value ? chatView(props.workspace.id, activeChat.value.id) : null)
const mode = agent.launchMode
// The shell owns the import dialog. Both places this thread renders — the
// console surface and the sidecar drawer — sit under `WorkspaceView`, so the
// context is always there; the fallback keeps the component mountable in a test
// harness that renders it on its own.
const shell = inject(workspaceContextKey, undefined)
// An engagement with no tables and no documents cannot run any of the work the
// assistant would otherwise offer, so the empty thread points at importing
// instead. Matches the onboarding condition the audit file used to carry.
// An engagement starts from imported files. An audit plan starts from its own
// methodology and universe, so it is never waiting on an import.
const needsSources = computed(
  () => props.workspace.kind !== 'audit_plan' && !props.workspace.tables.length && !props.workspace.document_count,
)

const activeChat = computed(() => chats.state.chat?.id === chats.state.activeChatId ? chats.state.chat : null)
watch(() => activeChat.value?.id, () => {
  pickerOpen.value = false
  renameOpen.value = false
  searchMentions('')
})
const headerRun = computed(() => activeChat.value?.active_workspace_run ?? null)
const status = computed(() => headerRun.value?.status ?? '')
const statusLabel = computed(() => headerRun.value?.status_label || (status.value ? sentenceCase(status.value) : ''))
const runActive = computed(() => agent.isActive.value)
const runSteerable = computed(() => agent.state.run?.engine === 'agent')
const runPaused = computed(() => agent.state.run?.status === 'paused')
const displayChat = computed<AssistantChat | null>(() => {
  const chat = activeChat.value
  const global = chat?.active_workspace_run
  if (!chat || !global || chat.runs.some(item => item.run_id === global.run_id)) return chat
  // A run owned by another chat is appended at the bottom, next to the
  // composer, and flagged so its card shows its own attention items.
  return { ...chat, transcript: [...chat.transcript, { ...global, foreign: true }] }
})

const routeContext = computed<AssistantUiContext | null>(() => {
  const name = String(route?.name ?? '')
  const params = (route?.params ?? {}) as Record<string, unknown>
  const query = (route?.query ?? {}) as Record<string, unknown>
  if (name === 'workspace-rcm-row' && params.rowId) {
    const id = String(params.rowId)
    return { surface: 'rcm', label: id, ref: `rcm:${id}` }
  }
  if (name === 'workspace-file') {
    const section = String(params.section ?? '')
    if (section === 'apm') return { surface: 'apm', label: 'APM', ref: 'planning:apm' }
    if (section === 'coverage' || section === 'rcm') {
      const rcmId = String(query.rcm || '').trim()
      return rcmId
        ? { surface: 'rcm', label: rcmId, ref: `rcm:${rcmId}` }
        : { surface: 'rcm', label: 'RCM' }
    }
    if (section === 'data-tests') {
      const testId = String(query.test || '').trim()
      return testId
        ? { surface: 'data-tests', label: testId, ref: `datatest:${testId}` }
        : { surface: 'data-tests', label: 'Data Tests' }
    }
    if (section === 'doc-tests') {
      const testId = String(query.test || '').trim()
      return testId
        ? { surface: 'doc-tests', label: testId, ref: `doctest:${testId}` }
        : { surface: 'doc-tests', label: 'Document Tests' }
    }
    if (section === 'findings') {
      const findingId = String(query.finding || '').trim()
      return findingId
        ? { surface: 'findings', label: findingId, ref: `finding:${findingId}` }
        : { surface: 'findings', label: 'Findings' }
    }
    if (section === 'report') return { surface: 'report', label: 'Draft Report', ref: 'report:working' }
    if (section === 'files' && (query.doc || query.scope === 'sources')) {
      const docId = String(query.doc || '').trim()
      if (docId) {
        const doc = documents.value.find(item => item.id === docId)
        return { surface: 'documents', label: doc?.title || docId, ref: `document:${docId}` }
      }
      return { surface: 'documents', label: 'Documents' }
    }
  }
  if (name === 'workspace-bench') {
    const section = String(params.section ?? '')
    if (section === 'tables') return { surface: 'tables', label: 'Tables' }
    if (section === 'query') return { surface: 'query', label: 'Query' }
    if (section === 'analysis') return { surface: 'analysis', label: 'Analysis' }
  }
  return null
})
const routeContextKey = computed(() => {
  const ctx = routeContext.value
  return ctx ? `${ctx.surface}:${ctx.ref ?? ctx.label}` : ''
})
const activeViewContext = computed<AssistantUiContext | null>(() => {
  const ctx = routeContext.value
  if (!ctx || view.value?.dismissed === routeContextKey.value) return null
  return ctx
})
function dismissActiveContext() {
  if (view.value) view.value.dismissed = routeContextKey.value
}

// The watchers below answer changes to a run the panel already shows. The run
// arriving with the panel's own first load is not one: `chats.init` fetches
// the chat after it, and refreshing on it as well fetched the same chat three
// times on every open.
let opened = false

onMounted(async () => {
  try {
    const cached = chats.state.initialized
    await Promise.all([agent.init(), chats.init(), loadDocuments(), loadMentions()])
    // A run can settle while the drawer is closed. Reconcile on remount.
    if (cached || agent.state.run?.id !== headerRun.value?.run_id) await chats.refresh()
  } catch (error) {
    syncError.value = 'Could not open the assistant.'
    fail('Could not open the assistant', error)
  } finally {
    opened = true
  }
})

// Mid-run ticks arrive in bursts (a stage settling emits a dozen events);
// one transcript fetch per burst is enough to keep the thread current.
let transcriptTimer: number | undefined
let transcriptDelay = Infinity
async function sync(light = false) {
  if (!light) {
    window.clearTimeout(transcriptTimer)
    transcriptTimer = undefined
    transcriptDelay = Infinity
  }
  try {
    await chats.init()
    if (light) await chats.refreshTranscript({ includeSuggestions: false })
    else await chats.refresh()
    syncError.value = ''
  } catch { syncError.value = 'Chat updates unavailable.' }
}
async function retryUpdates() {
  const runId = agent.state.retryRunId
  try {
    if (runId) await agent.openRun(runId)
    await Promise.all([agent.init(), loadDocuments(), loadMentions()])
    await sync()
  } catch (error) {
    syncError.value = 'Assistant updates unavailable.'
    fail('Could not refresh the assistant', error)
  }
}
let transcriptRevision = 0
async function refreshAfterStatus() {
  const revision = ++transcriptRevision
  await Promise.resolve()
  if (revision === transcriptRevision && opened) void sync()
}
function scheduleTranscriptRefresh(delay = 400) {
  if (transcriptTimer !== undefined) {
    if (delay >= transcriptDelay) return
    window.clearTimeout(transcriptTimer)
  }
  transcriptDelay = delay
  transcriptTimer = window.setTimeout(() => {
    transcriptTimer = undefined
    transcriptDelay = Infinity
    void sync(true)
  }, delay)
}
// Status transitions refresh suggestions and the chat list; mid-run activity
// ticks only refresh the open transcript without recomputing 34-capability
// readiness or re-scanning every chat in the workspace.
watch(() => [agent.state.run?.id, agent.state.run?.status].join(':'), () => {
  if (opened && chats.state.activeChatId) void refreshAfterStatus()
})

// Transcript-visible changes (messages, milestones, narration, context reads,
// approvals, interactions, child runs) refresh promptly; pure progress/unit
// ticks (`activity_revision` / `eventRevision`) are already read live from
// `agent.state.run` by TurnActivity and PlanSpine, so throttle full-chat
// refreshes to avoid hammering the transcript endpoint mid-stage.
watch(() => [
  agent.state.run?.graph_revision ?? 0,
  agent.state.run?.warnings.length ?? 0,
  agent.state.run?.pending_commands?.length ?? 0,
  agent.state.run?.approvals?.length ?? 0,
  agent.state.run?.interactions?.length ?? 0,
  agent.state.run?.children?.length ?? 0,
  agent.state.run?.narration?.length ?? 0,
  agent.state.run?.milestones?.length ?? 0,
  agent.state.run?.messages?.length ?? 0,
  agent.state.run?.context_reads?.length ?? 0,
].join(':'), () => {
  if (!opened || !chats.state.activeChatId) return
  if (runActive.value) scheduleTranscriptRefresh(400)
  else void refreshAfterStatus()
})

watch(() => [
  agent.state.run?.activity_revision ?? 0,
  agent.state.eventRevision ?? 0,
].join(':'), () => {
  if (!opened || !chats.state.activeChatId) return
  if (runActive.value) scheduleTranscriptRefresh(1500)
  else void refreshAfterStatus()
})

// The watcher above only tracks a run. What the assistant should suggest next,
// and which documents can be attached, both move on any durable change — an
// import from the shell most of all, which brings the first sources the
// suggestions are gated on.
//
// A run commits unit by unit, and each commit invalidates the workspace: the
// full chat, the chat list, the documents and the mentions were all fetched
// again for every one. While a run works, the transcript refresh above keeps
// the thread current; the rest waits for the run to settle and runs once.
let invalidatedWhileActive = false
function refreshWorkspaceViews({ chat = true } = {}) {
  invalidatedWhileActive = false
  if (chat && chats.state.activeChatId) void sync()
  void loadDocuments().catch(error => fail('Could not refresh documents', error))
  void loadMentions()
}
const unsubscribeInvalidated = agent.onWorkspaceInvalidated(() => {
  if (runActive.value) invalidatedWhileActive = true
  else refreshWorkspaceViews()
})
// The run's settling already refreshes the chat (the status watch above);
// what waited is the rest.
watch(runActive, active => { if (!active && invalidatedWhileActive) refreshWorkspaceViews({ chat: false }) })
onUnmounted(() => {
  opened = false
  unsubscribeInvalidated()
  if (mentionQueryTimer) window.clearTimeout(mentionQueryTimer)
  if (transcriptTimer !== undefined) window.clearTimeout(transcriptTimer)
})

async function loadDocuments() {
  documents.value = (await api.get<{ items: AuditDocument[] }>(`/api/workspaces/${props.workspace.id}/documents`, { reuseMs: 500 })).items
}
async function loadMentions() {
  try {
    const items = (await api.get<{ items: AssistantMention[] }>(`/api/workspaces/${props.workspace.id}/assistant/mentions?limit=80`)).items
    baseMentions.value = items
    mentions.value = items
  } catch {
    baseMentions.value = []
    mentions.value = []
  }
}
function searchMentions(query: string) {
  if (mentionQueryTimer) window.clearTimeout(mentionQueryTimer)
  const trimmed = query.trim()
  const seq = ++mentionSearchSeq
  if (!trimmed) {
    mentions.value = baseMentions.value
    return
  }
  mentionQueryTimer = window.setTimeout(async () => {
    try {
      const result = await api.get<{ items: AssistantMention[] }>(
        `/api/workspaces/${props.workspace.id}/assistant/mentions?q=${encodeURIComponent(trimmed)}&limit=30`,
      )
      if (seq === mentionSearchSeq) mentions.value = result.items
    } catch {
      /* keep current mentions on transient lookup failure */
    }
  }, 150)
}
function editMessage(text: string) {
  const current = view.value
  if (!current) return
  if (!current.draft.trim() || current.draft === text) return composerRef.value?.edit(text)
  confirm.require({
    header: 'Replace your draft?',
    message: 'The original message will stay in the conversation. Send the revised text as a new message.',
    acceptProps: { label: 'Replace draft' },
    rejectProps: { label: 'Keep draft', outlined: true },
    accept: () => { if (view.value === current) composerRef.value?.edit(text) },
  })
}
async function send(content: string, sendIntent: AssistantMessageIntent = 'auto', command?: string, source: 'composer'|'shortcut'|'tab_button'|'folder_intake' = 'composer', requestedOutcomes?: string[]) {
  const origin = view.value
  try {
    await chats.send(content, sendIntent, mode.value, {
      command,
      source,
      requestedOutcomes,
      uiContext: source === 'composer' ? activeViewContext.value : null,
    })
  } catch (error) {
    // The composer cleared its draft on submit; a message the server never
    // saw goes back into it rather than disappearing.
    if (error instanceof ChatNotSentError && source === 'composer' && origin && !origin.draft) origin.draft = content
    fail('Message not sent', error)
  }
}
async function sendFeedback(note: string) {
  const trimmed = note.trim()
  const origin = view.value
  if (!trimmed || !origin || !(await decisionResult)) return
  const recoverFeedback = () => {
    origin.draft = [origin.draft, trimmed].filter(Boolean).join('\n\n')
    toast.add({ severity: 'warn', summary: 'Feedback saved in the original chat draft', life: 4500 })
  }
  if (origin !== view.value) return recoverFeedback()
  try {
    // Approval feedback carries its own approval/run context prefix; do not
    // attach the currently viewed page as uiContext.
    await chats.send(trimmed, 'auto', mode.value, { source: 'composer', uiContext: null })
  } catch (error) {
    if (error instanceof ChatNotSentError) recoverFeedback()
    else fail('Feedback not sent', error)
  }
}
function stopAction() {
  if (chats.state.busy && !runActive.value) {
    chats.abortSend()
    return
  }
  stopRun()
}
const router = useRouter()
function nextStep(suggestion: AssistantSuggestion) {
  // A sign-off is a person's act and no request can make it: the card opens
  // the page where it is made.
  if (suggestion.destination) {
    void router.push(workspaceRoute(props.workspace.id, suggestion.destination, {}))
    return
  }
  // An offer the agent left as a question goes back as a question: it has no
  // outcomes to run, and forcing it through 'act' would ask the workspace to
  // change when the auditor asked to be told something.
  if (suggestion.message && !suggestion.requested_outcomes.length) {
    void send(suggestion.message, 'auto', undefined, 'shortcut')
    return
  }
  void chats
    .send(suggestion.command, 'act', mode.value, {
      source: 'shortcut',
      requestedOutcomes: suggestion.requested_outcomes,
      // What the agent scoped its offer to. Without this a "redraft DT-1"
      // offer would run against the whole workspace.
      ...(suggestion.target_refs?.length ? { runContext: { target_refs: suggestion.target_refs } } : {}),
    })
    .catch(error => fail('Message failed', error))
}
function stopRun() {
  confirm.require({
    header: 'Stop the run',
    message: 'Stop the agent here? Work already committed to the workspace is kept.',
    icon: 'aw-icon aw-icon-circle-stop',
    acceptProps: { label: 'Stop', severity: 'danger' },
    rejectProps: { label: 'Keep going', severity: 'secondary', outlined: true },
    accept: async () => {
      try { await agent.cancel() } catch (error) { fail('Could not stop the run', error) }
    },
  })
}
function shortcut(label: string, commandId: string) {
  const text = commandId === 'full_audit' ? 'Prepare a full audit working draft.' : `Start ${label.toLowerCase()} work for this engagement.`
  void send(text, 'act', commandId, 'shortcut')
}
function rename() {
  renameTitle.value = activeChat.value?.title ?? ''
  renameOpen.value = true
}
async function saveRename() {
  const title = renameTitle.value.trim()
  if (!title) return
  renameOpen.value = false
  try { await chats.rename(title) } catch (error) { fail('Rename failed', error) }
}
function remove() {
  confirm.require({
    header: 'Delete chat',
    message: 'Delete this chat? Workspace work products and runs are kept.',
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Delete', severity: 'danger' },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await chats.deleteActive()
      } catch (error) { fail('Delete failed', error) }
    },
  })
}
async function applyDocuments(values: Array<AuditDocument | string>) {
  contextBusy.value = true
  try { await chats.setDocuments(values) }
  catch (error) { fail('Could not update document context', error) }
  finally { contextBusy.value = false }
}
function removeDocument(id: string) {
  void applyDocuments((activeChat.value?.composer_context.document_ids ?? []).filter(value => value !== id))
}
// Feedback is emitted immediately after the decision. Only send it once
// rejection has succeeded, and only to the originating conversation.
let decisionResult = Promise.resolve(false)
function submitDecision(path: string, body: object) {
  if (actionBusy.value) return
  actionBusy.value = true
  decisionResult = api.post(path, body).then(() => {
    return sync().then(() => true)
  }).catch(error => {
    fail('Decision failed', error)
    return false
  }).finally(() => { actionBusy.value = false })
}
function respond(runId: string, interaction: AgentInteraction, response: Record<string, unknown>) {
  submitDecision(`/api/workspaces/${props.workspace.id}/agent/runs/${runId}/interactions/${interaction.id}/respond`, response)
}
function decide(runId: string, approval: AgentApproval, decisions: AgentDecision[]) {
  submitDecision(`/api/workspaces/${props.workspace.id}/agent/runs/${runId}/approvals/${approval.id}`, { decisions })
}
function fail(summary: string, error: unknown) { toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6500 }) }
// The chat list belongs to the frame; renaming and removing stay here, because
// the dialogs they need are in this template either way.
defineExpose({ rename, remove, send })
</script>

<template>
  <div class="console-thread" :class="{ 'console-thread--docked': hideTranscript }">
    <header v-if="!hideTranscript" class="thread-head">
      <i class="aw-icon aw-icon-sparkles" />
      <!-- The title edits in place; renaming was a dialog over a sidecar. -->
      <button class="title static" @dblclick="rename"><strong>{{ activeChat?.title ?? 'Audit assistant' }}</strong></button>
      <!-- One pill. The live dot went with it: the pill says the run is
           running, and `--aw-warn` on it says the connection dropped. -->
      <Tag
        v-if="status"
        :value="runActive && !agent.state.connected && !agent.state.retryRunId ? 'Reconnecting…' : statusLabel"
        :severity="status === 'failed' ? 'danger'
          : ['awaiting_approval','awaiting_input','interrupted'].includes(status) ? 'warn'
          : runActive && !agent.state.connected ? 'warn' : 'info'"
      />
      <span class="grow" />
      <Button icon="aw-icon aw-icon-plus" text size="small" severity="secondary" aria-label="New chat" @click="chats.createChat().catch(error => fail('Could not open chat', error))" />
      <slot name="head-actions" />
    </header>
    <div v-if="syncError || agent.state.retryRunId" class="sync-error" role="alert">
      {{ syncError || 'Live updates unavailable.' }}
      <Button label="Retry" size="small" text @click="retryUpdates" />
    </div>
    <template v-if="!hideTranscript">
      <div v-if="chats.state.loading && !displayChat" class="loading"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading chat…</div>
      <ChatTranscript v-else-if="displayChat" :key="displayChat.id" @edit="editMessage" :workspaceId="workspace.id" :chat="displayChat" :documents="documents" :actionBusy="actionBusy" :busy="chats.state.busy" :needsSources="needsSources" :hideNextSteps="hideNextSteps" @shortcut="shortcut" @suggestion="nextStep" @command="send($event, 'act')" @feedback="sendFeedback" @import="shell?.requestImport()" @retry="chats.retry($event, mode).catch(error => fail('Message failed', error))" @changed="sync()" @respond="respond" @decide="decide" />
    </template>
    <!-- What a frame offers above the composer: Overview's suggestions. -->
    <slot name="above-composer" />
    <ChatComposer
      v-if="activeChat && view"
      :key="activeChat.id"
      :view="view"
      :contextBusy="contextBusy"
      ref="composerRef"
      v-model:mode="mode"
      :busy="chats.state.busy"
      :capabilities="chats.state.capabilities"
      :documents="documents"
      :selectedIds="activeChat.composer_context.document_ids"
      :activeContext="activeViewContext"
      :defaultScope="defaultScope"
      :mentions="mentions"
      :runActive="runActive"
      :runSteerable="runSteerable"
      :runPaused="runPaused"
      @send="send"
      @documents="pickerOpen = true"
      @removeDocument="removeDocument"
      @dismissContext="dismissActiveContext"
      @stop="stopAction"
      @mention-query="searchMentions"
    />
  </div>

  <DocumentContextPicker
    v-model:visible="pickerOpen"
    :workspaceId="workspace.id"
    :selectedIds="activeChat?.composer_context.document_ids ?? []"
    @apply="applyDocuments"
  />

  <Dialog v-model:visible="renameOpen" modal header="Rename chat" :style="{ width: '22rem' }">
    <InputText v-model="renameTitle" class="rename-input" autofocus maxlength="120" @keydown.enter="saveRename" />
    <template #footer>
      <Button label="Cancel" severity="secondary" outlined size="small" @click="renameOpen = false" />
      <Button label="Save" size="small" :disabled="!renameTitle.trim()" @click="saveRename" />
    </template>
  </Dialog>
</template>

<style scoped>
.sync-error { padding:.4rem .8rem; font-size:var(--aw-text-sm); color:var(--aw-warn-ink); background:var(--aw-warn-soft); }
/* Positioned so the chat-history panel, which pins itself below the head, has a
   containing block in both the console and the drawer. */
.console-thread{position:relative;flex:1;display:flex;flex-direction:column;min-width:0;min-height:0;overflow:hidden;background:var(--aw-panel)}
.console-thread--docked{flex:0 0 auto;background:transparent;overflow:visible}
.thread-head{display:flex;align-items:center;gap:.45rem;min-height:3.1rem;padding:.55rem .7rem;border-bottom:1px solid var(--aw-border)}
.thread-head>i{color:var(--aw-teal)}
.title{display:flex;align-items:center;gap:.3rem;min-width:0;padding:.2rem;border:0;background:transparent;color:inherit;cursor:pointer}
.title.static{cursor:default}
.title strong{max-width:12rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:var(--aw-text-sm)}
.title i{font-size:var(--aw-text-2xs)}
.grow{flex:1}
.live-dot{width:.5rem;height:.5rem;border-radius:50%;background:var(--aw-ok)}
.live-dot.off{background:var(--aw-warn)}
.loading{display:grid;place-content:center;place-items:center;gap:.4rem;flex:1;color:var(--aw-muted);font-size:var(--aw-text-sm)}
.rename-input{width:100%}
</style>
