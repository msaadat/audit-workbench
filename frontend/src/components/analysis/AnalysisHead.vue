<script setup lang="ts">
import type { SavedAnalysis } from '../../types'
import { useWorkspaceNav } from '../../composables/useWorkspaceNavigation'

/**
 * What this procedure is, at the top of the detail — the test pages' head:
 * the title, the risk it was carried to, and the controls.
 *
 * Authorship and the tables it reads used to sit above the title as a badge
 * and a monospaced join path. Both are said under "What was tested" and in the
 * result's source line, where they explain something; above the title they
 * only pushed it down. The title is edited with the rest of the definition.
 */

const props = defineProps<{
  analysis: SavedAnalysis | null
  /** Shown while creating, where there is no record to name yet. */
  placeholder?: string
}>()
const nav = useWorkspaceNav()
</script>

<template>
  <header class="detail-head">
    <div class="detail-copy">
      <h2>{{ analysis?.title || placeholder || 'New procedure' }}</h2>
      <p v-if="props.analysis?.promotion?.rcm_id" class="detail-meta">
        <button type="button" class="quiet-link" @click="nav.push('rcm-row', { rcm: props.analysis.promotion.rcm_id })">
          For risk {{ props.analysis.promotion.rcm_id }}<i class="aw-icon aw-icon-arrow-up-right" aria-hidden="true" />
        </button>
      </p>
    </div>
    <slot name="actions" />
  </header>
</template>

<style scoped>
.detail-head { display: flex; align-items: flex-start; gap: .625rem; min-width: 0; }
.detail-copy { display: flex; flex-direction: column; gap: .25rem; flex: 1; min-width: 0; }
.detail-head h2 { margin: 0; color: var(--aw-ink-strong); font-size: var(--aw-text-lg); font-weight: 600; letter-spacing: -0.01em; }
.detail-meta { display: flex; align-items: center; gap: .75rem; margin: 0; }
.quiet-link {
  display: inline-flex; align-items: center; gap: .25rem;
  padding: 0; border: 0; background: none; color: var(--aw-ink-soft);
  font: inherit; font-size: var(--aw-text-xs); cursor: pointer;
}
.quiet-link:hover { color: var(--aw-teal-strong); text-decoration: underline; }
.quiet-link .aw-icon { font-size: var(--aw-text-2xs); }
.detail-head :deep(.p-button) { white-space: nowrap; }
</style>
