<script setup lang="ts">
/**
 * Compact segmented toggle between file-manager icon grid and list layout.
 */
defineProps<{ modelValue: 'grid' | 'list' }>()
const emit = defineEmits<{ 'update:modelValue': [value: 'grid' | 'list'] }>()
</script>

<template>
  <div class="ui-view-toggle" role="group" aria-label="Layout">
    <button
      type="button"
      :class="{ active: modelValue === 'grid' }"
      :aria-pressed="modelValue === 'grid'"
      aria-label="Icon grid view"
      v-tooltip.bottom="'Icons'"
      @click="emit('update:modelValue', 'grid')"
    >
      <i class="aw-icon aw-icon-layout-grid" aria-hidden="true" />
    </button>
    <button
      type="button"
      :class="{ active: modelValue === 'list' }"
      :aria-pressed="modelValue === 'list'"
      aria-label="List view"
      v-tooltip.bottom="'List'"
      @click="emit('update:modelValue', 'list')"
    >
      <i class="aw-icon aw-icon-list" aria-hidden="true" />
    </button>
  </div>
</template>

<style scoped>
.ui-view-toggle {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--aw-radius-control);
  background: var(--aw-raised);
}
.ui-view-toggle button {
  display: grid;
  place-items: center;
  width: 1.75rem;
  height: 1.5rem;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--aw-ink-soft);
  cursor: pointer;
}
.ui-view-toggle button.active {
  background: var(--aw-panel);
  color: var(--aw-ink-strong);
  box-shadow: var(--aw-shadow-sm);
}
</style>
