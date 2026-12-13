<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import Button from 'primevue/button'
import Menu from 'primevue/menu'
import Textarea from 'primevue/textarea'

import type { AssistantCapabilities, AssistantMention, AssistantSlashCommand, AssistantUiContext, AuditDocument } from '../../types'
import type { ChatView } from '../../composables/useAssistantChat'
import type { AgentMode } from '../../composables/useAgentRun'

const props = defineProps<{
  view?: ChatView
  busy: boolean
  contextBusy?: boolean
  capabilities: AssistantCapabilities | null
  mode: AgentMode
  documents: AuditDocument[]
  selectedIds: string[]
  activeContext?: AssistantUiContext | null
  /** Calm scope hint when no page-specific activeContext is present (e.g. Overview). */
  defaultScope?: string
  mentions?: AssistantMention[]
  runActive?: boolean
  /** The active run reads what is sent to it (the steering loop); a workflow
   *  run does not, and a request sent during one waits behind it. */
  runSteerable?: boolean
  runPaused?: boolean
}>()
const emit = defineEmits<{
  send: [string]
  'update:mode': [AgentMode]
  documents: []
  removeDocument: [string]
  dismissContext: []
  stop: []
  'mention-query': [string]
}>()
const fallback = ref('')
const draft = computed({
  get: () => props.view?.draft ?? fallback.value,
  set: value => {
    if (props.view) props.view.draft = value
    else fallback.value = value
  },
})
const surface = ref<HTMLElement | null>(null)
const textareaRef = ref()
const modeMenu = ref()
// Labels match the New engagement dialog's "How should the agent work?" — the
// same choice named two ways in two places reads as two settings.
const modeOptions = [
  { label: 'Auto', value: 'auto', hint: 'Apply changes automatically; pause only when input is needed' },
  { label: 'Ask first', value: 'permission', hint: 'Require approval before committing changes' },
]
const modeLabel = computed(() => modeOptions.find(option => option.value === props.mode)?.label ?? 'Auto')
// The hint travels with the item so the menu can say what each mode does; a
// bare "Auto / Ask first" made the reader guess which one commits work.
const modeMenuItems = computed(() => modeOptions.map(option => ({
  label: option.label,
  hint: option.hint,
  selected: option.value === props.mode,
  command: () => emit('update:mode', option.value as AgentMode),
})))
const canSend = computed(() => {
  if (!draft.value.trim() || props.busy || props.contextBusy) return false
  // `/status` is a local deterministic command and remains available even
  // when neither model profile has been configured.
  if (/^\/status$/i.test(draft.value.trim())) return true
  return Boolean(props.capabilities?.ask || props.capabilities?.act)
})
const placeholder = computed(() => {
  if (props.capabilities && !props.capabilities.ask && !props.capabilities.act) return 'Configure a model first'
  if (props.runActive && props.runPaused) return 'Ask a question, or resume the paused run…'
  if (props.runActive && props.runSteerable) return 'Send a message to steer the run…'
  if (props.runActive) return 'Ask a question or queue a follow-up…'
  return 'Ask or give a task (/ commands, @ artifacts)…'
})

// Slash-command autocomplete. Commands that take an instruction (such as
// `/revise rcm <instruction>`) close the menu once the command prefix is
// followed by a space so the auditor can type their instruction freely.
function normalize(text: string) { return text.trim().toLowerCase().replace(/[\s_-]+/g, ' ') }
const commandQuery = computed(() => {
  if (!draft.value.startsWith('/') || draft.value.includes('\n')) return null
  const raw = draft.value.slice(1)
  const all = props.capabilities?.commands ?? []
  const typingArgument = all.some(item => {
    if (!item.accepts_arguments) return false
    const prefix = normalize(item.slash)
    return normalize(raw).startsWith(`${prefix} `) || (raw.endsWith(' ') && normalize(raw) === prefix)
  })
  if (typingArgument) return null
  return normalize(raw)
})
const commandMatches = computed<AssistantSlashCommand[]>(() => {
  const query = commandQuery.value
  if (query === null) return []
  const all = props.capabilities?.commands ?? []
  if (!query) return all
  return all.filter(item => {
    const slash = normalize(item.slash)
    return slash.startsWith(query) || slash.includes(query)
  })
})
const menuOpen = ref(false)
const activeIndex = ref(0)
let suppressReopen = false
watch(commandMatches, matches => {
  activeIndex.value = 0
  if (suppressReopen) { suppressReopen = false; return }
  menuOpen.value = matches.length > 0
})
watch(commandQuery, query => { if (query === null) menuOpen.value = false })

async function selectCommand(item: AssistantSlashCommand) {
  suppressReopen = true
  draft.value = item.accepts_arguments ? `/${item.slash} ` : `/${item.slash}`
  menuOpen.value = false
  await nextTick()
  suppressReopen = false
  const el = textareaRef.value?.$el ?? textareaRef.value
  el?.focus?.()
  el?.setSelectionRange?.(draft.value.length, draft.value.length)
}

// @-mention autocomplete over workspace artifacts and tables.
const cursor = ref<number | null>(null)
function readCursor(event: Event) {
  const el = event.target as HTMLTextAreaElement
  cursor.value = el.selectionEnd
}
const mentionToken = computed(() => {
  const match = draft.value.slice(0, cursor.value ?? draft.value.length).match(/(?:^|\s)@([^\s@]*)$/)
  if (!match) return null
  return { raw: match[0], query: match[1].toLowerCase() }
})
const mentionMatches = computed<AssistantMention[]>(() => {
  const token = mentionToken.value
  if (!token) return []
  const all = props.mentions ?? []
  if (!token.query) return all.slice(0, 12)
  return all
    .filter(item => `${item.ref} ${item.label} ${item.detail} ${item.kind}`.toLowerCase().includes(token.query))
    .slice(0, 12)
})
const mentionOpen = ref(false)
const mentionIndex = ref(0)
let suppressedToken: string | null = null
watch(mentionMatches, matches => {
  mentionIndex.value = 0
  if (suppressedToken && suppressedToken === mentionToken.value?.raw) return
  suppressedToken = null
  mentionOpen.value = matches.length > 0
})
watch(mentionToken, token => {
  if (!token) {
    mentionOpen.value = false
    emit('mention-query', '')
    return
  }
  emit('mention-query', token.query)
})

async function selectMention(item: AssistantMention) {
  const end = cursor.value ?? draft.value.length
  const before = draft.value.slice(0,end).replace(/(^|\s)@[^\s@]*$/, (_, space) => space + '@' + item.ref + ' ')
  draft.value = before + draft.value.slice(end)
  cursor.value = before.length
  mentionOpen.value = false
  await focusAt(before.length)
}
async function focusAt(position: number) {
  await nextTick()
  const el = textareaRef.value?.$el ?? textareaRef.value
  el?.focus?.()
  el?.setSelectionRange?.(position, position)
}
function insertMention() {
  const el = textareaRef.value?.$el as HTMLTextAreaElement
  const end = el?.selectionEnd ?? draft.value.length
  const before = draft.value.slice(0, end)
  const prefix = before + (before && !/\s$/.test(before) ? ' @' : '@')
  draft.value = prefix + draft.value.slice(end)
  cursor.value = prefix.length
  void focusAt(prefix.length)
}
function edit(text: string) {
  draft.value = text
  cursor.value = null
  void focusAt(text.length)
}
watch([mentionIndex, activeIndex], async () => {
  await nextTick()
  surface.value?.querySelector<HTMLElement>('[aria-selected="true"]')?.scrollIntoView?.({ block: 'nearest' })
})

function submit() {
  const value = draft.value.trim()
  if (!value || !canSend.value) return
  draft.value = ''
  cursor.value = null
  menuOpen.value = false
  mentionOpen.value = false
  emit('send', value)
}
defineExpose({ edit })
function openModeMenu(event: Event) { modeMenu.value?.toggle(event) }
function keydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if (menuOpen.value && commandMatches.value.length) {
    if (event.key === 'ArrowDown') { event.preventDefault(); activeIndex.value = (activeIndex.value + 1) % commandMatches.value.length; return }
    if (event.key === 'ArrowUp') { event.preventDefault(); activeIndex.value = (activeIndex.value - 1 + commandMatches.value.length) % commandMatches.value.length; return }
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); menuOpen.value = false; return }
    if ((event.key === 'Enter' || event.key === 'Tab') && !event.shiftKey) {
      event.preventDefault()
      void selectCommand(commandMatches.value[activeIndex.value])
      return
    }
  }
  if (mentionOpen.value && mentionMatches.value.length) {
    if (event.key === 'ArrowDown') { event.preventDefault(); mentionIndex.value = (mentionIndex.value + 1) % mentionMatches.value.length; return }
    if (event.key === 'ArrowUp') { event.preventDefault(); mentionIndex.value = (mentionIndex.value - 1 + mentionMatches.value.length) % mentionMatches.value.length; return }
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); suppressedToken = mentionToken.value?.raw ?? null; mentionOpen.value = false; return }
    if ((event.key === 'Enter' || event.key === 'Tab') && !event.shiftKey) {
      event.preventDefault()
      void selectMention(mentionMatches.value[mentionIndex.value])
      return
    }
  }
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); submit() }
}
function label(id: string) { return props.documents.find(doc => doc.id === id)?.title ?? id }
</script>

<template>
  <div class="composer">
    <div class="composer-surface" ref="surface">
      <ul v-if="menuOpen && commandMatches.length" class="command-menu" role="listbox" aria-label="Slash commands">
        <li
          v-for="(item, index) in commandMatches" :key="item.id" role="option" :aria-selected="index === activeIndex"
          :class="{ active: index === activeIndex }"
          @mousedown.prevent="selectCommand(item)" @mouseenter="activeIndex = index"
        >
          <span class="command-slash">/{{ item.slash }}</span>
          <span class="command-label">{{ item.label }}</span>
          <span v-if="item.description" class="command-description">{{ item.description }}</span>
        </li>
      </ul>
      <ul v-if="mentionOpen && mentionMatches.length" class="command-menu mention-menu" role="listbox" aria-label="Mention artifacts">
        <li
          v-for="(item, index) in mentionMatches" :key="item.ref" role="option" :aria-selected="index === mentionIndex"
          :class="{ active: index === mentionIndex }"
          @mousedown.prevent="selectMention(item)" @mouseenter="mentionIndex = index"
        >
          <span class="command-slash">@{{ item.ref }}</span>
          <span class="command-label">{{ item.label }}</span>
          <span v-if="item.detail" class="command-description">{{ item.detail }}</span>
        </li>
      </ul>
      <div v-if="activeContext || defaultScope || selectedIds.length" class="chips">
        <span v-if="activeContext" class="view-chip" :title="activeContext.ref || activeContext.label">
          <i class="aw-icon aw-icon-eye" />{{ activeContext.label }}
          <button type="button" aria-label="Dismiss active view context" @click="emit('dismissContext')"><i class="aw-icon aw-icon-x" /></button>
        </span>
        <span v-else-if="defaultScope" class="view-chip scope-chip">
          <i class="aw-icon aw-icon-eye" />{{ defaultScope }}
        </span>
        <span v-for="id in selectedIds" :key="id">
          <button class="attached" type="button" :title="`Review ${label(id)}`" @click="emit('documents')"><i class="aw-icon aw-icon-file" /> {{ label(id) }}</button>
          <button :disabled="contextBusy" :aria-label="`Remove ${label(id)}`" @click="emit('removeDocument', id)"><i class="aw-icon aw-icon-x" /></button></span>
      </div>
      <!-- Stays enabled while busy so the next message can be drafted during a long reply. -->
      <Textarea ref="textareaRef" v-model="draft" rows="1" autoResize aria-label="Message assistant" :placeholder="placeholder" @keydown="keydown"
        @input="readCursor" @click="readCursor" @keyup.left="readCursor" @keyup.right="readCursor" />
      <div class="toolbar">
        <Button class="control" icon="aw-icon aw-icon-paperclip" label="Context" aria-label="Document context" :disabled="contextBusy" outlined size="small" severity="secondary" @click="emit('documents')" />
        <button class="mention-button" type="button" aria-label="Mention a workspace item" title="Mention a workspace item" @click="insertMention">@</button>
        <Button class="control mode" :label="modeLabel" icon="aw-icon aw-icon-chevron-down" iconPos="right" outlined size="small" severity="secondary" aria-haspopup="true" aria-controls="composer-mode-menu" @click="openModeMenu" />
        <Menu id="composer-mode-menu" ref="modeMenu" :model="modeMenuItems" popup>
          <template #item="{ item, props: itemProps }">
            <a class="mode-item" v-bind="itemProps.action">
              <i class="aw-icon" :class="item.selected ? 'aw-icon-check' : 'aw-icon-circle'" aria-hidden="true" />
              <span><strong>{{ item.label }}</strong><small>{{ item.hint }}</small></span>
            </a>
          </template>
        </Menu>
        <span class="grow" />
        <!-- Stopping a run or aborting an in-flight reply is a first-class action. -->
        <Button v-if="runActive || busy" icon="aw-icon aw-icon-circle-stop" size="small" severity="danger" outlined :aria-label="runActive ? 'Stop the run' : 'Cancel reply'" @click="emit('stop')" />
        <Button class="send" label="Send" icon="aw-icon aw-icon-send" iconPos="right" size="small" aria-label="Send" :loading="busy" :disabled="!canSend" @click="submit" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.composer { container-type:inline-size; }
.composer-surface { grid-template-columns:minmax(0,1fr); }
.mention-button { background:transparent; color:var(--aw-muted); font:inherit; font-weight:600; cursor:pointer; padding:.2rem; border:0; }
.mention-button:hover { color:var(--aw-teal); }
.chips button.attached { min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font:inherit; }
.chips button:last-child { flex:none; }
.composer-surface .command-menu li { flex-wrap:wrap; gap:.2rem .55rem; overflow-wrap:anywhere; }
.command-menu .command-label, .command-menu .command-slash { max-width:100%; white-space:normal; }
@container (max-width: 25rem) {
  .control:not(.mode) :deep(.p-button-label), .send :deep(.p-button-label) { display:none; }
  .toolbar .control, .toolbar .send { padding-inline:.45rem; }
}
.composer{padding:.55rem .7rem .65rem;border-top:1px solid var(--aw-border);background:var(--aw-canvas)}
.composer-surface{position:relative;display:grid;gap:.35rem;padding:.38rem .55rem .45rem;border:1px solid var(--aw-border-strong);border-radius:var(--aw-radius-control);background:var(--aw-panel);transition:border-color .15s,box-shadow .15s}
.composer-surface:focus-within{border-color:var(--aw-teal-600);box-shadow:0 0 0 2px rgb(13 148 136 / 10%)}
.command-menu{position:absolute;left:0;right:0;bottom:100%;margin:0 0 .4rem;padding:.3rem;list-style:none;border:1px solid var(--aw-border-strong);border-radius:var(--aw-radius-control);background:var(--aw-panel);max-height:14rem;overflow-y:auto;z-index:20}
.command-menu li{display:flex;align-items:baseline;gap:.45rem;padding:.4rem .5rem;border-radius:var(--aw-radius-control);cursor:pointer}
.command-menu li.active{background:var(--aw-teal-soft)}
.command-slash{flex:0 0 auto;font-family:var(--aw-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:var(--aw-text-xs);font-weight:600;color:var(--aw-teal)}
.command-label{flex:0 0 auto;font-size:var(--aw-text-sm);font-weight:600}
.command-description{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:var(--aw-text-xs);color:var(--aw-muted)}
.composer :deep(textarea){width:100%;min-height:1.6rem;padding:.18rem 0;border:0;border-radius:0;background:transparent;box-shadow:none;font-size:var(--aw-text-sm);line-height:1.35;max-height:9rem;resize:none}
.composer :deep(textarea:enabled:focus){border-color:transparent;outline:0;box-shadow:none}
.toolbar{display:flex;align-items:center;gap:.35rem}.grow{flex:1}.control{font-size:var(--aw-text-xs)}.control :deep(.p-button-label){font-weight:600}.control :deep(.p-button-icon){font-size:var(--aw-text-xs)}.mode{min-width:3.15rem}.send{font-size:var(--aw-text-xs)}.send :deep(.p-button-label){font-weight:700}.send :deep(.p-button-icon){font-size:var(--aw-text-2xs)}.chips{display:flex;gap:.3rem;overflow:auto}.chips span{display:flex;align-items:center;gap:.25rem;flex:0 0 auto;max-width:11rem;padding:.25rem .4rem;border-radius:var(--aw-radius-pill);background:var(--aw-teal-soft);color:var(--aw-teal);font-size:var(--aw-text-2xs)}.chips span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.chips span.view-chip{background:var(--aw-raised);color:var(--aw-ink-soft);border:1px solid var(--aw-border)}.chips span.scope-chip{max-width:none;color:var(--aw-muted)}.chips button{border:0;background:transparent;color:inherit;cursor:pointer;padding:0}
.mode-item{display:flex;align-items:flex-start;gap:.5rem;padding:.5rem .7rem}.mode-item i{padding-top:.15rem;font-size:var(--aw-text-2xs);color:var(--aw-teal)}.mode-item span{display:grid;gap:.1rem}.mode-item strong{font-size:var(--aw-text-sm)}.mode-item small{max-width:18rem;color:var(--aw-muted);font-size:var(--aw-text-xs);line-height:1.35;white-space:normal}
@media(max-width:520px){.composer{padding:.4rem}.control{padding-inline:.4rem}.control :deep(.p-button-label){display:none}.mode :deep(.p-button-label){display:inline}.send{padding-inline:.5rem}}
</style>
