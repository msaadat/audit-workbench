<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import InputText from 'primevue/inputtext'
import Button from 'primevue/button'
import { api } from '../../api'
import type { DocumentSearchResult } from '../../types'
import { plural } from '../../format'

const props = defineProps<{ base: string; scope: string }>()
const term = defineModel<string>({ required: true })
const emit = defineEmits<{ document: [id: string, page: number]; file: [id: string] }>()
interface WorkingHit { id: string; title: string; folder: string; excerpt: string }
interface Matches<T> { results: T[]; trimmed?: boolean }
const documents = ref<DocumentSearchResult[]>([])
const files = ref<WorkingHit[]>([])
const busy = ref(false)
const searched = ref(false)
const trimmed = ref(false)
const failed = ref<string[]>([])
let request: AbortController | undefined

function clear() {
  request?.abort()
  documents.value = []
  files.value = []
  failed.value = []
  searched.value = trimmed.value = busy.value = false
}
watch([term, () => props.scope, () => props.base], clear)
onUnmounted(clear)

async function search() {
  const query = term.value.trim()
  if (!query || busy.value || props.scope === 'skills') return
  clear()
  busy.value = true
  request = new AbortController()
  const { signal } = request
  async function find<T>(path: string, label: string, accept: (results: T[]) => void) {
    try {
      const data = await api.post<Matches<T>>(props.base + path, { query }, { signal })
      if (signal.aborted) return
      accept(data.results)
      if (data.trimmed) trimmed.value = true
    } catch {
      if (!signal.aborted) failed.value.push(label)
    }
  }
  await Promise.all([
    props.scope !== 'working' && find<DocumentSearchResult>('/documents/search', 'source documents', hits => { documents.value = hits }),
    props.scope !== 'sources' && find<WorkingHit>('/files/search', 'working files', hits => { files.value = hits }),
  ])
  if (!signal.aborted) {
    busy.value = false
    searched.value = true
  }
}
const placeholder = computed(() => (
  props.scope === 'sources' ? 'Search documents'
    : props.scope === 'working' ? 'Search working files'
    : props.scope === 'skills' ? 'Search skills'
    : 'Search file names'
))
</script>

<template>
  <form class="search" role="search" @submit.prevent="search">
    <InputText v-model="term" type="search" size="small" :placeholder="placeholder" :aria-label="placeholder" maxlength="256" />
    <Button v-if="term.trim() && scope !== 'skills'" type="submit" label="Search inside" icon="aw-icon aw-icon-search" severity="secondary" outlined size="small" :loading="busy" />
  </form>
  <div v-if="searched" class="matches" aria-live="polite">
    <div class="summary">
      <span>{{ trimmed ? 'Showing ' : '' }}{{ plural(documents.length + files.length, 'content match', 'content matches') }}{{ trimmed ? ' · Results limited' : '' }}</span>
      <Button label="Clear results" size="small" text severity="secondary" @click="clear" />
    </div>
    <span v-if="failed.length" role="alert">Could not search {{ failed.join(' and ') }}.</span>
    <button v-for="hit in documents" :key="hit.citation_id" class="hit" @click="emit('document', hit.document_id, hit.page)">
      <strong>{{ hit.title }} · Source document · Page {{ hit.page }}</strong>
      <span>{{ hit.excerpt }}</span>
    </button>
    <button v-for="hit in files" :key="hit.id" class="hit" @click="emit('file', hit.id)">
      <strong>{{ hit.title }} · Working file<template v-if="hit.folder !== 'Working files'"> · {{ hit.folder }}</template></strong>
      <span>{{ hit.excerpt }}</span>
    </button>
  </div>
</template>

<style scoped>
.search { display: flex; flex: 1 1 14rem; gap: .5rem; min-width: 0; }
.search :deep(input) { flex: 1; min-width: 0; }
.matches { order: 3; flex: 1 0 100%; min-width: 0; display: grid; gap: .25rem; color: var(--aw-muted); font-size: var(--aw-text-xs); }
.summary { display: flex; justify-content: space-between; align-items: center; }
.hit { display: grid; gap: .15rem; padding: .5rem .75rem; text-align: left; font: inherit; background: var(--aw-panel); border: 1px solid var(--aw-border); border-radius: var(--aw-radius-control); color: var(--aw-ink-soft); cursor: pointer; overflow-wrap: anywhere; }
.hit:hover { border-color: var(--aw-teal-line); }
.hit strong { color: var(--aw-ink-strong); }
.hit span { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
</style>
