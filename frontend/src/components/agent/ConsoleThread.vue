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
import { ChatNotSentError, useAssistantChat } from '../../composables/useAssistantChat'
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
const dismissedContextKey = ref('')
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

const activeChat = computed(() => chats.state.chat)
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
  if (!ctx || dismissedContextKey.value === routeContextKey.value) return null
  return ctx
})
function dismissActiveContext() {
  dismissedContextKey.value = routeContextKey.value
}

// The watchers below answer changes to a run the panel already shows. The run
// arriving with the panel's own first load is not one: `chats.init` fetches
// the chat after it, and refreshing on it as well fetched the same chat three
// times on every open.
let opened = false

onMounted(async () => {
  try {
    await Promise.all([agent.init(), chats.init(), loadDocuments(), loadMentions()])
  } catch (error) {
    fail('Could not open the assistant', error)
  } finally {
    opened = true
  }
})

// Mid-run ticks arrive in bursts (a stage settling emits a dozen events);
// one transcript fetch per burst is enough to keep the thread current.
let transcriptTimer: number | undefined
function scheduleTranscriptRefresh() {
  if (transcriptTimer !== undefined) return
  transcriptTimer = window.setTimeout(() => {
    transcriptTimer = undefined
    void chats.refreshTranscript({ includeSuggestions: false })
  }, 400)
}
// Status transitions refresh suggestions and the chat list; mid-run activity
// ticks only refresh the open transcript without recomputing 34-capability
// readiness or re-scanning every chat in the workspace.
watch(() => [agent.state.run?.id, agent.state.run?.status].join(':'), () => {
  if (opened && chats.state.activeChatId) void chats.refresh()
})

watch(() => [
  agent.state.run?.activity_revision ?? 0,
  agent.state.run?.graph_revision ?? 0,
  agent.state.eventRevision ?? 0,
  agent.state.run?.warnings.length ?? 0,
  agent.state.run?.pending_commands?.length ?? 0,
  // Narration, context reads, and the agent's own turns are the live content of
  // the transcript, so they pull a chat refresh the same way status changes do.
  agent.state.run?.narration?.length ?? 0,
  agent.state.run?.milestones?.length ?? 0,
  agent.state.run?.messages?.length ?? 0,
  agent.state.run?.context_reads?.length ?? 0,
].join(':'), () => {
  if (!opened || !chats.state.activeChatId) return
  if (runActive.value) scheduleTranscriptRefresh()
  else void chats.refresh()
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
  if (chat && chats.state.activeChatId) void chats.refresh()
  void loadDocuments()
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
  unsubscribeInvalidated()
  if (mentionQueryTimer) window.clearTimeout(mentionQueryTimer)
  if (transcriptTimer !== undefined) window.clearTimeout(transcriptTimer)
})

async function loadDocuments() {
  documents.value = (await api.get<{ items: AuditDocument[] }>(`/api/workspaces/${props.workspace.id}/documents`)).items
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
async function send(content: string, sendIntent: AssistantMessageIntent = 'auto', command?: string, source: 'composer'|'shortcut'|'tab_button'|'folder_intake' = 'composer', requestedOutcomes?: string[]) {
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
    if (error instanceof ChatNotSentError && source === 'composer') composerRef.value?.restore(content)
    fail('Message not sent', error)
  }
}
async function sendFeedback(note: string) {
  const trimmed = note.trim()
  if (!trimmed) return
  try {
    // Approval feedback carries its own approval/run context prefix; do not
    // attach the currently viewed page as uiContext.
    await chats.send(trimmed, 'auto', mode.value, { source: 'composer', uiContext: null })
  } catch (error) {
    fail('Feedback not sent', error)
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
async function applyDocuments(values: AuditDocument[]) { await chats.setDocuments(values) }
async function respond(runId: string, interaction: AgentInteraction, response: Record<string, unknown>) {
  actionBusy.value = true
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/agent/runs/${runId}/interactions/${interaction.id}/respond`, response)
    await chats.refresh()
  } catch (error) { fail('Response failed', error) }
  finally { actionBusy.value = false }
}
async function decide(runId: string, approval: AgentApproval, decisions: AgentDecision[]) {
  actionBusy.value = true
  try {
    await api.post(`/api/workspaces/${props.workspace.id}/agent/runs/${runId}/approvals/${approval.id}`, { decisions })
    await chats.refresh()
  } catch (error) { fail('Decision failed', error) }
  finally { actionBusy.value = false }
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
        :value="statusLabel"
        :severity="status === 'failed' ? 'danger'
          : ['awaiting_approval','awaiting_input','interrupted'].includes(status) ? 'warn'
          : runActive && !agent.state.connected ? 'warn' : 'info'"
      />
      <span class="grow" />
      <Button icon="aw-icon aw-icon-plus" text size="small" severity="secondary" aria-label="New chat" @click="chats.createChat()" />
      <slot name="head-actions" />
    </header>
    <template v-if="!hideTranscript">
      <div v-if="chats.state.loading && !displayChat" class="loading"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading chat…</div>
      <ChatTranscript v-else-if="displayChat" :workspaceId="workspace.id" :chat="displayChat" :documents="documents" :actionBusy="actionBusy" :busy="chats.state.busy" :needsSources="needsSources" :hideNextSteps="hideNextSteps" @shortcut="shortcut" @suggestion="nextStep" @command="send($event, 'act')" @feedback="sendFeedback" @import="shell?.requestImport()" @retry="chats.retry($event, mode).catch(error => fail('Message failed', error))" @changed="chats.refresh" @respond="respond" @decide="decide" />
    </template>
    <!-- What a frame offers above the composer: Overview's suggestions. -->
    <slot name="above-composer" />
    <ChatComposer
      v-if="activeChat"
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
      @removeDocument="chats.removeDocument"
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
