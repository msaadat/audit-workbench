<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import { useAgentRun } from '../../composables/useAgentRun'
import { useBinderFiles } from '../../composables/useBinderFiles'
import type { BinderCreate } from '../../composables/useBinderCreate'
import type { AgentRun, AuditDocument, RegisterPayload } from '../../types'
import type { FileFolder } from '../files/fileTree'
import AssessDialog from '../registers/AssessDialog.vue'
import ChecklistDialog from '../registers/ChecklistDialog.vue'

/**
 * The forms an addition opens when no page holds it: a checklist by hand, a
 * Markdown file, a folder, and the registers' own document-led dialogs, which
 * are used as they are. Each posts what its page posts, then opens what it
 * made. Mounted once by the shell in the binder layout.
 */

const props = defineProps<{ workspaceId: string; create: BinderCreate }>()
const toast = useToast()
const agent = useAgentRun(props.workspaceId)
const { files } = useBinderFiles(props.workspaceId)
const base = computed(() => `/api/workspaces/${props.workspaceId}`)

const busy = ref(false)
const error = ref('')
const title = ref('')
const description = ref('')
const folder = ref('')
const documents = ref<AuditDocument[] | null>(null)

function open(name: 'register' | 'markdown' | 'folder' | 'checklist' | 'assessment') {
  return computed({
    get: () => props.create.dialog.value === name,
    set: (value: boolean) => { if (!value && props.create.dialog.value === name) props.create.dialog.value = null },
  })
}
const registerOpen = open('register')
const markdownOpen = open('markdown')
const folderOpen = open('folder')
const checklistOpen = open('checklist')
const assessOpen = open('assessment')

/** Every folder under Files a file can be written into, by path. */
const folders = computed(() => {
  const root = files.tree?.folders.find(entry => entry.id === 'files')
  const out: Array<{ label: string; value: string }> = []
  const walk = (entry: FileFolder) => {
    for (const child of entry.folders) {
      if (child.path) out.push({ label: child.path, value: child.path })
      walk(child)
    }
  }
  if (root) walk(root)
  return out
})

watch(() => props.create.dialog.value, () => {
  error.value = ''
  title.value = ''
  description.value = ''
  folder.value = folders.value.find(entry => entry.value === 'Working files')?.value ?? folders.value[0]?.value ?? ''
})

// Only the document-led dialogs need the inventory.
watch([checklistOpen, assessOpen], async ([checklist, assessment], _, cleanup) => {
  documents.value = null
  if (!checklist && !assessment) return
  let closed = false
  cleanup(() => { closed = true })
  try {
    const result = await api.get<{ items: AuditDocument[] }>(`${base.value}/documents`, { reuseMs: 500 })
    if (!closed) documents.value = result.items ?? []
  } catch (failure) {
    if (closed) return
    props.create.dialog.value = null
    toast.add({ severity: 'error', summary: 'Could not load documents', detail: String(failure), life: 5000 })
  }
})

async function submit(make: () => Promise<void>) {
  if (!title.value.trim() || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await make()
  } catch (failure) {
    error.value = failure instanceof ApiError ? failure.message : String(failure)
  } finally {
    busy.value = false
  }
}

const makeRegister = () => submit(async () => {
  const register = await api.post<RegisterPayload>(`${base.value}/registers`, {
    title: title.value.trim(), description: description.value.trim(),
  })
  props.create.dialog.value = null
  await props.create.created({ destination: 'registers', state: { register: register.id } })
})

const makeMarkdown = () => submit(async () => {
  const made = await api.post<{ id: string }>(`${base.value}/files`, { title: title.value.trim(), folder: folder.value || undefined })
  props.create.dialog.value = null
  await props.create.created({ destination: 'files', state: { scope: 'working', file: made.id, edit: '1' } })
})

const makeFolder = () => submit(async () => {
  await api.post(`${base.value}/files/folders`, { path: title.value.trim() })
  props.create.dialog.value = null
  await props.create.created(null)
})

/** What the registers page does once one of its document-led runs starts. */
async function started(run: AgentRun, kind: 'assessment' | 'checklist') {
  toast.add({
    severity: 'info',
    summary: kind === 'checklist' ? 'Checklist started' : 'Gap assessment started',
    detail: kind === 'checklist'
      ? 'The register appears once the document\'s requirements are listed.'
      : 'The register fills in as each requirement is judged.',
    life: 3500,
  })
  try {
    await agent.openRun(run.id)
  } catch {
    /* the drawer shows the run once its stream connects */
  }
  agent.openPanel()
}
</script>

<template>
  <Dialog v-model:visible="registerOpen" modal header="New checklist" :closable="!busy" :style="{ width: 'min(32rem, 96vw)' }">
    <form class="form" @submit.prevent="makeRegister">
      <p class="aw-type-meta">A register you fill in by hand: requirements on the left, the columns answering them on the right.</p>
      <label class="field"><span class="aw-label">Title</span><InputText v-model="title" autofocus placeholder="Branch visit checklist" /></label>
      <label class="field"><span class="aw-label">Description</span><Textarea v-model="description" rows="2" auto-resize /></label>
      <p v-if="error" class="error">{{ error }}</p>
    </form>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="registerOpen = false" />
      <Button label="Create" size="small" :loading="busy" :disabled="!title.trim()" @click="makeRegister" />
    </template>
  </Dialog>

  <Dialog v-model:visible="markdownOpen" modal header="New working note" :closable="!busy" :style="{ width: 'min(32rem, 96vw)' }">
    <form class="form" @submit.prevent="makeMarkdown">
      <label class="field"><span class="aw-label">Title</span><InputText v-model="title" autofocus placeholder="Walkthrough notes" /></label>
      <label v-if="folders.length" class="field">
        <span class="aw-label">Folder</span>
        <Select v-model="folder" :options="folders" option-label="label" option-value="value" aria-label="Folder" />
      </label>
      <p class="aw-type-meta">A draft until someone signs it off.</p>
      <p v-if="error" class="error">{{ error }}</p>
    </form>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="markdownOpen = false" />
      <Button label="Create" size="small" :loading="busy" :disabled="!title.trim()" @click="makeMarkdown" />
    </template>
  </Dialog>

  <Dialog v-model:visible="folderOpen" modal header="New folder" :closable="!busy" :style="{ width: 'min(28rem, 96vw)' }">
    <form class="form" @submit.prevent="makeFolder">
      <label class="field"><span class="aw-label">Name</span><InputText v-model="title" autofocus placeholder="Interviews" /></label>
      <p class="aw-type-meta">In Working files.</p>
      <p v-if="error" class="error">{{ error }}</p>
    </form>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="folderOpen = false" />
      <Button label="Create" size="small" :loading="busy" :disabled="!title.trim()" @click="makeFolder" />
    </template>
  </Dialog>

  <ChecklistDialog
    v-if="documents && checklistOpen"
    v-model:visible="checklistOpen"
    :workspace-id="workspaceId"
    :documents="documents"
    :mode="agent.launchMode.value"
    @started="run => started(run, 'checklist')"
  />
  <AssessDialog
    v-if="documents && assessOpen"
    v-model:visible="assessOpen"
    :workspace-id="workspaceId"
    :documents="documents"
    :register="null"
    :mode="agent.launchMode.value"
    @started="run => started(run, 'assessment')"
  />
</template>

<style scoped>
.form { display: flex; flex-direction: column; gap: 0.875rem; }
.field { display: flex; flex-direction: column; gap: 0.375rem; }
.field :deep(.p-inputtext), .field :deep(.p-textarea), .field :deep(.p-select) { width: 100%; }
.error { margin: 0; color: var(--aw-danger); font-size: var(--aw-text-sm); }
</style>
