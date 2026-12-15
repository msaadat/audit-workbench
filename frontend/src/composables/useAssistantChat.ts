import { computed, reactive, readonly } from 'vue'

import { api } from '../api'
import type {
  AssistantArtifact,
  AssistantCapabilities,
  AssistantChat,
  AssistantChatMessage,
  AssistantChatSummary,
  AssistantMessageIntent,
  AssistantUiContext,
  AuditDocument,
} from '../types'
import { useAgentRun, type AgentMode } from './useAgentRun'


interface ChatState {
  workspaceId: string
  summaries: AssistantChatSummary[]
  activeChatId: string | null
  chat: AssistantChat | null
  capabilities: AssistantCapabilities | null
  initialized: boolean
  loading: boolean
  busy: boolean
  error: string | null
}

const ACTIVE_KEY = 'audit-workbench:assistant-chat:'
const stores = new Map<string, ChatState>()
// Per-login UI state stays in memory. Keep drafts out of browser storage.
export interface ChatView {
  draft: string
  scrollTop: number | null
  dismissed: string
}
// Approval edits survive drawer remounts, scoped to one proposal and login.
const decisions = new Map<string, object>()
export function decisionDraft<T extends object>(key: string, create: () => T): T {
  if (!key) return create()
  if (!decisions.has(key)) decisions.set(key, create())
  return decisions.get(key) as T
}
export function clearDecision(key: string) { decisions.delete(key) }

const views = new Map<string, Map<string, ChatView>>()
export function chatView(workspaceId: string, chatId: string): ChatView {
  let workspace = views.get(workspaceId)
  if (!workspace) views.set(workspaceId, workspace = new Map())
  let view = workspace.get(chatId)
  if (!view) {
    view = reactive({ draft: '', scrollTop: null, dismissed: '' }) as ChatView
    workspace.set(chatId, view)
  }
  return view
}

const initializers = new Map<string, Promise<void>>()

/**
 * Bookkeeping that must not be reactive: the latest request issued per kind,
 * so an older response never overwrites a newer one, and the messages a send
 * has shown but the server has not yet returned, so a refresh that lands
 * mid-send does not erase them.
 */
interface ChatTracking {
  chatSeq: number
  summarySeq: number
  pending: Map<string, AssistantChatMessage[]>
  abortController: AbortController | null
  /**
   * The full refresh in flight, if any. A refresh asked for the same chat
   * while one runs joins it and has it run once more when it lands, rather
   * than starting its own: each one recomputes the chat's suggestions.
   */
  refreshing: { chatId: string; again: boolean; task: Promise<void> } | null
}
const tracking = new Map<string, ChatTracking>()

function track(workspaceId: string): ChatTracking {
  let value = tracking.get(workspaceId)
  if (!value) {
    value = { chatSeq: 0, summarySeq: 0, pending: new Map(), abortController: null, refreshing: null }
    tracking.set(workspaceId, value)
  }
  return value
}

/**
 * Forget every cached chat. Called on sign-out and on every 401: a store
 * initialised under one account would otherwise be shown, as already loaded,
 * to the next. Composables still holding an old store write into an object
 * nothing reads any more, so an in-flight response cannot leak across.
 */
export function resetAssistantChatState(): void {
  for (const value of tracking.values()) value.abortController?.abort()
  views.clear()
  decisions.clear()
  stores.clear()
  initializers.clear()
  tracking.clear()
}

function savedChatId(workspaceId: string): string | null {
  try { return window.localStorage.getItem(`${ACTIVE_KEY}${workspaceId}`) }
  catch { return null }
}

function remember(workspaceId: string, chatId: string | null) {
  try {
    if (chatId) window.localStorage.setItem(`${ACTIVE_KEY}${workspaceId}`, chatId)
    else window.localStorage.removeItem(`${ACTIVE_KEY}${workspaceId}`)
  } catch { /* hardened browser storage */ }
}

function state(workspaceId: string): ChatState {
  let value = stores.get(workspaceId)
  if (!value) {
    value = reactive<ChatState>({
      workspaceId, summaries: [], activeChatId: null, chat: null,
      capabilities: null, initialized: false, loading: false, busy: false, error: null,
    })
    stores.set(workspaceId, value)
  }
  return value
}

/**
 * A message refused before it reached the server. Distinct from a failed POST,
 * which the transcript keeps as a failed bubble with Retry: this one left no
 * trace, so the composer must get its text back.
 */
export class ChatNotSentError extends Error {}

function requestId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `request-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export function useAssistantChat(workspaceId: string) {
  const store = state(workspaceId)
  const tracked = track(workspaceId)
  const agent = useAgentRun(workspaceId)
  // A sign-out can land between reading the list and opening or creating a
  // chat. Never continue that operation in a subsequent login.
  const currentSession = () => stores.get(workspaceId) === store

  async function loadSummaries() {
    const seq = ++tracked.summarySeq
    const result = await api.get<{ chats: AssistantChatSummary[]; next_cursor?: number | null }>(
      `/api/workspaces/${workspaceId}/assistant/chats?limit=100`,
    )
    while (result.next_cursor != null && seq === tracked.summarySeq) {
      const page = await api.get<typeof result>(`/api/workspaces/${workspaceId}/assistant/chats?limit=100&cursor=${result.next_cursor}`)
      result.chats.push(...page.chats)
      result.next_cursor = page.next_cursor
    }
    if (seq === tracked.summarySeq) store.summaries = result.chats
    return result.chats
  }

  /**
   * Install a chat the server returned, if it is still the one on screen.
   * Messages a send has shown and the server has not yet recorded are carried
   * over, so a refresh landing mid-send does not make them vanish.
   */
  function applyChat(chatId: string, chat: AssistantChat): boolean {
    if (store.activeChatId !== chatId) return false
    const pending = (tracked.pending.get(chatId) ?? [])
      .filter(item => !chat.messages.some(message => message.request_id === item.request_id))
    if (pending.length) chat.transcript = [...chat.transcript, ...pending]
    // Mid-run lightweight refreshes omit suggestions/guided_workflows to skip
    // recomputing 34-capability readiness; keep the previous ones intact.
    if (chat.suggestions == null) {
      chat.suggestions = store.chat?.id === chatId ? (store.chat.suggestions ?? []) : []
    }
    if (chat.guided_workflows == null) {
      chat.guided_workflows = store.chat?.id === chatId ? (store.chat.guided_workflows ?? []) : []
    }
    store.chat = chat
    store.capabilities = chat.capabilities
    // Keep the chat list title in sync when a background LLM rename lands.
    const summary = store.summaries.find(item => item.id === chatId)
    if (summary && summary.title !== chat.title) {
      summary.title = chat.title
      summary.title_source = chat.title_source
    }
    return true
  }

  async function fetchChat(chatId: string, includeSuggestions = true) {
    const seq = ++tracked.chatSeq
    const suffix = includeSuggestions ? '' : '?include_suggestions=false'
    const chat = await api.get<AssistantChat>(`/api/workspaces/${workspaceId}/assistant/chats/${chatId}${suffix}`)
    if (seq === tracked.chatSeq) applyChat(chatId, chat)
  }

  async function refreshTranscript(options: { includeSuggestions?: boolean } = {}) {
    if (!store.activeChatId) return
    if (tracked.refreshing?.chatId === store.activeChatId) {
      await tracked.refreshing.task
      if (!store.activeChatId) return
    }
    await fetchChat(store.activeChatId, options.includeSuggestions ?? false)
  }

  function refresh(): Promise<void> {
    const chatId = store.activeChatId
    if (!chatId) return Promise.resolve()
    const running = tracked.refreshing
    if (running && running.chatId === chatId) {
      // What changed since it started is not in what it will return, so it
      // goes round once more — once, however many asked meanwhile.
      running.again = true
      return running.task
    }
    const entry: NonNullable<ChatTracking['refreshing']> = { chatId, again: false, task: Promise.resolve() }
    entry.task = (async () => {
      try {
        do {
          entry.again = false
          await fetchChat(chatId, true)
          await loadSummaries()
        } while (entry.again && store.activeChatId === chatId)
      } finally {
        if (tracked.refreshing === entry) tracked.refreshing = null
      }
    })()
    tracked.refreshing = entry
    return entry.task
  }

  async function switchChat(chatId: string, summariesLoaded = false) {
    store.loading = true
    try {
      store.activeChatId = chatId
      remember(workspaceId, chatId)
      if (summariesLoaded) await fetchChat(chatId, true)
      else await refresh()
    } catch (error) {
      if (currentSession() && store.activeChatId === chatId) {
        store.activeChatId = store.chat?.id ?? null
        remember(workspaceId, store.activeChatId)
        store.error = String(error)
      }
      throw error
    } finally {
      if (store.activeChatId === chatId || store.activeChatId === store.chat?.id) store.loading = false
    }
  }

  async function createChat() {
    const chat = await api.post<AssistantChat>(`/api/workspaces/${workspaceId}/assistant/chats`)
    if (!currentSession()) return chat
    // A newer chat supersedes whatever load was in flight for the old one.
    tracked.chatSeq++
    store.loading = false
    store.chat = chat
    store.capabilities = chat.capabilities
    store.activeChatId = chat.id
    remember(workspaceId, chat.id)
    await loadSummaries()
    return chat
  }

  async function init() {
    // Idempotent: sends and document changes await this freely without
    // re-fetching summaries and the active chat on every call.
    if (!currentSession() || store.initialized) return
    const existing = initializers.get(workspaceId)
    if (existing) return existing
    const task = (async () => {
      store.loading = true
      try {
        const summaries = await loadSummaries()
        if (!currentSession()) return
        const remembered = savedChatId(workspaceId)
        const target = summaries.find(item => item.id === remembered)?.id ?? summaries[0]?.id
        if (target) await switchChat(target, true)
        else await createChat()
        store.initialized = true
      } finally { store.loading = false }
    })()
    initializers.set(workspaceId, task)
    try { await task }
    finally { if (initializers.get(workspaceId) === task) initializers.delete(workspaceId) }
  }

  async function rename(title: string) {
    const chatId = store.activeChatId
    if (!chatId) return
    const chat = await api.patch<AssistantChat>(
      `/api/workspaces/${workspaceId}/assistant/chats/${chatId}`, { title },
    )
    applyChat(chatId, chat)
    await loadSummaries()
  }

  async function deleteActive() {
    const chatId = store.activeChatId
    if (!chatId) return
    await api.del(`/api/workspaces/${workspaceId}/assistant/chats/${chatId}`)
    if (!currentSession()) return
    views.get(workspaceId)?.delete(chatId)
    if (store.activeChatId !== chatId) {
      await loadSummaries()
      return
    }
    store.activeChatId = null
    store.chat = null
    remember(workspaceId, null)
    const summaries = await loadSummaries()
    if (!currentSession() || store.activeChatId) return
    if (summaries[0]) await switchChat(summaries[0].id)
    else await createChat()
  }

  async function setDocuments(values: Array<AuditDocument | string>) {
    await init()
    if (!currentSession()) return
    const chatId = store.activeChatId
    if (!chatId) return
    const document_ids = values.map(value => typeof value === 'string' ? value : value.id)
    const chat = await api.patch<AssistantChat>(
      `/api/workspaces/${workspaceId}/assistant/chats/${chatId}`, { document_ids },
    )
    applyChat(chatId, chat)
  }

  async function addDocument(document: AuditDocument) {
    await init()
    const ids = new Set(store.chat?.composer_context.document_ids ?? [])
    ids.add(document.id)
    await setDocuments([...ids])
  }

  async function removeDocument(documentId: string) {
    await setDocuments((store.chat?.composer_context.document_ids ?? []).filter(id => id !== documentId))
  }

  function abortSend() {
    if (!tracked.abortController) return
    tracked.abortController.abort()
    tracked.abortController = null
  }

  async function send(
    content: string,
    intent: AssistantMessageIntent = 'auto',
    mode: AgentMode = 'auto',
    options: {
      command?: string | null
      goalTemplate?: string | null
      source?: 'composer' | 'shortcut' | 'tab_button' | 'folder_intake'
      requestedOutcomes?: string[]
      runKind?: 'intake'
      runContext?: Record<string, unknown>
      uiContext?: AssistantUiContext | null
      requestId?: string
    } = {},
  ) {
    const intendedChat = store.activeChatId
    await init()
    if (!currentSession() || (intendedChat && intendedChat !== store.activeChatId)) {
      throw new ChatNotSentError('The open conversation changed. Send again from the original chat.')
    }
    // Never a silent return: the composer has already cleared its draft by the
    // time this runs, so returning nothing here lost the auditor's message
    // with no bubble, no error and no Retry. Refusing says why, and the caller
    // hands the text back to the composer.
    if (!store.activeChatId) await createChat()
    if (!currentSession() || store.activeChatId !== store.chat?.id) throw new ChatNotSentError('Wait for the conversation to open before sending.')
    if (store.busy) throw new ChatNotSentError('The previous message is still being sent. Send this one again in a moment.')
    // The chat this message belongs to, fixed now: switching chats while it is
    // in flight must neither post it to the new chat nor show its reply there.
    const chatId = store.activeChatId
    if (!chatId) throw new ChatNotSentError('No chat is open. Send this again in a moment.')
    store.busy = true
    store.error = null
    const controller = new AbortController()
    tracked.abortController = controller
    const rid = options.requestId ?? requestId()
    // Show the user's message immediately; the server response replaces it.
    const optimistic: AssistantChatMessage = {
      id: `optimistic-${rid}`, ordinal: store.chat?.next_ordinal ?? 0, type: 'message',
      derived: false, role: 'user', kind: 'text', content,
      created_at: new Date().toISOString(), request_id: rid, state: 'pending',
      requested_intent: intent, resolved_intent: null, reply_to_id: null,
      artifact_ids: [], outcome: null, error: null,
    }
    store.chat?.transcript.push(optimistic)
    const pending = tracked.pending.get(chatId) ?? []
    tracked.pending.set(chatId, [...pending, optimistic])
    const settle = () => {
      const left = (tracked.pending.get(chatId) ?? []).filter(item => item.id !== optimistic.id)
      if (left.length) tracked.pending.set(chatId, left)
      else tracked.pending.delete(chatId)
    }
    const payload = {
      content, intent, mode, request_id: rid,
      command: options.command ?? null,
      goal_template: options.goalTemplate ?? null, source: options.source ?? 'composer',
      requested_outcomes: options.requestedOutcomes ?? [],
      run_kind: options.runKind ?? null, run_context: options.runContext ?? null,
      ...(options.uiContext ? { ui_context: options.uiContext } : {}),
    }
    try {
      const result = await api.post<{ outcome: Record<string, unknown>; chat: AssistantChat }>(
        `/api/workspaces/${workspaceId}/assistant/chats/${chatId}/messages`,
        payload,
        { signal: controller.signal },
      )
      settle()
      if (!currentSession()) return undefined
      if (store.activeChatId === chatId) tracked.chatSeq++
      applyChat(chatId, result.chat)
      const runId = String(result.outcome?.run_id ?? '')
      if (runId) await agent.openRun(runId).catch(() => undefined)
      const outcome = result.outcome as { kind?: string; message?: string } | undefined
      if (outcome?.kind === 'error') {
        throw new Error(outcome.message || 'The assistant could not process this message.')
      }
      await loadSummaries()
      // Background LLM titling finishes shortly after the opening message; do
      // one lightweight poll so the refined title appears even on fast turns.
      if (
        result.chat.title_source === 'auto'
        && result.chat.messages.filter(item => item.role === 'user').length === 1
      ) {
        window.setTimeout(() => {
          if (!currentSession() || store.activeChatId !== chatId) return
          if (store.chat?.id === chatId && store.chat.title_source === 'auto') {
            void fetchChat(chatId, false).catch(() => undefined)
          }
        }, 2500)
      }
      return result
    } catch (error) {
      settle()
      if (!currentSession()) return undefined
      const aborted = error instanceof DOMException && error.name === 'AbortError'
      if (aborted) {
        if (store.activeChatId === chatId) {
          await refresh().catch(() => undefined)
          const stillPending = () => Boolean(
            store.activeChatId === chatId
            && store.chat?.messages.some(item => item.request_id === rid && item.state === 'pending'),
          )
          if (stillPending()) {
            void (async () => {
              for (const delay of [250, 500, 1000, 1500]) {
                await new Promise(resolve => window.setTimeout(resolve, delay))
                if (store.activeChatId !== chatId || store.busy || !stillPending()) break
                await refreshTranscript({ includeSuggestions: false }).catch(() => undefined)
              }
              if (store.activeChatId === chatId && !store.busy) {
                await refresh().catch(() => undefined)
              }
            })()
          }
        }
        return undefined
      }
      const detail = error instanceof Error ? error.message : String(error)
      if (store.activeChatId !== chatId) throw error
      store.error = detail
      await refresh().catch(() => undefined)
      // If the server never recorded the message (network/validation error),
      // keep a failed copy in the transcript so Retry stays available.
      if (store.chat && store.activeChatId === chatId) {
        store.chat.transcript = store.chat.transcript.filter(item => item.id !== optimistic.id)
        if (!store.chat.messages.some(item => item.request_id === rid)) {
          store.chat.transcript.push({ ...optimistic, state: 'failed', error: detail })
        }
      }
      throw error
    } finally {
      if (tracked.abortController === controller) tracked.abortController = null
      store.busy = false
    }
  }

  async function retry(message: AssistantChatMessage, mode: AgentMode) {
    return send(message.content, message.requested_intent ?? 'auto', mode, {
      source: 'composer', requestId: message.request_id ?? undefined,
    })
  }

  async function updateArtifact(artifact: AssistantArtifact, changes: Record<string, unknown>) {
    const chatId = store.activeChatId
    if (!chatId) return
    const updated = await api.patch<AssistantArtifact>(
      `/api/workspaces/${workspaceId}/assistant/chats/${chatId}/artifacts/${artifact.id}`,
      { revision: artifact.revision, changes },
    )
    if (store.chat && store.activeChatId === chatId) store.chat.artifacts[artifact.id] = updated
    return updated
  }

  async function rerunArtifact(artifact: AssistantArtifact) {
    const chatId = store.activeChatId
    if (!chatId) return
    const updated = await api.post<AssistantArtifact>(
      `/api/workspaces/${workspaceId}/assistant/chats/${chatId}/artifacts/${artifact.id}/rerun`,
      { revision: artifact.revision },
    )
    if (store.chat && store.activeChatId === chatId) store.chat.artifacts[artifact.id] = updated
    return updated
  }

  return {
    state: readonly(store) as Readonly<ChatState>,
    activeChat: computed(() => store.chat),
    documentIds: computed(() => store.chat?.composer_context.document_ids ?? []),
    init, loadSummaries, refresh, refreshTranscript, createChat, switchChat, rename, deleteActive,
    setDocuments, addDocument, removeDocument, send, abortSend, retry,
    updateArtifact, rerunArtifact,
  }
}
