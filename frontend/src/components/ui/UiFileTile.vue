<script setup lang="ts">
/**
 * File-manager icon tile shared by Documents and Files views.
 */
defineProps<{
  title: string
  tooltip?: string
  meta?: string
  active?: boolean
  draggable?: boolean
}>()

const emit = defineEmits<{
  click: [event: MouseEvent]
  dragstart: [event: DragEvent]
}>()
</script>

<template>
  <button
    type="button"
    class="ui-file-tile"
    :class="{ active }"
    :title="tooltip || title"
    :draggable="draggable ? 'true' : undefined"
    @click="emit('click', $event)"
    @dragstart="draggable && emit('dragstart', $event)"
  >
    <span v-if="$slots.badge" class="ui-file-tile__badge">
      <slot name="badge" />
    </span>
    <span class="ui-file-tile__icon">
      <slot name="icon" />
    </span>
    <span class="ui-file-tile__title">{{ title }}</span>
    <span v-if="$slots.meta || meta" class="ui-file-tile__meta">
      <slot name="meta">{{ meta }}</slot>
    </span>
  </button>
</template>

<style scoped>
.ui-file-tile {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: .45rem;
  padding: 1rem .75rem .75rem;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
  color: inherit;
  font: inherit;
  text-align: center;
  cursor: pointer;
  transition: border-color 120ms ease, box-shadow 120ms ease, transform 120ms ease;
}
.ui-file-tile:hover {
  border-color: var(--aw-teal-line);
  box-shadow: var(--aw-shadow-sm);
  transform: translateY(-1px);
}
.ui-file-tile:hover .ui-file-tile__title {
  color: var(--aw-teal-strong);
}
.ui-file-tile.active {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
}
.ui-file-tile__badge {
  position: absolute;
  top: .5rem;
  right: .5rem;
}
.ui-file-tile__icon {
  display: grid;
  place-items: center;
  width: 3rem;
  height: 3.25rem;
  border-radius: var(--aw-radius-control);
  background: var(--aw-canvas);
  color: var(--aw-ink-soft);
  font-size: 1.35rem;
  margin: .1rem 0 .15rem;
}
.ui-file-tile__title {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
  word-break: break-word;
  color: var(--aw-ink-strong);
  font-size: var(--aw-text-xs);
  font-weight: 600;
  line-height: 1.35;
}
.ui-file-tile__meta {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: .25rem;
  color: var(--aw-muted);
  font-size: var(--aw-text-2xs);
  line-height: 1.2;
}
</style>
