<script setup lang="ts">
import { computed, ref } from 'vue'

import { downloadTable, serializeTable } from './chatTransfer'
import type { AssistantArtifact, EvidenceRef } from '../../types'
import MarkdownView from '../MarkdownView.vue'
import ChatArtifactCard from './ChatArtifactCard.vue'
import { answerSegments } from './chatAnswer'
import type { LinkableDocument } from './refLinks'

/**
 * A reply as written: prose, with the results it computed placed where it
 * put them.
 *
 * The reply places a result with the EDA memo's fence (` ```embed` with
 * `artifact: <id>`), rewritten from the turn's result id when the reply was
 * kept (`app/chat_results.py`). Each result is drawn as a card holding its
 * chart or table and the code that made it, which the auditor can edit and
 * run again. Results the reply showed without placing follow the prose.
 */
const props = defineProps<{
  workspaceId: string
  content: string
  artifactIds: string[]
  artifacts: Record<string, AssistantArtifact>
  documents?: LinkableDocument[]
  citations?: EvidenceRef[]
}>()

const segments = computed(() => answerSegments(props.content))
const unplaced = computed(() => {
  const placed = new Set(segments.value.flatMap(item => item.kind === 'embed' ? [item.artifactId] : []))
  return props.artifactIds.filter(id => !placed.has(id) && props.artifacts[id])
})
const emit = defineEmits<{ cite: [EvidenceRef] }>()
const status = ref('')
const markers = computed(() => new Map((props.citations ?? []).map(c => [c.chat_marker, c])))

// Only decorate rendered text nodes. Never turn code examples, attributes,
// a failed citation or an existing link into a clickable evidence reference.
function decorate(html: string) {
  if (!/<table|<pre|\[c\d+\]/.test(html)) return html
  const root = document.createElement('template')
  root.innerHTML = html
  for (const block of root.content.querySelectorAll('.table-scroll, pre')) {
    const bar = document.createElement('div')
    bar.className = 'transfer'
    const code = block.tagName === 'PRE'
    for (const action of code ? ['Copy code'] : ['Copy table', 'Export CSV']) {
      const button = document.createElement('button')
      button.type = 'button'
      button.dataset.transfer = action
      button.textContent = action
      bar.append(button)
    }
    block.before(bar)
  }
  const walker = document.createTreeWalker(root.content, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  while (walker.nextNode()) {
    const node = walker.currentNode as Text
    if (node.data.includes('[c') && !node.parentElement?.closest('a, pre, code, button')) nodes.push(node)
  }
  for (const node of nodes) {
    const parts = node.data.split(/(\[c\d+\])/g)
    node.replaceWith(...parts.map((part, i) => {
      if (i % 2 === 0) return part
      const marker = part.slice(1,-1)
      const citation = markers.value.get(marker)
      const button = document.createElement('button')
      button.type = 'button'
      button.className = 'citation'
      button.dataset.marker = marker
      button.disabled = !citation || citation.available === false || !props.documents?.some(d => d.id === citation.source_id)
      button.title = button.disabled ? 'Source changed or citation unavailable' : citation!.excerpt
      button.textContent = button.disabled ? 'Unverified' : `p. ${citation!.page}`
      return button
    }))
  }
  return root.innerHTML
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    status.value = 'Copied'
  } catch { status.value = 'Clipboard unavailable' }
}
function copyAnswer() {
  const text = segments.value.map(part => part.kind === 'text' ? part.markdown
    : part.caption || props.artifacts[part.artifactId]?.title || '').join('\n\n')
  const sources = (props.citations ?? []).map(c => {
    const doc = props.documents?.find(d => d.id === c.source_id)
    return `${c.chat_marker ? '[' + c.chat_marker + '] ' : ''}${doc?.source || doc?.title || c.source_id}, p. ${c.page}${c.available === false ? ' (unavailable)' : ''}`
  })
  void copy([text, ...sources].join('\n'))
}
function action(event: MouseEvent) {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>('button')
  if (!button || button.disabled) return
  const citation = markers.value.get(button.dataset.marker ?? '')
  if (citation) return emit('cite', citation)
  const block = button.parentElement?.nextElementSibling
  if (!button.dataset.transfer || !block) return
  if (button.dataset.transfer === 'Copy code') return void copy(block.textContent ?? '')
  const rows = Array.from(block.querySelectorAll('tr'), row => Array.from(row.cells, cell => cell.textContent ?? ''))
  if (button.dataset.transfer === 'Copy table') return void copy(serializeTable(rows))
  try {
    downloadTable(rows, 'answer-table')
    status.value = 'CSV ready'
  } catch { status.value = 'Export failed' }
}
</script>

<template>
  <div class="chat-answer" @click="action">
    <template v-for="(segment, index) in segments" :key="index">
      <MarkdownView v-if="segment.kind === 'text'" class="bubble-markdown" :decorate="decorate" :markdown="segment.markdown" linkRefs :documents="documents" />
      <figure v-else-if="artifacts[segment.artifactId]" class="placed">
        <ChatArtifactCard :workspaceId="workspaceId" :artifact="artifacts[segment.artifactId]" />
        <figcaption v-if="segment.caption">{{ segment.caption }}</figcaption>
      </figure>
    </template>
    <ChatArtifactCard v-for="id in unplaced" :key="id" :workspaceId="workspaceId" :artifact="artifacts[id]" />
    <div class="tools">
      <button type="button" @click="copyAnswer"><i class="aw-icon aw-icon-copy" /> Copy answer</button>
      <span role="status">{{ status }}</span>
    </div>
  </div>
</template>

<style scoped>
.chat-answer { grid-template-columns:minmax(0,1fr); overflow-wrap:anywhere; }
.tools, .chat-answer :deep(.transfer) { display:flex; gap:.65rem; align-items:center; font-size:var(--aw-text-xs); color:var(--aw-muted); }
.tools button, .chat-answer :deep(.transfer button) { display:inline-flex; gap:.3rem; align-items:center; border:0; cursor:pointer; padding:.2rem 0; background:transparent; color:inherit; font:inherit; }
.tools button:hover, .chat-answer :deep(.transfer button:hover) { color:var(--aw-teal); }
.chat-answer :deep(.citation) { border:0; border-radius:var(--aw-radius-control); color:var(--aw-teal); background:var(--aw-teal-soft); font-size:var(--aw-text-xs); cursor:pointer; padding:.08rem .32rem; }
.chat-answer :deep(.citation:disabled) { color:var(--aw-muted); background:var(--aw-raised); cursor:help; }
.chat-answer :deep(.transfer + *) { margin-top:.15rem; }
.chat-answer :deep(pre) { line-height:1.55; font-size:var(--aw-text-xs); }
.chat-answer :deep(.table-scroll) { border-radius:var(--aw-radius-control); font-variant-numeric:tabular-nums; }
.chat-answer :deep(tr:nth-child(even)) { background:var(--aw-canvas); }
.chat-answer :deep(th) { white-space:nowrap; }
.chat-answer :deep(h2) { font-size:var(--aw-text-base); }
.chat-answer :deep(p:first-child) { margin-top:0; }
.chat-answer :deep(p:last-child) { margin-bottom:0; }
.chat-answer { display: grid; gap: .35rem; min-width: 0; width: 100%; }
.placed { margin: .2rem 0; }
.placed figcaption { margin-top: .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
</style>
