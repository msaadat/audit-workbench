<script setup lang="ts">
import { computed, defineAsyncComponent, inject, onMounted, ref, watch, watchEffect } from 'vue'
import { useRoute } from 'vue-router'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import type { FramePayload, WorkspaceSummary } from '../../types'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { splitDrop, stagedFromFile } from '../../composables/useFileDrop'
import type { StagedFile } from '../../composables/useFileDrop'
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'
import AllFiles from './AllFiles.vue'
import FileSearch from './FileSearch.vue'
import { workspaceContextKey } from '../../composables/useWorkspaceContext'
import { plural, sentenceCase } from '../../format'
import FrameTable from '../FrameTable.vue'
import MarkdownEditor from '../MarkdownEditor.vue'
import MarkdownView from '../MarkdownView.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import UiViewModeToggle from '../ui/UiViewModeToggle.vue'
import FileTreeFolder from './FileTreeFolder.vue'
import SkillPanel from './SkillPanel.vue'
import {
  filesIn, childPath, fileIcon, filterFolder, findFile, folderOf, folderPaths, isFreeFile,
  renamedPath, signOffFor, skillName, viewerFor,
} from './fileTree'
import type { FileFolder, FileNode, FileTree, FolderAction } from './fileTree'

// One browser for source readings, working files and links to the dedicated
// workpaper pages. The document inventory and reader stay mounted together
// so review filters, grouping and the review queue survive opening a source.
const DocumentsTab = defineAsyncComponent(() => import('../DocumentsTab.vue'))

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()
const shell = inject(workspaceContextKey, null)

const tree = ref<FileTree | null>(null)
const loading = ref(true)
const busy = ref(false)
const search = ref('')
/** What `GET /files/<id>` returned for the selected file. */
const detail = ref<Record<string, unknown> | null>(null)
const detailLoading = ref(false)

const base = computed(() => `/api/workspaces/${props.workspace.id}`)
const selectedId = computed(() => String(route.query.file ?? ''))
const viewMode = ref<'grid' | 'list'>('list')
const viewPrefsKey = computed(() => `aw-files-view:${props.workspace.id}`)
const selected = computed(() => findFile(tree.value, selectedId.value))
const scope = computed(() => {
  const value = route.query.scope
  return value === 'working' || value === 'sources' || value === 'skills' ? value : ''
})
const sourceOpen = computed(() => Boolean(route.query.doc))
const browsing = computed(() => !sourceOpen.value && !selectedId.value)
const workingRoot = computed(() => tree.value?.folders.find(folder => folder.id === 'files'))
const defaultFolder = computed(() => workingRoot.value?.folders.find(folder => folder.path === 'Working files'))
const scopes = computed(() => {
  const sources = tree.value?.folders.find(folder => folder.id === 'inputs')
  const count = tree.value?.folders.reduce((sum, folder) => sum + filesIn(folder).filter(item => !item.empty).length, 0)
  return [
    { key: '', label: 'All', count },
    { key: 'sources', label: 'Source documents', count: sources && filesIn(sources).filter(item => item.kind === 'document').length },
    { key: 'working', label: 'Working files', count: workingRoot.value?.count },
    ...(scope.value === 'skills' ? [{ key: 'skills', label: 'Skills', count: tree.value?.folders.find(folder => folder.id === 'skills')?.count }] : []),
  ]
})
const folders = computed(() => {
  const roots = scope.value === 'skills'
    ? tree.value?.folders.filter(folder => folder.id === 'skills')
    : workingRoot.value?.folders
  return (roots ?? []).map(folder => filterFolder(folder, search.value))
    .filter(folder => !search.value.trim() || filesIn(folder).length)
})
const documentsTab = ref<InstanceType<typeof DocumentsTab> | null>(null)
const viewer = computed(() => (selected.value ? viewerFor(selected.value) : null))
const signOff = computed(() => (selected.value ? signOffFor(selected.value) : null))
const skill = computed(() => skillName(selected.value))
const skillsOnly = computed(() => scope.value === 'skills')
const addMenu = ref<InstanceType<typeof Menu> | null>(null)
const additions = computed<MenuItem[]>(() => [
  { label: 'Import source documents', icon: 'aw-icon aw-icon-cloud-upload', command: () => shell?.requestImport() },
  { separator: true },
  { label: 'New working note', icon: 'aw-icon aw-icon-file-plus', disabled: !defaultFolder.value, command: () => act('new-file', defaultFolder.value!) },
  { label: 'Upload working file', icon: 'aw-icon aw-icon-upload', disabled: !defaultFolder.value, command: () => act('upload', defaultFolder.value!) },
  { label: 'New folder', icon: 'aw-icon aw-icon-folder-plus', disabled: !workingRoot.value, command: () => act('new-folder', workingRoot.value!) },
])

function loadViewPref() {
  try {
    const saved = localStorage.getItem(viewPrefsKey.value)
    if (saved === 'grid' || saved === 'list') viewMode.value = saved
  } catch { /* ignore */ }
}
watch(viewMode, value => {
  try { localStorage.setItem(viewPrefsKey.value, value) } catch { /* ignore */ }
})

function fail(summary: string, error: unknown) {
  toast.add({ severity: 'error', summary, detail: error instanceof ApiError ? error.message : String(error), life: 6000 })
}

let loadSeq = 0
async function load() {
  const seq = ++loadSeq
  loading.value = true
  try {
    const next = await api.get<FileTree>(`${base.value}/files/tree`)
    if (seq === loadSeq) tree.value = next
  } catch (error) {
    fail('The files could not be read', error)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

let detailSeq = 0
let detailInFlight = ''
async function loadDetail(preserve = false) {
  const seq = ++detailSeq
  const node = selected.value
  if (!preserve) {
    detail.value = null
    detailLoading.value = false
  }
  if (!node || skillName(node)) {
    detail.value = null
    detailLoading.value = false
    detailInFlight = ''
    return
  }
  // Old ?file=document.X bookmarks and links from the review queue.
  const target = viewerFor(node)
  if (target) {
    detail.value = null
    detailLoading.value = false
    detailInFlight = ''
    if (target.destination === 'documents') void nav.replace('files', { scope: scope.value, ...target.state })
    else void nav.replace(target.destination, target.state)
    return
  }
  detailInFlight = node.id
  if (!preserve) detailLoading.value = true
  try {
    const result = await api.get<Record<string, unknown>>(`${base.value}/files/${encodeURIComponent(node.id)}`)
    if (seq === detailSeq) detail.value = result
  } catch (error) {
    if (seq === detailSeq) fail('The file could not be read', error)
  } finally {
    if (seq === detailSeq) {
      detailLoading.value = false
      detailInFlight = ''
    }
  }
}

function openDocument(doc: string, page = 1) {
  void nav.push('files', { scope: scope.value, doc, page })
}

function openFile(file: string) {
  void nav.push('files', { scope: scope.value, file })
}

function select(node: FileNode) {
  const target = viewerFor(node)
  if (target?.destination === 'documents') openDocument(target.state.doc)
  else if (target) void nav.push(target.destination, target.state)
  else openFile(node.id)
}

function closeFile() {
  void nav.replace('files', { scope: scope.value })
}

/** A skill saved or accepted: its state in the tree moved, and a renamed one moved with it. */
async function skillChanged(name: string) {
  await load()
  emit('changed')
  if (name !== skill.value) void nav.replace('files', { scope: scope.value, file: `skill.${name}` })
}

onMounted(() => {
  loadViewPref()
  void load()
})
// An import, or a run, moves the workspace's revision: the tree follows it.
watch(() => [props.workspace.id, props.workspace.revision], load)
watch(selected, (node, previous) => {
  if (node && node.id === previous?.id) {
    // A background refresh must never overwrite text being written or flash a file already on screen.
    if (editing.value || detailInFlight === node.id) return
    if (node.updated === previous.updated && node.sign_off === previous.sign_off) return
    void loadDetail(true)
    return
  }
  void loadDetail(false)
})

/* --- the generic viewer ------------------------------------------------- */
const content = computed(() => detail.value?.content)
const contentType = computed(() => String(detail.value?.content_type ?? ''))
const frame = computed<FramePayload | null>(() => {
  const value = content.value as Partial<FramePayload> | undefined
  return contentType.value === 'table' && value?.columns && value.rows
    ? { columns: value.columns, dtypes: value.dtypes ?? [], rows: value.rows }
    : null
})
const rowsWithheld = computed(() => Number((content.value as { rows_withheld?: number } | undefined)?.rows_withheld ?? 0))
const json = computed(() => (contentType.value === 'json' ? JSON.stringify(content.value, null, 2) : ''))
const incomplete = computed(() => detail.value?.complete === false)
interface MemberEntry { ref: string; kind: string; title: string; status?: string | null }
const members = computed(() => (detail.value?.member_entries as MemberEntry[] | undefined) ?? [])
const membersWithheld = computed(() => Number(detail.value?.members_withheld ?? 0))
const nativeSha = computed(() => String(detail.value?.sha1 ?? ''))
/** A file of records counted by where each record's sign-off stands. */
const COUNT_WORDS: Record<string, string> = {
  signed: 'signed off', unverified: 'unverified',
  changed_since: 'changed since sign-off', open: 'awaiting sign-off',
}
const counts = computed(() => {
  const signed = detail.value?.sign_off as { counts?: Record<string, number>; records?: number } | undefined
  if (!signed?.counts || !signed.records || selected.value?.mode === 'native') return ''
  return Object.entries(COUNT_WORDS)
    .filter(([key]) => signed.counts![key])
    .map(([key, words]) => `${signed.counts![key]} ${words}`)
    .join(' · ')
})
const canSign = computed(() => selected.value?.mode === 'native' && ['open', 'changed_since', 'unverified'].includes(selected.value.sign_off))
const canWithdraw = computed(() => selected.value?.mode === 'native' && ['signed', 'changed_since', 'unverified'].includes(selected.value.sign_off))

/** A person signs off a file as they read it: refused if it moved since. */
async function signFile() {
  const node = selected.value
  if (!node) return
  busy.value = true
  try {
    await api.post(`${base.value}/sign-off`, { ref: node.ref, sha1: nativeSha.value || undefined })
    await Promise.all([load(), loadDetail(true)])
    emit('changed')
  } catch (error) {
    fail('The file was not signed off', error)
  } finally {
    busy.value = false
  }
}

async function withdrawFile() {
  const node = selected.value
  if (!node) return
  busy.value = true
  try {
    await api.post(`${base.value}/sign-off/withdraw`, { ref: node.ref })
    await Promise.all([load(), loadDetail(true)])
    emit('changed')
  } catch (error) {
    fail('The sign-off was not withdrawn', error)
  } finally {
    busy.value = false
  }
}

/* --- folders, and a person's files in them ------------------------------ */
const paths = computed(() => folderPaths(tree.value))
const currentFolder = computed(() => (selected.value ? folderOf(tree.value, selected.value.id) : null))
const free = computed(() => isFreeFile(selected.value))
const markdown = computed(() => free.value && contentType.value === 'markdown')

/** The one dialog that asks for a name: a folder, a file, or a folder's new name. */
const naming = ref<{ action: 'new-folder' | 'new-file' | 'rename'; folder: FileFolder } | null>(null)
const name = ref('')
const noteFolder = ref('')
const NAMING_TITLE = { 'new-folder': 'New folder', 'new-file': 'New working note', rename: 'Rename folder' }
const uploadInput = ref<HTMLInputElement | null>(null)
const uploadInto = ref('')

async function changed(select?: string) {
  await load()
  emit('changed')
  if (select) void nav.push('files', { file: select, scope: scope.value ? 'working' : '' })
}

function act(action: FolderAction, folder: FileFolder) {
  if (action === 'import') return shell?.requestImport()
  if (action === 'upload') {
    uploadInto.value = folder.path ?? ''
    uploadInput.value?.click()
    return
  }
  if (action === 'remove') return removeFolder(folder)
  name.value = action === 'rename' ? folder.label : ''
  noteFolder.value = folder.path ?? ''
  naming.value = { action, folder }
}

async function submitName() {
  const asked = naming.value
  if (!asked || !name.value.trim()) return
  const path = asked.folder.path ?? ''
  busy.value = true
  try {
    if (asked.action === 'new-folder') {
      await api.post(`${base.value}/files/folders`, { path: childPath(path, name.value) })
      await changed()
      search.value = ''
      if (scope.value !== 'working') void nav.push('files', { scope: 'working' })
    } else if (asked.action === 'rename') {
      await api.patch(`${base.value}/files/folders`, { path, to: renamedPath(path, name.value) })
      await changed()
    } else {
      const made = await api.post<{ id: string }>(`${base.value}/files`, { title: name.value.trim(), folder: noteFolder.value })
      // A new file opens to be written.
      editFor.value = made.id
      await changed(made.id)
    }
    naming.value = null
  } catch (error) {
    fail(asked.action === 'new-file' ? 'The file was not created' : 'The folder was not changed', error)
  } finally {
    busy.value = false
  }
}

function removeFolder(folder: FileFolder) {
  confirm.require({
    header: 'Remove the folder',
    message: `Remove the empty folder ${folder.label}?`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Remove', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await api.del(`${base.value}/files/folders?path=${encodeURIComponent(folder.path ?? '')}`)
        await changed()
      } catch (error) {
        fail('The folder was not removed', error)
      }
    },
  })
}

/** Upload what the person chose into the folder they chose it for, one by one. */
async function uploadChosen(event: Event) {
  const input = event.target as HTMLInputElement
  const chosen = Array.from(input.files ?? [])
  input.value = ''
  await uploadWorking(chosen.map(file => stagedFromFile(file)), uploadInto.value)
}

async function uploadWorking(chosen: StagedFile[], folder: string) {
  if (!chosen.length || busy.value) return
  busy.value = true
  let last = ''
  const refused: string[] = []
  for (const staged of chosen) {
    try {
      const file = new File([await staged.read()], staged.relativePath.split('/').pop()!, { type: staged.type })
      last = (await api.uploadOne<{ id: string }>(`${base.value}/files/upload`, file, { folder })).id
    } catch (error) {
      refused.push(error instanceof ApiError ? error.message : `${staged.relativePath}: ${String(error)}`)
    }
  }
  busy.value = false
  if (refused.length) {
    toast.add({ severity: 'warn', summary: `${plural(refused.length, 'file')} not uploaded`, detail: refused.join(' '), life: 8000 })
  }
  if (last) await changed(last)
}

const pendingDrop = ref<ReturnType<typeof splitDrop> | null>(null)
async function applyDrop(batch: ReturnType<typeof splitDrop>, asWorking: boolean) {
  pendingDrop.value = null
  const { sources, working, ambiguous } = batch
  const imports = asWorking ? sources : [...sources, ...ambiguous]
  if (imports.length) await shell?.importFiles(imports)
  await uploadWorking(asWorking ? [...working, ...ambiguous] : working, 'Working files')
}

watchEffect(cleanup => {
  if (!shell?.browserDrop || !browsing.value || scope.value === 'skills') return
  const current = scope.value
  const target = {
    label: current === 'working' ? 'Upload working files · Markdown, text or JSON'
      : current === 'sources' ? 'Import sources' : 'Add files to the engagement',
    receive(files: StagedFile[], folder?: string) {
      if (current === 'sources') return void shell.importFiles(files)
      if (current === 'working') return void uploadWorking(files, folder || 'Working files')
      const batch = splitDrop(files)
      if (batch.ambiguous.length) pendingDrop.value = batch
      else void applyDrop(batch, false)
    },
  }
  shell.browserDrop.value = target
  cleanup(() => { shell.browserDrop.value = null })
})

async function moveFile(id: string, path: string) {
  busy.value = true
  try {
    await api.post(`${base.value}/files/${encodeURIComponent(id)}/move`, { folder: path })
    await changed()
  } catch (error) {
    fail('The file was not moved', error)
  } finally {
    busy.value = false
  }
}

function deleteFile() {
  const node = selected.value
  if (!node) return
  confirm.require({
    header: 'Delete the file',
    message: `Delete ${node.title}? It cannot be restored from here.`,
    icon: 'aw-icon aw-icon-trash-2',
    acceptProps: { label: 'Delete', severity: 'danger', outlined: true },
    rejectProps: { label: 'Cancel', severity: 'secondary', outlined: true },
    accept: async () => {
      try {
        await api.del(`${base.value}/files/${encodeURIComponent(node.id)}`)
        await load()
        emit('changed')
        closeFile()
      } catch (error) {
        fail('The file was not deleted', error)
      }
    },
  })
}

/* --- editing a Markdown file, against the text the person read ---------- */
const editing = ref(false)
/** The file to open for writing once it is selected: one just created. */
const editFor = ref('')
const draft = ref('')
watch(detail, value => { draft.value = String(value?.content ?? '') })
watch(selectedId, id => {
  const fromQuery = Boolean(id) && route.query.edit === '1'
  editing.value = Boolean(id) && (id === editFor.value || fromQuery)
  editFor.value = ''
  if (fromQuery) void nav.replace('files', { scope: scope.value, file: id })
}, { immediate: true })
const edited = computed(() => editing.value && draft.value !== String(content.value ?? ''))

async function saveText() {
  const node = selected.value
  if (!node) return
  busy.value = true
  try {
    await api.patch(`${base.value}/files/${encodeURIComponent(node.id)}`, { content: draft.value, sha1: nativeSha.value })
    editing.value = false
    await Promise.all([load(), loadDetail(true)])
    emit('changed')
  } catch (error) {
    fail('The file was not saved', error)
  } finally {
    busy.value = false
  }
}

/** What the tree already says about the file, in one line. */
const facts = computed(() => {
  const node = selected.value
  if (!node) return ''
  const parts: string[] = []
  if (node.grain === 'bundle') parts.push(plural(node.member_count, 'record'))
  if (node.children?.length) parts.push(`${plural(node.children.length, 'voucher')} cut from it`)
  if (node.updated) parts.push(`updated ${when(node.updated)}`)
  return parts.join(' · ')
})

function when(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}
</script>

<template>
  <section class="files" :class="{ 'files--reading': sourceOpen }">
    <header v-show="browsing" class="page-head">
      <h1>{{ skillsOnly ? 'Skills' : 'Files' }}</h1>
      <FileSearch v-model="search" :scope="scope" :base="base" @document="openDocument" @file="openFile" />
      <UiViewModeToggle v-model="viewMode" />
      <Button icon="aw-icon aw-icon-refresh-cw" size="small" text severity="secondary" aria-label="Refresh files" :loading="loading" @click="load(); documentsTab?.refresh()" />
      <template v-if="!skillsOnly">
        <Button label="Add" icon="aw-icon aw-icon-plus" size="small" aria-haspopup="menu" :loading="busy" @click="addMenu?.toggle($event)" />
        <Menu ref="addMenu" :model="additions" popup />
      </template>
      <nav v-if="!skillsOnly" class="scopes" aria-label="File filters">
        <button v-for="item in scopes" :key="item.key" type="button" :aria-pressed="scope === item.key" @click="nav.push('files', { scope: item.key })">
          {{ item.label }} <span v-if="item.count != null" class="aw-figure">{{ item.count }}</span>
        </button>
      </nav>
    </header>

    <input
      ref="uploadInput"
      type="file"
      class="upload-input"
      multiple
      accept=".md,.markdown,.txt,.json"
      aria-hidden="true"
      tabindex="-1"
      @change="uploadChosen"
    />

    <DocumentsTab
      ref="documentsTab"
      v-if="sourceOpen || (browsing && (!scope || scope === 'sources'))"
      :workspace="workspace"
      :browser="{ scope, search, view: viewMode }"
      @changed="emit('changed')"
      @import-requested="shell?.requestImport()"
    >
      <template v-if="!scope" #inventory="{ documents, ready }">
        <AllFiles v-if="tree && ready !== false" :tree="tree" :documents="documents" :search="search" :view="viewMode" @select="select" />
        <p v-else class="aw-type-meta">{{ loading || ready === false ? 'Loading files…' : 'Files unavailable. Refresh to try again.' }}</p>
      </template>
    </DocumentsTab>
    <nav v-else-if="browsing" class="tree" :class="{ 'tree--grid': viewMode === 'grid' }" aria-label="Folders">
      <p v-if="!folders.length && !loading" class="aw-type-meta">No matching files.</p>
      <FileTreeFolder
        v-for="folder in folders"
        :key="folder.id"
        :folder="folder"
        :flat="folder.path === 'Working files' && workingRoot?.folders.length === 1 && !folder.folders.length"
        :selected-id="selectedId"
        :searching="Boolean(search.trim())"
        :view="viewMode"
        @select="select"
        @act="act"
        @move="moveFile"
      />
    </nav>

    <!-- Detail View: Full-width file viewer -->
    <div v-else-if="selected && !viewer" class="detail">
      <div class="detail__nav">
        <button type="button" class="back-to-files" @click="closeFile">
          <i class="aw-icon aw-icon-arrow-left" aria-hidden="true" />
          <span>{{ scope ? scopes.find(item => item.key === scope)?.label : 'All files' }}</span>
        </button>
      </div>
      <header class="detail__head">
          <i :class="['aw-icon', fileIcon(selected), 'detail__icon']" aria-hidden="true" />
          <div class="detail__copy">
            <h2 class="aw-type-section">{{ selected.title }}</h2>
            <p v-if="facts" class="aw-type-meta">{{ facts }}</p>
          </div>
          <span class="grow" />
        </header>

        <div v-if="signOff" class="sign-off" :data-state="selected.sign_off">
          <UiStateIcon :state="signOff.state" :label="signOff.label" show-label />
          <span v-if="selected.mode !== 'native' && !skill && selected.sign_off !== 'signed'" class="aw-type-meta">
            <template v-if="counts">{{ counts }}. </template>{{ selected.grain === 'bundle' ? 'Signed off record by record on its page.' : 'Signed off on its page.' }}
          </span>
          <span class="grow" />
          <Button
            v-if="canSign"
            :label="selected.sign_off === 'open' ? 'Sign off' : 'Re-sign'"
            icon="aw-icon aw-icon-file-check"
            size="small"
            :disabled="busy || detailLoading || !detail || editing"
            @click="signFile"
          />
          <Button
            v-if="canWithdraw && !editing"
            label="Withdraw sign-off"
            size="small"
            outlined
            severity="secondary"
            :disabled="busy"
            @click="withdrawFile"
          />
        </div>

        <div v-if="free" class="placement">
          <label class="aw-label" for="file-folder">Folder</label>
          <Select
            input-id="file-folder"
            :model-value="currentFolder"
            :options="paths"
            size="small"
            class="placement__folder"
            :disabled="busy"
            @update:model-value="(path: string) => path && path !== currentFolder && moveFile(selected!.id, path)"
          />
          <span class="grow" />
          <Button
            v-if="markdown && !editing"
            label="Edit"
            icon="aw-icon aw-icon-pencil"
            size="small"
            outlined
            severity="secondary"
            :disabled="busy || detailLoading || !detail"
            @click="editing = true"
          />
          <Button
            label="Delete"
            icon="aw-icon aw-icon-trash-2"
            size="small"
            outlined
            severity="danger"
            :disabled="busy"
            @click="deleteFile"
          />
        </div>

        <SkillPanel v-if="skill" :workspace-id="workspace.id" :name="skill" @changed="skillChanged" />

        <!-- The generic viewer: what the file holds, for a file no page shows. -->
        <template v-else>
          <div v-if="detailLoading" class="aw-type-meta"><i class="aw-icon aw-icon-spin aw-icon-loader-circle" /> Loading…</div>
          <template v-else-if="detail">
            <p v-if="incomplete" class="note">
              Partial coverage — see details below.
            </p>
            <template v-if="contentType === 'markdown' && editing">
              <MarkdownEditor v-model="draft" class="content" />
              <div class="edit-actions">
                <Button label="Save" icon="aw-icon aw-icon-save" size="small" outlined :disabled="busy || !edited" @click="saveText" />
                <Button label="Cancel" size="small" outlined severity="secondary" :disabled="busy" @click="editing = false; draft = String(content ?? '')" />
              </div>
            </template>
            <MarkdownView v-else-if="contentType === 'markdown' && String(content ?? '').trim()" class="content" :markdown="String(content ?? '')" />
            <p v-else-if="contentType === 'markdown'" class="aw-type-meta">Nothing written yet.</p>
            <template v-else-if="frame">
              <FrameTable :frame="frame" scroll-height="28rem" />
              <p v-if="rowsWithheld" class="aw-type-meta">{{ plural(rowsWithheld, 'row') }} omitted.</p>
            </template>
            <pre v-else-if="json" class="json">{{ json }}</pre>
            <template v-else-if="members.length">
              <h3 class="aw-label">Contents</h3>
              <ul class="members">
                <li v-for="member in members" :key="member.ref">
                  <span class="members__title">{{ member.title }}</span>
                  <span v-if="member.status" class="aw-type-meta">{{ sentenceCase(member.status) }}</span>
                </li>
              </ul>
              <p v-if="membersWithheld" class="aw-type-meta">and {{ membersWithheld }} more.</p>
            </template>
            <p v-else class="aw-type-meta">Nothing to show for this file.</p>
          </template>
        </template>
    </div>

    <div v-else-if="!loading && !selected" class="aw-type-meta">
      File unavailable. <Button label="Back to files" text @click="closeFile" />
    </div>

    <Dialog :visible="Boolean(pendingDrop)" modal header="How should these files be used?" :style="{ width: '30rem' }" @update:visible="pendingDrop = null">
      <template v-if="pendingDrop">
        <p>{{ plural(pendingDrop.ambiguous.length, 'Markdown or text file') }} can be imported for analysis or saved as editable working notes.</p>
        <p v-if="pendingDrop.sources.length || pendingDrop.working.length" class="aw-type-meta">
          Other sources will be imported and JSON saved as working files.
        </p>
        <div class="naming__actions">
          <Button label="Import as sources" size="small" outlined @click="applyDrop(pendingDrop, false)" />
          <Button label="Save as working files" size="small" @click="applyDrop(pendingDrop, true)" />
        </div>
      </template>
    </Dialog>
    <Dialog
      :visible="Boolean(naming)"
      modal
      :header="naming ? NAMING_TITLE[naming.action] : ''"
      :style="{ width: '26rem' }"
      @update:visible="value => { if (!value) naming = null }"
    >
      <form class="naming" @submit.prevent="submitName">
        <label class="aw-label" for="file-name">{{ naming?.action === 'new-file' ? 'Title' : 'Name' }}</label>
        <InputText id="file-name" v-model="name" autofocus :disabled="busy" />
        <template v-if="naming?.action === 'new-file'">
          <label class="aw-label" for="note-folder">Folder</label>
          <Select v-model="noteFolder" input-id="note-folder" :options="paths" :disabled="busy" />
        </template>
        <p v-else-if="naming?.action !== 'rename'" class="aw-type-meta">
          <template v-if="naming?.folder.path">In {{ naming.folder.path }}.</template>
          <template v-else>Top-level folder.</template>
        </p>
        <div class="naming__actions">
          <Button label="Cancel" size="small" outlined severity="secondary" :disabled="busy" @click="naming = null" />
          <Button
            type="submit"
            :label="naming?.action === 'rename' ? 'Rename' : 'Create'"
            size="small"
            :disabled="busy || !name.trim()"
          />
        </div>
      </form>
    </Dialog>
  </section>
</template>

<style scoped>
.files { display: flex; flex-direction: column; gap: var(--aw-section-gap, 1rem); }
.grow { flex: 1; }
.files--reading { height: 100%; }
.scopes { flex: 1 0 100%; order: 2; display: flex; flex-wrap: wrap; gap: .25rem 1.25rem; border-bottom: 1px solid var(--aw-border); }
.scopes button {
  display: inline-flex; gap: .45rem; align-items: center; padding: .45rem 0 .6rem;
  color: var(--aw-muted); background: none; border: 0; border-bottom: 2px solid transparent;
  font: inherit; font-size: var(--aw-text-sm); font-weight: 500; cursor: pointer;
}
.scopes button[aria-pressed=true], .scopes button:hover { color: var(--aw-teal-strong); border-color: currentColor; }
.scopes span { padding: .1rem .4rem; font-size: var(--aw-text-xs); border-radius: var(--aw-radius-control); background: var(--aw-raised); }
@container workspace-panel (max-width: 34rem) {
  .page-head :deep(.search) { order: 1; flex-basis: 100%; }
  .scopes { column-gap: .75rem; }
  .scopes span { display: none; }
  .scopes button { font-size: var(--aw-text-xs); }
  .detail__copy { min-width: 0; overflow-wrap: anywhere; }
}
.tree { display: flex; flex-direction: column; gap: .5rem; }
.tree--grid { gap: .75rem; }
.detail { display: flex; flex-direction: column; gap: .75rem; min-width: 0; }
.detail__nav { display: flex; align-items: center; }
.back-to-files {
  display: inline-flex; align-items: center; gap: .35rem;
  padding: .25rem .5rem; margin-left: -.5rem;
  border: 0; border-radius: var(--aw-radius-control);
  background: transparent; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-sm); font-weight: 600;
  cursor: pointer;
}
.back-to-files:hover { background: var(--aw-raised); color: var(--aw-ink-strong); }
.detail__head { display: flex; align-items: flex-start; gap: .625rem; flex-wrap: wrap; }
.detail__icon { margin-top: .3rem; color: var(--aw-muted); }
.detail__copy { display: flex; flex-direction: column; gap: .25rem; }
.detail__copy p { margin: 0; }
.sign-off {
  display: flex; align-items: center; gap: .75rem; flex-wrap: wrap;
  padding: .5rem .75rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.sign-off[data-state='changed_since'] { border-color: var(--aw-warn-line); background: var(--aw-warn-soft); }
.note { margin: 0; max-width: var(--aw-measure); color: var(--aw-warn); }
.content { max-width: var(--aw-measure); }
.json {
  margin: 0; padding: .75rem;
  max-height: 32rem; overflow: auto;
  border: 1px solid var(--aw-border); border-radius: var(--aw-radius-surface);
  background: var(--aw-panel-wash);
  font-family: var(--aw-font-mono); font-size: var(--aw-text-xs);
}
.members { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; max-width: var(--aw-measure); }
.members li { display: flex; align-items: baseline; gap: .75rem; padding: .35rem 0; border-bottom: 1px solid var(--aw-border); }
.members__title { flex: 1; color: var(--aw-ink); }
.upload-input { display: none; }
.placement { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }
.placement__folder { min-width: 14rem; }
.edit-actions { display: flex; gap: .5rem; }
.naming { display: flex; flex-direction: column; gap: .5rem; }
.naming p { margin: 0; }
.naming__actions { display: flex; justify-content: flex-end; gap: .5rem; margin-top: .25rem; }
</style>
