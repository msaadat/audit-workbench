<script setup lang="ts">
import { defineAsyncComponent, inject } from 'vue'

import { useShellLayout } from '../composables/useShellLayout'
import { workspaceContextKey } from '../composables/useWorkspaceContext'
import EngagementRecordTab from '../components/EngagementRecordTab.vue'

// The binder layout lands on Overview (docs/ui-redesign.md §5) at the same
// URL; the classic layout keeps the record until the cutover.
const OverviewView = defineAsyncComponent(() => import('../components/overview/OverviewView.vue'))

/**
 * The workspace landing surface.
 *
 * It used to be the chat, whose most prominent element was a list of
 * auto-titled conversations — twenty-seven of them on the demo engagement,
 * twenty-four repeating the last. That answered "what have I asked for", which
 * is not the question anyone arrives with. The record answers "what was done
 * here, from what, and what did it cost", and the chat is still one click away
 * in the sidecar drawer that every other surface already carries.
 *
 * No rail: this surface has one thing on it.
 */

const { workspace, requestImport } = inject(workspaceContextKey)!
const { binder } = useShellLayout()
</script>

<template>
  <OverviewView v-if="binder" />
  <div v-else class="ui-surface">
    <div class="ui-surface__panel">
      <EngagementRecordTab :workspace="workspace" @import-requested="requestImport" />
    </div>
  </div>
</template>
