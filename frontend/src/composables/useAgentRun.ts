import { computed, reactive, readonly, ref, watch } from 'vue'

import { invalidateReads } from '../workspaceReads'
import { api } from '../api'
import type {
  AgentDecision,
  AgentInteraction,
  AgentRun,
  AgentRunStatus,
  AgentRunSummary,
  AssistantStatus,
  WorkspaceChange,
} from '../types'

/**
 * Shared agent-run state, one store per workspace, owned at module scope so
 * the drawer and every tab observe the same run without a global store
 * library. The store owns the EventSource: events drive a debounced refetch
 * of the full run record (simple and always consistent with the backend) and
 * fan `workspace_changed` notifications out to subscribed tabs so they can
 * live-refresh while the agent populates the workspace.
 */

interface AgentState {
  workspaceId: string
  status: AssistantStatus | null
  run: AgentRun | null
  runs: AgentRunSummary[]
  /**
   * Where the assistant is: nowhere, beside the page, or over it.
   *
   * It was a boolean, because the assistant was a sidecar and the console was
   * a route. One panel in three widths replaces both, so "open" is no longer
   * one answer — and the width is the property the console existed to provide.
   */
  panelMode: PanelMode
  panelAutoOpened: boolean
  connected: boolean
  retryRunId: string | null
  starting: boolean
  /** Incremented when the watched run (or a child run forwarded through its SSE stream) emits state events. */
  eventRevision: number
  /** True while a child workflow run is awaiting auditor approval or input. */
  childAttention: boolean
  lastChange: (WorkspaceChange & { at: number }) | null
  /**
   * Live text from the model call in flight. Transient by design: it is never
   * part of the run record, is dropped when the call ends, and exists only so a
   * long generation shows movement instead of a frozen label.
   */
  stream: {
    runId: string; callId: string; stage: string; label: string; text: string
    /** The same call's text, whole up to `STREAM_REPLY_CHARS`: a reply being written, read in full. */
    reply: string
  } | null
  /**
   * Structured read of the same call — headings drafted so far, rows drafted
   * so far — for a response whose raw text (JSON, mostly) is not worth
   * showing a reader directly. Same lifecycle as `stream`: transient, cleared
   * the moment the call settles.
   */
  progress: { runId: string; callId: string; stage: string; items: AgentProgressItem[] } | null
}

export interface AgentProgressItem {
  label: string
  state: 'done' | 'current' | string
}

// Enough of the tail to show the model is producing sense, bounded so a long
// generation cannot grow this without limit.
const STREAM_TAIL_CHARS = 480
// A chat agent's answer streams into its reply bubble, which shows all of it;
// past this the start scrolls off, the same bound a long answer would hit.
const STREAM_REPLY_CHARS = 24_000

type ChangeListener = (change: WorkspaceChange) => void
type InvalidationListener = (kinds: ReadonlySet<string>) => void
export type AgentMode = 'auto' | 'permission'
export type PanelMode = 'closed' | 'docked' | 'expanded'

/** The narrowest a docked panel is drawn, and what the page beside it needs. */
export const PANEL_MIN_WIDTH = 360
/** A surface rail plus a two-pane detail layout that still reads. */
export const PAGE_MIN_WIDTH = 880

/**
 * Below this, a docked panel would leave the page less than it needs, so a
 * request to dock is answered by expanding instead. It is the panel's
 * *narrowest* width plus the page's, not its default width: the docked panel
 * shrinks to fit. Sized from the default (1320) it put a 1280px laptop — the
 * commonest width there is — into the expanded panel every time, where the
 * chat covers the page and the Dock button did nothing.
 */
export const EXPAND_BELOW = PANEL_MIN_WIDTH + PAGE_MIN_WIDTH

/** What the window can actually accommodate, whatever was asked for. */
export function affordableMode(mode: PanelMode): PanelMode {
  if (mode !== 'docked') return mode
  const width = typeof window === 'undefined' ? EXPAND_BELOW : window.innerWidth
  return width < EXPAND_BELOW ? 'expanded' : 'docked'
}

const MODE_STORAGE_KEY = 'audit-workbench:agent-mode'
const PANEL_STORAGE_PREFIX = 'audit-workbench:agent-panel-open:'

/**
 * The mode this workspace was last left in, so reopening restores the width
 * that was being worked in rather than always the narrow one.
 */
function savedPanelState(workspaceId: string): PanelMode {
  try {
    const value = window.localStorage.getItem(`${PANEL_STORAGE_PREFIX}${workspaceId}`)
    // No preference recorded yet for this workspace: open by default.
    if (value === null) return 'docked'
    if (value === 'expanded') return 'expanded'
    // `true` is what the drawer's boolean wrote; it means docked.
    return value === 'docked' || value === 'true' ? 'docked' : 'closed'
  } catch {
    return 'docked'
  }
}

function rememberPanelState(workspaceId: string, mode: PanelMode) {
  try {
    window.localStorage.setItem(`${PANEL_STORAGE_PREFIX}${workspaceId}`, mode)
  } catch {
    /* Storage can be unavailable in hardened/private browser contexts. */
  }
}

function savedMode(): AgentMode {
  try {
    return window.localStorage.getItem(MODE_STORAGE_KEY) === 'permission'
      ? 'permission'
      : 'auto'
  } catch {
    return 'auto'
  }
}

// One launch preference is shared by every assistant entry point. Individual
// runs still persist their selected mode in the backend once they start.
const launchMode = ref<AgentMode>(savedMode())
watch(launchMode, (mode) => {
  try {
    window.localStorage.setItem(MODE_STORAGE_KEY, mode)
  } catch {
    /* Storage can be unavailable in hardened/private browser contexts. */
  }
})

const stores = new Map<string, AgentState>()
const listeners = new Map<string, Set<ChangeListener>>()
const invalidationListeners = new Map<string, Set<InvalidationListener>>()
const sources = new Map<string, EventSource>()
// The workspace shell owns the connection. Panels and tabs only observe it.
interface Session {
  owners: number
  detached: boolean
  initialized: boolean
  initializing?: Promise<void>
  selection: number
  refresh: number
  history: number
  runId?: string
  cursor: number
}
const sessions = new WeakMap<AgentState, Session>()
function session(store: AgentState) {
  let value = sessions.get(store)
  if (!value) {
    value = { owners: 0, detached: false, initialized: false, selection: 0, refresh: 0, history: 0, cursor: 0 }
    sessions.set(store, value)
  }
  return value
}
function attached(store: AgentState) {
  return stores.get(store.workspaceId) === store && !session(store).detached
}
const refetchTimers = new Map<string, number>()
const invalidationKinds = new Map<string, Set<string>>()
const invalidationTimers = new Map<string, number>()
interface CachedRun {
  key: string
  run?: AgentRun
  inflight?: Promise<AgentRun>
}
const runCache = new Map<string, CachedRun>()
const MAX_RUN_CACHE = 40

export const ACTIVE_STATUSES = new Set([
  'queued',
  'interpreting',
  'executing',
  'awaiting_approval',
  'awaiting_input',
  'verifying',
  'paused',
])

/**
 * The run-status vocabulary, owned here so a new status is added in one place
 * rather than in each list that happens to enumerate it.
 * `completed_with_failures` is a run that committed real work and left some
 * units unsettled — finished, but not cleanly, and worth the user's attention.
 */
export const COMPLETED_STATUSES: AgentRunStatus[] = [
  'completed',
  'completed_with_open_items',
  'completed_with_issues',
  'completed_with_failures',
]
export const FAILURE_STATUSES: AgentRunStatus[] = ['failed', 'completed_with_failures']
export const TERMINAL_STATUSES: AgentRunStatus[] = [
  ...COMPLETED_STATUSES,
  'failed',
  'cancelled',
]

function state(workspaceId: string): AgentState {
  let existing = stores.get(workspaceId)
  if (!existing) {
    existing = reactive<AgentState>({
      workspaceId,
      status: null,
      run: null,
      runs: [],
      // The assistant starts out of the way unless the user explicitly left it
      // open or a run requires their attention.
      panelMode: affordableMode(savedPanelState(workspaceId)),
      panelAutoOpened: false,
      connected: false,
      retryRunId: null,
      starting: false,
      eventRevision: 0,
      childAttention: false,
      lastChange: null,
      stream: null,
      progress: null,
    })
    stores.set(workspaceId, existing)
  }
  return existing
}

/**
 * Show the panel without touching the saved preference. A run started from
 * another surface has to be watchable there and then, and the panel closes
 * again when the run settles rather than becoming the new default — that is
 * what `panelAutoOpened` means. An already-expanded panel stays expanded.
 */
function showPanel(store: AgentState) {
  if (store.panelMode !== 'closed') return
  store.panelMode = affordableMode('docked')
  store.panelAutoOpened = true
}

function emitChange(workspaceId: string, change: WorkspaceChange) {
  state(workspaceId).lastChange = { ...change, at: Date.now() }
  for (const listener of listeners.get(workspaceId) ?? []) listener(change)
  scheduleInvalidation(workspaceId, change.kind)
}

function scheduleInvalidation(workspaceId: string, kind = '*') {
  invalidateReads(workspaceId)
  const kinds = invalidationKinds.get(workspaceId) ?? new Set<string>()
  kinds.add(kind)
  invalidationKinds.set(workspaceId, kinds)
  // A single commit can emit an artifact event, a revision event, and several
  // run-projection events. Collapse that burst into one workspace reload.
  const existing = invalidationTimers.get(workspaceId)
  if (existing) window.clearTimeout(existing)
  invalidationTimers.set(
    workspaceId,
    window.setTimeout(() => {
      invalidationTimers.delete(workspaceId)
      invalidationKinds.delete(workspaceId)
      for (const listener of invalidationListeners.get(workspaceId) ?? []) listener(kinds)
    }, 180),
  )
}

function disconnect(workspaceId: string) {
  window.clearTimeout(refetchTimers.get(workspaceId))
  refetchTimers.delete(workspaceId)
  session(state(workspaceId)).refresh++
  sources.get(workspaceId)?.close()
  sources.delete(workspaceId)
  state(workspaceId).connected = false
  state(workspaceId).childAttention = false
  state(workspaceId).stream = null
  state(workspaceId).progress = null
}

function scheduleRefetch(workspaceId: string, runId: string, attempt = 0) {
  // Events arrive in bursts; one refetch ~150ms after the last event of a
  // burst keeps the record consistent without hammering the API.
  const existing = refetchTimers.get(workspaceId)
  if (existing) window.clearTimeout(existing)
  refetchTimers.set(
    workspaceId,
    window.setTimeout(async () => {
      refetchTimers.delete(workspaceId)
      const store = state(workspaceId)
      const life = session(store)
      const seq = ++life.refresh
      try {
        const run = await api.get<AgentRun>(
          `/api/workspaces/${workspaceId}/agent/runs/${runId}`,
        )
        if (attached(store) && life.refresh === seq && store.run?.id === runId) {
          store.run = run
          store.retryRunId = null
          store.eventRevision += 1
          if (
            run.status === 'awaiting_approval' ||
            run.status === 'awaiting_input' ||
            FAILURE_STATUSES.includes(run.status) ||
            store.childAttention
          ) {
            showPanel(store)
          } else if (
            store.panelAutoOpened &&
            [...COMPLETED_STATUSES, 'cancelled'].includes(run.status)
          ) {
            store.panelMode = affordableMode(savedPanelState(workspaceId))
            store.panelAutoOpened = false
          }
        }
      } catch {
        // stream_end has no next event. Retry the final read too, then
        // offer a manual refresh without sending the command a second time.
        if (!attached(store) || seq !== life.refresh || store.run?.id !== runId) return
        if (attempt < 2) scheduleRefetch(workspaceId, runId, attempt + 1)
        else store.retryRunId = runId
      }
    }, 150 * 5 ** attempt),
  )
}

function connect(workspaceId: string, runId: string) {
  const store = state(workspaceId)
  const life = session(store)
  if (!attached(store) || (life.runId === runId && sources.has(workspaceId))) return
  disconnect(workspaceId)
  if (life.runId !== runId) life.cursor = 0
  life.runId = runId
  const source = new EventSource(
    `/api/workspaces/${workspaceId}/agent/runs/${runId}/events?cursor=${life.cursor}`,
  )
  sources.set(workspaceId, source)
  function listen(type: string, handler: (event: MessageEvent) => void) {
    source.addEventListener(type, event => {
      if (sources.get(workspaceId) !== source) return
      const message = event as MessageEvent
      const seq = Number(message.lastEventId)
      if (Number.isSafeInteger(seq)) life.cursor = Math.max(life.cursor, seq)
      handler(message)
    })
  }
  source.onopen = () => {
    if (sources.get(workspaceId) !== source) return
    store.connected = true
    store.retryRunId = null
  }
  source.onerror = () => {
    if (sources.get(workspaceId) !== source) return
    store.connected = false
    // Browsers retry transient failures with Last-Event-ID. A permanently
    // closed stream needs an explicit reopen from the last observed cursor.
    if (source.readyState === 2) {
      disconnect(workspaceId)
      store.retryRunId = runId
    }
  }
  const refetch = () => scheduleRefetch(workspaceId, runId)
  for (const type of [
    'run_status',
    'task_update',
    'approval_request',
    'approval_resolved',
    'message',
    'narration',
    'milestone',
    'warning',
    'summary_ready',
    'command_queued',
    'graph_update',
    'action_update',
    'interaction_request',
    'interaction_resolved',
    'action_conflict',
    'activity_update',
    'workflow_resolved',
    'workflow_explanation',
    'stage_update',
    'unit_update',
    'unit_retry',
    'stage_summary',
    'checkpoint_request',
    'checkpoint_resolved',
    'interaction_response_stored',
    'approval_response_stored',
    'evidence_available',
    'child_run',
    'plan_update',
    'context_read',
  ]) {
    listen(type, refetch)
  }
  // Track attention state on child runs forwarded through the parent loop's
  // stream so Ask-first approvals and interactions surface immediately instead
  // of stalling until a manual reload.
  for (const type of ['approval_request', 'interaction_request', 'checkpoint_request']) {
    listen(type, (event) => {
      try {
        const payload = JSON.parse((event as MessageEvent).data)
        if (payload?.data?.child_run_id) store.childAttention = true
      } catch { /* ignore malformed frame */ }
    })
  }
  for (const type of ['approval_resolved', 'interaction_resolved', 'checkpoint_resolved']) {
    listen(type, (event) => {
      try {
        const payload = JSON.parse((event as MessageEvent).data)
        if (payload?.data?.child_run_id) store.childAttention = false
      } catch { /* ignore malformed frame */ }
    })
  }
  listen('run_status', (event) => {
    try {
      const payload = JSON.parse((event as MessageEvent).data)
      if (!payload?.data?.child_run_id) return
      const childStatus = String(payload.data.status ?? '')
      store.childAttention = ['awaiting_approval', 'awaiting_input', ...FAILURE_STATUSES].includes(childStatus)
    } catch { /* ignore malformed frame */ }
  })
  // Deliberately not in the list above: streamed text carries its own payload
  // and must never trigger a refetch of the run record, which is exactly the
  // cost this event exists to avoid.
  listen('model_stream', (event) => {
    try {
      const payload = JSON.parse((event as MessageEvent).data)
      const { call_id: callId, stage, label, text, child_run_id: childRunId } = payload.data as {
        call_id: string
        stage: string
        label: string
        text: string
        child_run_id?: string
      }
      // Accumulate within one call only. A new call id starts a new tail, so
      // two calls of the same stage never run together into one block.
      const same = store.stream?.callId === callId
      const current = same ? store.stream!.text : ''
      const reply = same ? store.stream!.reply : ''
      store.stream = {
        runId: childRunId || runId,
        callId,
        stage,
        label,
        text: (current + text).slice(-STREAM_TAIL_CHARS),
        reply: (reply + text).slice(-STREAM_REPLY_CHARS),
      }
    } catch {
      /* malformed frame — the next one replaces it */
    }
  })
  // Deliberately not in the refetch list either: a structured progress read is
  // a projection of the same in-flight call the text stream carries, not a
  // change to durable run state.
  listen('model_progress', (event) => {
    try {
      const payload = JSON.parse((event as MessageEvent).data)
      const { call_id: callId, stage, items, child_run_id: childRunId } = payload.data as {
        call_id: string
        stage: string
        items: AgentProgressItem[]
        child_run_id?: string
      }
      store.progress = { runId: childRunId || runId, callId, stage, items }
    } catch {
      /* malformed frame — the next one replaces it */
    }
  })
  // A settled unit or stage means the call that was streaming is over; leaving
  // its text on screen would attribute finished work to work still in flight.
  for (const type of ['unit_update', 'stage_update', 'run_status', 'stream_end']) {
    listen(type, () => {
      store.stream = null
      store.progress = null
    })
  }
  listen('workspace_revision', () => {
    refetch()
    scheduleInvalidation(workspaceId)
  })
  listen('workspace_changed', (event) => {
    refetch()
    try {
      const payload = JSON.parse((event as MessageEvent).data)
      emitChange(workspaceId, payload.data as WorkspaceChange)
    } catch {
      /* malformed event — refetch still keeps state consistent */
    }
  })
  listen('stream_end', () => {
    disconnect(workspaceId)
    scheduleRefetch(workspaceId, runId)
    void loadRuns(workspaceId).catch(() => undefined)
  })
}

async function loadRuns(workspaceId: string) {
  const store = state(workspaceId)
  const life = session(store)
  const seq = ++life.history
  const runs = (
    await api.get<{ runs: AgentRunSummary[] }>(
      `/api/workspaces/${workspaceId}/agent/runs?compact=true`,
    )
  ).runs
  if (attached(store) && life.history === seq) store.runs = runs
  return store.runs
}

/**
 * Drop every live stream and cached store. Called on sign-out: these maps are
 * module-global and keyed by workspace id, so without this the next account to
 * sign in on the same page would inherit the previous one's open EventSources
 * and agent state.
 */
export function resetAgentState() {
  for (const workspaceId of [...sources.keys()]) disconnect(workspaceId)
  for (const timer of refetchTimers.values()) window.clearTimeout(timer)
  for (const timer of invalidationTimers.values()) window.clearTimeout(timer)
  refetchTimers.clear()
  invalidationTimers.clear()
  invalidationKinds.clear()
  runCache.clear()
  stores.clear()
  listeners.clear()
  invalidationListeners.clear()
}

export function useAgentRun(workspaceId: string) {
  const store = state(workspaceId)

  const life = session(store)
  function acquire() {
    life.owners++
    life.detached = false
    void init()
    let released = false
    return () => {
      if (released) return
      released = true
      if (--life.owners || !attached(store)) return
      life.detached = true
      life.initialized = false
      life.initializing = undefined
      life.selection++
      life.history++
      disconnect(workspaceId)
      window.clearTimeout(invalidationTimers.get(workspaceId))
      invalidationTimers.delete(workspaceId)
      invalidationKinds.delete(workspaceId)
    }
  }

  const isActive = computed(
    () => !!store.run && ACTIVE_STATUSES.has(store.run.status),
  )
  const pendingApproval = computed(
    () => store.run?.approvals.find((a) => a.status === 'pending') ?? null,
  )
  const pendingInteraction = computed(
    () => store.run?.interactions?.find((item) => item.status === 'pending') ?? null,
  )

  async function refreshStatus() {
    try {
      store.status = await api.get<AssistantStatus>('/api/agent/status')
    } catch {
      store.status = {
        configured: false,
        backend: '',
        model: '',
        base_url: '',
      }
    }
  }

  /** Load history and reattach to a still-active run (e.g. after a reload). */
  async function init() {
    if (!attached(store) || life.initialized) return
    if (life.initializing) return life.initializing
    const selection = life.selection
    const task = (async () => {
      const [, runs] = await Promise.all([refreshStatus(), loadRuns(workspaceId)])
      if (!attached(store) || selection !== life.selection) return
      const latest = runs.find(r => ACTIVE_STATUSES.has(r.status)) ?? runs[0]
      if (latest) await openRun(latest.id)
    })()
    life.initializing = task
    try {
      await task
      if (life.initializing === task) life.initialized = true
    } catch {
      // Let the next open retry a failed initial request.
    } finally {
      if (life.initializing === task) life.initializing = undefined
    }
  }

  async function openRun(runId: string) {
    if (!attached(store)) return
    const selection = ++life.selection
    const refresh = ++life.refresh
    const run = await api.get<AgentRun>(
      `/api/workspaces/${workspaceId}/agent/runs/${runId}`,
    ).catch(error => {
      if (attached(store) && selection === life.selection) store.retryRunId = runId
      throw error
    })
    if (!attached(store) || selection !== life.selection) return
    if (store.run?.id === runId && life.refresh !== refresh && sources.has(workspaceId)) return
    store.run = run
    store.retryRunId = null
    if (
      store.run.status === 'awaiting_approval' ||
      store.run.status === 'awaiting_input' ||
      FAILURE_STATUSES.includes(store.run.status)
    ) {
      showPanel(store)
    }
    if (ACTIVE_STATUSES.has(store.run.status)) connect(workspaceId, runId)
    else disconnect(workspaceId)
  }

  async function startCommand(
    mode: AgentMode,
    text: string,
    goalTemplate?: string,
    source: 'chat' | 'goal_template' | 'tab_button' | 'follow_up' = goalTemplate ? 'goal_template' : 'chat',
  ) {
    const selection = ++life.selection
    store.starting = true
    try {
      const run = await api.post<AgentRun>(
        `/api/workspaces/${workspaceId}/agent/runs`,
        { mode, command: { source, text: text.trim(), goal_template: goalTemplate || null } },
      )
      if (!attached(store) || life.selection !== selection) return run
      store.run = run
      store.retryRunId = null
      showPanel(store)
      connect(workspaceId, run.id)
      void loadRuns(workspaceId).catch(() => undefined)
      return run
    } finally {
      store.starting = false
    }
  }

  async function control(action: 'pause' | 'resume' | 'cancel') {
    const id = store.run?.id
    if (!id) return
    await api.post(`/api/workspaces/${workspaceId}/agent/runs/${id}/${action}`)
    if (attached(store) && store.run?.id === id) await openRun(id)
  }

  /** Steer a live run, or spawn a linked follow-up run after completion. */
  async function sendMessage(content: string) {
    if (!store.run) return startCommand(launchMode.value, content)
    const response = await api.post<{ handled: string; run: AgentRun }>(
      `/api/workspaces/${workspaceId}/agent/runs/${store.run.id}/messages`,
      { content },
    )
    if (!attached(store)) return response
    if (response.handled === 'follow_up_run') {
      life.selection++
      store.run = response.run
      connect(workspaceId, response.run.id)
      void loadRuns(workspaceId).catch(() => undefined)
    } else {
      scheduleRefetch(workspaceId, store.run.id)
    }
    return response
  }

  async function respond(interaction: AgentInteraction, response: Record<string, unknown>) {
    if (!store.run) return
    await api.post(
      `/api/workspaces/${workspaceId}/agent/runs/${store.run.id}/interactions/${interaction.id}/respond`,
      response,
    )
    scheduleRefetch(workspaceId, store.run.id)
  }

  async function decide(approvalId: string, decisions: AgentDecision[]) {
    if (!store.run) return
    await api.post(
      `/api/workspaces/${workspaceId}/agent/runs/${store.run.id}/approvals/${approvalId}`,
      { decisions },
    )
    scheduleRefetch(workspaceId, store.run.id)
  }

  /** Tabs subscribe to live workspace changes; returns an unsubscribe. */
  function onWorkspaceChanged(listener: ChangeListener): () => void {
    let set = listeners.get(workspaceId)
    if (!set) {
      set = new Set()
      listeners.set(workspaceId, set)
    }
    set.add(listener)
    return () => set!.delete(listener)
  }

  /**
   * Subscribe to durable workspace mutations. Unlike the detailed change
   * stream, this also fires when a commit only exposes a revision advance.
   * Notifications are debounced across a burst of related agent events.
   */
  function onWorkspaceInvalidated(listener: () => void, unrelated: readonly string[] = []): () => void {
    // Skip only when *every* event is known to be unrelated. A revision
    // without a kind, an import, or a new artifact type always refreshes.
    const notify: InvalidationListener = kinds => {
      if ([...kinds].some(kind => !unrelated.includes(kind))) listener()
    }
    let set = invalidationListeners.get(workspaceId)
    if (!set) {
      set = new Set()
      invalidationListeners.set(workspaceId, set)
    }
    set.add(notify)
    return () => set!.delete(notify)
  }

  /**
   * Fetch one run record, sharing cached/in-flight reads across surfaces
   * (`TurnActivity` and `PlanSpine`) when they inspect the same historical run.
   */
  async function fetchRun(runId: string, cacheKey = runId): Promise<AgentRun> {
    if (store.run?.id === runId) return store.run
    const id = `${workspaceId}:${runId}`
    const existing = runCache.get(id)
    if (existing && existing.key === cacheKey) {
      if (existing.run) return existing.run
      if (existing.inflight) return existing.inflight
    }
    const inflight = api
      .get<AgentRun>(`/api/workspaces/${workspaceId}/agent/runs/${runId}`)
      .then((run) => {
        if (runCache.get(id)?.inflight === inflight) {
          runCache.set(id, { key: cacheKey, run })
        }
        if (runCache.size > MAX_RUN_CACHE) {
          const oldest = runCache.keys().next().value
          if (oldest) runCache.delete(oldest)
        }
        return run
      })
      .catch((error) => {
        if (runCache.get(id)?.inflight === inflight) runCache.delete(id)
        throw error
      })
    runCache.set(id, { key: cacheKey, inflight })
    return inflight
  }

  return {
    state: readonly(store) as Readonly<AgentState>,
    launchMode,
    isActive,
    pendingApproval,
    pendingInteraction,
    init,
    refreshStatus,
    loadRuns: () => loadRuns(workspaceId),
    fetchRun,
    openRun,
    startCommand,
    acquire,
    pause: () => control('pause'),
    resume: () => control('resume'),
    cancel: () => control('cancel'),
    sendMessage,
    decide,
    respond,
    onWorkspaceChanged,
    onWorkspaceInvalidated,
    /**
     * Publish an invalidation for a durable change made outside an agent run.
     * The bus is otherwise fed only by a run's event stream, so a plain REST
     * mutation — a folder import above all — leaves every subscribed surface
     * showing the workspace as it stood before it.
     */
    invalidateWorkspace: () => scheduleInvalidation(workspaceId),
    /**
     * Show the sidecar without touching the saved preference. A run started
     * from another surface has to be watchable there and then, and the drawer
     * closes again when the run settles rather than becoming the new default —
     * that is what `drawerAutoOpened` means.
     */
    openPanel: () => { showPanel(store) },
    /** Closed ⇄ the last open mode; the width is a preference, not a default. */
    togglePanel: () => {
      const next: PanelMode = store.panelMode === 'closed'
        ? affordableMode(savedPanelState(workspaceId) === 'expanded' ? 'expanded' : 'docked')
        : 'closed'
      store.panelMode = next
      store.panelAutoOpened = false
      rememberPanelState(workspaceId, next)
    },
    setPanelMode: (mode: PanelMode, persist = true) => {
      store.panelMode = affordableMode(mode)
      store.panelAutoOpened = false
      if (persist) rememberPanelState(workspaceId, store.panelMode)
    },
  }
}
