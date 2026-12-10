<script setup lang="ts">
// A driver's direction on a unit's risk: an icon, and the word unless compact.
import { computed } from 'vue'
import { directionMeta, type DirectionMeta } from './planDirections'

const props = defineProps<{
  direction?: string | null
  /** A precomputed mark (the grid's net direction) in place of ``direction``. */
  meta?: DirectionMeta
  compact?: boolean
}>()

const shown = computed(() => props.meta ?? directionMeta(props.direction))
</script>

<template>
  <span class="dir-badge" :class="`dir--${shown.tone}`" :title="shown.label">
    <i :class="shown.icon" aria-hidden="true" />
    <span v-if="!compact">{{ shown.label.replace(/^Risk /, '') }}</span>
    <span v-else class="sr-only">{{ shown.label }}</span>
  </span>
</template>

<style scoped>
.dir-badge {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.05rem 0.4rem;
  border: 1px solid var(--aw-border);
  border-radius: 999px;
  font-size: var(--aw-text-xs);
  line-height: 1.4;
  white-space: nowrap;
  text-transform: none;
}

.dir--up {
  background: var(--aw-danger-soft);
  border-color: var(--aw-danger-line);
  color: var(--aw-danger-ink);
}

.dir--down {
  background: var(--aw-ok-soft);
  border-color: var(--aw-ok-line);
  color: var(--aw-ok);
}

.dir--flat,
.dir--unknown {
  background: var(--aw-raised);
  color: var(--aw-ink-soft);
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
</style>
