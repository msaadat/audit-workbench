<script setup lang="ts">
import { useScrollMemory } from '../../composables/usePageMemory'
import { snapshot } from '../../workspaceReads'
import { computed, inject, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import Drawer from 'primevue/drawer'
import InputText from 'primevue/inputtext'
import Popover from 'primevue/popover'
import Tag from 'primevue/tag'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { api, ApiError } from '../../api'
import { sentenceCase } from '../../format'
import type { AgentRunSummary } from '../../types'
import { useAgentRun } from '../../composables/useAgentRun'
import { useAssistantChat } from '../../composables/useAssistantChat'
import { binderCreateKey } from '../../composables/useBinderCreate'
import { useBinderFiles } from '../../composables/useBinderFiles'
import { workspaceContextKey } from '../../composables/useWorkspaceContext'
import ChatList from '../agent/ChatList.vue'
import ConsoleThread from '../agent/ConsoleThread.vue'
import { buildRail } from '../shell/binderRail'
import UiStateIcon from '../ui/UiStateIcon.vue'
import UiLoading from '../ui/UiLoading.vue'
import OverviewStatus from './OverviewStatus.vue'
import { nextRow, overviewSections, strip, suggestions } from './overviewStatus'
import type { OverviewPayload } from './overviewStatus'

/**
 * The binder layout's landing page (docs/ui-redesign.md §5).
 *
 * Two clean, non-colliding modes instead of two stacked scroll boxes:
 * - Overview mode (default on arrival): compact summary grid on the canvas with
 *   a docked composer + single suggested strip at the bottom, and a one-click
 *   pill to resume an existing conversation. Zero clipped transcript.
 * - Chat mode (on sending a message, picking a suggestion, clicking Continue,
 *   or arriving during a live run): status collapses to a single top strip and
 *   the conversation gets the full viewport height.
 */

const { workspace, phases, refreshed, reload } = inject(workspaceContextKey)!
const create = inject(binderCreateKey, null)
const vRememberScroll = useScrollMemory()
const confirm = useConfirm()
const toast = useToast()
const agent = useAgentRun(workspace.value.id)
const chats = useAssistantChat(workspace.value.id)
const { files, load: loadFiles } = useBinderFiles(workspace.value.id)

const payload = ref(snapshot<OverviewPayload>(`/api/workspaces/${workspace.value.id}/engagement/overview`))
const failed = ref('')
const threadRef = ref<InstanceType<typeof ConsoleThread> | null>(null)
const chatMenu = ref<InstanceType<typeof Popover> | null>(null)

const briefOpen = ref(false)
const briefEntity = ref('')
const briefPeriod = ref('')
const briefBusy = ref(false)

function openBrief() {
  briefEntity.value = payload.value?.entity ?? ''
  briefPeriod.value = payload.value?.period ?? ''
  briefOpen.value = true
}

async function saveBrief() {
  briefBusy.value = true
  try {
    await api.patch(`/api/workspaces/${workspace.value.id}/planning`, {
      context: { entity: briefEntity.value.trim(), period: briefPeriod.value.trim() },
    })
    briefOpen.value = false
    await reload()
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not save brief', detail: error instanceof ApiError ? error.message : String(error), life: 5000 })
  } finally {
    briefBusy.value = false
  }
}

const runsOpen = ref(false)
const runsLoading = ref(false)
const runs = ref<AgentRunSummary[]>([])

async function openRuns() {
  runsOpen.value = true
  runsLoading.value = true
  try {
    const data = await api.get<{ runs: AgentRunSummary[] }>(`/api/workspaces/${workspace.value.id}/agent/runs?compact=true`)
    runs.value = data.runs ?? []
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not load runs', detail: error instanceof ApiError ? error.message : String(error), life: 5000 })
  } finally {
    runsLoading.value = false
  }
}

function runSeverity(status: string): 'success' | 'danger' | 'warn' | 'info' | 'secondary' {
  if (status === 'completed') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'awaiting_approval' || status === 'awaiting_input' || status === 'interrupted') return 'warn'
  if (status === 'running' || status === 'queued') return 'info'
  return 'secondary'
}

function formatDuration(ms: number | null | undefined): string {
  if (!ms || ms < 0) return ''
  if (ms < 1000) return `${ms}ms`
  const secs = Math.round(ms / 1000)
  return secs < 60 ? `${secs}s` : `${Math.floor(secs / 60)}m ${secs % 60}s`
}

function formatRunDate(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function chatFailed(error: unknown) {
  toast.add({ severity: 'error', summary: 'Could not open chat', detail: String(error), life: 5000 })
}
function pickChat(id: string) {
  void chats.switchChat(id).catch(chatFailed)
  chatOpen.value = true
  chatMenu.value?.hide()
}

function startNewChat() {
  void chats.createChat().catch(chatFailed)
  chatOpen.value = true
  chatMenu.value?.hide()
}

let loadSeq = 0
async function load() {
  const seq = ++loadSeq
  try {
    const result = await api.get<OverviewPayload>(`/api/workspaces/${workspace.value.id}/engagement/overview`)
    if (seq !== loadSeq) return
    payload.value = result
    failed.value = ''
  } catch (error) {
    if (seq !== loadSeq) return
    failed.value = error instanceof Error ? error.message : String(error)
  }
}

watch(refreshed ?? phases, () => { void load() })
onMounted(() => {
  void load()
  if (!files.tree) void loadFiles()
})

const runLive = computed(() => agent.isActive.value)
const activeRun = computed(() => runLive.value ? agent.state.run : null)
const runControlBusy = ref(false)
const chatOpen = ref(runLive.value)
watch(runLive, live => { if (live) chatOpen.value = true })
watch(() => chats.state.busy, busy => { if (busy) chatOpen.value = true })
watch(runLive, (live, was) => { if (was && !live) void load() })

function openActiveRun() {
  const targetChatId = activeRun.value?.chat_id
  if (targetChatId && targetChatId !== chats.state.activeChatId) {
    void chats.switchChat(targetChatId).catch(chatFailed)
  }
  chatOpen.value = true
}

async function controlActiveRun(action: 'pause' | 'resume') {
  if (runControlBusy.value) return
  runControlBusy.value = true
  try {
    if (action === 'pause') await agent.pause()
    else await agent.resume()
  } catch (error) {
    toast.add({
      severity: 'error',
      summary: action === 'pause' ? 'Could not pause run' : 'Could not resume run',
      detail: error instanceof ApiError ? error.message : String(error),
      life: 5000,
    })
  } finally {
    runControlBusy.value = false
  }
}

function stopActiveRun() {
  confirm.require({
    header: 'Stop the run',
    message: 'Stop the agent here? Work already committed to the workspace is kept.',
    icon: 'aw-icon aw-icon-circle-stop',
    acceptProps: { label: 'Stop', severity: 'danger' },
    rejectProps: { label: 'Keep going', severity: 'secondary', outlined: true },
    accept: async () => {
      runControlBusy.value = true
      try {
        await agent.cancel()
      } catch (error) {
        toast.add({
          severity: 'error',
          summary: 'Could not stop the run',
          detail: error instanceof ApiError ? error.message : String(error),
          life: 5000,
        })
      } finally {
        runControlBusy.value = false
      }
    },
  })
}

const sections = computed(() => payload.value ? overviewSections(payload.value, buildRail(files.tree, files.reviewCount)) : [])
const offered = computed(() => payload.value ? suggestions(payload.value, sections.value) : [])
const stripParts = computed(() => payload.value
  ? strip(payload.value, sections.value, runLive.value && agent.state.run ? { status: agent.state.run.status } : null)
  : [])
const next = computed(() => nextRow(sections.value))

const recentChatTitle = computed(() => {
  const active = chats.state.chat
  if (!active?.messages.length) return ''
  return active.title || 'Previous conversation'
})
const hasChats = computed(() => chats.state.summaries.length > 0)

function suggest(message: string) {
  chatOpen.value = true
  void threadRef.value?.send(message, 'act', undefined, 'shortcut')
}
</script>

<template>
  <div class="overview" :class="{ 'overview--chat': chatOpen }">
    <!-- Chat mode: single-line status strip at the top -->
    <div v-if="chatOpen" class="strip">
      <div class="strip-inner">
        <UiStateIcon v-if="next" state="next" />
        <span class="strip-text">
          <template v-for="(part, index) in stripParts" :key="index">
            <span v-if="index" class="sep" aria-hidden="true">·</span>{{ part }}
          </template>
          <template v-if="!stripParts.length">{{ payload?.name ?? workspace.name }}</template>
        </span>
        <Button
          label="Show overview"
          icon="aw-icon aw-icon-chevron-down"
          icon-pos="right"
          text
          size="small"
          severity="secondary"
          @click="chatOpen = false"
        />
      </div>
    </div>

    <!-- Overview mode: calm summary canvas above the docked composer -->
    <div v-else v-remember-scroll="'overview'" class="status-canvas">
      <div class="status-inner">
        <p v-if="failed && !payload" class="failed">Could not read where the engagement stands: {{ failed }}</p>
        <OverviewStatus
          v-else-if="payload"
          :workspace-id="workspace.id"
          :payload="payload"
          :sections="sections"
          :create="create"
          :recent-chat-title="recentChatTitle"
          :active-run="activeRun"
          :run-control-busy="runControlBusy"
          @open-chat="chatOpen = true"
          @open-run="openActiveRun"
          @pause-run="controlActiveRun('pause')"
          @resume-run="controlActiveRun('resume')"
          @stop-run="stopActiveRun"
          @open-brief="openBrief"
          @open-runs="openRuns"
        />
        <UiLoading v-else label="Reading the engagement…" />
      </div>
    </div>

    <!-- Composer dock (Overview mode) OR full conversation thread (Chat mode) -->
    <div class="chat" :class="{ 'chat--dock': !chatOpen }">
      <ConsoleThread
        ref="threadRef"
        :workspace="workspace"
        :hide-transcript="!chatOpen"
        hide-next-steps
        default-scope="Looking at: whole engagement"
      >
        <template #head-actions>
          <Button
            icon="aw-icon aw-icon-messages-square"
            text
            size="small"
            severity="secondary"
            aria-label="Chats"
            v-tooltip.bottom="'Chats'"
            @click="chatMenu?.toggle($event)"
          />
        </template>
        <template #above-composer>
          <div v-if="!chatOpen && (offered.length || hasChats)" class="dock-bar">
            <div v-if="offered.length" class="suggestions" aria-label="Suggested">
              <span class="suggestions-label">Suggested</span>
              <button
                v-for="item in offered"
                :key="item.label"
                type="button"
                class="suggest-chip"
                :disabled="chats.state.busy"
                @click="suggest(item.message)"
              >{{ item.label }}</button>
            </div>
            <span class="grow" />
            <Button
              v-if="hasChats"
              icon="aw-icon aw-icon-messages-square"
              label="Chats"
              text
              size="small"
              severity="secondary"
              @click="chatMenu?.toggle($event)"
            />
          </div>
        </template>
      </ConsoleThread>
    </div>

    <Popover ref="chatMenu">
      <div class="chat-popover">
        <ChatList
          :chats="chats.state.summaries"
          :activeId="chats.state.activeChatId"
          @select="pickChat"
          @create="startNewChat"
          @rename="chatMenu?.hide(); threadRef?.rename()"
          @remove="chatMenu?.hide(); threadRef?.remove()"
        />
      </div>
    </Popover>

    <Dialog v-model:visible="briefOpen" modal header="Engagement brief" :closable="!briefBusy" :style="{ width: 'min(28rem, 96vw)' }">
      <form class="brief-form" @submit.prevent="saveBrief">
        <label class="brief-field">
          <span class="aw-label">Entity</span>
          <InputText v-model="briefEntity" placeholder="e.g. Global Bank" :disabled="briefBusy" autofocus />
        </label>
        <label class="brief-field">
          <span class="aw-label">Period</span>
          <InputText v-model="briefPeriod" placeholder="e.g. FY26 (1 Apr 2025 – 31 Mar 2026)" :disabled="briefBusy" />
        </label>
        <div class="brief-actions">
          <Button label="Cancel" size="small" outlined severity="secondary" :disabled="briefBusy" @click="briefOpen = false" />
          <Button type="submit" label="Save" size="small" :loading="briefBusy" />
        </div>
      </form>
    </Dialog>

    <Drawer v-model:visible="runsOpen" position="right" header="All runs" :style="{ width: 'min(34rem, 96vw)' }">
      <UiLoading v-if="runsLoading" label="Loading runs…" />
      <p v-else-if="!runs.length" class="aw-type-meta">No runs yet in this engagement.</p>
      <ul v-else class="runs-list">
        <li v-for="run in runs" :key="run.id" class="run-row">
          <div class="run-row__top">
            <Tag :value="sentenceCase(run.status)" :severity="runSeverity(run.status)" />
            <span class="run-row__kind">{{ sentenceCase(run.kind || 'audit') }}</span>
            <span class="grow" />
            <span class="aw-type-meta aw-type-mono">{{ run.task_counts.completed }}/{{ run.task_counts.total }}</span>
            <span v-if="formatDuration(run.duration_ms)" class="aw-type-meta aw-type-mono">{{ formatDuration(run.duration_ms) }}</span>
          </div>
          <div class="run-row__meta aw-type-meta">
            <span>{{ formatRunDate(run.created) }}</span>
            <span class="aw-type-mono">{{ run.id }}</span>
          </div>
          <p v-if="run.error" class="run-row__error">{{ run.error }}</p>
        </li>
      </ul>
      <template #footer>
        <div class="runs-footer">
          <RouterLink :to="`/workspace/${workspace.id}/debug`" class="runs-debug" @click="runsOpen = false">
            Open diagnostics <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
          </RouterLink>
        </div>
      </template>
    </Drawer>
  </div>
</template>

<style scoped>
.overview {
  --aw-thread-width: 56rem;
  --inset: clamp(0.75rem, 3vw, 1.5rem);
  --gutter: max(var(--inset), calc((100% - var(--aw-thread-width)) / 2 + var(--inset)));
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  height: 100%;
  background: var(--aw-canvas);
}
.overview--chat {
  background: var(--aw-panel);
}

/* --- Overview status canvas ---------------------------------------------- */
.status-canvas {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
}
.status-inner {
  max-width: var(--aw-thread-width);
  margin-inline: auto;
  padding: clamp(1rem, 2.5vh, 1.5rem) var(--inset) 1rem;
}

/* --- Collapsed strip (Chat mode) ----------------------------------------- */
.strip {
  flex: 0 0 auto;
  border-bottom: 1px solid var(--aw-border);
  background: var(--aw-canvas);
}
.strip-inner {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  max-width: var(--aw-thread-width);
  min-height: 2.75rem;
  margin-inline: auto;
  padding: 0.25rem var(--inset);
  font-size: var(--aw-text-sm);
}
.strip-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aw-ink);
}
.sep { margin: 0 0.45rem; color: var(--aw-muted); }

/* --- Chat container (full height in Chat mode, bottom dock in Overview) -- */
.chat {
  flex: 1 1 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.chat--dock {
  flex: 0 0 auto;
  padding-top: 0.25rem;
}
.chat :deep(.console-thread) { background: transparent; }
.chat :deep(.transcript) { scrollbar-gutter: stable both-edges; }
.chat :deep(.thread-head) { padding-inline: var(--gutter) var(--gutter); }
.chat :deep(.composer) { padding-inline: var(--gutter); }

/* Docked composer sits cleanly on the tinted canvas without a hard bar */
.chat--dock :deep(.composer) {
  border-top: 0;
  background: transparent;
  padding-top: 0.35rem;
  padding-bottom: clamp(0.75rem, 1.75vh, 1.25rem);
}
.chat--dock :deep(.composer-surface) {
  border-color: var(--aw-border);
  border-radius: var(--aw-radius-surface);
  box-shadow: var(--aw-shadow-sm);
  padding: 0.5rem 0.7rem 0.55rem;
}
.chat--dock :deep(.composer-surface:focus-within) {
  border-color: var(--aw-teal-600);
}

/* --- Suggested row above docked composer --------------------------------- */
.dock-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  width: 100%;
  max-width: var(--aw-thread-width);
  margin-inline: auto;
  padding: 0.25rem var(--inset) 0.15rem;
}
.suggestions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}
.suggestions-label {
  color: var(--aw-muted);
  font-size: var(--aw-text-xs);
  font-weight: 600;
  margin-right: 0.15rem;
}
.suggest-chip {
  padding: 0.3rem 0.65rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-xs);
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.12s, background-color 0.12s, color 0.12s;
}
.suggest-chip:hover:not(:disabled) {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
  color: var(--aw-teal);
}
.suggest-chip:disabled { opacity: 0.55; cursor: default; }
.grow { flex: 1; }

.chat-popover { width: min(20rem, 80vw); max-height: 24rem; display: flex; }
.chat-popover :deep(.chat-list) { flex: 1; min-height: 0; }
.failed {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--aw-danger);
  font-size: var(--aw-text-sm);
}
.brief-form { display: flex; flex-direction: column; gap: 0.85rem; }
.brief-field { display: flex; flex-direction: column; gap: 0.35rem; }
.brief-actions { display: flex; justify-content: flex-end; gap: 0.5rem; margin-top: 0.25rem; }
.runs-list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 0.6rem; }
.run-row { padding: 0.65rem 0.75rem; border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); background: var(--aw-panel); display: flex; flex-direction: column; gap: 0.3rem; }
.run-row__top { display: flex; align-items: center; gap: 0.5rem; }
.run-row__kind { font-size: var(--aw-text-sm); font-weight: 600; color: var(--aw-ink-strong); }
.run-row__meta { display: flex; justify-content: space-between; gap: 0.5rem; font-size: var(--aw-text-xs); }
.run-row__error { margin: 0; color: var(--aw-danger); font-size: var(--aw-text-xs); }
.runs-footer { display: flex; justify-content: flex-end; }
.runs-debug { display: inline-flex; align-items: center; gap: 0.3rem; color: var(--aw-teal); font-size: var(--aw-text-sm); font-weight: 600; text-decoration: none; }
.runs-debug:hover { text-decoration: underline; }
</style>
