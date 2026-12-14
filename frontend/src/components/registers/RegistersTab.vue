<script setup lang="ts">
import { usePageRefresh } from '../../composables/usePageRefresh'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Textarea from 'primevue/textarea'
import type { MenuItem } from 'primevue/menuitem'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { usePageValue } from '../../composables/usePageMemory'
import { snapshot } from '../../workspaceReads'
import { ApiError, api } from '../../api'
import { useAgentRun } from '../../composables/useAgentRun'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import type {
  AgentRun,
  AuditDocument,
  RegisterColumn,
  RegisterItem,
  RegisterPayload,
  RegisterScale,
  RegisterSummary,
  WorkspaceSummary,
} from '../../types'
import UiEmptyState from '../ui/UiEmptyState.vue'
import UiMasterDetail from '../ui/UiMasterDetail.vue'
import UiOverflowMenu from '../ui/UiOverflowMenu.vue'
import AssessDialog from './AssessDialog.vue'
import ChecklistDialog from './ChecklistDialog.vue'
import RegisterGrid from './RegisterGrid.vue'
import {
  FILTER_LABEL,
  type RegisterFilter,
  filterCounts,
  isAssessmentColumn,
  matchesFilter,
  matchesQuery,
} from './registerStatus'

/**
 * Requirement registers (framework 4d): requirements on the left, the columns
 * that answer them on the right.
 *
 * Filled by hand — physical verification, evidence seen, notes — a register is
 * a checklist. A gap assessment has the model fill a coverage column against
 * the policies or procedures named, at design level; the auditor may correct
 * any cell it filled and add columns of their own beside it, so design and
 * operation are judged over one list. Each requirement is a criterion
 * (`requirement:<register>/<item>`): tests link to it, findings cite it, and
 * its answer stands over its tests.
 *
 * It sits under planning beside the matrix for now; both are criteria files.
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()

const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()
const agent = useAgentRun(props.workspace.id)

const base = computed(() => `/api/workspaces/${props.workspace.id}/registers`)

const registers = ref(snapshot<{ items: RegisterSummary[] }>(base.value)?.items ?? [])
const lastId = usePageValue('registers.selected', '')
const initialId = String(route.query.register ?? lastId.value)
const register = ref(initialId ? snapshot<RegisterPayload>(`${base.value}/${encodeURIComponent(initialId)}`) : null)
const documents = ref<AuditDocument[]>([])
const loading = ref(true)
const busy = ref(false)

const selectedId = computed(() => {
  const asked = String(route.query.register ?? lastId.value)
  return registers.value.some(entry => entry.id === asked) ? asked : registers.value[0]?.id ?? ''
})
/**
 * The binder rail lists every register, so one it names opens alone: no
 * second list, no page header over it. The heading itself, and its `+`, still
 * open the whole page, which is where a register is made.
 */
const alone = computed(() => registers.value.some(entry => entry.id === route.query.register))

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

/* ------------------------------------------------------------------ loading */
let listSeq = 0
let detailSeq = 0

async function loadRegister(id: string) {
  const seq = ++detailSeq
  if (!id) {
    register.value = null
    return
  }
  const payload = await api.get<RegisterPayload>(`${base.value}/${encodeURIComponent(id)}`)
  if (seq !== detailSeq || id !== selectedId.value) return
  lastId.value = id
  register.value = payload
}

async function load(options: { quiet?: boolean } = {}) {
  const seq = ++listSeq
  if (!options.quiet) loading.value = true
  try {
    const list = await api.get<{ items: RegisterSummary[] }>(base.value)
    if (seq !== listSeq) return
    registers.value = list.items
    await loadRegister(selectedId.value)
  } catch (error) {
    if (!options.quiet) fail('Could not load the requirement registers', error)
  } finally {
    if (seq === listSeq) loading.value = false
  }
}

// List refreshes already fetch the selected record. Only navigation needs a second path.
watch(() => route.query.register, () => {
  const id = selectedId.value
  detailSeq++
  if (id && id !== register.value?.id) void loadRegister(id).catch(error => fail('Could not open the register', error))
})

onMounted(() => {
  void load()
  void api.get<{ items: AuditDocument[] }>(`/api/workspaces/${props.workspace.id}/documents`)
    .then(result => { documents.value = result.items })
    .catch(() => { documents.value = [] })
  void agent.init()
})

// A gap assessment fills cells inside a run; each commit refreshes the page.
usePageRefresh(agent, () => load({ quiet: true }), ['report', 'finding', 'analysis'], () => busy.value)
onUnmounted(() => { listSeq++; detailSeq++ })

function select(id: string) {
  void nav.replace('registers', { register: id })
}

/** Take a mutation's answer as the register, and keep the rail in step. */
function accept(payload: RegisterPayload) {
  listSeq++
  loading.value = false
  detailSeq++
  lastId.value = payload.id
  register.value = payload
  const { content: _content, assessments: _assessments, scales: _scales, ...summary } = payload
  const index = registers.value.findIndex(entry => entry.id === payload.id)
  if (index >= 0) registers.value.splice(index, 1, summary)
  else registers.value.push(summary)
  emit('changed')
}

async function mutate(summary: string, action: () => Promise<RegisterPayload>) {
  busy.value = true
  try {
    accept(await action())
  } catch (error) {
    fail(summary, error)
  } finally {
    busy.value = false
  }
}

/* ---------------------------------------------------------- new and import */
const editOpen = ref(false)
const editMode = ref<'create' | 'rename'>('create')
const editTitle = ref('')
const editDescription = ref('')

function openCreate() {
  editMode.value = 'create'
  editTitle.value = ''
  editDescription.value = ''
  editOpen.value = true
}

function openRename() {
  if (!register.value) return
  editMode.value = 'rename'
  editTitle.value = register.value.title
  editDescription.value = register.value.description
  editOpen.value = true
}

async function saveRegister() {
  const body = { title: editTitle.value.trim(), description: editDescription.value.trim() }
  if (editMode.value === 'create') {
    await mutate('Could not create the register', () => api.post<RegisterPayload>(base.value, body))
    if (register.value) select(register.value.id)
  } else if (register.value) {
    const id = register.value.id
    await mutate('Could not rename the register', () => api.patch<RegisterPayload>(`${base.value}/${id}`, body))
  }
  editOpen.value = false
}

const fileInput = ref<HTMLInputElement | null>(null)
async function importWorkbook(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  await mutate('Could not import the workbook', () => api.uploadOne<RegisterPayload>(`${base.value}/import`, file))
  if (register.value) {
    select(register.value.id)
    toast.add({ severity: 'success', summary: 'Register imported', detail: `${register.value.items} requirements.`, life: 3000 })
  }
}

async function exportWorkbook() {
  if (!register.value) return
  try {
    await api.downloadGet(`${base.value}/${register.value.id}/export`, `${register.value.title}.xlsx`)
  } catch (error) {
    fail('Could not export the register', error)
  }
}

function removeRegister() {
  const target = register.value
  if (!target) return
  confirm.require({
    header: 'Delete the register',
    message: `Delete "${target.title}" with its ${target.items} requirements and every answer in it? This cannot be undone.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Delete', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      busy.value = true
      try {
        await api.del(`${base.value}/${target.id}`)
        registers.value = registers.value.filter(entry => entry.id !== target.id)
        register.value = null
        emit('changed')
        select(registers.value[0]?.id ?? '')
        if (registers.value[0]) await loadRegister(registers.value[0].id)
      } catch (error) {
        fail('Could not delete the register', error)
      } finally {
        busy.value = false
      }
    },
  })
}

const registerMenu = computed<MenuItem[]>(() => [
  { label: 'Rename', icon: 'aw-icon aw-icon-pencil', command: openRename },
  { label: 'Export workbook', icon: 'aw-icon aw-icon-download', command: () => void exportWorkbook() },
  { separator: true },
  { label: 'Delete register', icon: 'aw-icon aw-icon-trash-2', class: 'danger', command: removeRegister },
])

/* ------------------------------------------------------------------ columns */
const columnsOpen = ref(false)
const newColumn = ref<{ title: string; type: 'result' | 'text'; scale: RegisterScale }>({
  title: '', type: 'result', scale: 'response',
})
const columnTitles = ref<Record<string, string>>({})

function openColumns() {
  newColumn.value = { title: '', type: 'result', scale: 'response' }
  columnTitles.value = Object.fromEntries((register.value?.content.columns ?? []).map(column => [column.id, column.title]))
  columnsOpen.value = true
}

async function addColumn() {
  if (!register.value || !newColumn.value.title.trim()) return
  const id = register.value.id
  const spec = {
    title: newColumn.value.title.trim(),
    type: newColumn.value.type,
    ...(newColumn.value.type === 'result' ? { scale: newColumn.value.scale } : {}),
  }
  await mutate('Could not add the column', () => api.post<RegisterPayload>(`${base.value}/${id}/columns`, spec))
  newColumn.value = { title: '', type: 'result', scale: 'response' }
  columnTitles.value = Object.fromEntries((register.value?.content.columns ?? []).map(column => [column.id, column.title]))
}

async function renameColumn(column: RegisterColumn) {
  const title = columnTitles.value[column.id]?.trim()
  if (!register.value || !title || title === column.title) return
  const id = register.value.id
  await mutate('Could not rename the column', () =>
    api.patch<RegisterPayload>(`${base.value}/${id}/columns/${column.id}`, { title }))
}

function removeColumn(column: RegisterColumn) {
  const target = register.value
  if (!target) return
  const filled = target.content.items.filter(item => item.cells?.[column.id]?.value).length
  confirm.require({
    header: 'Remove the column',
    message: filled
      ? `Remove "${column.title}" and the ${filled} answers in it? The requirements stay. This cannot be undone.`
      : `Remove "${column.title}"? The requirements stay.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Remove', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: () => void mutate('Could not remove the column', () =>
      api.del<RegisterPayload>(`${base.value}/${target.id}/columns/${column.id}`)),
  })
}

function scaleLabel(column: RegisterColumn): string {
  if (column.type === 'text') return 'Text'
  return column.scale === 'coverage' ? 'Covered / partly / not found' : 'Yes / partly / no'
}

/* -------------------------------------------------------------------- cells */
function setCell(itemId: string, columnId: string, values: { value?: string; note?: string }) {
  const target = register.value
  if (!target) return
  void mutate('Could not save the answer', () =>
    api.put<RegisterPayload>(
      `${base.value}/${target.id}/items/${encodeURIComponent(itemId)}/cells/${encodeURIComponent(columnId)}`,
      values,
    ))
}

/* ------------------------------------------------------------- requirements */
const itemOpen = ref(false)
const itemEditing = ref<RegisterItem | null>(null)
const itemDraft = ref<Record<string, string>>({})
const ITEM_FIELDS: Array<[string, string]> = [
  ['requirement', 'Requirement'],
  ['actor', 'Actor'],
  ['timing', 'Timing'],
  ['threshold', 'Threshold'],
  ['evidence_expected', 'Evidence expected'],
  ['section', 'Section'],
  ['citation', 'Citation'],
]

function openItem(item: RegisterItem | null) {
  itemEditing.value = item
  itemDraft.value = Object.fromEntries(
    ITEM_FIELDS.map(([key]) => [key, item ? String((item as unknown as Record<string, unknown>)[key] ?? '') : '']),
  )
  if (!item) itemDraft.value.id = ''
  itemOpen.value = true
}

async function saveItem() {
  const target = register.value
  if (!target || !itemDraft.value.requirement?.trim()) return
  const values = Object.fromEntries(Object.entries(itemDraft.value).map(([key, value]) => [key, value.trim()]))
  if (itemEditing.value) {
    const itemId = itemEditing.value.id
    delete values.id
    await mutate('Could not save the requirement', () =>
      api.patch<RegisterPayload>(`${base.value}/${target.id}/items/${encodeURIComponent(itemId)}`, values))
  } else {
    if (!values.id) delete values.id
    await mutate('Could not add the requirement', () =>
      api.post<RegisterPayload>(`${base.value}/${target.id}/items`, values))
  }
  itemOpen.value = false
}

function removeItem(item: RegisterItem) {
  const target = register.value
  if (!target) return
  confirm.require({
    header: 'Remove the requirement',
    message: `Remove ${item.id} and its answers from the register? This cannot be undone.`,
    icon: 'aw-icon aw-icon-triangle-alert',
    acceptProps: { label: 'Remove', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: () => void mutate('Could not remove the requirement', () =>
      api.del<RegisterPayload>(`${base.value}/${target.id}/items/${encodeURIComponent(item.id)}`)),
  })
}

/* --------------------------------------------------------- gap assessments */
const assessOpen = ref(false)
const assessRegister = ref<RegisterPayload | null>(null)
const assessTargets = ref<string[]>([])
const assessForce = ref(false)

function openAssess(options: { register?: RegisterPayload | null; column?: RegisterColumn; force?: boolean } = {}) {
  assessRegister.value = options.register ?? null
  assessTargets.value = options.column?.assessment?.target_document_ids ?? []
  assessForce.value = !!options.force
  assessOpen.value = true
}

const checklistOpen = ref(false)

async function onStarted(run: AgentRun, kind: 'assessment' | 'checklist' = 'assessment') {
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

const assessmentColumns = computed(() =>
  (register.value?.content.columns ?? []).filter(isAssessmentColumn))

function assessmentLine(column: RegisterColumn): string {
  const summary = register.value?.assessments[column.id]
  if (!summary) return ''
  const parts = [`${summary.judged} of ${summary.total} judged`]
  if (summary.stale) parts.push(`${summary.stale} out of date`)
  if (summary.by_auditor) parts.push(`${summary.by_auditor} by you`)
  return parts.join(' · ')
}

function assessmentTargets(column: RegisterColumn): string {
  return (register.value?.assessments[column.id]?.target_documents ?? [])
    .map(target => (target.missing ? `${target.title} (removed)` : target.title))
    .join(', ')
}

/** What the assessment still owes: empty cells, or cells out of date. */
function owes(column: RegisterColumn): boolean {
  const summary = register.value?.assessments[column.id]
  return !!summary && (summary.pending > 0 || summary.stale > 0)
}

/* ------------------------------------------------------------ the grid view */
const filter = usePageValue<RegisterFilter>('registers.filter', 'all')
const query = usePageValue('registers.query', '')
if (initialId !== lastId.value) { filter.value = 'all'; query.value = '' }
const counts = computed(() => filterCounts(register.value?.content.items ?? []))
const visibleItems = computed(() =>
  (register.value?.content.items ?? []).filter(item => matchesFilter(item, filter.value) && matchesQuery(item, query.value)))
const filters = computed(() =>
  (Object.keys(FILTER_LABEL) as RegisterFilter[]).filter(key => key === 'all' || counts.value[key] > 0))

watch(() => register.value?.id, (_, previous) => {
  if (!previous) return
  filter.value = 'all'
  query.value = ''
})

function openDocument(documentId: string, page: number) {
  void nav.push('documents', { doc: documentId, page })
}

function sourceTitle(entry: RegisterSummary): string {
  if (entry.source?.kind === 'document') return entry.source.title ?? ''
  return ''
}
</script>

<template>
  <section class="registers">
    <header v-if="!alone" class="page-head">
      <h1>Requirement registers</h1>
      <span class="grow" />
      <input ref="fileInput" type="file" accept=".xlsx,.xls,.csv,.tsv" hidden @change="importWorkbook">
      <Button
        label="Import workbook"
        icon="aw-icon aw-icon-upload"
        size="small"
        outlined
        severity="secondary"
        :disabled="busy"
        @click="fileInput?.click()"
      />
      <Button
        label="New register"
        icon="aw-icon aw-icon-plus"
        size="small"
        outlined
        severity="secondary"
        :disabled="busy"
        @click="openCreate"
      />
      <Button
        label="Checklist from document"
        icon="aw-icon aw-icon-list-checks"
        size="small"
        outlined
        severity="secondary"
        :disabled="busy || !documents.length"
        @click="checklistOpen = true"
      />
      <Button
        label="Assess regulation"
        icon="aw-icon aw-icon-sparkles"
        size="small"
        :outlined="registers.length > 0"
        :severity="registers.length > 0 ? 'secondary' : undefined"
        :disabled="busy || !documents.length"
        @click="openAssess()"
      />
    </header>

    <UiEmptyState
      v-if="!loading && !registers.length"
      icon="aw-icon aw-icon-list-checks"
      title="No requirement registers"
      description="Import a workbook, create a checklist, or run a gap assessment."
    />

    <UiMasterDetail v-else-if="registers.length" rail-width="17rem" :empty="alone">
      <template #rail>
        <nav class="rail" aria-label="Registers">
          <button
            v-for="entry in registers"
            :key="entry.id"
            type="button"
            class="rail__entry"
            :class="{ on: entry.id === selectedId }"
            :aria-current="entry.id === selectedId ? 'page' : undefined"
            @click="select(entry.id)"
          >
            <span class="rail__title">{{ entry.title }}</span>
            <span class="rail__meta">
              {{ entry.answered }} of {{ entry.items }} answered
              <template v-if="sourceTitle(entry)"> · from {{ sourceTitle(entry) }}</template>
            </span>
          </button>
        </nav>
      </template>

      <div v-if="register" class="detail">
        <header class="detail__head">
          <div class="detail__copy">
            <h2 class="aw-type-section">{{ register.title }}</h2>
            <p v-if="register.description" class="aw-type-meta">{{ register.description }}</p>
            <p class="aw-type-meta">
              {{ register.items }} requirements · {{ register.answered }} answered
              <template v-if="register.source?.kind === 'document' && register.source.complete === false">
                · extraction in progress
              </template>
            </p>
          </div>
          <span class="grow" />
          <Button label="Columns" icon="aw-icon aw-icon-columns-3" size="small" outlined severity="secondary" :disabled="busy" @click="openColumns" />
          <Button
            label="Gap assessment"
            icon="aw-icon aw-icon-sparkles"
            size="small"
            outlined
            severity="secondary"
            :disabled="busy || !documents.length"
            @click="openAssess({ register })"
          />
          <UiOverflowMenu :items="registerMenu" tooltip="More register actions" />
        </header>

        <div v-for="column in assessmentColumns" :key="column.id" class="assessment" :data-current="register.assessments[column.id]?.current">
          <i class="aw-icon aw-icon-sparkles" aria-hidden="true" />
          <div class="assessment__copy">
            <span class="assessment__title">{{ column.title }}</span>
            <span class="aw-type-meta">against {{ assessmentTargets(column) }} · {{ assessmentLine(column) }}</span>
          </div>
          <span class="grow" />
          <Button
            v-if="owes(column)"
            :label="register.assessments[column.id]?.stale ? 'Bring up to date' : 'Finish'"
            icon="aw-icon aw-icon-play"
            size="small"
            outlined
            severity="secondary"
            :disabled="busy"
            @click="openAssess({ register, column })"
          />
          <Button
            label="Assess again"
            icon="aw-icon aw-icon-refresh-cw"
            size="small"
            text
            severity="secondary"
            :disabled="busy"
            v-tooltip.bottom="'Judge every requirement again; your own answers stay'"
            @click="openAssess({ register, column, force: true })"
          />
        </div>

        <div class="toolbar">
          <div class="filters" role="group" aria-label="Show requirements">
            <button
              v-for="key in filters"
              :key="key"
              type="button"
              class="filter"
              :class="{ on: filter === key }"
              :data-filter="key"
              :aria-pressed="filter === key"
              @click="filter = key"
            >
              {{ FILTER_LABEL[key] }} <span class="filter__count">{{ counts[key] }}</span>
            </button>
          </div>
          <span class="grow" />
          <InputText v-model="query" size="small" placeholder="Search requirements" aria-label="Search requirements" class="search" />
        </div>

        <RegisterGrid
          v-if="register.content.items.length"
          :register="register"
          :items="visibleItems"
          :busy="busy"
          @set-cell="setCell"
          @edit-item="openItem"
          @remove-item="removeItem"
          @open-document="openDocument"
        />
        <UiEmptyState
          v-else
          compact
          icon="aw-icon aw-icon-list-plus"
          title="No requirements yet"
          description="Add them one by one, or import a workbook as a new register."
        />
        <p v-if="register.content.items.length && !visibleItems.length" class="aw-type-meta">
          No requirement matches.
        </p>
        <div class="detail__foot">
          <Button label="Add requirement" icon="aw-icon aw-icon-plus" size="small" text :disabled="busy" @click="openItem(null)" />
        </div>
      </div>
    </UiMasterDetail>

    <Dialog
      v-model:visible="editOpen"
      modal
      :header="editMode === 'create' ? 'New register' : 'Rename the register'"
      :style="{ width: 'min(32rem, 96vw)' }"
    >
      <div class="form">
        <label class="field"><span class="aw-label">Title</span><InputText v-model="editTitle" autofocus /></label>
        <label class="field"><span class="aw-label">Description</span><Textarea v-model="editDescription" rows="3" auto-resize /></label>
        <p v-if="editMode === 'create'" class="aw-type-meta">
          Starts with a Response column (Yes / Partly / No / N/A).
        </p>
      </div>
      <template #footer>
        <Button label="Cancel" size="small" severity="secondary" text @click="editOpen = false" />
        <Button :label="editMode === 'create' ? 'Create' : 'Save'" size="small" :disabled="busy || !editTitle.trim()" @click="saveRegister" />
      </template>
    </Dialog>

    <Dialog v-model:visible="columnsOpen" modal header="Columns" :style="{ width: 'min(36rem, 96vw)' }">
      <div class="form">
        <p class="aw-type-meta">
          Result columns score requirements (worst answer wins). Text columns hold notes.
        </p>
        <ul class="columns">
          <li v-for="column in register?.content.columns ?? []" :key="column.id" class="columns__row">
            <InputText
              v-model="columnTitles[column.id]"
              size="small"
              :aria-label="`Title of ${column.title}`"
              @keydown.enter="renameColumn(column)"
              @blur="renameColumn(column)"
            />
            <span class="aw-type-meta">{{ scaleLabel(column) }}<template v-if="isAssessmentColumn(column)"> · gap assessment</template></span>
            <Button
              icon="aw-icon aw-icon-trash-2"
              size="small"
              text
              severity="danger"
              :aria-label="`Remove ${column.title}`"
              :disabled="busy"
              @click="removeColumn(column)"
            />
          </li>
        </ul>
        <div class="columns__add">
          <InputText v-model="newColumn.title" size="small" placeholder="New column, e.g. Field verification" aria-label="New column title" @keydown.enter="addColumn" />
          <select v-model="newColumn.type" class="native-select" aria-label="Column type">
            <option value="result">Result</option>
            <option value="text">Text</option>
          </select>
          <select v-if="newColumn.type === 'result'" v-model="newColumn.scale" class="native-select" aria-label="Scale">
            <option value="response">Yes / partly / no</option>
            <option value="coverage">Covered / partly / not found</option>
          </select>
          <Button label="Add" size="small" outlined severity="secondary" :disabled="busy || !newColumn.title.trim()" @click="addColumn" />
        </div>
      </div>
      <template #footer>
        <Button label="Done" size="small" severity="secondary" text @click="columnsOpen = false" />
      </template>
    </Dialog>

    <Dialog
      v-model:visible="itemOpen"
      modal
      :header="itemEditing ? `Edit ${itemEditing.id}` : 'Add a requirement'"
      :style="{ width: 'min(40rem, 96vw)' }"
    >
      <div class="form">
        <label v-if="!itemEditing" class="field">
          <span class="aw-label">Ref (optional)</span>
          <InputText v-model="itemDraft.id" placeholder="Auto-numbered if blank" />
        </label>
        <label v-for="[key, label] in ITEM_FIELDS" :key="key" class="field">
          <span class="aw-label">{{ label }}</span>
          <Textarea v-if="key === 'requirement'" v-model="itemDraft[key]" rows="3" auto-resize />
          <InputText v-else v-model="itemDraft[key]" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" size="small" severity="secondary" text @click="itemOpen = false" />
        <Button :label="itemEditing ? 'Save' : 'Add'" size="small" :disabled="busy || !itemDraft.requirement?.trim()" @click="saveItem" />
      </template>
    </Dialog>

    <AssessDialog
      v-model:visible="assessOpen"
      :workspace-id="workspace.id"
      :documents="documents"
      :register="assessRegister"
      :initial-targets="assessTargets"
      :force="assessForce"
      :mode="agent.launchMode.value"
      @started="onStarted"
    />
    <ChecklistDialog
      v-model:visible="checklistOpen"
      :workspace-id="workspace.id"
      :documents="documents"
      :mode="agent.launchMode.value"
      @started="run => onStarted(run, 'checklist')"
    />
  </section>
</template>

<style scoped>
.registers { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.rail { display: flex; flex-direction: column; gap: .125rem; }
.rail__entry {
  display: flex;
  flex-direction: column;
  gap: .125rem;
  padding: .5rem .625rem;
  border: 1px solid transparent;
  border-radius: var(--aw-radius-control);
  background: none;
  color: var(--aw-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.rail__entry:hover { background: var(--aw-panel-wash); }
.rail__entry.on { border-color: var(--aw-accent-line); background: var(--aw-accent-soft); }
.rail__title { color: var(--aw-ink-strong); font-weight: 600; line-height: 1.3; }
.rail__meta { color: var(--aw-muted); font-size: var(--aw-text-xs); }
.detail { display: flex; flex-direction: column; gap: .75rem; min-width: 0; }
.detail__head { display: flex; align-items: flex-start; gap: .5rem; flex-wrap: wrap; }
.detail__copy { display: flex; flex-direction: column; gap: .25rem; }
.detail__copy p { margin: 0; max-width: var(--aw-measure); }
.detail__foot { display: flex; }
.assessment {
  display: flex;
  align-items: center;
  gap: .75rem;
  padding: .5rem .75rem;
  border: 1px solid var(--aw-teal-line);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-teal-soft);
}
.assessment[data-current='false'] { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); }
.assessment > .aw-icon { color: var(--aw-teal); }
.assessment[data-current='false'] > .aw-icon { color: var(--aw-warn); }
.assessment__copy { display: flex; flex-direction: column; gap: .125rem; }
.assessment__title { color: var(--aw-ink-strong); font-weight: 600; }
.toolbar { display: flex; align-items: center; gap: .75rem; flex-wrap: wrap; }
.filters { display: flex; gap: .25rem; flex-wrap: wrap; }
.filter {
  display: inline-flex;
  align-items: center;
  gap: .375rem;
  padding: .25rem .625rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-pill);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}
.filter.on { border-color: var(--aw-accent-line); background: var(--aw-accent-soft); color: var(--aw-accent); }
.filter__count { color: var(--aw-muted); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); }
.search { width: 16rem; }
.form { display: flex; flex-direction: column; gap: .75rem; }
.form p { margin: 0; }
.field { display: flex; flex-direction: column; gap: .25rem; }
.columns { display: flex; flex-direction: column; gap: .375rem; margin: 0; padding: 0; list-style: none; }
.columns__row { display: grid; grid-template-columns: minmax(10rem, 1fr) auto auto; align-items: center; gap: .5rem; }
.columns__add { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; padding-top: .5rem; border-top: 1px solid var(--aw-border); }
.columns__add :deep(input) { flex: 1; min-width: 12rem; }
.native-select {
  height: var(--aw-control-height-sm, 1.75rem);
  padding: 0 .375rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  background: var(--aw-panel);
  color: var(--aw-ink);
  font: inherit;
  font-size: var(--aw-text-sm);
}
</style>
