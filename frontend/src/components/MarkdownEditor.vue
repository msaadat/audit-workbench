<script lang="ts">
import type { MarkdownEditorInstance } from './markdownEditorRuntime'

type MarkdownEditorRuntime = typeof import('./markdownEditorRuntime')

let runtimePromise: Promise<MarkdownEditorRuntime> | null = null

function loadMarkdownEditorRuntime(): Promise<MarkdownEditorRuntime> {
  if (!runtimePromise) {
    runtimePromise = import('./markdownEditorRuntime').catch((error) => {
      runtimePromise = null
      throw error
    })
  }
  return runtimePromise
}
</script>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

// WYSIWYG markdown editor: a thin v-model wrapper around Milkdown Crepe.
// Crepe stores content as markdown natively, so it round-trips with workspace documents.
const props = withDefaults(defineProps<{
  modelValue: string
  placeholder?: string
  /**
   * A written work product: edit it on the same sheet it is read on — the
   * same width, face and margin — so switching to Edit reflows no paragraph.
   */
  document?: boolean
}>(), {
  // Crepe ships "Please enter…", which is neither this product's voice nor
  // this product's language. Callers override it with something about the
  // document they are editing.
  placeholder: 'Start writing, or generate a draft.',
  document: false,
})
const emit = defineEmits<{
  'update:modelValue': [string]
  ready: [HTMLElement]
}>()

const router = useRouter()
const host = ref<HTMLElement>()
let crepe: MarkdownEditorInstance | null = null
// Last value that originated inside the editor — lets the watcher below tell an
// external change (agent regenerated the APM) apart from our own keystrokes.
let lastEmitted = ''
let initialMarkdown = ''
let initialSource = ''
let readyGeneration = 0

// Return the live text even before the debounced listener fires. Preserve
// original whitespace for untouched Markdown that the editor normalizes.
function snapshot() {
  if (!crepe || readyGeneration !== generation) return props.modelValue
  const value = crepe.getMarkdown()
  return value === initialMarkdown ? initialSource : value
}
defineExpose({ snapshot })
let disposed = false
let generation = 0
let lifecycleQueue: Promise<void> = Promise.resolve()

function enqueue(task: () => Promise<void>) {
  lifecycleQueue = lifecycleQueue.then(task, task).catch((error) => {
    console.error('MarkdownEditor lifecycle error', error)
  })
  return lifecycleQueue
}

async function destroyCurrent() {
  const current = crepe
  crepe = null
  if (current) await current.destroy()
}

function rebuild(value: string) {
  const gen = ++generation
  void enqueue(async () => {
    await destroyCurrent()
    if (disposed || gen !== generation || !host.value) return
    const runtime = await loadMarkdownEditorRuntime()
    if (disposed || gen !== generation || !host.value) return
    const instance = runtime.createCrepeEditor(host.value, value, props.placeholder, (markdown, prev) => {
      if (disposed || gen !== generation) return
      if (markdown !== prev) {
        lastEmitted = markdown
        emit('update:modelValue', markdown)
      }
    })
    try {
      await instance.create()
    } catch (error) {
      await instance.destroy().catch(() => undefined)
      throw error
    }
    if (disposed || gen !== generation) {
      await instance.destroy().catch(() => undefined)
      return
    }
    readyGeneration = gen
    initialSource = value
    initialMarkdown = instance.getMarkdown?.() ?? value
    crepe = instance
    const target = host.value?.querySelector<HTMLElement>('.ProseMirror')
    if (target) emit('ready', target)
  })
}

onMounted(() => {
  lastEmitted = props.modelValue
  rebuild(props.modelValue)
})

// Crepe's defaultValue only seeds the initial content, so an external change
// (e.g. reload() swapping in an agent draft) requires rebuilding the editor.
// Skip when the value came from our own edit to avoid clobbering the cursor.
watch(
  () => props.modelValue,
  (value) => {
    if (value === lastEmitted) return
    lastEmitted = value
    rebuild(value)
  },
)

onBeforeUnmount(() => {
  disposed = true
  ++generation
  void enqueue(destroyCurrent)
})

/**
 * Follow a workbench link in place instead of in a second tab.
 *
 * Milkdown's link tooltip renders its anchor with `target="_blank"` — right for
 * an external citation, wrong for a workspace route: the finding references in
 * a generated report opened a fresh copy of the app rather than moving to the
 * finding. Only the tooltip's anchor is intercepted. Inside the document a
 * click on a link places the cursor, which is what an editor should do, and
 * modified or middle clicks keep the browser's own "open elsewhere" meaning.
 */
function followInternalLink(event: MouseEvent) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const anchor = (event.target as HTMLElement | null)
    ?.closest?.('.milkdown-link-preview a[href]') as HTMLAnchorElement | null
  // `origin` and `pathname` are the DOM's own resolution of the href, so a
  // relative link is already absolute by the time it is compared.
  if (!anchor || anchor.origin !== window.location.origin) return
  event.preventDefault()
  void router.push(anchor.pathname + anchor.search + anchor.hash)
}
</script>

<template>
  <!-- The tooltip is appended inside the editor's own DOM, so one delegated
       listener on the host catches it without reaching across the component. -->
  <div ref="host" :class="['markdown-editor', { 'is-document': props.document }]" @click="followInternalLink" />
</template>

<style scoped>
.markdown-editor {
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  overflow: auto;
  background: var(--aw-panel);
}

/*
 * Crepe intentionally ships a self-contained document theme. Map that theme
 * to the workbench tokens here so the editor is a native surface rather than
 * a second visual language inside the app.
 */
.markdown-editor :deep(.milkdown) {
  --crepe-color-background: var(--aw-panel);
  --crepe-color-on-background: var(--aw-ink);
  --crepe-color-surface: var(--aw-raised);
  --crepe-color-surface-low: var(--aw-canvas);
  --crepe-color-on-surface: var(--aw-ink);
  --crepe-color-on-surface-variant: var(--aw-ink-soft);
  --crepe-color-outline: var(--aw-border-strong);
  --crepe-color-primary: var(--aw-teal);
  --crepe-color-secondary: var(--aw-teal-soft);
  --crepe-color-on-secondary: var(--aw-teal);
  --crepe-color-inverse: var(--aw-navy-900);
  --crepe-color-on-inverse: var(--aw-on-navy);
  --crepe-color-inline-code: var(--aw-ink);
  --crepe-color-error: var(--aw-danger);
  --crepe-color-hover: var(--aw-teal-soft);
  --crepe-color-selected: var(--aw-teal-line);
  --crepe-color-inline-area: var(--aw-raised);
  --crepe-font-title: var(--aw-font-sans);
  --crepe-font-default: var(--aw-font-sans);
  --crepe-font-code: var(--aw-font-mono);
  --crepe-shadow-1: var(--aw-shadow-sm);
  --crepe-shadow-2: var(--aw-shadow-md);
}

/*
 * A memorandum is read, not filled in.
 *
 * The editor drew the APM and the report as full-width interface text at body
 * size — the visual language of a form field, over a document a partner is
 * meant to read end to end. A measure, a reading size and page-like padding
 * are the difference between "a textarea with Markdown in it" and a planning
 * memorandum, and they cost no component logic.
 *
 * The measure is set as padding on the content box, not as `max-width` plus
 * `margin-inline: auto` on each block. Centring blocks individually gives each
 * one its own left edge — a heading, a paragraph and a list all start at
 * different x, because their boxes are different widths — and Crepe's drag
 * handles, which position against the block, drift with them. Padding gives
 * every child one shared edge and lets a wide table use the room it needs.
 */
.markdown-editor :deep(.milkdown .ProseMirror) {
  padding-block: 1.5rem;
  padding-inline: max(1.25rem, calc((100% - var(--aw-measure)) / 2));
  font-size: var(--aw-text-md);
  line-height: 1.65;
}
.markdown-editor :deep(.milkdown .ProseMirror > :is(h1, h2, h3)) {
  margin-top: 1.6em;
  line-height: 1.25;
  letter-spacing: -0.01em;
  text-wrap: balance;
}
.markdown-editor :deep(.milkdown .ProseMirror > h1) { font-size: var(--aw-text-2xl); }
.markdown-editor :deep(.milkdown .ProseMirror > h2) { font-size: var(--aw-text-xl); }
.markdown-editor :deep(.milkdown .ProseMirror > h3) { font-size: var(--aw-text-lg); }

.markdown-editor:focus-within {
  border-color: var(--aw-teal-600);
  box-shadow: 0 0 0 1px var(--aw-teal-600);
}

/* The sheet the document is read on (`UiDocumentSheet`), as an editor. A
   shadow and no border, because it floats on the desk; the serif and the
   sheet's own margin, so a paragraph breaks where it broke in the view. */
.markdown-editor.is-document {
  width: 100%; max-width: var(--aw-sheet-width);
  margin-inline: auto;
  border: 0; border-radius: 3px;
  background: var(--aw-sheet);
  box-shadow: var(--aw-sheet-shadow);
}
.markdown-editor.is-document:focus-within { box-shadow: var(--aw-sheet-shadow), 0 0 0 1px var(--aw-teal-600); }
.markdown-editor.is-document :deep(.milkdown) {
  --crepe-color-background: var(--aw-sheet);
  --crepe-font-title: var(--aw-font-serif);
  --crepe-font-default: var(--aw-font-serif);
}
.markdown-editor.is-document :deep(.milkdown .ProseMirror) {
  padding: 2.75rem clamp(1.25rem, 9%, 4.5rem) 3rem;
  font-family: var(--aw-font-serif);
  font-size: var(--aw-text-doc);
  line-height: 1.62;
}

/* Compact the Crepe top bar (toolbar) and align its controls with PrimeVue. */
.markdown-editor :deep(.milkdown-top-bar) {
  min-height: 32px;
  padding: 0 8px;
  border-bottom-color: var(--aw-border);
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-divider) {
  height: 18px;
  margin: 7px;
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-heading-selector) {
  padding: 4px;
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-heading-button) {
  height: 24px;
  padding: 2px 2px 2px 6px;
  border-radius: var(--aw-radius-control);
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-heading-label) {
  font-size: 12px;
  line-height: 16px;
  min-width: 60px;
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-chevron) {
  width: 18px;
  height: 18px;
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-chevron svg) {
  width: 12px;
  height: 12px;
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-item) {
  width: 24px;
  height: 24px;
  margin: 4px;
  padding: 2px;
  border-radius: var(--aw-radius-control);
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-item svg) {
  width: 18px;
  height: 18px;
}

.markdown-editor :deep(.milkdown-toolbar .toolbar-item) {
  width: 24px;
  height: 24px;
  margin: 4px;
  padding: 2px;
  border-radius: var(--aw-radius-control);
}

.markdown-editor :deep(.milkdown-toolbar .toolbar-item svg) {
  width: 18px;
  height: 18px;
}

.markdown-editor :deep(.milkdown-toolbar .divider) {
  height: 18px;
  margin: 7px;
}

.markdown-editor :deep(.milkdown-top-bar .top-bar-heading-dropdown),
.markdown-editor :deep(.milkdown-toolbar) {
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
}

.markdown-editor :deep(.milkdown button:focus-visible),
.markdown-editor :deep(.milkdown input:focus-visible) {
  outline: 3px solid rgb(13 148 136 / 30%);
  outline-offset: 1px;
}

.markdown-editor :deep(.ProseMirror) {
  padding: var(--aw-space-4) var(--aw-space-5);
  color: var(--aw-ink);
  font-family: var(--aw-font-sans);
  font-size: var(--aw-text-base);
  line-height: 1.55;
}

/* Match the compact markdown renderer used in previews, chat, and reports. */
.markdown-editor :deep(.ProseMirror h1),
.markdown-editor :deep(.ProseMirror h2),
.markdown-editor :deep(.ProseMirror h3),
.markdown-editor :deep(.ProseMirror h4),
.markdown-editor :deep(.ProseMirror h5),
.markdown-editor :deep(.ProseMirror h6) {
  color: var(--aw-ink);
  font-family: var(--aw-font-sans);
  font-weight: 700;
  letter-spacing: -0.02em;
}

.markdown-editor :deep(.ProseMirror h1) { font-size: var(--aw-text-xl); line-height: 1.25; margin: 0 0 0.8rem; }
.markdown-editor :deep(.ProseMirror h2) { font-size: var(--aw-text-lg); line-height: 1.3; margin: 1rem 0 0.4rem; }
.markdown-editor :deep(.ProseMirror h3),
.markdown-editor :deep(.ProseMirror h4) { font-size: var(--aw-text-md); line-height: 1.35; margin: 0.8rem 0 0.3rem; }
.markdown-editor :deep(.ProseMirror h5),
.markdown-editor :deep(.ProseMirror h6) { font-size: var(--aw-text-base); line-height: 1.4; margin: 0.7rem 0 0.25rem; }

.markdown-editor :deep(.ProseMirror p) {
  padding: 0;
  margin: 0.35rem 0;
  font-size: var(--aw-text-base);
  line-height: 1.55;
}

.markdown-editor :deep(.ProseMirror ul),
.markdown-editor :deep(.ProseMirror ol) {
  margin: 0.35rem 0;
  padding-left: 1.25rem;
}

.markdown-editor :deep(.ProseMirror li) { line-height: 1.55; }

.markdown-editor :deep(.ProseMirror a) {
  color: var(--aw-teal);
  text-underline-offset: 2px;
}

.markdown-editor :deep(.ProseMirror code) {
  display: inline;
  padding: 0 0.25rem;
  border-radius: var(--aw-radius-control);
  background: var(--aw-raised);
  color: var(--aw-ink);
  font-family: var(--aw-font-mono);
}

.markdown-editor :deep(.ProseMirror pre) {
  margin: 0.75rem 0;
  padding: var(--aw-space-3);
  border-radius: var(--aw-radius-control);
  background: var(--aw-raised);
}

.markdown-editor :deep(.ProseMirror pre code) { padding: 0; }

.markdown-editor :deep(.ProseMirror blockquote) {
  margin: 0.75rem 0;
  padding-left: var(--aw-space-3);
  color: var(--aw-ink-soft);
}

.markdown-editor :deep(.ProseMirror blockquote::before) { background: var(--aw-teal-line); }

.markdown-editor :deep(.milkdown-table-block) { margin: 0.75rem 0; }

.markdown-editor :deep(.milkdown-table-block table) {
  width: 100%;
  font-size: var(--aw-text-sm);
}

.markdown-editor :deep(.milkdown-table-block th),
.markdown-editor :deep(.milkdown-table-block td) {
  padding: 0.45rem 0.55rem;
  border-color: var(--aw-border);
  text-align: left;
  vertical-align: top;
}

.markdown-editor :deep(.milkdown-table-block th) { background: var(--aw-raised); }

@media (max-width: 700px) {
  .markdown-editor :deep(.ProseMirror) { padding: var(--aw-space-3) var(--aw-space-4); }
}
</style>
