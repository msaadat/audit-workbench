<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'

import { ApiError, api } from '../../api'
import type { FramePayload, WorkspaceSummary } from '../../types'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'
import { destinationLabel } from '../../composables/useWorkspaceNavigation'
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
  awaiting, childPath, fileIcon, filterFolder, findFile, folderOf, folderPaths, isFreeFile,
  renamedPath, signOffFor, skillName, viewerFor,
} from './fileTree'
import type { FileFolder, FileNode, FileTree, FolderAction } from './fileTree'

/**
 * Every file of the engagement, in its folder (framework 1g).
 *
 * The folders are the kinds' own (`artifact_kinds.FOLDERS`): what came in,
 * then what was made of it, then the auditor's own files and skills. A bundle
 * is one entry — the matrix, the findings register — and a document pack holds
 * the vouchers cut from it. Selecting a file says what it is and where its
 * sign-off stands; a file a page shows opens on that page, which is the
 * viewer for its kind, and a file no page shows — a working file, a skill's
 * output — is shown here, by the generic viewer. A skill is read here too,
 * and accepted: the agent drafts skills, and a person accepts them (S6).
 *
 * Files is the person's own folder: they make folders in it, write a
 * Markdown file or upload Markdown, text or JSON into one, move a file between
 * them (from its page, or by dragging it onto a folder), edit a Markdown file
 * and delete a file. Where a file is filed is not what it says, so a move
 * leaves its sign-off standing. Inputs takes its files through the import.
 */

const props = defineProps<{ workspace: WorkspaceSummary }>()
const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const nav = useWorkspaceNav()
const toast = useToast()
const confirm = useConfirm()
const shell = inject(workspaceContextKey, null)

const tree = ref<FileTree | null>(null)
const loading = ref(false)
const busy = ref(false)
const search = ref('')
/** What `GET /files/<id>` returned for the selected file. */
const detail = ref<Record<string, unknown> | null>(null)
const detailLoading = ref(false)

const base = computed(() => `/api/workspaces/${props.workspace.id}`)
const selectedId = computed(() => String(route.query.file ?? ''))
const viewMode = ref<'grid' | 'list'>('grid')
const viewPrefsKey = computed(() => `aw-files-view:${props.workspace.id}`)
const selected = computed(() => findFile(tree.value, selectedId.value))
const folders = computed(() => (tree.value?.folders ?? []).map(folder => filterFolder(folder, search.value)))
const viewer = computed(() => (selected.value ? viewerFor(selected.value) : null))
const signOff = computed(() => (selected.value ? signOffFor(selected.value) : null))
const skill = computed(() => skillName(selected.value))
const waiting = computed(() => (tree.value?.folders ?? []).reduce((sum, folder) => sum + awaiting(folder), 0))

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

async function load() {
  loading.value = true
  try {
    tree.value = await api.get<FileTree>(`${base.value}/files/tree`)
  } catch (error) {
    fail('The files could not be read', error)
  } finally {
    loading.value = false
  }
}

async function loadDetail() {
  detail.value = null
  const node = selected.value
  // A skill is read by its own panel.
  if (!node || skillName(node)) return
  detailLoading.value = true
  try {
    detail.value = await api.get<Record<string, unknown>>(`${base.value}/files/${encodeURIComponent(node.id)}`)
  } catch (error) {
    fail('The file could not be read', error)
  } finally {
    detailLoading.value = false
  }
}

function select(node: FileNode) {
  void nav.push('files', { file: node.id })
}

function closeFile() {
  void nav.replace('files', {})
}

/** A skill saved or accepted: its state in the tree moved, and a renamed one moved with it. */
async function skillChanged(name: string) {
  await load()
  emit('changed')
  if (name !== skill.value) void nav.replace('files', { file: `skill.${name}` })
}

onMounted(() => {
  loadViewPref()
  void load()
})
// An import, or a run, moves the workspace's revision: the tree follows it.
watch(() => [props.workspace.id, props.workspace.revision], load)
watch(selected, loadDetail, { immediate: true })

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
    await Promise.all([load(), loadDetail()])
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
    await Promise.all([load(), loadDetail()])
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
const NAMING_TITLE = { 'new-folder': 'New folder', 'new-file': 'New Markdown file', rename: 'Rename folder' }
const uploadInput = ref<HTMLInputElement | null>(null)
const uploadInto = ref('')

async function changed(select?: string) {
  await load()
  emit('changed')
  if (select) void nav.replace('files', { file: select })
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
    } else if (asked.action === 'rename') {
      await api.patch(`${base.value}/files/folders`, { path, to: renamedPath(path, name.value) })
      await changed()
    } else {
      const made = await api.post<{ id: string }>(`${base.value}/files`, { title: name.value.trim(), folder: path })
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
  if (!chosen.length) return
  busy.value = true
  let last = ''
  const refused: string[] = []
  for (const file of chosen) {
    try {
      last = (await api.uploadOne<{ id: string }>(`${base.value}/files/upload`, file, { folder: uploadInto.value })).id
    } catch (error) {
      refused.push(error instanceof ApiError ? error.message : `${file.name}: ${String(error)}`)
    }
  }
  busy.value = false
  if (refused.length) {
    toast.add({ severity: 'warn', summary: `${plural(refused.length, 'file')} not uploaded`, detail: refused.join(' '), life: 8000 })
  }
  if (last) await changed(last)
}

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
        void nav.replace('files', {})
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
  editing.value = Boolean(id) && id === editFor.value
  editFor.value = ''
})
const edited = computed(() => editing.value && draft.value !== String(content.value ?? ''))

async function saveText() {
  const node = selected.value
  if (!node) return
  busy.value = true
  try {
    await api.patch(`${base.value}/files/${encodeURIComponent(node.id)}`, { content: draft.value, sha1: nativeSha.value })
    editing.value = false
    await Promise.all([load(), loadDetail()])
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
  <section class="files">
    <header v-if="!selected" class="page-head">
      <h1>Files</h1>
      <span v-if="tree" class="aw-type-meta">
        {{ plural(tree.count, 'file') }}<template v-if="waiting"> · {{ waiting }} awaiting sign-off</template>
      </span>
      <span class="grow" />
      <InputText v-model="search" class="search" size="small" placeholder="Find a file" aria-label="Find a file" />
      <UiViewModeToggle v-model="viewMode" />
      <Button
        icon="aw-icon aw-icon-refresh-cw"
        size="small"
        outlined
        severity="secondary"
        aria-label="Refresh the files"
        :loading="loading"
        @click="load"
      />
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

    <!-- Index View: Full-width File Manager (Icons by default) -->
    <nav v-if="!selected" class="tree" :class="{ 'tree--grid': viewMode === 'grid' }" aria-label="Files">
      <FileTreeFolder
        v-for="folder in folders"
        :key="folder.id"
        :folder="folder"
        :selected-id="selectedId"
        :searching="Boolean(search.trim())"
        :view="viewMode"
        @select="select"
        @act="act"
        @move="moveFile"
      />
    </nav>

    <!-- Detail View: Full-width file viewer -->
    <div v-else class="detail">
      <div class="detail__nav">
        <button type="button" class="back-to-files" @click="closeFile">
          <i class="aw-icon aw-icon-arrow-left" aria-hidden="true" />
          <span>Files</span>
        </button>
      </div>
      <header class="detail__head">
          <i :class="['aw-icon', fileIcon(selected), 'detail__icon']" aria-hidden="true" />
          <div class="detail__copy">
            <h2 class="aw-type-section">{{ selected.title }}</h2>
            <p v-if="facts" class="aw-type-meta">{{ facts }}</p>
          </div>
          <span class="grow" />
          <RouterLink
            v-if="viewer"
            :to="nav.to(viewer.destination, viewer.state)"
            class="p-button p-button-sm open"
          >
            <i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />Open in {{ destinationLabel(viewer.destination).toLowerCase() }}
          </RouterLink>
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
            :disabled="busy || detailLoading"
            @click="signFile"
          />
          <Button
            v-if="canWithdraw"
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
            :disabled="busy || detailLoading"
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
        <template v-else-if="!viewer">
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
        <p v-if="naming?.action !== 'rename'" class="aw-type-meta">
          <template v-if="naming?.folder.path">In {{ naming.folder.path }}.</template>
          <template v-else>Directly under Files.</template>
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
.search { width: 14rem; }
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
.open { display: inline-flex; align-items: center; gap: .4rem; text-decoration: none; }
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
