<script setup lang="ts">
defineProps<{ label: string }>()
</script>

<template>
  <div class="loading-state" role="status">
    <span class="aw-type-meta">{{ label }}</span>
    <div class="lines" aria-hidden="true"><i /><i /><i /></div>
  </div>
</template>

<style scoped>
.loading-state {
  display: grid;
  gap: var(--aw-space-3);
  padding: var(--aw-space-4);
  border-radius: var(--aw-radius-surface);
  background: var(--aw-panel);
}
.lines { display: grid; gap: .625rem; }
.lines i { height: .625rem; border-radius: var(--aw-radius-pill); background: var(--aw-raised); }
.lines i:first-child { width: 74%; }
.lines i:last-child { width: 48%; }
@media (prefers-reduced-motion: no-preference) {
  .lines { animation: pulse 1.25s ease-in-out .2s infinite alternate; }
  @keyframes pulse { to { opacity: .45; } }
}
</style>
