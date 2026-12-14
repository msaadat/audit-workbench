<script setup lang="ts">
import { providePageMemory } from '../composables/usePageMemory'
import { computed, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'

import { invalidateReads } from '../workspaceReads'
import { api } from '../api'
import { useAgentRun } from '../composables/useAgentRun'
import { useAssistantChat } from '../composables/useAssistantChat'
import type { EngagementPhase, EngagementSection, EngagementStatusPayload, WorkspaceSummary } from '../types'
import AssistantPanel from '../components/agent/AssistantPanel.vue'
import BinderCreateHost from '../components/shell/BinderCreateHost.vue'
import BinderNewMenu from '../components/shell/BinderNewMenu.vue'
import BinderRail from '../components/shell/BinderRail.vue'
import ImportDialog from '../components/ImportDialog.vue'
import UiLoading from '../components/ui/UiLoading.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import type { BrowserDrop } from '../composables/useFileDrop'
import { collectDroppedFiles, dragHasFiles } from '../composables/useFileDrop'
import { binderCreateKey, createBinderCreate } from '../composables/useBinderCreate'
import { useEngagementCrumb } from '../composables/useShell'
import { useWorkspaceNav } from '../composables/useWorkspaceNavigation'
import { workspaceContextKey } from '../composables/useWorkspaceContext'

/**
 * The workspace shell. It owns the folder-import dialog and drop target and
 * the workspace/phase state every surface reads. Surfaces themselves are
 * routes — see docs/agentic-ux-plan.md.
 *
 * It used to draw a header of its own as well: a second navy bar with the same
 * brand mark, the engagement's name as plain text, and eight icon-only
 * controls whose only label was a tooltip. There is one bar now, in `App.vue`.
 * What this still owns is the *state* the bar shows — which engagement, and
 * what the assistant is doing — so it publishes the engagement to the shell
 * and teleports the assistant toggle into the bar with its bindings intact.
 */

const props = defineProps<{ id: string }>()
const toast = useToast()

const route = useRoute()
const router = useRouter()
const nav = useWorkspaceNav()

providePageMemory()
const workspace = ref<WorkspaceSummary | null>(null)
const loadFailed = ref(false)
const folderImportOpen = ref(false)
const importDialogRef = ref<InstanceType<typeof ImportDialog> | null>(null)
const dropActive = ref(false)
const browserDrop = ref<BrowserDrop | null>(null)
let dragDepth = 0
const phases = ref<EngagementPhase[]>([])
const sectionById = ref<Record<string, EngagementSection>>({})

const agent = useAgentRun(props.id)
const chats = useAssistantChat(props.id)

/**
 * The panel's state, in the header, on every page.
 *
 * It is the only trace of the assistant when it is closed — the collapsed rail
 * that cost 52px of every surface for one icon is gone — so it has to say
 * whether a run is live without being opened.
 */
const assistantOpen = computed(() => agent.state.panelMode !== 'closed')
/**
 * On the binder's Overview the chat is docked under the status
 * (docs/ui-redesign.md §5.4): one chat, two placements, never both at once. So
 * the drawer and its toggle step aside there, and arriving with the drawer
 * open closes it — the conversation carries on docked.
 */
const onOverview = computed(() => route.name === 'workspace')
watch(onOverview, docked => { if (docked && agent.state.panelMode !== 'closed') agent.setPanelMode('closed') }, { immediate: true })
// Never open a file link underneath a full-width assistant on a phone.
const smallScreen = window.matchMedia?.('(max-width: 48rem)')
function fitFiles() {
  if (route.params.section !== 'files' || !smallScreen?.matches || route.query.chat || route.query.assistant) return
  if (agent.state.panelMode !== 'closed') agent.setPanelMode('closed', false)
}
watch(() => route.params.section, fitFiles, { immediate: true })
smallScreen?.addEventListener('change', fitFiles)
onUnmounted(() => smallScreen?.removeEventListener('change', fitFiles))

const pageCovered = computed(() => !onOverview.value && agent.state.panelMode === 'expanded')
const assistantAttention = computed(() => {
  if (agent.state.childAttention) return true
  const status = agent.state.run?.status ?? ''
  return status === 'awaiting_approval' || status === 'awaiting_input' || status === 'failed'
})
const assistantLive = computed(() => agent.isActive.value)

/**
 * A deep link can carry the panel: `?assistant=full` on any workspace route,
 * and `?chat=<id>` for the conversation it should open. Applied once and then
 * stripped, so the page's own history entries stay clean.
 */
watch(() => route.query, (query: Record<string, unknown>) => {
  const wanted = String(query.assistant || '')
  const chat = String(query.chat || '')
  if (!wanted && !chat) return
  if (wanted === 'full') agent.setPanelMode('expanded')
  else if (wanted) agent.openPanel()
  else if (chat) agent.openPanel()
  if (chat) void chats.init().then(() => chats.switchChat(chat)).catch(() => undefined)
  const rest = { ...route.query }
  delete rest.assistant
  delete rest.chat
  void router.replace({ ...route, query: rest })
}, { immediate: true, deep: true })

const refreshed = ref(0)
let statusSeq = 0
let workspaceSeq = 0
async function loadEngagementStatus() {
  const seq = ++statusSeq
  try {
    const payload = await api.get<EngagementStatusPayload>(`/api/workspaces/${props.id}/engagement/status`)
    if (seq !== statusSeq) return
    phases.value = payload.phases
    sectionById.value = payload.sections ?? {}
  } catch {
    if (seq !== statusSeq) return
    phases.value = []
    sectionById.value = {}
  }
}

async function loadWorkspace() {
  const seq = ++workspaceSeq
  loadFailed.value = false
  try {
    const next = await api.get<WorkspaceSummary>(`/api/workspaces/${props.id}`)
    if (seq === workspaceSeq) workspace.value = next
  } catch (error) {
    if (seq !== workspaceSeq) return
    loadFailed.value = true
    toast.add({ severity: 'error', summary: 'Engagement not found', detail: String(error), life: 5000 })
  }
}

// The bar names the engagement as soon as the route does, and corrects the
// name once the workspace answers: an id in the trail is a worse first frame
// than the real name a moment later, but both beat an empty bar.
useEngagementCrumb(() => ({ id: props.id, name: workspace.value?.name || props.id }))

async function reload() {
  const updating = !!workspace.value
  const seq = workspaceSeq + 1
  await Promise.all([loadWorkspace(), loadEngagementStatus()])
  if (updating && seq === workspaceSeq) refreshed.value++
}

async function reloadStatus() {
  await loadEngagementStatus()
  refreshed.value++
}

function handleImported() {
  // An import is a durable workspace mutation with no agent run behind it, so
  // nothing on the event stream announces it. Publishing on the shared bus is
  // what refreshes this shell (through its own subscription below) *and* every
  // surface listening on it — the engagement record's next step among them,
  // which is exactly the thing an import moves.
  agent.invalidateWorkspace()
}

// Additions chosen in the binder: the rail's `+`, an empty heading's page and
// the header's `+ New` carry out the same choice the same way.
const binderCreate = createBinderCreate({
  workspaceId: props.id,
  requestImport: () => { importDialogRef.value?.pickFiles() },
  reload: () => reload(),
})
provide(binderCreateKey, binderCreate)

provide(workspaceContextKey, {
  // Surfaces only render below `v-if="workspace"`, so the non-null assertion
  // holds for every consumer.
  workspace: workspace as unknown as import('vue').Ref<WorkspaceSummary>,
  phases,
  sectionById,
  reload,
  refreshed,
  covered: pageCovered,
  reloadStatus,
  browserDrop,
  importFiles: async files => { await importDialogRef.value?.importFiles(files) },
  // Straight to the system file picker: choosing files is the import, and the
  // dialog appears only once there is progress to show.
  requestImport: () => { importDialogRef.value?.pickFiles() },
})

// Workspace-wide desktop drop target. Listeners live on window so a drop on
// any part of the page (including the dialog mask portal) never triggers the
// browser's default file navigation.
function onWindowDragEnter(event: DragEvent) {
  if (!dragHasFiles(event) || folderImportOpen.value) return
  dragDepth += 1
  dropActive.value = true
}

function onWindowDragOver(event: DragEvent) {
  if (dragHasFiles(event)) event.preventDefault()
}

function onWindowDragLeave(event: DragEvent) {
  if (!dragHasFiles(event) || folderImportOpen.value) return
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dropActive.value = false
}

async function onWindowDrop(event: DragEvent) {
  if (!dragHasFiles(event)) return
  event.preventDefault()
  dragDepth = 0
  dropActive.value = false
  // The open dialog's own dropzone handles its drops.
  if (folderImportOpen.value) return
  const target = browserDrop.value
  const folder = event.target instanceof Element
    ? event.target.closest<HTMLElement>('[data-working-folder]')?.dataset.workingFolder : undefined
  try {
    const files = await collectDroppedFiles(event)
    if (!files.length) return
    if (target) target.receive(files, folder)
    else void importDialogRef.value?.importFiles(files)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not read the dropped files', detail: String(error), life: 5000 })
  }
}

const releaseRun = agent.acquire()
onUnmounted(releaseRun)

onMounted(async () => {
  window.addEventListener('dragenter', onWindowDragEnter)
  window.addEventListener('dragover', onWindowDragOver)
  window.addEventListener('dragleave', onWindowDragLeave)
  window.addEventListener('drop', onWindowDrop)
  await reload()
  if (route.query.import === '1') {
    folderImportOpen.value = true
    const query = { ...route.query }
    delete query.import
    await router.replace({ query })
  }
})

// A workspace revision is the universal invalidation boundary for agent
// commits. Refresh the shell counts and phase status; surfaces subscribe
// separately for their own content.
let refreshing = false
let refreshPending = false
let disposed = false
async function refreshAfterCommit() {
  if (refreshing) { refreshPending = true; return }
  refreshing = true
  try {
    do {
      refreshPending = false
      await reload()
    } while (refreshPending && !disposed)
  } finally { refreshing = false }
}
const unsubscribe = agent.onWorkspaceInvalidated(refreshAfterCommit)
onUnmounted(() => {
  disposed = true
  invalidateReads(props.id)
  unsubscribe()
  window.removeEventListener('dragenter', onWindowDragEnter)
  window.removeEventListener('dragover', onWindowDragOver)
  window.removeEventListener('dragleave', onWindowDragLeave)
  window.removeEventListener('drop', onWindowDrop)
})
</script>

<template>
  <div class="page workspace-page" v-if="workspace">
    <!-- The one control that belongs to the engagement, in the bar at the top
         of the app. It is rendered here, where its state lives, and lands in
         the header as one of its own children, so the bar shows what the
         assistant is doing without owning any of it.

         `Import` was beside it and is not any more. Importing is something an
         engagement needs a few times and then never again, and it was already
         offered everywhere it is actually wanted: the record's Sources row,
         `Add documents` and `Add files` on the two pages that hold them, the
         assistant's own prompt, and a drop anywhere on the window. A button on
         every page for it bought nothing and cost the bar its one-control
         right cluster. -->
    <Teleport to="#shell-actions">
      <BinderNewMenu :create="binderCreate" />
      <Button
        v-if="!onOverview"
        :label="assistantAttention ? 'Assistant · needs you' : assistantLive ? 'Assistant · working' : 'Assistant'"
        icon="aw-icon aw-icon-sparkles"
        size="small"
        class="assistant-toggle"
        :class="{ on: assistantOpen, attention: assistantAttention }"
        :aria-pressed="assistantOpen"
        aria-label="Assistant"
        :title="assistantOpen ? 'Close the assistant' : 'Open the assistant'"
        @click="agent.togglePanel()"
      />
    </Teleport>

    <div class="workspace-layout">
      <!-- The binder's one navigation: every heading of the audit file in a left rail. -->
      <BinderRail :workspace="workspace" />
      <!-- The assistant, expanded, covers this box and not the rail beside it:
           in the binder layout the rail is the one way to anywhere else. -->
      <div class="workspace-stage">
        <!-- Expanded, the assistant covers the page, which stays mounted beneath
             so `Esc` returns to it. Covered is not gone: without `inert` its
             buttons kept their focus order and accessible names, so Tab, a
             screen reader or a scripted click still reached "Confirm for
             reporting" through an opaque panel, and nothing happened that
             anyone could see. `display: contents` keeps the page the layout's
             flex item, as if the wrapper were not there. -->
        <div class="workspace-surface" :inert="pageCovered">
          <router-view />
        </div>
        <AssistantPanel v-if="!onOverview" :workspace="workspace" />
      </div>
    </div>

    <BinderCreateHost :workspace-id="props.id" :create="binderCreate" />
    <ImportDialog
      ref="importDialogRef"
      v-model="folderImportOpen"
      :workspaceId="props.id"
      @imported="handleImported"
      @planning-started="router.push(nav.to('apm'))"
    />
    <div v-if="dropActive" class="drop-overlay" aria-hidden="true">
      <div class="drop-overlay-card">
        <i class="aw-icon aw-icon-cloud-upload" />
        <strong>{{ browserDrop?.label ?? 'Drop to import' }}</strong>
        <span v-if="!browserDrop">Files, folders and zip archives import as soon as you drop them.</span>
      </div>
    </div>
  </div>
  <div v-else class="page">
    <UiEmptyState v-if="loadFailed" title="Could not open this engagement" icon="aw-icon aw-icon-triangle-alert">
      <Button label="All engagements" severity="secondary" outlined @click="router.push('/')" />
      <Button label="Retry" icon="aw-icon aw-icon-refresh-cw" @click="reload" />
    </UiEmptyState>
    <UiLoading v-else label="Opening engagement…" />
  </div>
</template>

<style scoped>
.workspace-page {
  flex: 1;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.drop-overlay {
  position: fixed;
  z-index: 1300;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgb(7 22 43 / 45%);
  pointer-events: none;
}
.drop-overlay-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.35rem;
  padding: 2.2rem 3rem;
  border: 2px dashed var(--aw-mint);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-navy-950);
  color: var(--aw-on-dark);
  box-shadow: var(--aw-shadow-lg);
}
.drop-overlay-card i { font-size: var(--aw-text-3xl); color: var(--aw-mint); }
.drop-overlay-card strong { font-size: var(--aw-text-lg); }
.drop-overlay-card span { color: var(--aw-on-navy-muted); font-size: var(--aw-text-sm); }

.workspace-surface { display: contents; }

.workspace-layout,
.workspace-stage {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  align-items: stretch;
  overflow: hidden;
}
</style>
