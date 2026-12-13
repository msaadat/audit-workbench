<script setup lang="ts">
import { computed, onUnmounted, ref, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import Button from 'primevue/button'
import Popover from 'primevue/popover'
import Select from 'primevue/select'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { plural } from '../../format'
import MarkdownEditor from '../MarkdownEditor.vue'
import MarkdownView from '../MarkdownView.vue'
import UiDocumentSheet from '../ui/UiDocumentSheet.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import { signOffFor, type FileNode } from './fileTree'

const props = defineProps<{
  file: FileNode
  saved: string
  busy: boolean
  folder: string | null
  folders: string[]
  backLabel: string
  updated: string
  incomplete: boolean
  canSign: boolean
  canWithdraw: boolean
}>()
const editing = defineModel<boolean>('editing', { required: true })
const draft = defineModel<string>('draft', { required: true })
const emit = defineEmits<{
  close: []
  save: [content: string]
  cancel: []
  sign: []
  withdraw: []
  move: [folder: string]
  remove: []
}>()
const router = useRouter()
const confirm = useConfirm()
const toast = useToast()
const editor = ref<InstanceType<typeof MarkdownEditor> | null>(null)
const actions = ref<InstanceType<typeof Popover> | null>(null)
const contents = ref<InstanceType<typeof Popover> | null>(null)
const desk = ref<HTMLElement | null>(null)
const headings = shallowRef<HTMLElement[]>([])
const state = computed(() => signOffFor(props.file))
const text = computed(() => editing.value ? draft.value : props.saved)
const dirty = computed(() => editing.value && draft.value !== props.saved)
const words = computed(() => plural(text.value.match(/[\p{L}\p{N}]+(?:[.’'-][\p{L}\p{N}]+)*/gu)?.length ?? 0, 'word'))
const modes = ['Write', 'Markdown', 'Preview'] as const
type Mode = typeof modes[number]
const mode = ref<Mode>('Write')
const reading = computed(() => !editing.value || mode.value === 'Preview')
const titleOnly = computed(() => text.value.trim() === props.file.title.trim())
const titleParagraph = computed(() => text.value.trim().split(/\r?\n\s*\r?\n/, 1)[0] === props.file.title.trim())
const hasHeading = computed(() => /^#\s/.test(text.value.trimStart()))

// The formatted editor batches change notifications. A shortcut or a mode
// change can arrive before its final update, so take a synchronous snapshot.
function snapshot() {
  return editor.value?.snapshot?.() ?? draft.value
}
function switchMode(next: Mode) {
  if (props.busy || mode.value === next) return
  draft.value = snapshot()
  mode.value = next
}
function edit() {
  mode.value = 'Write'
  editing.value = true
}
function focusEditor(target: HTMLElement) {
  target.focus({ preventScroll: true })
  const title = target.firstChild
  if (titleOnly.value && title) window.getSelection()?.collapse(title, title.childNodes.length)
}
function save() {
  if (!editing.value || props.busy) return
  const value = snapshot()
  draft.value = value
  if (value !== props.saved) emit('save', value)
}
function shortcut(event: KeyboardEvent) {
  if (!editing.value || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 's') return
  event.preventDefault()
  save()
}

function discard(): Promise<boolean> {
  if (!editing.value || snapshot() === props.saved) return Promise.resolve(true)
  if (props.busy) return Promise.resolve(false)
  return new Promise(resolve => {
    confirm.require({
      header: 'Discard unsaved edits?',
      message: 'Your changes to “' + props.file.title + '” have not been saved.',
      acceptProps: { label: 'Discard edits', severity: 'danger', outlined: true },
      rejectProps: { label: 'Keep writing' },
      accept: () => resolve(true),
      reject: () => resolve(false),
      onHide: () => resolve(false),
    })
  })
}
async function cancel() {
  if (!props.busy && await discard()) emit('cancel')
}
const removeGuard = router.beforeEach((to, from) => {
  if (to.path === from.path && to.query.file === from.query.file && !to.query.doc) return true
  return discard()
})
function beforeUnload(event: BeforeUnloadEvent) {
  if (editing.value && snapshot() !== props.saved) event.preventDefault()
}
window.addEventListener('beforeunload', beforeUnload)
onUnmounted(() => {
  removeGuard()
  window.removeEventListener('beforeunload', beforeUnload)
})

watch([desk, reading, text], () => {
  headings.value = reading.value && desk.value
    ? [...desk.value.querySelectorAll<HTMLElement>('.markdown-view :is(h1,h2,h3,h4)')]
    : []
}, { flush: 'post' })
function jump(heading: HTMLElement) {
  contents.value?.hide()
  heading.scrollIntoView({ block: 'start' })
}
async function copy() {
  actions.value?.hide()
  try {
    await navigator.clipboard.writeText(editing.value ? snapshot() : text.value)
    toast.add({ severity: 'success', summary: 'Markdown copied', life: 2000 })
  } catch {
    toast.add({ severity: 'error', summary: 'Clipboard unavailable', life: 4000 })
  }
}
function download() {
  actions.value?.hide()
  const url = URL.createObjectURL(new Blob([editing.value ? snapshot() : text.value], { type: 'text/markdown;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = props.file.title.replace(/\.md$/i, '') + '.md'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
function chooseFolder(path: string) {
  if (!path || path === props.folder) return
  actions.value?.hide()
  emit('move', path)
}
</script>

<template>
  <section class="working-note" aria-label="Working note" @keydown="shortcut">
    <header class="note-tools">
      <button type="button" class="back-to-files" @click="emit('close')">
        <i class="aw-icon aw-icon-arrow-left" /> {{ backLabel }}
      </button>
      <span class="slash">/</span>
      <strong class="file-name" :title="file.title">{{ file.title }}</strong>
      <UiStateIcon v-if="state && !editing" :state="state.state" :label="state.label" show-label />
      <span v-if="editing" role="status" class="status" :class="{ dirty }">{{ dirty ? 'Unsaved edits' : 'No changes' }}</span>
      <template v-if="editing">
        <div class="edit-actions">
          <Button label="Save" icon="aw-icon aw-icon-save" :loading="busy" :disabled="!dirty || busy"
            v-tooltip.bottom="'Save (Ctrl or ⌘ + S)'" @click="save" />
          <Button label="Cancel" severity="secondary" text :disabled="busy" @click="cancel" />
        </div>
      </template>
      <template v-else>
        <Button v-if="canSign" :label="file.sign_off === 'open' ? 'Sign off' : 'Re-sign'" icon="aw-icon aw-icon-file-check"
          severity="secondary" outlined :disabled="busy" @click="emit('sign')" />
        <Button label="Edit" icon="aw-icon aw-icon-pencil" :disabled="busy" @click="edit" />
      </template>
      <Button icon="aw-icon aw-icon-ellipsis-vertical" severity="secondary" text aria-label="Note actions"
        v-tooltip.bottom="'Note actions'" @click="actions?.toggle($event)" />
      <Popover ref="actions">
        <div class="note-actions">
          <template v-if="!editing">
            <label for="note-folder" class="aw-label">Folder</label>
            <Select input-id="note-folder" :model-value="folder" :options="folders" :disabled="busy" @update:model-value="chooseFolder" />
          </template>
          <Button label="Copy Markdown" text severity="secondary" icon="aw-icon aw-icon-copy" @click="copy" />
          <Button label="Download Markdown" text severity="secondary" icon="aw-icon aw-icon-download" @click="download" />
          <Button v-if="canWithdraw && !editing" label="Withdraw sign-off" text severity="secondary" :disabled="busy"
            icon="aw-icon aw-icon-undo-2" @click="actions?.hide(); emit('withdraw')" />
          <Button v-if="!editing" label="Delete" text severity="danger" icon="aw-icon aw-icon-trash-2"
            :disabled="busy" @click="actions?.hide(); emit('remove')" />
        </div>
      </Popover>
    </header>
    <div class="note-frame">
      <div class="file-meta">
        <div v-if="editing" class="modes" role="group" aria-label="Editing mode">
          <button v-for="item in modes" :key="item" type="button" :aria-pressed="mode === item" @click="switchMode(item)">{{ item }}</button>
        </div>
        <template v-else>
          <i class="aw-icon aw-icon-folder" />
          <span class="folder" :title="folder || undefined">{{ folder || 'Working files' }}</span>
          <span v-if="updated" class="modified">Updated {{ updated }}</span>
        </template>
        <span class="word-count">{{ words }}</span>
        <template v-if="headings.length > 1">
          <Button label="Outline" text severity="secondary" icon="aw-icon aw-icon-list" @click="contents?.toggle($event)" />
          <Popover ref="contents">
            <nav class="outline" aria-label="Note outline">
              <button v-for="(heading, index) in headings" :key="index" type="button" :class="heading.tagName" @click="jump(heading)">
                {{ heading.textContent }}
              </button>
            </nav>
          </Popover>
        </template>
      </div>
      <p v-if="incomplete" class="coverage">Partial coverage</p>
      <div ref="desk" class="desk" :inert="busy && editing">
        <UiDocumentSheet v-if="reading" class="page">
          <h1 v-if="!hasHeading && !titleParagraph" class="note-title">{{ file.title }}</h1>
          <MarkdownView v-if="text.trim()" class="body" :class="{ 'title-paragraph': titleParagraph }" :markdown="text" linkRefs />
          <button v-if="!editing && (!text.trim() || titleOnly)" type="button" class="begin" @click="edit">
            <i class="aw-icon aw-icon-pencil" /> {{ titleOnly ? 'Continue writing' : 'Start writing' }}
          </button>
        </UiDocumentSheet>
        <MarkdownEditor v-else-if="mode === 'Write'" ref="editor" v-model="draft" document @ready="focusEditor"
          placeholder="Write a note or type / for formatting" class="write" />
        <textarea v-else v-model="draft" class="raw" aria-label="Markdown source" placeholder="Write Markdown…" spellcheck="true" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.working-note, .note-frame { display:flex; flex-direction:column; min-height:0; min-width:0; flex:1; }
.working-note { gap:.75rem; }
.note-frame { background:var(--aw-desk); border:1px solid var(--aw-border); border-radius:var(--aw-radius-surface); overflow:hidden; }
.note-tools, .file-meta, .edit-actions, .back-to-files, .modes, .begin { display:flex; align-items:center; gap:.5rem; }
.note-tools, .file-meta { flex-wrap:wrap; }
.back-to-files, .begin, .outline button, .modes button { border:0; background:none; font:inherit; cursor:pointer; color:var(--aw-ink-soft); }
.back-to-files, .begin { font-weight:600; padding:.3rem 0; font-size:var(--aw-text-sm); }
.back-to-files:hover, .begin, .outline button:hover { color:var(--aw-teal); }
.slash, .file-meta, .status { color:var(--aw-muted); font-size:var(--aw-text-xs); }
.file-name { flex:1 1 8rem; min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; color:var(--aw-ink-strong); }
.dirty, .coverage { color:var(--aw-warn-ink); }
.file-meta { padding:.35rem 1rem; gap:.5rem .75rem; min-height:3rem; background:var(--aw-panel); border-bottom:1px solid var(--aw-border); }
.folder { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:40%; }
.modified { border-left:1px solid var(--aw-border); padding-left:.75rem; }
.word-count { margin-left:auto; }
.modes { gap:2px; padding:3px; background:var(--aw-raised); border-radius:var(--aw-radius-control); }
.modes button { padding:.25rem .65rem; border-radius:5px; font-weight:600; }
.modes button[aria-pressed=true] { background:var(--aw-panel); box-shadow:var(--aw-shadow-sm); color:var(--aw-ink-strong); }
.desk { flex:1; min-height:0; overflow:auto; padding:1.5rem clamp(.5rem,3%,2rem); scrollbar-gutter:stable both-edges; }
.page.doc-desk { min-height:100%; display:flex; padding:0; }
.page :deep(.doc-sheet), .write.markdown-editor, .raw {
  min-height:max(100%, 34rem); min-width:0; width:100%; max-width:var(--aw-sheet-width);
  margin:0 auto; box-shadow:var(--aw-sheet-shadow); background:var(--aw-sheet);
}
.page :deep(.doc-sheet) { min-height:34rem; }
.body { line-height:1.65; }
.body :deep(:is(h1,h2,h3,h4)) { scroll-margin-top:1.5rem; }
.note-title, .title-paragraph :deep(p:first-child), .body :deep(h1) { font-size:var(--aw-text-2xl); font-weight:650; letter-spacing:-.02em; color:var(--aw-ink-strong); margin:0 0 1.25rem; }
.begin { font-family:var(--aw-font-sans); }
.write.markdown-editor { overflow:visible; }
.write :deep(.milkdown .ProseMirror) { min-height:30rem; }
.raw { display:block; resize:none; outline-offset:2px; padding:2rem; border:0; font:var(--aw-text-sm)/1.65 var(--aw-font-mono); color:var(--aw-ink); }
.note-actions, .outline { display:flex; flex-direction:column; gap:.25rem; width:min(17rem,75vw); }
.note-actions :deep(.p-button) { justify-content:flex-start; }
.outline { max-height:50vh; overflow:auto; }
.outline button { text-align:left; padding:.4rem; font-size:var(--aw-text-sm); overflow-wrap:anywhere; }
.outline .H3,.outline .H4 { padding-left:1.3rem; }
@container workspace-panel (max-width:38rem) {
  .modified, .slash { display:none; }
  .desk { padding:.75rem .25rem; scrollbar-gutter:auto; }
  .file-meta { padding:.35rem .5rem; }
}
</style>
