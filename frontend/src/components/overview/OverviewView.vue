<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import Button from 'primevue/button'
import Popover from 'primevue/popover'

import { api } from '../../api'
import { useAgentRun } from '../../composables/useAgentRun'
import { useAssistantChat } from '../../composables/useAssistantChat'
import { binderCreateKey } from '../../composables/useBinderCreate'
import { useBinderFiles } from '../../composables/useBinderFiles'
import { workspaceContextKey } from '../../composables/useWorkspaceContext'
import ChatList from '../agent/ChatList.vue'
import ConsoleThread from '../agent/ConsoleThread.vue'
import { buildRail } from '../shell/binderRail'
import UiStateIcon from '../ui/UiStateIcon.vue'
import OverviewStatus from './OverviewStatus.vue'
import { nextRow, overviewSections, strip, suggestions } from './overviewStatus'
import type { OverviewPayload } from './overviewStatus'

/**
 * The binder layout's landing page (docs/ui-redesign.md §5): the engagement's
 * status on top, its conversation docked below with the composer at the
 * bottom — the same chat the drawer shows on every other page, never both at
 * once.
 *
 * The status opens expanded, unless a run is live or waiting, and collapses to
 * one line once the auditor sends a message; *Show status* opens it again.
 */

const { workspace, phases } = inject(workspaceContextKey)!
const create = inject(binderCreateKey, null)
const agent = useAgentRun(workspace.value.id)
const chats = useAssistantChat(workspace.value.id)
const { files, load: loadFiles } = useBinderFiles(workspace.value.id)

const payload = ref<OverviewPayload | null>(null)
const failed = ref('')
const threadRef = ref<InstanceType<typeof ConsoleThread> | null>(null)
const chatMenu = ref<InstanceType<typeof Popover> | null>(null)

/** The engagement's chats, as the drawer switches between them. */
function pickChat(id: string) {
  void chats.switchChat(id)
  chatMenu.value?.hide()
}

async function load() {
  try {
    payload.value = await api.get<OverviewPayload>(`/api/workspaces/${workspace.value.id}/engagement/overview`)
    failed.value = ''
  } catch (error) {
    failed.value = error instanceof Error ? error.message : String(error)
  }
}

// What the rail refetches on is what moves the status: a reload of the
// workspace (every commit and import) or of its phases (every page edit).
watch([workspace, phases], () => { void load() })
onMounted(() => {
  void load()
  if (!files.tree) void loadFiles()
})

const runLive = computed(() => agent.isActive.value)
const collapsed = ref(runLive.value)
watch(runLive, live => { if (live) collapsed.value = true })
// Sending is chatting: the status steps aside for the conversation.
watch(() => chats.state.busy, busy => { if (busy) collapsed.value = true })
// A run that ends restates the engagement.
watch(runLive, (live, was) => { if (was && !live) void load() })

const sections = computed(() => payload.value ? overviewSections(payload.value, buildRail(files.tree, files.reviewCount)) : [])
const offered = computed(() => payload.value ? suggestions(payload.value, sections.value) : [])
const stripParts = computed(() => payload.value
  ? strip(payload.value, sections.value, runLive.value && agent.state.run ? { status: agent.state.run.status } : null)
  : [])
const next = computed(() => nextRow(sections.value))

function suggest(message: string) {
  collapsed.value = true
  void threadRef.value?.send(message, 'act', undefined, 'shortcut')
}
</script>

<template>
  <div class="overview" :class="{ collapsed }">
    <div v-if="collapsed" class="strip">
      <UiStateIcon v-if="next" state="next" />
      <span class="strip-text">
        <template v-for="(part, index) in stripParts" :key="index">
          <span v-if="index" class="sep" aria-hidden="true">·</span>{{ part }}
        </template>
        <template v-if="!stripParts.length">{{ payload?.name ?? workspace.name }}</template>
      </span>
      <Button
        label="Show status"
        icon="aw-icon aw-icon-chevron-down"
        icon-pos="right"
        text
        size="small"
        severity="secondary"
        @click="collapsed = false"
      />
    </div>
    <div v-else class="status-pane">
      <div class="status-inner">
        <p v-if="failed && !payload" class="failed">Could not read where the engagement stands: {{ failed }}</p>
        <OverviewStatus
          v-else-if="payload"
          :workspace-id="workspace.id"
          :payload="payload"
          :sections="sections"
          :create="create"
        />
        <p v-else class="loading"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Reading the engagement…</p>
      </div>
      <Button
        v-if="chats.state.chat?.messages.length"
        class="hide-status"
        label="Hide status"
        icon="aw-icon aw-icon-chevron-up"
        icon-pos="right"
        text
        size="small"
        severity="secondary"
        @click="collapsed = true"
      />
    </div>

    <div class="chat">
      <ConsoleThread ref="threadRef" :workspace="workspace">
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
          <div v-if="offered.length" class="suggestions" aria-label="Suggested">
            <span class="aw-label">Suggested</span>
            <Button
              v-for="item in offered"
              :key="item.label"
              :label="item.label"
              size="small"
              severity="secondary"
              outlined
              :disabled="chats.state.busy"
              @click="suggest(item.message)"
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
          @create="chats.createChat()"
          @rename="threadRef?.rename()"
          @remove="threadRef?.remove()"
        />
      </div>
    </Popover>
  </div>
</template>

<style scoped>
/* One column down the page — the status, the chat's head, the transcript,
   the suggestions and the composer all start at the same edge. Rules and
   backgrounds still run the full width; only the content is held to it. */
.overview {
  --aw-thread-width: 52rem;
  --gutter: max(1.5rem, calc((100% - var(--aw-thread-width)) / 2 + 1.5rem));
  display: flex; flex-direction: column; flex: 1; min-height: 0; height: 100%; background: var(--aw-panel);
}
.status-pane {
  position: relative; flex: 0 1 auto; max-height: 62%; overflow: auto;
  border-bottom: 1px solid var(--aw-border);
}
.status-inner { padding: 1.5rem var(--gutter) 1.25rem; }
.hide-status { position: absolute; top: .75rem; right: .75rem; }
.strip {
  display: flex; align-items: center; gap: .5rem; min-height: 2.75rem; padding: .25rem .75rem .25rem var(--gutter);
  border-bottom: 1px solid var(--aw-border); font-size: var(--aw-text-sm);
}
.strip-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sep { margin: 0 .4rem; color: var(--aw-muted); }
.chat { flex: 1 1 18rem; min-height: 18rem; display: flex; }
/* Docked under the status, the thread is a page, not a sidecar: its head is
   the divider over the transcript. The transcript widens itself through
   `--aw-thread-width` and its own container query. */
.chat :deep(.console-thread) { background: transparent; }
/* The column centres on the page, not on the page less a scrollbar. */
.chat :deep(.transcript) { scrollbar-gutter: stable both-edges; }
.chat :deep(.thread-head) { padding-inline: var(--gutter) .75rem; }
.chat :deep(.composer) { padding-inline: var(--gutter); }
.suggestions {
  display: flex; flex-wrap: wrap; align-items: center; gap: .5rem;
  padding: .5rem var(--gutter) .25rem;
}
.chat-popover { width: min(20rem, 80vw); max-height: 24rem; display: flex; }
.chat-popover :deep(.chat-list) { flex: 1; min-height: 0; }
.loading, .failed { margin: 0; display: flex; align-items: center; gap: .5rem; color: var(--aw-muted); font-size: var(--aw-text-sm); }
.failed { color: var(--aw-danger); }
</style>
