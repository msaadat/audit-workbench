<script setup lang="ts">
import { computed } from 'vue'
import type { AuditDocument } from '../../types'
import { documentStatus } from '../../composables/documentStatus'
import { isAnalysed, isReviewed, needsReview } from '../documents/documentsStatus'
import FileBadge from '../documents/FileBadge.vue'
import UiFileRow from '../ui/UiFileRow.vue'
import UiFileGrid from '../ui/UiFileGrid.vue'
import UiFileTile from '../ui/UiFileTile.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import type { UiState } from '../ui/UiStateIcon.vue'
import { fileIcon, isFreeFile, signOffFor } from './fileTree'
import type { FileFolder, FileNode, FileTree } from './fileTree'

const props = defineProps<{
  tree: FileTree
  documents: AuditDocument[]
  search: string
  view: 'grid' | 'list'
}>()
defineEmits<{ select: [node: FileNode] }>()

function reading(doc: AuditDocument): { state: UiState; label: string } {
  const status = documentStatus(doc)
  if (status.level === 'attention') return { state: 'attention', label: status.label }
  if (status.level === 'processing') return { state: 'next', label: status.label }
  if (isReviewed(doc)) return { state: 'done', label: 'Reviewed' }
  if (needsReview(doc)) return { state: 'next', label: 'Needs review' }
  if (isAnalysed(doc)) return { state: 'done', label: 'Analysed' }
  return { state: 'not_started', label: 'Not analysed' }
}

// Keep the original filename searchable alongside its assigned title. The
// folder tree owns identity and sign-off, the inventory owns reading status.
const byTitle = new Intl.Collator(undefined, { numeric: true })
const sorted = computed(() => {
  const docs = new Map(props.documents.map(doc => ['document.' + doc.id, doc]))
  function entry(node: FileNode, folder: FileFolder, parent?: FileNode) {
    const doc = docs.get(node.id)
    const source = node.kind === 'document'
    const title = doc?.source || node.title
    const where = source ? (parent ? 'Voucher · ' + parent.title : 'Source document')
      : isFreeFile(node) ? (folder.path === 'Working files' ? 'Working file' : 'Working file · ' + folder.path)
      : folder.label
    return { node, doc, title, where, status: doc ? reading(doc) : source ? null : signOffFor(node) }
  }
  const rows: ReturnType<typeof entry>[] = []
  function collect(folder: FileFolder) {
    for (const node of folder.items) {
      if (node.empty) continue
      rows.push(entry(node, folder))
      for (const child of node.children ?? []) rows.push(entry(child, folder, node))
    }
    folder.folders.forEach(collect)
  }
  props.tree.folders.forEach(collect)
  return rows.sort((a, b) => byTitle.compare(a.title, b.title))
})

const entries = computed(() => {
  const term = props.search.trim().toLowerCase()
  return sorted.value.filter(({ title, doc, node }) =>
    !term || [title, doc?.title, node.title].some(value => value?.toLowerCase().includes(term)),
  )
})
</script>

<template>
  <p v-if="!entries.length" class="aw-type-meta">{{ search.trim() ? 'No file name matches your search.' : 'Use Add to import a source or create a working note.' }}</p>
  <UiFileGrid v-else-if="view === 'grid'">
    <UiFileTile v-for="item in entries" :key="item.node.id" :title="item.title" :meta="item.where" @click="$emit('select', item.node)">
      <template #icon>
        <FileBadge v-if="item.doc" :file="item.doc.file" />
        <i v-else :class="['aw-icon', fileIcon(item.node)]" aria-hidden="true" />
      </template>
      <template v-if="item.status" #badge><UiStateIcon v-bind="item.status" /></template>
    </UiFileTile>
  </UiFileGrid>
  <div v-else class="rows">
    <UiFileRow v-for="item in entries" :key="item.node.id" :name="item.title" @click="$emit('select', item.node)">
      <template #icon>
        <FileBadge v-if="item.doc" :file="item.doc.file" />
        <i v-else :class="['aw-icon', fileIcon(item.node)]" aria-hidden="true" />
      </template>
      {{ item.where }}
      <template v-if="item.status" #status><UiStateIcon v-bind="item.status" show-label /></template>
    </UiFileRow>
  </div>
</template>

<style scoped>
.rows { background: var(--aw-panel); border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface); overflow: hidden; }
</style>
