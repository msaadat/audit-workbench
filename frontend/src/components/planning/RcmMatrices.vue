<script setup lang="ts">
import { computed, ref } from 'vue'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import MultiSelect from 'primevue/multiselect'
import Textarea from 'primevue/textarea'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import { plural } from '../../format'
import type { AnalysisMemoSummary, AuditDocument, RcmMatrix, RcmMatrixScope } from '../../types'
import UiOverflowMenu from '../ui/UiOverflowMenu.vue'

/**
 * The engagement's risk and control matrices (framework 4f): one per cycle, or
 * one imported from a client's own framework beside the one the agent drafted.
 * The default matrix is the one the agent drafts; another is imported from a
 * workbook or written by hand. Drawn only once there is a second, so an
 * engagement with one matrix sees nothing new. Creating one is reached from the
 * page's menu through `openCreate`.
 *
 * A matrix other than the default has its own stages (slice 2a): the steps its
 * rows' processes are chosen from, edited here one per line. A workbook
 * imported into a matrix with none gives it the processes it names.
 *
 * A matrix is drafted by the agent or kept by hand (slice 2b): a drafted one
 * gets its own cycle and rows from the memorandum, for what its title and
 * description name, the next time the plan is drafted.
 *
 * A matrix other than the default records what it covers (slice 3): the
 * tables, documents and memos its drafting reads. A list left empty covers
 * every one, and the memos follow the tables when none is named.
 */

const props = defineProps<{
  workspaceId: string
  matrices: RcmMatrix[]
  processes?: string[]
  /** The engagement's imported tables, for what a matrix covers. */
  tables?: string[]
}>()
const matrix = defineModel<string>({ required: true })
const emit = defineEmits<{ changed: [] }>()
const toast = useToast()
const confirm = useConfirm()

const base = computed(() => `/api/workspaces/${props.workspaceId}/rcm`)
const current = computed(() => props.matrices.find(entry => entry.id === matrix.value) ?? props.matrices[0])

const busy = ref(false)
const editOpen = ref(false)
const editMode = ref<'create' | 'rename'>('create')
const title = ref('')
const description = ref('')
const drafted = ref(false)
const workbook = ref<File | null>(null)
const workbookInput = ref<HTMLInputElement | null>(null)
const importInput = ref<HTMLInputElement | null>(null)
const coverTables = ref<string[]>([])
const coverDocuments = ref<string[]>([])
const coverMemos = ref<string[]>([])
const documentOptions = ref<Array<{ id: string; label: string }>>([])
const memoOptions = ref<Array<{ id: string; label: string }>>([])
const stagesOpen = ref(false)
const stagesText = ref('')
const stageList = computed(() => [...new Set(stagesText.value.split('\n').map(line => line.trim()).filter(Boolean))])

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

/** The documents and memos a matrix may cover, read when the dialog opens. */
async function loadCoverOptions() {
  const root = `/api/workspaces/${props.workspaceId}`
  const [documents, memos] = await Promise.all([
    api.get<{ items: AuditDocument[] }>(`${root}/documents`).catch(() => ({ items: [] as AuditDocument[] })),
    api.get<{ items: AnalysisMemoSummary[] }>(`${root}/analyses/memos`).catch(() => ({ items: [] as AnalysisMemoSummary[] })),
  ])
  documentOptions.value = (documents.items ?? []).map(item => ({ id: item.id, label: item.title || item.file || item.id }))
  memoOptions.value = (memos.items ?? []).map(item => ({ id: item.id, label: item.title || item.id }))
}

function setCover(scope: RcmMatrixScope | undefined) {
  coverTables.value = [...(scope?.tables ?? [])]
  coverDocuments.value = [...(scope?.documents ?? [])]
  coverMemos.value = [...(scope?.memos ?? [])]
}

const cover = computed<RcmMatrixScope>(() => ({
  tables: coverTables.value,
  documents: coverDocuments.value,
  memos: coverMemos.value,
}))

function openCreate() {
  editMode.value = 'create'
  title.value = ''
  description.value = ''
  drafted.value = false
  workbook.value = null
  setCover(undefined)
  editOpen.value = true
  void loadCoverOptions()
}

function openRename() {
  if (!current.value || current.value.default) return
  editMode.value = 'rename'
  title.value = current.value.title
  description.value = current.value.description
  drafted.value = current.value.drafted
  setCover(current.value.scope)
  editOpen.value = true
  void loadCoverOptions()
}

/** The matrix's steps, or the processes its rows already name where it has none. */
function openStages() {
  if (!current.value || current.value.default) return
  const steps = (current.value.cycle?.steps ?? []).map(step => step.name)
  stagesText.value = (steps.length ? steps : props.processes ?? []).join('\n')
  stagesOpen.value = true
}

async function saveStages() {
  const target = current.value
  if (!target || target.default) return
  busy.value = true
  try {
    // A step kept by name keeps what the agent bound to it — its document
    // roles and populations — so renaming one step does not unbind the rest.
    const held = new Map((target.cycle?.steps ?? []).map(step => [step.name, step]))
    await api.put(`${base.value}/files/${encodeURIComponent(target.id)}/cycle`, {
      name: target.cycle?.name || target.title,
      steps: stageList.value.map(name => {
        const step = held.get(name)
        return step ? { name, roles: step.roles, populations: step.populations, themes: step.themes } : { name }
      }),
      ...(target.cycle?.cross_cutting ? { cross_cutting: target.cycle.cross_cutting } : {}),
    })
    stagesOpen.value = false
    emit('changed')
  } catch (error) {
    fail('Could not save the stages', error)
  } finally {
    busy.value = false
  }
}

defineExpose({ openCreate })

function pickWorkbook(event: Event) {
  const input = event.target as HTMLInputElement
  workbook.value = input.files?.[0] ?? null
  input.value = ''
}

async function importInto(id: string, file: File): Promise<{ added: number; updated: number; skipped: number; cycle_steps: number }> {
  return api.uploadOne(`${base.value}/import?matrix=${encodeURIComponent(id)}`, file)
}

async function save() {
  busy.value = true
  try {
    if (editMode.value === 'create') {
      const created = await api.post<RcmMatrix>(`${base.value}/files`, {
        title: title.value, description: description.value, drafted: drafted.value, scope: cover.value,
      })
      if (workbook.value && !drafted.value) {
        const result = await importInto(created.id, workbook.value)
        toast.add({
          severity: 'success',
          summary: `${created.title}: ${plural(result.added, 'row')} imported`,
          detail: result.cycle_steps ? `Its stages are the ${plural(result.cycle_steps, 'process', 'processes')} the workbook names.` : undefined,
          life: 5000,
        })
      }
      matrix.value = created.id
    } else if (current.value) {
      await api.patch(`${base.value}/files/${encodeURIComponent(current.value.id)}`, {
        title: title.value, description: description.value, drafted: drafted.value, scope: cover.value,
      })
    }
    editOpen.value = false
    emit('changed')
  } catch (error) {
    fail(editMode.value === 'create' ? 'Could not create the matrix' : 'Could not rename the matrix', error)
  } finally {
    busy.value = false
  }
}

async function importRows(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !current.value) return
  busy.value = true
  try {
    const result = await importInto(current.value.id, file)
    toast.add({
      severity: 'success',
      summary: `${plural(result.added, 'row')} added, ${plural(result.updated, 'row')} updated`,
      detail: [
        result.skipped ? `${plural(result.skipped, 'row')} without a risk skipped.` : '',
        result.cycle_steps ? `Its stages are the ${plural(result.cycle_steps, 'process', 'processes')} the workbook names.` : '',
      ].filter(Boolean).join(' ') || undefined,
      life: 6000,
    })
    emit('changed')
  } catch (error) {
    fail('Could not import into the matrix', error)
  } finally {
    busy.value = false
  }
}

function remove() {
  const target = current.value
  if (!target || target.default) return
  confirm.require({
    header: `Delete ${target.title}?`,
    message: 'The matrix is removed. It must hold no rows: move or remove them first.',
    acceptProps: { label: 'Delete', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', text: true },
    accept: async () => {
      try {
        await api.del(`${base.value}/files/${encodeURIComponent(target.id)}`)
        matrix.value = 'default'
        emit('changed')
      } catch (error) {
        fail('Could not delete the matrix', error)
      }
    },
  })
}

const menu = computed(() => [
  { label: 'Import a workbook into this matrix', icon: 'aw-icon aw-icon-upload', command: () => importInput.value?.click() },
  ...(current.value && !current.value.default
    ? [
        { label: 'Edit details', icon: 'aw-icon aw-icon-pencil', command: openRename },
        { label: 'Edit stages', icon: 'aw-icon aw-icon-list-ordered', command: openStages },
        { separator: true },
        { label: 'Delete matrix', icon: 'aw-icon aw-icon-trash-2', class: 'danger', command: remove },
      ]
    : []),
  { separator: true },
  { label: 'New matrix', icon: 'aw-icon aw-icon-plus', command: openCreate },
])
</script>

<template>
  <div v-if="matrices.length > 1" class="matrices">
    <div class="aw-segmented" role="group" aria-label="Matrix">
      <button
        v-for="entry in matrices"
        :key="entry.id"
        type="button"
        :class="{ on: entry.id === matrix }"
        :aria-pressed="entry.id === matrix"
        :data-matrix="entry.id"
        @click="matrix = entry.id"
      >{{ entry.title }} <span class="aw-figure">{{ entry.rows }}</span></button>
    </div>
    <span v-if="current && !current.default" class="aw-type-meta">{{
      current.drafted
        ? 'Drafted by the agent, for what its description names.'
        : 'Imported or written by hand; nothing in a workflow drafts it.'
    }}</span>
    <span class="grow" />
    <UiOverflowMenu :items="menu" tooltip="Matrix actions" />
  </div>
  <input ref="importInput" type="file" accept=".xlsx,.xls,.csv,.tsv" hidden @change="importRows">

  <Dialog
    v-model:visible="editOpen"
    modal
    :header="editMode === 'create' ? 'New risk and control matrix' : 'Edit the matrix'"
    :closable="!busy"
    :style="{ width: 'min(32rem, 96vw)' }"
  >
    <div class="edit">
      <label class="field">
        <span class="aw-label">Title</span>
        <InputText v-model="title" aria-label="Title" placeholder="Payroll" />
      </label>
      <div class="field">
        <span class="aw-label">Written by</span>
        <div class="aw-segmented" role="group" aria-label="Written by">
          <button type="button" :class="{ on: !drafted }" :aria-pressed="!drafted" @click="drafted = false">Imported or by hand</button>
          <button type="button" :class="{ on: drafted }" :aria-pressed="drafted" @click="drafted = true">The agent</button>
        </div>
        <span class="aw-type-meta">{{
          drafted
            ? 'The agent drafts its cycle and rows from the memorandum, for what the description names, the next time the plan is drafted.'
            : 'Nothing in a workflow writes it: import a workbook or add rows yourself.'
        }}</span>
      </div>
      <label class="field">
        <span class="aw-label">{{ drafted ? 'What it covers' : 'Description' }}</span>
        <Textarea v-model="description" rows="2" auto-resize aria-label="Description" />
      </label>
      <div class="field">
        <span class="aw-label">Covers</span>
        <MultiSelect
          v-model="coverTables"
          :options="tables ?? []"
          display="chip"
          filter
          placeholder="Every table"
          aria-label="Tables it covers"
        />
        <MultiSelect
          v-model="coverDocuments"
          :options="documentOptions"
          option-label="label"
          option-value="id"
          display="chip"
          filter
          placeholder="Every document"
          aria-label="Documents it covers"
        />
        <MultiSelect
          v-model="coverMemos"
          :options="memoOptions"
          option-label="label"
          option-value="id"
          display="chip"
          placeholder="The memos over its tables"
          aria-label="Memos it draws on"
        />
        <span class="aw-type-meta">{{
          drafted
            ? 'Drafting reads only these. A list left empty covers every one; with no memo named, it draws on the memos written over its tables.'
            : 'What it is about. A list left empty covers every one.'
        }}</span>
      </div>
      <div v-if="editMode === 'create' && !drafted" class="field">
        <span class="aw-label">Rows</span>
        <input ref="workbookInput" type="file" accept=".xlsx,.xls,.csv,.tsv" hidden @change="pickWorkbook">
        <div class="workbook">
          <Button
            :label="workbook ? workbook.name : 'Import from a workbook'"
            icon="aw-icon aw-icon-upload"
            size="small"
            outlined
            severity="secondary"
            @click="workbookInput?.click()"
          />
          <span class="aw-type-meta">Optional. Needs a risk column; the export's columns are read where present.</span>
        </div>
      </div>
    </div>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="editOpen = false" />
      <Button
        :label="editMode === 'create' ? 'Create' : 'Save'"
        size="small"
        :disabled="busy || !title.trim() || (drafted && !description.trim())"
        @click="save"
      />
    </template>
  </Dialog>

  <Dialog
    v-model:visible="stagesOpen"
    modal
    header="Stages of this matrix"
    :closable="!busy"
    :style="{ width: 'min(32rem, 96vw)' }"
  >
    <div class="edit">
      <p class="aw-type-meta">
        One step per line, in the order the cycle runs. A row whose process names
        no step is shown outside the cycle.
      </p>
      <Textarea v-model="stagesText" rows="8" auto-resize aria-label="Stages" class="stages" />
    </div>
    <template #footer>
      <Button label="Cancel" size="small" severity="secondary" text :disabled="busy" @click="stagesOpen = false" />
      <Button label="Save" size="small" :disabled="busy || !stageList.length" @click="saveStages" />
    </template>
  </Dialog>
</template>

<style scoped>
.matrices { display: flex; align-items: center; gap: .75rem; flex-wrap: wrap; }
.edit { display: flex; flex-direction: column; gap: .875rem; }
.field { display: flex; flex-direction: column; gap: .375rem; }
.workbook { display: flex; align-items: center; gap: .75rem; flex-wrap: wrap; }
.stages { font: inherit; }
</style>
