<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import UiFileRow from '../ui/UiFileRow.vue'
import UiFileGrid from '../ui/UiFileGrid.vue'
import UiFileTile from '../ui/UiFileTile.vue'
import UiStateIcon from '../ui/UiStateIcon.vue'
import { awaiting, fileIcon, filesIn, folderActions, holdsFiles, isFreeFile, signOffFor } from './fileTree'
import type { FileFolder, FileNode, FolderAction } from './fileTree'

// The Working files scope owns folder actions. Skills are read-only here.
// Source packs and their individual vouchers are listed in AllFiles.
const props = defineProps<{ folder: FileFolder; selectedId: string; searching: boolean; flat?: boolean; depth?: number; view?: 'grid' | 'list' }>()
const emit = defineEmits<{
  select: [node: FileNode]
  act: [action: FolderAction, folder: FileFolder]
  move: [fileId: string, path: string]
}>()

/** The drag carries a free file's id under the app's own type, never as text. */
const DRAG_TYPE = 'application/x-aw-file'

const all = computed(() => filesIn(props.folder))
const holdsSelected = computed(() => all.value.some(node => node.id === props.selectedId))
const open = ref(
  props.folder.path === 'Working files'
  || holdsSelected.value
  || (all.value.length > 0 && all.value.length <= 12),
)
watch(holdsSelected, value => { if (value) open.value = true })
const shown = computed(() => props.flat || open.value || (props.searching && all.value.length > 0))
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

</script>

<template>
  <div class="folder" :data-working-folder="holdsFiles(folder) ? folder.path : undefined" :class="{ 'folder--grid': view === 'grid', 'folder--root': (depth ?? 0) === 0 }" :style="{ '--depth': depth ?? 0 }">
    <div
      v-if="!flat"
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
        {{ flat ? 'No working files yet. Use Add to create a note or upload a file.' : 'Empty' }}
      </p>
      <UiFileGrid v-if="view === 'grid' && folder.items.length" class="folder-tile-grid">
        <UiFileTile
          v-for="node in folder.items"
          :key="node.id"
          :title="node.title"
          :meta="signOffFor(node)?.label"
          :active="node.id === selectedId"
          :draggable="isFreeFile(node)"
          @dragstart="dragStart($event, node)"
          @click="emit('select', node)"
        >
          <template v-if="signOffFor(node)" #badge>
            <UiStateIcon v-bind="signOffFor(node)!" />
          </template>
          <template #icon>
            <i :class="['aw-icon', fileIcon(node)]" aria-hidden="true" />
          </template>
        </UiFileTile>
      </UiFileGrid>
      <template v-else>
        <div v-for="node in folder.items" :key="node.id" class="entry-row">
          <UiFileRow
            :name="node.title"
            :draggable="isFreeFile(node) ? 'true' : 'false'"
            @dragstart="isFreeFile(node) && dragStart($event, node)"
            @click="emit('select', node)"
          >
            <template #icon><i :class="['aw-icon', fileIcon(node)]" aria-hidden="true" /></template>
            <template v-if="signOffFor(node)" #status>
              <UiStateIcon v-bind="signOffFor(node)!" show-label />
            </template>
          </UiFileRow>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.folder { display: flex; flex-direction: column; }
.folder--root {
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
@media (hover: none) { .folder__actions { display: inline-flex; } }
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
.entry-row + .entry-row { border-top: 1px solid var(--aw-border); }
.entry-row { background: var(--aw-panel); display: flex; align-items: center; padding-left: calc(var(--depth) * .9rem); }
</style>
