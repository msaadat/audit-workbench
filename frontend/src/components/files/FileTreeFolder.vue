<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import UiFileGrid from '../ui/UiFileGrid.vue'
import UiFileTile from '../ui/UiFileTile.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import { plural } from '../../format'
import { SIGN_OFF, awaiting, fileIcon, filesIn, folderActions, holdsFiles, isFreeFile } from './fileTree'
import type { FileFolder, FileNode, FolderAction } from './fileTree'

/**
 * One folder of the folder view, its files and its subfolders.
 *
 * Open when it holds the selected file, and while searching; otherwise as the
 * reader left it. An empty folder is drawn closed and says so: an engagement
 * with nothing in Fieldwork yet is a fact worth seeing.
 *
 * A folder under Files is the person's: its row offers what can be done to
 * it (a file or folder made or uploaded in it, renamed, removed once empty),
 * and a free file dragged onto it is moved there. Inputs offers the import.
 */
const props = defineProps<{ folder: FileFolder; selectedId: string; searching: boolean; depth?: number; view?: 'grid' | 'list' }>()
const emit = defineEmits<{
  select: [node: FileNode]
  act: [action: FolderAction, folder: FileFolder]
  move: [fileId: string, path: string]
}>()

/** The drag carries a free file's id under the app's own type, never as text. */
const DRAG_TYPE = 'application/x-aw-file'

const all = computed(() => filesIn(props.folder))
const holdsSelected = computed(() => all.value.some(node => node.id === props.selectedId))
// Files itself opens: it holds the person's folders, which are its point.
const open = ref(
  holdsSelected.value
  || props.folder.path === ''
  || ((props.depth ?? 0) === 0 && all.value.length > 0 && all.value.length <= 12),
)
watch(holdsSelected, value => { if (value) open.value = true })
const shown = computed(() => open.value || (props.searching && all.value.length > 0))
const waiting = computed(() => awaiting(props.folder))
const empty = computed(() => all.value.length === 0)
const actions = computed(() => folderActions(props.folder))
/** A folder under Files opens even when empty: a person files into it. */
const openable = computed(() => !empty.value || typeof props.folder.path === 'string')

const ACTION: Record<FolderAction, { icon: string; label: string }> = {
  'new-file': { icon: 'aw-icon-file-plus', label: 'New file in' },
  upload: { icon: 'aw-icon-upload', label: 'Upload into' },
  'new-folder': { icon: 'aw-icon-folder-plus', label: 'New folder in' },
  rename: { icon: 'aw-icon-pencil', label: 'Rename' },
  remove: { icon: 'aw-icon-trash-2', label: 'Remove folder' },
  import: { icon: 'aw-icon-cloud-upload', label: 'Import into' },
}

/** Acting on a folder opens it, so what is made in it is seen there. */
function act(action: FolderAction) {
  if (action !== 'remove' && action !== 'import') open.value = true
  emit('act', action, props.folder)
}

/* --- moving a free file by dragging it onto a folder -------------------- */
const over = ref(false)
function dragStart(event: DragEvent, node: FileNode) {
  if (!event.dataTransfer) return
  event.dataTransfer.setData(DRAG_TYPE, node.id)
  event.dataTransfer.effectAllowed = 'move'
}
function carriesFile(event: DragEvent): boolean {
  return holdsFiles(props.folder) && Array.from(event.dataTransfer?.types ?? []).includes(DRAG_TYPE)
}
function dragOver(event: DragEvent) {
  if (!carriesFile(event)) return
  event.preventDefault()
  event.stopPropagation()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
  over.value = true
}
function drop(event: DragEvent) {
  over.value = false
  if (!carriesFile(event)) return
  event.preventDefault()
  event.stopPropagation()
  const id = event.dataTransfer?.getData(DRAG_TYPE)
  if (id && !props.folder.items.some(node => node.id === id)) emit('move', id, props.folder.path!)
}

/** A pack's vouchers open with it when one of them is selected. */
const openPacks = ref(new Set<string>())
function packOpen(node: FileNode): boolean {
  return props.searching || openPacks.value.has(node.id) || Boolean(node.children?.some(child => child.id === props.selectedId))
}
function togglePack(node: FileNode) {
  const next = new Set(openPacks.value)
  if (next.has(node.id)) next.delete(node.id)
  else next.add(node.id)
  openPacks.value = next
}
function tileMeta(node: FileNode): string {
  if (node.children?.length) return plural(node.children.length, 'voucher')
  if (node.grain === 'bundle' && node.member_count) return plural(node.member_count, 'record')
  return ''
}
</script>

<template>
  <div class="folder" :class="{ 'folder--grid': view === 'grid', 'folder--root': (depth ?? 0) === 0 }" :style="{ '--depth': depth ?? 0 }">
    <div
      class="folder__row"
      :class="{ over }"
      @dragover="dragOver"
      @dragleave="over = false"
      @drop="drop"
    >
      <button
        type="button"
        class="folder__head"
        :aria-expanded="shown"
        :disabled="!openable"
        @click="open = !open"
      >
        <i :class="['aw-icon', shown ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right']" aria-hidden="true" />
        <i v-if="view === 'grid'" :class="['aw-icon', shown ? 'aw-icon-folder-open' : 'aw-icon-folder', 'folder__icon']" aria-hidden="true" />
        <span class="folder__label">{{ folder.label }}</span>
        <span v-if="!empty" class="folder__count">{{ all.length }}</span>
        <span v-if="!shown && waiting" class="folder__waiting" :title="`${waiting} awaiting sign-off`">{{ waiting }} open</span>
      </button>
      <span v-if="actions.length" class="folder__actions">
        <button
          v-for="action in actions"
          :key="action"
          type="button"
          class="folder__action"
          :aria-label="`${ACTION[action].label} ${folder.label}`"
          :title="`${ACTION[action].label} ${folder.label}`"
          @click="act(action)"
        >
          <i :class="['aw-icon', ACTION[action].icon]" aria-hidden="true" />
        </button>
      </span>
    </div>

    <div v-if="shown" class="folder__body">
      <FileTreeFolder
        v-for="child in folder.folders"
        :key="child.id"
        :folder="child"
        :selected-id="selectedId"
        :searching="searching"
        :depth="(depth ?? 0) + 1"
        :view="view"
        @select="node => emit('select', node)"
        @act="(action, child) => emit('act', action, child)"
        @move="(id, path) => emit('move', id, path)"
      />
      <p v-if="empty && holdsFiles(folder)" class="folder__empty">
        Empty
      </p>
      <UiFileGrid v-if="view === 'grid' && folder.items.length" class="folder-tile-grid">
        <UiFileTile
          v-for="node in folder.items"
          :key="node.id"
          :title="node.title"
          :meta="tileMeta(node)"
          :active="node.id === selectedId"
          :draggable="isFreeFile(node)"
          @dragstart="dragStart($event, node)"
          @click="emit('select', node)"
        >
          <template v-if="SIGN_OFF[node.sign_off]" #badge>
            <UiStateIcon :state="SIGN_OFF[node.sign_off]!.state" :label="SIGN_OFF[node.sign_off]!.label" />
          </template>
          <template #icon>
            <i :class="['aw-icon', fileIcon(node)]" aria-hidden="true" />
          </template>
        </UiFileTile>
      </UiFileGrid>
      <template v-else>
        <template v-for="node in folder.items" :key="node.id">
          <div class="entry-row">
            <button
              v-if="node.children?.length"
              type="button"
              class="pack-toggle"
              :aria-expanded="packOpen(node)"
              :aria-label="packOpen(node) ? `Hide the vouchers in ${node.title}` : `Show the vouchers in ${node.title}`"
              @click="togglePack(node)"
            >
              <i :class="['aw-icon', packOpen(node) ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right']" aria-hidden="true" />
            </button>
            <button
              type="button"
              class="entry"
              :class="{ on: node.id === selectedId }"
              :aria-current="node.id === selectedId ? 'page' : undefined"
              :draggable="isFreeFile(node) ? 'true' : undefined"
              @dragstart="isFreeFile(node) && dragStart($event, node)"
              @click="emit('select', node)"
            >
              <i :class="['aw-icon', fileIcon(node)]" aria-hidden="true" />
              <span class="entry__title">{{ node.title }}</span>
              <UiStateIcon v-if="SIGN_OFF[node.sign_off]" :state="SIGN_OFF[node.sign_off]!.state" :label="SIGN_OFF[node.sign_off]!.label" />
            </button>
          </div>
          <div v-if="node.children?.length && packOpen(node)" class="pack">
            <button
              v-for="child in node.children"
              :key="child.id"
              type="button"
              class="entry"
              :class="{ on: child.id === selectedId }"
              :aria-current="child.id === selectedId ? 'page' : undefined"
              @click="emit('select', child)"
            >
              <i :class="['aw-icon', fileIcon(child)]" aria-hidden="true" />
              <span class="entry__title">{{ child.title }}</span>
              <UiStateIcon v-if="SIGN_OFF[child.sign_off]" :state="SIGN_OFF[child.sign_off]!.state" :label="SIGN_OFF[child.sign_off]!.label" />
            </button>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>

<style scoped>
.folder { display: flex; flex-direction: column; }
.folder--grid.folder--root {
  padding: .35rem .625rem .625rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-canvas);
}
.folder__icon { color: var(--aw-ink-soft); font-size: var(--aw-text-sm); }
.folder-tile-grid { padding-left: calc(.25rem + var(--depth) * .9rem); }
.folder__row { display: flex; align-items: center; border-radius: var(--aw-radius-control); }
.folder__row.over { outline: 1px dashed var(--aw-accent); background: var(--aw-accent-soft); }
.folder__actions { display: none; gap: .125rem; padding-right: .25rem; }
.folder__row:hover .folder__actions,
.folder__row:focus-within .folder__actions { display: inline-flex; }
.folder__action {
  display: inline-flex; align-items: center; justify-content: center;
  width: 1.5rem; height: 1.5rem;
  border: 0; border-radius: var(--aw-radius-control);
  background: none; color: var(--aw-muted); cursor: pointer;
}
.folder__action:hover { background: var(--aw-panel-wash); color: var(--aw-ink); }
.folder__action .aw-icon { font-size: var(--aw-text-sm); }
.folder__empty {
  margin: 0; padding: .2rem .5rem .3rem calc(1.6rem + var(--depth) * .9rem);
  color: var(--aw-muted); font-size: var(--aw-text-xs);
}
.folder__head {
  flex: 1; min-width: 0;
  display: flex; align-items: center; gap: .4rem;
  padding: .3rem .4rem;
  padding-left: calc(.4rem + var(--depth) * .9rem);
  border: 0; border-radius: var(--aw-radius-control);
  background: none; color: var(--aw-ink-strong);
  font: inherit; font-weight: 600; text-align: left; cursor: pointer;
}
.folder__head:hover:not(:disabled) { background: var(--aw-panel-wash); }
.folder__head:disabled { color: var(--aw-muted); cursor: default; font-weight: 500; }
.folder__head .aw-icon { font-size: var(--aw-text-xs); color: var(--aw-muted); }
.folder__label { flex: 1; }
.folder__count { color: var(--aw-muted); font-family: var(--aw-font-mono); font-size: var(--aw-text-xs); font-weight: 400; }
.folder__waiting {
  padding: 0 .4rem; border-radius: var(--aw-radius-pill);
  background: var(--aw-accent-soft); color: var(--aw-accent);
  font-size: var(--aw-text-xs); font-weight: 500;
}
.folder__body { display: flex; flex-direction: column; gap: .0625rem; }
.entry-row { display: flex; align-items: center; padding-left: calc(var(--depth) * .9rem); }
.pack-toggle {
  display: inline-flex; align-items: center; justify-content: center;
  width: 1.25rem; margin-left: .6rem;
  border: 0; background: none; color: var(--aw-muted); cursor: pointer;
}
.pack-toggle .aw-icon { font-size: var(--aw-text-xs); }
.entry {
  flex: 1; min-width: 0;
  display: flex; align-items: center; gap: .5rem;
  padding: .3rem .5rem .3rem 1.6rem;
  border: 1px solid transparent; border-radius: var(--aw-radius-control);
  background: none; color: var(--aw-ink);
  font: inherit; font-size: var(--aw-text-sm); text-align: left; cursor: pointer;
}
.pack-toggle + .entry { padding-left: .3rem; }
.entry:hover { background: var(--aw-panel-wash); }
.entry.on { border-color: var(--aw-accent-line); background: var(--aw-accent-soft); }
.entry > .aw-icon { color: var(--aw-muted); flex: none; }
.entry__title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pack { display: flex; flex-direction: column; padding-left: calc(var(--depth) * .9rem + 1.4rem); }
</style>
