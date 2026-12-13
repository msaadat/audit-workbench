<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'

import { api } from '../../api'
import { ACTIVE_STATUSES } from '../../composables/useAgentRun'
import { useAssistantChat } from '../../composables/useAssistantChat'
import type { AssistantChatSummary } from '../../types'
import UiOverflowMenu from '../ui/UiOverflowMenu.vue'
import { plural } from '../../format'

/**
 * The conversations, as rows in the fieldwork form.
 *
 * `ChatHistoryPanel` said a title, a timestamp and a message count, which is
 * the same three facts about every chat — so choosing between them meant
 * opening them. What actually distinguishes one from another is what happened
 * in it: whether a run is live, and whether any of its runs failed.
 */

const props = defineProps<{
  chats: AssistantChatSummary[]
  activeId: string | null
}>()
const emit = defineEmits<{ select: [string]; create: []; rename: []; remove: [] }>()

const search = ref('')
const results = ref<AssistantChatSummary[] | null>(null)
const error = ref('')
const searching = ref(false)
const pinning = ref('')
const visible = computed(() => results.value ?? (search.value.trim() ? [] : props.chats))
const workspaceId = computed(() => props.chats[0]?.workspace_id)
watch([search, workspaceId, () => props.chats], ([text, id], _, cleanup) => {
  const query = text.trim()
  results.value = null
  error.value = ''
  searching.value = Boolean(query && id)
  if (!query || !id) return
  let stale = false
  const timer = window.setTimeout(async () => {
    try {
      const matches: AssistantChatSummary[] = []
      let cursor: number | null = 0
      while (cursor !== null && !stale) {
        const page: { chats: AssistantChatSummary[]; next_cursor: number | null } = await api.get(
          `/api/workspaces/${id}/assistant/chats?limit=100&cursor=${cursor}&q=${encodeURIComponent(query)}`,
        )
        matches.push(...page.chats)
        cursor = page.next_cursor ?? null
      }
      if (!stale) results.value = matches
    } catch (reason) {
      if (!stale) error.value = `Search failed. ${reason}`
    } finally { if (!stale) searching.value = false }
  }, 250)
  cleanup(() => { stale = true; window.clearTimeout(timer) })
})

async function pin(chat: AssistantChatSummary) {
  pinning.value = chat.id
  error.value = ''
  try {
    await api.patch(`/api/workspaces/${chat.workspace_id}/assistant/chats/${chat.id}`, { pinned: !chat.pinned })
    await useAssistantChat(chat.workspace_id).loadSummaries()
  } catch (reason) { error.value = `Could not update pin. ${reason}` }
  finally { pinning.value = '' }
}

// Rename and delete belong to a chat, not to the panel. Beside `New chat` they
// read as three peers, which put "create" and "delete for ever" a few pixels
// apart and made both apply to whichever chat happened to be selected.
const rowActions = [
  { label: 'Rename chat', icon: 'aw-icon aw-icon-pencil', command: () => emit('rename') },
  { label: 'Delete chat', icon: 'aw-icon aw-icon-trash-2', command: () => emit('remove') },
]

function tone(chat: AssistantChatSummary): 'info' | 'warn' | 'ok' | 'neutral' {
  if (['paused', 'interrupted', 'awaiting_approval', 'awaiting_input'].includes(chat.last_run_status ?? '')) return 'warn'
  if (chat.last_run_status && ACTIVE_STATUSES.has(chat.last_run_status)) return 'info'
  if (chat.failed_run_count) return 'warn'
  return chat.run_count ? 'ok' : 'neutral'
}

function when(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.valueOf())
    ? ''
    : date.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

function meta(chat: AssistantChatSummary): string {
  const parts: string[] = []
  const status = chat.last_run_status
  if (status === 'awaiting_input' || status === 'awaiting_approval') parts.push('Needs you')
  else if (status === 'paused') parts.push('Paused')
  else if (status === 'interrupted') parts.push('Interrupted')
  else if (status && ACTIVE_STATUSES.has(status)) parts.push('Working')
  parts.push(when(chat.updated_at))
  parts.push(plural(chat.message_count, 'message'))
  if (chat.failed_run_count) parts.push(`${chat.failed_run_count} failed`)
  return parts.filter(Boolean).join(' · ')
}
</script>

<template>
  <div class="chat-list">
    <header>
      <h3 class="aw-label">Chats</h3>
      <Button icon="aw-icon aw-icon-plus" text size="small" aria-label="New chat" v-tooltip.bottom="'New chat'" @click="emit('create')" />
    </header>
    <div class="search">
      <IconField>
        <InputIcon class="aw-icon aw-icon-search" />
        <InputText v-model="search" size="small" placeholder="Search titles and messages" aria-label="Search titles and messages" maxlength="200" />
      </IconField>
    </div>
    <small v-if="error" role="alert">{{ error }}</small>
    <small v-if="searching" role="status">Searching…</small>
    <div class="rows">
      <div v-for="chat in visible" :key="chat.id" class="row" :class="{ active: chat.id === activeId }">
        <button type="button" class="open" @click="emit('select', chat.id)">
          <span class="dot" :data-tone="tone(chat)" aria-hidden="true" />
          <span class="copy">
            <span class="title">{{ chat.title }}</span>
            <span v-if="chat.match" class="excerpt">{{ chat.match }}</span>
            <span class="meta aw-figure" :data-tone="tone(chat)">{{ meta(chat) }}</span>
          </span>
        </button>
        <button type="button" class="pin" :class="{ pinned: chat.pinned }" :disabled="!!pinning"
          :title="chat.pinned ? 'Unpin chat' : 'Pin chat'" :aria-label="`${chat.pinned ? 'Unpin' : 'Pin'} ${chat.title}`"
          :aria-pressed="!!chat.pinned" @click="pin(chat)">
          <svg width="15" height="15" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true">
            <path d="M7 3h10l-1 9 3 3v1H5v-1l3-3zM12 16v6"/>
          </svg>
        </button>
        <UiOverflowMenu v-if="chat.id === activeId" :items="rowActions" :tooltip="`Actions for ${chat.title}`" />
      </div>
      <p v-if="!visible.length && !searching && !error" class="empty">{{ chats.length ? 'No chat matches.' : 'No chats yet.' }}</p>
    </div>
  </div>
</template>

<style scoped>
.pin { display:grid; place-items:center; padding:.42rem; border:0; background:transparent; fill:none; color:var(--aw-muted); cursor:pointer; }
.pin.pinned { fill:currentColor; color:var(--aw-teal); }
.pin:hover { color:var(--aw-teal); background:var(--aw-raised); }
.excerpt { white-space:normal; overflow-wrap:anywhere; font-size:var(--aw-text-xs); color:var(--aw-ink-soft); }
small { padding:.3rem .75rem; color:var(--aw-muted); }
small[role=alert] { color:var(--aw-danger); }
.chat-list { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
header { display: flex; align-items: center; justify-content: space-between; gap: .5rem; min-height: 2.75rem; padding: 0 .5rem 0 .75rem; }
header h3 { margin: 0; }
.search { padding: 0 .625rem .5rem; }
.search :deep(.p-iconfield), .search :deep(.p-inputtext) { width: 100%; }
.rows { flex: 1; min-height: 0; overflow-y: auto; }

.row { display: flex; align-items: center; gap: .1rem; min-width: 0; border-left: 3px solid transparent; }
.row:hover:not(.active) { background: var(--aw-raised); }
.row.active { border-left-color: var(--aw-teal); background: var(--aw-teal-soft); }
.open {
  display: flex; align-items: center; gap: .5rem;
  flex: 1; min-width: 0;
  padding: .5rem .5rem .5rem .625rem;
  border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
}
.dot { width: 9px; height: 9px; flex: none; border-radius: 50%; background: var(--aw-border-strong); }
.dot[data-tone='info'] { background: var(--aw-info); }
.dot[data-tone='warn'] { background: var(--aw-warn); }
.dot[data-tone='ok'] { background: var(--aw-ok); }
.copy { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.title { overflow: hidden; color: var(--aw-ink); font-size: var(--aw-text-sm); text-overflow: ellipsis; white-space: nowrap; }
.row.active .title { color: var(--aw-ink-strong); font-weight: 600; }
.meta { overflow: hidden; color: var(--aw-muted); font-size: var(--aw-text-2xs); text-overflow: ellipsis; white-space: normal; }
.meta[data-tone='warn'] { color: var(--aw-warn-ink); }
.empty { padding: 1rem .75rem; color: var(--aw-muted); font-size: var(--aw-text-sm); text-align: center; }
</style>
