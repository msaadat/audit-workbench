<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Tag from 'primevue/tag'

import { api } from '../../api'
import type { AuditDocument, DocumentPage } from '../../types'

const props = defineProps<{
  visible: boolean
  workspaceId: string
  selectedIds: string[]
}>()
const emit = defineEmits<{
  'update:visible': [boolean]
  apply: [AuditDocument[]]
}>()

const documents = ref<AuditDocument[]>([])
const draftIds = ref<string[]>([])
const search = ref('')
const loading = ref(false)

const failed = ref('')
const previewId = ref('')
const preview = ref('')
let previewRevision = 0
async function showPreview(id: string) {
  const revision = ++previewRevision
  if (previewId.value === id) { previewId.value = ''; return }
  previewId.value = id
  preview.value = 'Loading preview…'
  try {
    const result = await api.get<{ pages: DocumentPage[] }>(`/api/workspaces/${props.workspaceId}/documents/${id}/preview`)
    if (revision !== previewRevision) return
    const page = result.pages.find(p => p.text?.trim() || p.markdown?.trim())
    const text = (page?.text || page?.markdown || '').trim()
    preview.value = page ? `Page ${page.page} · ${text.slice(0, 750)}${text.length > 750 ? '…' : ''}` : 'No extracted text available.'
  } catch {
    if (revision === previewRevision) preview.value = 'Preview unavailable.'
  }
}

const filtered = computed(() => {
  const term = search.value.trim().toLowerCase()
  return documents.value.filter((doc) => !term || `${doc.title} ${doc.source} ${doc.category}`.toLowerCase().includes(term))
})

watch(() => props.visible, async (visible, _, cleanup) => {
  if (!visible) return
  let stale = false
  cleanup(() => { stale = true; previewRevision++ })
  failed.value = ''
  documents.value = []
  previewId.value = ''
  draftIds.value = [...props.selectedIds]
  search.value = ''
  loading.value = true
  try {
    const list = (await api.get<{ items: AuditDocument[] }>(
      `/api/workspaces/${props.workspaceId}/documents`,
    )).items
    if (stale) return
    documents.value = list
    draftIds.value = draftIds.value.filter((id) => documents.value.some((doc) => doc.id === id))
  } catch (error) {
    if (!stale) failed.value = String(error)
  } finally {
    if (!stale) loading.value = false
  }
}, { immediate: true })

function apply() {
  if (loading.value || failed.value) return
  emit('apply', documents.value.filter((doc) => draftIds.value.includes(doc.id)))
  emit('update:visible', false)
}
</script>

<template>
  <Dialog
    :visible="visible"
    modal
    header="Add document context"
    :style="{ width: 'min(42rem, 94vw)' }"
    @update:visible="emit('update:visible', $event)"
  >
    <InputText v-model="search" class="search" placeholder="Search documents" />
    <div class="document-list" :class="{ loading }">
      <p v-if="failed" role="alert">{{ failed }}</p>
      <p v-else-if="loading" role="status">Loading documents…</p>
      <div v-for="doc in filtered" :key="doc.id" class="document-option">
        <label class="document-card">
        <Checkbox v-model="draftIds" :value="doc.id" />
        <span class="file-icon"><i class="aw-icon aw-icon-file" /></span>
        <span class="identity">
          <strong>{{ doc.title }}</strong>
          <small>{{ doc.source }} · {{ doc.pages || 0 }} page{{ doc.pages === 1 ? '' : 's' }}</small>
        </span>
        <Tag :value="doc.text_state.replace('_', ' ')" :severity="doc.text_state === 'extracted' ? 'success' : doc.text_state === 'failed' ? 'danger' : 'warn'" />
        </label>
        <button class="preview-toggle" type="button" :aria-expanded="previewId === doc.id" @click="showPreview(doc.id)">
          {{ previewId === doc.id ? 'Hide preview' : 'Preview text' }}
        </button>
        <p v-if="previewId === doc.id" class="preview">{{ preview }}</p>
      </div>
      <p v-if="!failed && !loading && !filtered.length" class="empty">No documents match your search.</p>
    </div>
    <p class="budget-note"><i class="aw-icon aw-icon-info" /> Whole documents are attached. If they exceed the safe context budget, the answer will identify any trimmed pages.</p>

    <template #footer>
      <Button label="Cancel" severity="secondary" text @click="emit('update:visible', false)" />
      <Button :label="`Use ${draftIds.length} document${draftIds.length === 1 ? '' : 's'}`" icon="aw-icon aw-icon-paperclip" :disabled="loading || !!failed" @click="apply" />
    </template>
  </Dialog>
</template>

<style scoped>
.preview-toggle { cursor:pointer; font:inherit; font-size:var(--aw-text-xs); padding:.25rem .4rem; background:none; border:0; color:var(--aw-teal); }
.preview { margin:.3rem; padding:.6rem; font-size:var(--aw-text-sm); background:var(--aw-canvas); white-space:pre-wrap; overflow-wrap:anywhere; }
.search { width:100%; margin:0 0 .65rem; }
.document-list { display:grid; gap:.55rem; max-height:24rem; overflow:auto; padding:.1rem; }.document-list.loading { opacity:.55; }
.document-card { display:flex; align-items:center; gap:.65rem; padding:.7rem; border:1px solid var(--aw-border); border-radius:var(--aw-radius-control); cursor:pointer; background:var(--aw-panel); }.document-card:hover { border-color:var(--aw-teal); }
.file-icon { display:grid; place-items:center; width:2.15rem; height:2.15rem; border-radius:var(--aw-radius-control); color:var(--aw-info); background:var(--aw-info-soft); }.identity { display:grid; min-width:0; flex:1; gap:.12rem; }.identity strong,.identity small { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }.identity small,.empty,.budget-note { color:var(--aw-muted); font-size:var(--aw-text-xs); }.empty { padding:2rem; text-align:center; }.budget-note { display:flex; gap:.4rem; margin:.75rem 0 0; }
</style>
