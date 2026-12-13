<script setup lang="ts">
/** Shared counterpart to UiFileTile. The caller supplies the file's own
 * status and its activation/drag behavior. */
defineProps<{ name: string }>()
</script>

<template>
  <button type="button" class="file-row">
    <span class="format"><slot name="icon" /></span>
    <span class="identity">
      <span class="name">{{ name }}</span>
      <span v-if="$slots.default" class="meta aw-type-meta"><slot /></span>
    </span>
    <span v-if="$slots.status" class="state"><slot name="status" /></span>
    <i class="aw-icon aw-icon-chevron-right" aria-hidden="true" />
  </button>
</template>

<style scoped>
.file-row {
  flex: 1; width: 100%; min-width: 0; display: grid; align-items: center; gap: .75rem;
  grid-template-columns: 1.5rem minmax(0,1fr) auto 1rem;
  padding: .65rem .9rem; text-align: left; background: transparent; border: 0;
  color: var(--aw-ink-strong); font: inherit; font-weight: 500; cursor: pointer;
}
.file-row + .file-row { border-top: 1px solid var(--aw-border); }
.file-row:hover { background: var(--aw-panel-wash); }
.file-row:hover .name { color: var(--aw-teal-strong); }
.file-row > .aw-icon { grid-column: 4; }
.format, .file-row > .aw-icon { color: var(--aw-muted); display: grid; place-items: center; }
.identity { display: grid; gap: .125rem; min-width: 0; overflow-wrap: anywhere; }
.meta { font-weight: 400; }
.state { display: flex; align-items: center; gap: .35rem; font-size: var(--aw-text-sm); color: var(--aw-ink-soft); }
@container workspace-panel (max-width: 32rem) {
  .file-row { gap: .3rem .6rem; grid-template-columns: 1.5rem minmax(0,1fr) 1rem; }
  .state { grid-row: 2; grid-column: 2; }
  .file-row > .aw-icon { grid-column: 3; grid-row: 1; }
}
</style>
