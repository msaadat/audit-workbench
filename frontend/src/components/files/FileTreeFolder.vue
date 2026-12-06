<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import UiStateIcon from '../ui/UiStateIcon.vue'
import { SIGN_OFF, awaiting, fileIcon, filesIn } from './fileTree'
import type { FileFolder, FileNode } from './fileTree'

/**
 * One folder of the folder view, its files and its subfolders.
 *
 * Open when it holds the selected file, and while searching; otherwise as the
 * reader left it. An empty folder is drawn closed and says so: an engagement
 * with nothing in Fieldwork yet is a fact worth seeing.
 */
const props = defineProps<{ folder: FileFolder; selectedId: string; searching: boolean; depth?: number }>()
const emit = defineEmits<{ select: [node: FileNode] }>()

const all = computed(() => filesIn(props.folder))
const holdsSelected = computed(() => all.value.some(node => node.id === props.selectedId))
const open = ref(holdsSelected.value || (props.depth ?? 0) === 0 && all.value.length > 0 && all.value.length <= 12)
watch(holdsSelected, value => { if (value) open.value = true })
const shown = computed(() => open.value || (props.searching && all.value.length > 0))
const waiting = computed(() => awaiting(props.folder))
const empty = computed(() => all.value.length === 0)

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
</script>

<template>
  <div class="folder" :style="{ '--depth': depth ?? 0 }">
    <button
      type="button"
      class="folder__head"
      :aria-expanded="shown"
      :disabled="empty"
      @click="open = !open"
    >
      <i :class="['aw-icon', shown ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right']" aria-hidden="true" />
      <span class="folder__label">{{ folder.label }}</span>
      <span class="folder__count">{{ empty ? 'empty' : all.length }}</span>
      <span v-if="waiting" class="folder__waiting" :title="`${waiting} awaiting sign-off`">{{ waiting }} open</span>
    </button>

    <div v-if="shown" class="folder__body">
      <FileTreeFolder
        v-for="child in folder.folders"
        :key="child.id"
        :folder="child"
        :selected-id="selectedId"
        :searching="searching"
        :depth="(depth ?? 0) + 1"
        @select="node => emit('select', node)"
      />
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
    </div>
  </div>
</template>

<style scoped>
.folder { display: flex; flex-direction: column; }
.folder__head {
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
